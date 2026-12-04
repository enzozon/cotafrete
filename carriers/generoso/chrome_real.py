"""O Chrome do robô para os portais Generoso e Favorita.

Desde 11/2026 o login dos dois portais tem captcha, e o robô não passa por
ele: o `_entrar` antigo preenchia e-mail e senha e a tela ficava em /login.
A saída (testada pelo Allan num script solto, `generoso.py`) é a mesma de
um vendedor: uma pessoa loga UMA vez num Chrome de verdade, e o robô usa a
sessão que ficou.

Como fica:

- Um Chrome instalado (não o Chromium do Playwright), com perfil próprio em
  `perfil_chrome_portais/` e a porta de depuração aberta só em 127.0.0.1. O
  perfil guarda os cookies: a sessão sobrevive a fechar o Chrome e a
  reiniciar o servidor, enquanto o portal não a derrubar.
- Uma pessoa loga à mão (`python -m carriers.generoso.chrome_real` abre as
  duas telas de login). Nada se conecta ao Chrome enquanto o login não
  passou: no script do Allan, conectar o Selenium antes do captcha fazia o
  portal desconfiar.
- A cotação conecta o Playwright por CDP (`connect_over_cdp`), abre uma aba,
  faz o serviço e fecha SÓ a aba. O Chrome continua aberto.
- `manter_sessao` roda no servidor (web/app.py). Assim que o Cotafrete
  sobe, ele abre o Chrome do robô e deixa a tela de login aberta em cada
  portal deslogado. Depois visita o painel de cada portal de tempos em
  tempos, pelo endpoint HTTP da porta de depuração, sem conectar automação
  nenhuma. É o que mantém a sessão viva entre cotações.

Sessão caída não se conserta sozinha: a cotação sai INTERVENCAO_NECESSARIA
(`SessaoExpirada`), e o robô deixa uma aba aberta no login para a pessoa.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from carriers.base import CredencialRecusada

RAIZ = Path(__file__).resolve().parent.parent.parent

# 9223 e não o 9222 do script solto: os dois rodando juntos brigariam pela
# porta, e o Chrome que sobe na porta ocupada não abre depuração nenhuma.
PORTA = int(os.getenv("PORTAIS_CHROME_PORTA", "9223"))
PERFIL = Path(os.getenv("PORTAIS_CHROME_PERFIL",
                        str(RAIZ / "perfil_chrome_portais")))
CAMINHOS_CHROME = (
    os.getenv("PORTAIS_CHROME_CAMINHO", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.join(os.getenv("LOCALAPPDATA", ""),
                 r"Google\Chrome\Application\chrome.exe"),
)
ESPERA_PORTA_S = 20

# Os portais que o Chrome do robô atende: os dois são a mesma plataforma.
PORTAIS = {
    "Generoso": "https://cliente.generoso.com.br",
    "Favorita": "https://cliente.favorita.com.br",
}
# De quanto em quanto tempo `manter_sessao` visita cada portal, e quanto a
# aba fica aberta para o SPA carregar e o portal ver a sessão em uso.
INTERVALO_MANTER_S = int(os.getenv("PORTAIS_MANTER_MIN", "10")) * 60
ABA_ABERTA_S = 20


class SessaoExpirada(CredencialRecusada):
    """O portal mandou para /login: a sessão do Chrome do robô caiu.

    Filha de `CredencialRecusada` para sair INTERVENCAO_NECESSARIA e não
    repetir: sem uma pessoa resolvendo o captcha, a segunda tentativa cai no
    mesmo /login."""


def endereco() -> str:
    return f"http://127.0.0.1:{PORTA}"


def porta_aberta() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORTA)) == 0


def caminho_do_chrome() -> str:
    for caminho in CAMINHOS_CHROME:
        if caminho and os.path.isfile(caminho):
            return caminho
    raise RuntimeError(
        "não achei o Google Chrome instalado. Instale o Chrome ou ponha o "
        "caminho do chrome.exe em PORTAIS_CHROME_CAMINHO no .env.")


def garantir_aberto(*urls: str) -> None:
    """Sobe o Chrome do robô se ele não estiver no ar. Já no ar, não faz nada.

    Subir não loga: com o perfil guardado a sessão costuma voltar sozinha, e
    quando não volta quem descobre é o `_entrar` da cotação."""
    if porta_aberta():
        return
    PERFIL.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([
        caminho_do_chrome(),
        # A porta só escuta em 127.0.0.1 (padrão do Chrome): quem a alcança
        # usa a sessão logada, então ela não pode sair da máquina.
        f"--remote-debugging-port={PORTA}",
        f"--user-data-dir={PERFIL}",
        "--start-maximized",
        "--no-first-run",
        "--no-default-browser-check",
        *urls,
    ])
    limite = time.time() + ESPERA_PORTA_S
    while not porta_aberta():
        if time.time() > limite:
            raise RuntimeError(
                f"o Chrome do robô não abriu a porta {PORTA} em "
                f"{ESPERA_PORTA_S} s. Se há um Chrome aberto com o mesmo "
                f"perfil ({PERFIL}) sem a porta, feche-o e tente de novo.")
        time.sleep(0.3)


# ------------------------------------------- endpoint HTTP, sem automação
def _pedir(caminho: str, metodo: str = "GET"):
    pedido = urllib.request.Request(endereco() + caminho, method=metodo)
    with urllib.request.urlopen(pedido, timeout=5) as r:
        corpo = r.read()
    try:
        return json.loads(corpo)
    except ValueError:
        return None


def abas() -> list[dict]:
    return [a for a in _pedir("/json") if a.get("type") == "page"]


def abrir_aba(url: str) -> dict:
    # PUT: o Chrome 111+ recusa GET em /json/new.
    return _pedir("/json/new?" + urllib.parse.quote(url, safe=":/?&="),
                  metodo="PUT")


def fechar_aba(id_aba: str) -> None:
    _pedir(f"/json/close/{id_aba}")


def deixar_login_aberto(url_base: str) -> None:
    """Uma aba no login do portal, para a pessoa que vier resolver. Uma só:
    cada cotação com a sessão caída abriria mais uma."""
    try:
        if any(a.get("url", "").startswith(url_base + "/login")
               for a in abas()):
            return
        abrir_aba(url_base + "/login")
    except OSError:
        pass


def _limpar_sobras(url_base: str) -> bool:
    """Fecha o que voltas antigas deixaram no portal e diz se já há uma tela
    de login esperando a pessoa.

    Fica no máximo UMA aba de /login; abas de /dashboard são sempre sobra
    (visita que estourou o tempo, ou a aba onde a pessoa logou). Outras
    páginas do portal, como a /cotacao de uma cotação em andamento, ficam."""
    tem_login = False
    for aba in abas():
        url = aba.get("url", "")
        if url.startswith(url_base + "/login") and not tem_login:
            tem_login = True
        elif (url.startswith(url_base + "/login")
              or url.startswith(url_base + "/dashboard")):
            fechar_aba(aba["id"])
    return tem_login


def visitar(url_base: str) -> bool:
    """Abre o painel do portal numa aba e espera. True = continua logado, e
    a aba fecha. False = o portal mandou para /login, e a aba FICA: é nela
    que a pessoa loga.

    Com uma tela de login já aberta, a sessão está caída e a pessoa ainda não
    entrou: devolve False sem abrir nada. Antes, cada volta abria mais uma
    aba que caía no login e ficava; em um dia o Chrome travava a VM."""
    if _limpar_sobras(url_base):
        return False
    aba = abrir_aba(url_base + "/dashboard")
    logado = True
    try:
        time.sleep(ABA_ABERTA_S)
        url = next((a.get("url", "") for a in abas()
                    if a.get("id") == aba.get("id")), "")
        logado = "/login" not in url
    finally:
        if logado:
            fechar_aba(aba["id"])
    return logado


def manter_sessao(parar: threading.Event | None = None,
                  avisar=print) -> threading.Event:
    """Laço em segundo plano. A primeira volta é na hora: abre o Chrome do
    robô e, em cada portal deslogado, deixa a tela de login aberta para a
    pessoa entrar. Depois, uma volta a cada INTERVALO_MANTER_S visita os
    portais para a sessão não expirar. Chrome fechado no meio do dia volta a
    abrir na volta seguinte.

    Devolve o Event que para o laço."""
    parar = parar or threading.Event()
    caidos: set[str] = set()

    def volta() -> None:
        try:
            garantir_aberto()
        except Exception as exc:  # noqa: BLE001 — o laço não pode morrer
            avisar(f"[cotafrete] Chrome do robô não abriu ({exc}).")
            return
        for nome, url_base in PORTAIS.items():
            try:
                logado = visitar(url_base)
            except Exception as exc:  # noqa: BLE001 — o laço não pode morrer
                avisar(f"[cotafrete] {nome}: visita da sessão falhou "
                       f"({exc!r}).")
                continue
            if logado:
                caidos.discard(nome)
                continue
            # A aba da visita ficou no login; esta só abre outra se a pessoa
            # tiver fechado aquela.
            deixar_login_aberto(url_base)
            if nome not in caidos:
                caidos.add(nome)
                avisar(f"[cotafrete] {nome}: entre à mão no Chrome do robô "
                       f"({url_base}/login). Depois o Cotafrete mantém a "
                       "sessão ativa.")

    def laco() -> None:
        volta()
        while not parar.wait(INTERVALO_MANTER_S):
            volta()

    threading.Thread(target=laco, name="chrome-portais", daemon=True).start()
    return parar


if __name__ == "__main__":
    # Para a pessoa que vai logar: abre o Chrome do robô nas duas telas de
    # login. Com ele já aberto, abre só as abas.
    logins = [u + "/login" for u in PORTAIS.values()]
    if porta_aberta():
        for url in logins:
            abrir_aba(url)
    else:
        garantir_aberto(*logins)
    print("Entre nos portais no Chrome que abriu (captcha e Entrar). "
          "Pode deixar o Chrome aberto: o Cotafrete usa essa sessão.")

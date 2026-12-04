"""A sessão do Chrome do robô (carriers/generoso/chrome_real.py).

Desde 11/2026 o login da Generoso e da Favorita tem captcha. Uma pessoa loga
no Chrome do robô e as cotações usam essa sessão. O que este arquivo prova:

- sessão caída sai INTERVENCAO_NECESSARIA, sem repetir, e deixa UMA aba de
  login aberta para quem vier resolver;
- a cotação fecha a aba dela e solta a conexão, mas não fecha o Chrome;
- a visita que mantém a sessão viva abre e fecha a aba, e diz se caiu.

Nada aqui abre navegador nem toca a rede.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from carriers.base import CredencialRecusada, erro_do_adapter
from carriers.favorita.adapter import FavoritaAdapter
from carriers.generoso import chrome_real
from carriers.generoso.adapter import GenerosoAdapter
from carriers.generoso.chrome_real import SessaoExpirada
from core.models import StatusCotacao


class _Pagina:
    """Só o que o `_entrar` lê: a URL depois do goto e se há campo de senha."""

    def __init__(self, url_final: str, senha_na_tela: bool) -> None:
        self.url = ""
        self._url_final = url_final
        self._senha = senha_na_tela

    def goto(self, url, **_k):
        self.url = self._url_final

    def locator(self, seletor):
        loc = MagicMock()
        loc.count.return_value = 1 if self._senha else 0
        return loc


@pytest.fixture
def logins(monkeypatch):
    abertos: list[str] = []
    monkeypatch.setattr(chrome_real, "deixar_login_aberto", abertos.append)
    return abertos


def test_sessao_caida_vira_intervencao_e_deixa_o_login_aberto(logins):
    a = FavoritaAdapter()
    with pytest.raises(SessaoExpirada) as e:
        a._entrar(_Pagina("https://cliente.favorita.com.br/login", True))

    assert isinstance(e.value, CredencialRecusada), "não pode repetir"
    res = erro_do_adapter(a.slug, e.value)
    assert res.status is StatusCotacao.INTERVENCAO_NECESSARIA
    assert "Favorita" in str(e.value) and "captcha" in str(e.value)
    assert logins == ["https://cliente.favorita.com.br"]


def test_sessao_viva_segue_sem_mexer_no_login(logins):
    GenerosoAdapter()._entrar(
        _Pagina("https://cliente.generoso.com.br/cotacao", False))
    assert logins == []


def test_a_cotacao_fecha_a_aba_e_nao_o_chrome(monkeypatch):
    monkeypatch.setattr(chrome_real, "garantir_aberto", lambda *u: None)
    p = MagicMock()
    browser = p.chromium.connect_over_cdp.return_value
    contexto = MagicMock()
    browser.contexts = [contexto]

    page, fechar = GenerosoAdapter()._abrir_pagina(p)
    fechar()

    p.chromium.connect_over_cdp.assert_called_once_with(chrome_real.endereco())
    assert page is contexto.new_page.return_value, "usa o contexto logado"
    page.close.assert_called_once()
    browser.close.assert_called_once()   # no CDP, só desconecta
    p.chromium.launch.assert_not_called()


def test_fechar_nao_esconde_o_erro_da_cotacao(monkeypatch):
    monkeypatch.setattr(chrome_real, "garantir_aberto", lambda *u: None)
    p = MagicMock()
    p.chromium.connect_over_cdp.return_value.contexts = [MagicMock()]
    page, fechar = GenerosoAdapter()._abrir_pagina(p)
    page.close.side_effect = RuntimeError("Chrome fechado no meio")
    fechar()   # não levanta


def test_so_uma_aba_de_login_por_portal(monkeypatch):
    abertas: list[str] = []
    monkeypatch.setattr(chrome_real, "abas", lambda: [
        {"url": "https://cliente.generoso.com.br/login", "id": "1"}])
    monkeypatch.setattr(chrome_real, "abrir_aba", abertas.append)

    chrome_real.deixar_login_aberto("https://cliente.generoso.com.br")
    chrome_real.deixar_login_aberto("https://cliente.favorita.com.br")

    assert abertas == ["https://cliente.favorita.com.br/login"]


@pytest.mark.parametrize("url_final, logado, fechadas", [
    ("https://cliente.generoso.com.br/dashboard", True, ["7"]),
    # Deslogado, a aba da visita fica: é nela que a pessoa loga.
    ("https://cliente.generoso.com.br/login", False, []),
])
def test_a_visita_diz_se_caiu_e_so_fecha_a_aba_logada(
        monkeypatch, url_final, logado, fechadas):
    fechou: list[str] = []
    abertas: list[dict] = []
    monkeypatch.setattr(chrome_real, "ABA_ABERTA_S", 0)
    monkeypatch.setattr(chrome_real, "abrir_aba",
                        lambda url: abertas.append({"id": "7"}) or {"id": "7"})
    monkeypatch.setattr(chrome_real, "abas", lambda: [
        {"id": a["id"], "url": url_final} for a in abertas])
    monkeypatch.setattr(chrome_real, "fechar_aba", fechou.append)

    assert chrome_real.visitar("https://cliente.generoso.com.br") is logado
    assert fechou == fechadas


class _ChromeFalso:
    """O endpoint HTTP da porta de depuração, com as abas em memória.

    Deslogado, toda aba aberta no portal vai parar em /login, como no
    portal de verdade."""

    def __init__(self, monkeypatch, logado: bool, abas=()) -> None:
        self.logado = logado
        self.lista = [dict(a) for a in abas]
        self._proximo = 100
        monkeypatch.setattr(chrome_real, "ABA_ABERTA_S", 0)
        monkeypatch.setattr(chrome_real, "abas", lambda: list(self.lista))
        monkeypatch.setattr(chrome_real, "abrir_aba", self.abrir)
        monkeypatch.setattr(chrome_real, "fechar_aba", self.fechar)

    def abrir(self, url: str) -> dict:
        self._proximo += 1
        if not self.logado:
            url = url.split("/dashboard")[0].split("/login")[0] + "/login"
        aba = {"id": str(self._proximo), "url": url, "type": "page"}
        self.lista.append(aba)
        return aba

    def fechar(self, id_aba: str) -> None:
        self.lista = [a for a in self.lista if a["id"] != id_aba]

    def urls(self) -> list[str]:
        return sorted(a["url"] for a in self.lista)


GEN = "https://cliente.generoso.com.br"
FAV = "https://cliente.favorita.com.br"


def test_deslogado_o_dia_todo_fica_uma_aba_de_login_por_portal(monkeypatch):
    """O bug de 12/2026: cada volta (10 min) abria um /dashboard que caía em
    /login e ficava. No fim do dia eram centenas de abas e o Chrome travava
    a VM."""
    chrome = _ChromeFalso(monkeypatch, logado=False)
    for _ in range(50):   # ~8 h de voltas
        for url_base in (GEN, FAV):
            assert chrome_real.visitar(url_base) is False
            chrome_real.deixar_login_aberto(url_base)

    assert chrome.urls() == [FAV + "/login", GEN + "/login"]


def test_logado_o_dia_todo_nao_sobra_aba(monkeypatch):
    chrome = _ChromeFalso(monkeypatch, logado=True)
    for _ in range(50):
        assert chrome_real.visitar(GEN) is True
    assert chrome.urls() == []


def test_a_visita_limpa_o_que_sobrou_e_nao_toca_na_cotacao(monkeypatch):
    """Sobras de voltas antigas (visita que estourou o tempo, Chrome que
    reabriu as abas da véspera) fecham. A aba de uma cotação em andamento e
    a de outro portal ficam."""
    chrome = _ChromeFalso(monkeypatch, logado=False, abas=[
        {"id": "1", "url": GEN + "/login"},
        {"id": "2", "url": GEN + "/login"},
        {"id": "3", "url": GEN + "/login?redirect=%2Fdashboard"},
        {"id": "4", "url": GEN + "/dashboard"},
        {"id": "5", "url": GEN + "/cotacao"},
        {"id": "6", "url": FAV + "/login"},
    ])

    assert chrome_real.visitar(GEN) is False

    assert chrome.urls() == [FAV + "/login", GEN + "/cotacao", GEN + "/login"]


def test_quem_logou_na_aba_de_login_volta_a_ser_visitado(monkeypatch):
    """A pessoa logou: a aba de login virou /dashboard. A volta fecha essa
    aba, visita e confirma a sessão."""
    chrome = _ChromeFalso(monkeypatch, logado=True,
                          abas=[{"id": "1", "url": GEN + "/dashboard"}])
    assert chrome_real.visitar(GEN) is True
    assert chrome.urls() == []


def test_na_subida_abre_o_chrome_e_o_login_de_quem_esta_deslogado(
        monkeypatch):
    """O que a pessoa vê ao iniciar o Cotafrete: o Chrome do robô com a tela
    de login de cada portal deslogado. Logado, nada para fazer."""
    subiu: list[bool] = []
    logins: list[str] = []
    avisos: list[str] = []
    monkeypatch.setattr(chrome_real, "garantir_aberto",
                        lambda *u: subiu.append(True))
    monkeypatch.setattr(chrome_real, "visitar",
                        lambda url: "generoso" not in url)
    monkeypatch.setattr(chrome_real, "deixar_login_aberto", logins.append)
    monkeypatch.setattr(chrome_real, "INTERVALO_MANTER_S", 3600)

    parar = chrome_real.manter_sessao(avisar=avisos.append)
    try:
        for _ in range(100):
            if avisos:
                break
            time.sleep(0.02)
    finally:
        parar.set()

    assert subiu, "a primeira volta é na subida, sem esperar o intervalo"
    assert logins == ["https://cliente.generoso.com.br"]
    assert len(avisos) == 1 and "Generoso" in avisos[0]


def test_chrome_que_nao_abre_nao_derruba_o_laco(monkeypatch):
    avisos: list[str] = []

    def falhar(*u):
        raise RuntimeError("não achei o Google Chrome instalado")

    monkeypatch.setattr(chrome_real, "garantir_aberto", falhar)
    monkeypatch.setattr(chrome_real, "INTERVALO_MANTER_S", 3600)
    parar = chrome_real.manter_sessao(avisar=avisos.append)
    try:
        for _ in range(100):
            if avisos:
                break
            time.sleep(0.02)
    finally:
        parar.set()
    assert avisos and "Chrome" in avisos[0]

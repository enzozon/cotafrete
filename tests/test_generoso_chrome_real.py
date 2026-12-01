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
    monkeypatch.setattr(chrome_real, "ABA_ABERTA_S", 0)
    monkeypatch.setattr(chrome_real, "abrir_aba", lambda url: {"id": "7"})
    monkeypatch.setattr(chrome_real, "abas",
                        lambda: [{"id": "7", "url": url_final}])
    monkeypatch.setattr(chrome_real, "fechar_aba", fechou.append)

    assert chrome_real.visitar("https://cliente.generoso.com.br") is logado
    assert fechou == fechadas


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

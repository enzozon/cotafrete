"""Login pelo Maestro: bilhete assinado (/maestro/entrar)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from core.banco import Banco

SEGREDO = "segredo-de-teste-com-32-caracteres!"
BILHETE = ("eyJ2IjoiTUlDSEVMSSIsImUiOiJtaWNoZWxpQGV4ZW1wbG8uY29tIiwibiI6Ik1JQ0hFTEkgREEgU0lMVkEgUklCRUlSTyIsImV4cCI6MTc2NDU5MDQ2MCwibm9uY2UiOiIwMDExMjIzMzQ0NTU2Njc3ODg5OWFhYmJjY2RkZWVmZiJ9"
           ".IvlEEs0PVkrnD9J9fozz5ShgtjooxFRBOykJvhu7VdY")
AGORA = 1764590400


def _b64(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()


def gerar(v="MICHELI", e="micheli@exemplo.com", exp=None, nonce="aa" * 16, segredo=SEGREDO):
    exp = int(time.time()) + 60 if exp is None else exp
    parte = _b64(json.dumps({"v": v, "e": e, "n": "X", "exp": exp, "nonce": nonce},
                            separators=(",", ":")).encode())
    return parte + "." + _b64(hmac.new(segredo.encode(), parte.encode(), hashlib.sha256).digest())


@pytest.fixture
def app_web(tmp_path, monkeypatch):
    from web import app as modulo
    from web import adm, api_dav, dav_ui, maestro_sso
    monkeypatch.setenv("COTAFRETE_SSO_SEGREDO", SEGREDO)
    banco = Banco(tmp_path / "teste.db")
    for mod in (dav_ui, api_dav, maestro_sso):
        monkeypatch.setattr(mod, "banco", banco)
    monkeypatch.setattr(modulo, "banco", banco)
    monkeypatch.setattr(adm, "banco", banco)
    return modulo


@pytest.fixture
def cli(app_web):
    return TestClient(app_web.app, follow_redirects=False)


def test_ler_bilhete_fixture():
    from web.maestro_sso import ler_bilhete
    d = ler_bilhete(BILHETE, SEGREDO, AGORA)
    assert d["v"] == "MICHELI" and d["e"] == "micheli@exemplo.com"


def test_ler_bilhete_recusa():
    from web.maestro_sso import ler_bilhete
    ruim = BILHETE[:-1] + ("A" if BILHETE[-1] != "A" else "B")
    assert ler_bilhete(ruim, SEGREDO, AGORA) is None
    assert ler_bilhete(BILHETE, SEGREDO, 1764590461) is None
    assert ler_bilhete(BILHETE, "outro-segredo-com-32-caracteres-xx", AGORA) is None
    assert ler_bilhete(BILHETE, SEGREDO, AGORA - 61) is None   # exp > agora + 120
    assert ler_bilhete("lixo", SEGREDO, AGORA) is None
    assert ler_bilhete(gerar(v="  "), SEGREDO, int(time.time())) is None
    assert ler_bilhete(gerar(v=""), SEGREDO, int(time.time())) is None


def test_destino_seguro():
    from web.maestro_sso import destino_seguro
    for ok in ("/dav", "/dav/12", "/dav?origem=3"):
        assert destino_seguro(ok) == ok
    for ruim in ("//evil.com", "https://x", "/adm", "/dav/../adm", "/dav/%2e%2e/adm",
                  "/dav/.%2E/adm", "/dav\n","/davx", ""):
        assert destino_seguro(ruim) == "/dav"


def test_entrar_cria_conta_e_abre_sessao(cli, app_web):
    r = cli.get("/maestro/entrar", params={"bilhete": gerar(), "destino": "/dav"})
    assert r.status_code == 303 and r.headers["location"] == "/dav"
    assert "cotafrete_usuario" in r.cookies
    assert app_web.banco.conta("MICHELI") is not None
    assert cli.get("/dav").status_code == 200


def test_entrar_bilhete_reusado(cli):
    b = gerar()
    assert cli.get("/maestro/entrar", params={"bilhete": b}).status_code == 303
    r = cli.get("/maestro/entrar", params={"bilhete": b})
    assert r.status_code == 401
    assert "Este acesso expirou. Feche e abra de novo pelo Maestro." in r.text


def test_entrar_bilhete_invalido(cli):
    r = cli.get("/maestro/entrar", params={"bilhete": "x.y"})
    assert r.status_code == 401 and "cotafrete_usuario" not in r.cookies


def test_entrar_transfere_davs_da_api(cli, app_web):
    b = app_web.banco
    dav_id = b.dav_criar("maestro:MICHELI", "a.xlsx", "h1", "Cli A")
    cli.get("/maestro/entrar", params={"bilhete": gerar()})
    assert b.dav(dav_id, "MICHELI") is not None


def test_entrar_sem_segredo(cli, monkeypatch):
    monkeypatch.delenv("COTAFRETE_SSO_SEGREDO")
    assert cli.get("/maestro/entrar", params={"bilhete": gerar()}).status_code == 503


def test_entrar_segredo_curto(cli, monkeypatch):
    curto = "x" * 31
    monkeypatch.setenv("COTAFRETE_SSO_SEGREDO", curto)
    assert cli.get("/maestro/entrar", params={"bilhete": gerar(segredo=curto)}).status_code == 503


def test_entrar_sem_cache(cli):
    r = cli.get("/maestro/entrar", params={"bilhete": gerar()})
    assert r.status_code == 303 and r.headers["cache-control"] == "no-store"
    assert cli.get("/maestro/entrar", params={"bilhete": "x.y"}).headers["cache-control"] == "no-store"


def test_dav_tem_script_de_moldura(cli):
    cli.get("/maestro/entrar", params={"bilhete": gerar()})
    assert "data-moldura" in cli.get("/dav").text


def test_dav_sem_sessao_em_iframe_da_401(cli):
    r = cli.get("/dav", headers={"Sec-Fetch-Dest": "iframe"})
    assert r.status_code == 401
    assert "Este acesso expirou. Feche e abra de novo pelo Maestro." in r.text


def test_dav_sem_sessao_fora_de_iframe_redireciona(cli):
    r = cli.get("/dav")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_entrar_conta_ambigua(cli, app_web):
    app_web.banco.criar_conta("Ana")
    app_web.banco.criar_conta("ANA")
    r = cli.get("/maestro/entrar", params={"bilhete": gerar(v="ana", e="")})
    assert r.status_code == 409
    assert "Conta ambígua no Cotafrete, peça ao administrador." in r.text


def _assinar_parte(parte: str) -> str:
    return parte + "." + _b64(hmac.new(SEGREDO.encode(), parte.encode(), hashlib.sha256).digest())


def test_ler_bilhete_recusa_nonce_fora_do_formato():
    from web.maestro_sso import ler_bilhete
    agora = int(time.time())
    assert ler_bilhete(gerar(nonce="aa" * 16), SEGREDO, agora) is not None
    for ruim in ("x", "AA" * 16, "aa" * 15, "aa" * 17, "zz" * 16, "aa" * 16 + "\n"):
        assert ler_bilhete(gerar(nonce=ruim), SEGREDO, agora) is None


def test_ler_bilhete_base64_estrito():
    from web.maestro_sso import ler_bilhete
    parte = BILHETE.split(".")[0]
    assert ler_bilhete(_assinar_parte(parte), SEGREDO, AGORA) is not None   # controle
    assert ler_bilhete(_assinar_parte(parte[:10] + "!" + parte[10:]), SEGREDO, AGORA) is None


def test_iframe_liberado_no_dav(cli, monkeypatch):
    monkeypatch.delenv("MAESTRO_ORIGENS", raising=False)
    cli.get("/maestro/entrar", params={"bilhete": gerar(), "destino": "/dav"})
    r = cli.get("/dav")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == "frame-ancestors https://maestro.ventura.inf.br"
    assert "x-frame-options" not in r.headers


def test_iframe_bloqueado_fora_do_dav(cli):
    r = cli.get("/login")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == "frame-ancestors 'none'"


def test_iframe_caminho_parecido():
    from web.maestro_sso import cabecalho_de_iframe
    o = "https://maestro.ventura.inf.br"
    assert cabecalho_de_iframe("/davx", o) is None
    assert cabecalho_de_iframe("/dav", o) == "frame-ancestors " + o
    assert cabecalho_de_iframe("/dav/x", o) == "frame-ancestors " + o
    assert cabecalho_de_iframe("/maestro/entrar", o) == "frame-ancestors " + o
    assert cabecalho_de_iframe("/dav", "") is None


def test_iframe_origens_vazias_desliga(cli, monkeypatch):
    monkeypatch.setenv("MAESTRO_ORIGENS", "")
    cli.get("/maestro/entrar", params={"bilhete": gerar(), "destino": "/dav"})
    r = cli.get("/dav")
    assert r.headers["x-frame-options"] == "DENY"

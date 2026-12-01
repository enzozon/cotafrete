"""Login pelo Maestro: o portal entrega um bilhete assinado e o Cotafrete abre a sessão.

Bilhete: base64url(JSON) + "." + base64url(HMAC-SHA256(segredo, parte1)), sem
padding, validade curta e uso único (nonce). `banco` e `abrir_sessao` são
injetados por web/app.py (importar web.app daqui seria circular). O bilhete
nunca vai para log.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from core.banco import ContaAmbigua

router = APIRouter(include_in_schema=False)

# Injetados por web/app.py.
banco = None
abrir_sessao = None
pedido_https = None

_JANELA_S = 120
# Sem `%`: `%2e%2e` seria segmento `..` codificado e o navegador o resolveria.
_DESTINO = re.compile(r"^/dav([/?][A-Za-z0-9_\-/?=&.]*)?$")
_NONCE = re.compile(r"[0-9a-f]{32}")
_FRASE_EXPIROU = "Este acesso expirou. Feche e abra de novo pelo Maestro."
_FRASE_AMBIGUA = "Conta ambígua no Cotafrete, peça ao administrador."


def origens_do_maestro() -> str:
    """Origens do Maestro que podem enquadrar o DAV (vazio = ninguém)."""
    return os.environ.get("MAESTRO_ORIGENS", "https://maestro.ventura.inf.br").strip()


def cabecalho_de_iframe(caminho: str, origens: str) -> str | None:
    """Valor de CSP que libera o iframe só para o Maestro, ou None (bloqueio padrão)."""
    if not origens:
        return None
    if caminho == "/dav" or caminho.startswith("/dav/") or caminho == "/maestro/entrar":
        return "frame-ancestors " + origens
    return None


def _desfazer_b64(texto: str) -> bytes:
    # validate=True: caractere fora do alfabeto base64url invalida o bilhete.
    return base64.b64decode(texto + "=" * (-len(texto) % 4), altchars=b"-_", validate=True)


def ler_bilhete(bilhete: str, segredo: str, agora: int) -> dict | None:
    """Payload do bilhete, ou None se for inválido, vencido ou sem vendedor."""
    try:
        parte, assinatura = bilhete.split(".")
        esperada = hmac.new(segredo.encode(), parte.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(esperada, _desfazer_b64(assinatura)):
            return None
        dados = json.loads(_desfazer_b64(parte))
        exp = dados["exp"]
        if isinstance(exp, bool) or not isinstance(exp, int):
            return None
        if exp < agora or exp > agora + _JANELA_S:
            return None
        if not isinstance(dados.get("v"), str) or not dados["v"].strip():
            return None
        if not isinstance(dados.get("nonce"), str) or not _NONCE.fullmatch(dados["nonce"]):
            return None
        return dados
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        return None


def destino_seguro(destino: str) -> str:
    """Só caminhos de /dav; qualquer outra coisa (ou `..`) vira /dav."""
    if ".." in destino or not _DESTINO.fullmatch(destino):
        return "/dav"
    return destino


def _pagina(status: int, frase: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><p>{frase}</p>",
                        status_code=status, headers={"Cache-Control": "no-store"})


def pagina_expirou() -> HTMLResponse:
    r = _pagina(401, _FRASE_EXPIROU)
    r.headers["Cache-Control"] = "no-store"
    return r


@router.get("/maestro/entrar")
def entrar(request: Request, bilhete: str = "", destino: str = "/dav"):
    segredo = os.environ.get("COTAFRETE_SSO_SEGREDO", "")
    if len(segredo) < 32:
        return _pagina(503, "Login pelo Maestro não configurado.")
    agora = int(time.time())
    dados = ler_bilhete(bilhete, segredo, agora)
    if dados is None or not banco.usar_nonce(dados["nonce"], dados["exp"]):
        return _pagina(401, _FRASE_EXPIROU)
    vendedor = dados["v"].strip()
    email = str(dados.get("e") or "").strip()
    try:
        conta, _ = banco.garantir_conta_maestro(vendedor)
    except ContaAmbigua:
        return _pagina(409, _FRASE_AMBIGUA)
    donos = ["maestro:" + vendedor] + (["maestro:" + email] if email else [])
    banco.vincular_maestro(conta, donos)
    resp = abrir_sessao(conta, pedido_https(request), destino_seguro(destino))
    resp.headers["Cache-Control"] = "no-store"
    return resp

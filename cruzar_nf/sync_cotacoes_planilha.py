"""Planilha antiga dos estagiários: aba COTAÇÃO <- COTAÇÕES.json do portal, no fim do dia.

Os robôs do Coupa/Vale gravam as cotações só no COTAÇÕES.json. Esta rodada leva
para a aba COTAÇÃO da "PLANILHA DE CONTROLE VALE - ESTAGIARIOS (copia 1).xlsx":

1. cotação (número) que está no JSON e não está na planilha: acrescenta todas as
   linhas dela no fim da aba, na ordem do JSON;
2. cotação que já está na planilha: atualiza RESPOSTA e VENDEDOR quando o JSON
   tem valor preenchido e diferente. Valor vazio no JSON nunca apaga a planilha,
   RESPONDIDO na planilha nunca volta, e texto livre na RESPOSTA (ex.: "INST.
   VALE") fica como está;
3. o resto da planilha não muda: o Excel é editado no XML (estilos, filtro,
   links e a aba PEDIDOS intactos), com backup, temporário na mesma pasta,
   troca de uma vez e conferência célula a célula depois.

Planilha aberta no Excel: adia (a tarefa tenta de novo). Não guarda estado: a
rodada só olha o que está no JSON e na planilha, então repetir não duplica.

Com --pedidos-tambem, depois roda a sincronização de pedidos que já existe
(sync_planilha_portal --gravar), para o que entrou no portal depois das 12:30.

    python -m cruzar_nf.sync_cotacoes_planilha            (prévia, não grava)
    python -m cruzar_nf.sync_cotacoes_planilha --gravar --diario --pedidos-tambem

Compatível com Python 3.8.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import io
import json
import os
import re
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

import openpyxl
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.utils.datetime import to_excel

from cruzar_nf import nf_planilha as NP

ARQ_RELATORIO = "sync_cotacoes_planilha.json"
PREFIXO_BACKUP = "PLANILHA antes das cotacoes"
MANTER_BACKUPS = 10
ATUALIZAVEIS = ("RESPOSTA", "VENDEDOR")
HORA_DIARIO = dt.time(18, 0)        # --diario: só depois disto, uma rodada concluída por dia
MAX_TEXTO = 32767                   # limite de caracteres de uma célula do Excel
TENTATIVAS_JSON = 5

RESPONDIDO, NAO_RESPONDIDO, RASCUNHO = "RESPONDIDO", "NÃO RESPONDIDO", "RASCUNHO"


class Adiado(RuntimeError):
    """Planilha aberta ou mudando: nada foi gravado, a próxima tentativa refaz."""


# -- normalização -------------------------------------------------------------

def _sem_acento(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in texto if not unicodedata.combining(c))


def nome_coluna(nome: Any) -> str:
    """'MARCAS ' / 'Cotação' / 'COTAÃ‡ÃƒO' -> 'MARCAS' / 'COTACAO'."""
    texto = _sem_acento(str(nome or "")).upper().strip()
    return re.sub(r"[^A-Z0-9 ]", "", texto).strip()


def numero(valor: Any) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor).strip()


def status(valor: Any) -> str:
    """RESPONDIDO, NÃO RESPONDIDO, RASCUNHO, '' (vazio) ou None (texto livre)."""
    texto = str(valor or "").strip().upper()
    if not texto:
        return ""
    if texto in ("RESPONDIDO", "RESPONDIDA"):
        return RESPONDIDO
    if texto == RASCUNHO:
        return RASCUNHO
    if texto.startswith("N") and texto.endswith(("RESPONDIDO", "RESPONDIDA")):   # aceita o "NÃƒO" quebrado
        return NAO_RESPONDIDO
    return None


def data_vencimento(texto: Any) -> Optional[dt.date]:
    """Mesma regra do planilha_manager: DD/MM; MM/DD só quando o segundo número não cabe em mês."""
    m = re.fullmatch(r"\s*(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\s*", str(texto or ""))
    if not m:
        return None
    p1, p2, ano = map(int, m.groups())
    ano += 2000 if ano < 100 else 0
    dia, mes = (p2, p1) if p2 > 12 else (p1, p2)
    try:
        return dt.date(ano, mes, dia)
    except ValueError:
        return None


def _texto_limpo(valor: Any) -> str:
    texto = str(valor)
    texto = "".join(c if (ord(c) >= 32 or c in "\t\n\r") else " " for c in texto)
    texto = re.sub("[\ud800-\udfff￾￿]", " ", texto)
    return texto[:MAX_TEXTO]


# -- leitura ------------------------------------------------------------------

def ler_json(caminho: str) -> List[Dict[str, Any]]:
    """Linhas do COTAÇÕES.json. O gerenciador troca o arquivo inteiro: lê de novo se mudou no meio."""
    for _ in range(TENTATIVAS_JSON):
        antes = NP._assinatura(caminho)
        dados = Path(caminho).read_bytes()
        if NP._assinatura(caminho) == antes:
            break
        time.sleep(1)
    else:
        raise Adiado("COTAÇÕES.json mudou durante a leitura.")
    banco = json.loads(dados.decode("utf-8-sig"))
    linhas = banco.get("COTAÇÃO") if isinstance(banco, dict) else None
    if not isinstance(linhas, list):
        raise ValueError("COTAÇÕES.json sem a lista COTAÇÃO.")
    saida = []
    for linha in linhas:
        if isinstance(linha, dict):
            saida.append({nome_coluna(k): v for k, v in linha.items()})
    return saida


def titulo_aba(nomes: List[str]) -> str:
    for nome in nomes:
        if nome_coluna(nome).startswith("COTAC"):
            return nome
    raise NP.GravacaoRecusada("A planilha não tem a aba COTAÇÃO.")


def ler_planilha(original: bytes) -> Dict[str, Any]:
    """Cabeçalho (nome -> letra), valores das linhas e células com fórmula da aba COTAÇÃO."""
    w = openpyxl.load_workbook(io.BytesIO(original), data_only=False)
    try:
        s = w[titulo_aba(w.sheetnames)]
        colunas = {}
        for c in s[1]:
            nome = nome_coluna(c.value)
            if nome and nome not in colunas:
                colunas[nome] = c.column_letter
        if "COTACAO" not in colunas:
            raise NP.GravacaoRecusada("Aba COTAÇÃO sem a coluna COTAÇÃO no cabeçalho.")
        largura = max(openpyxl.utils.column_index_from_string(l) for l in colunas.values())
        linhas, formulas = {}, set()
        for row in s.iter_rows(min_row=2, max_col=largura):
            valores = {}
            for c in row:
                if c.data_type == "f":
                    formulas.add(c.coordinate)
                valores[c.column_letter] = c.value
            if any(v is not None and str(v).strip() != "" for v in valores.values()):
                linhas[row[0].row] = valores
        return {"aba": s.title, "colunas": colunas, "linhas": linhas, "formulas": formulas, "epoch": w.epoch}
    finally:
        w.close()


# -- plano --------------------------------------------------------------------

def _valor_json(rows: List[Dict[str, Any]], campo: str) -> str:
    """Valor da cotação no JSON: o último preenchido; na RESPOSTA, o status mais avançado."""
    valores = [str(r.get(campo) or "").strip() for r in rows]
    valores = [v for v in valores if v]
    if not valores:
        return ""
    if campo == "RESPOSTA":
        achados = {status(v) for v in valores}
        for s in (RESPONDIDO, RASCUNHO, NAO_RESPONDIDO):
            if s in achados:
                return s
        return ""                       # só texto livre no JSON: não leva
    return valores[-1]


def planejar(cotacoes: List[Dict[str, Any]], planilha: Dict[str, Any]) -> Dict[str, Any]:
    colunas, linhas, formulas = planilha["colunas"], planilha["linhas"], planilha["formulas"]
    col_num = colunas["COTACAO"]
    na_planilha: Dict[str, List[int]] = {}
    for n, valores in linhas.items():
        k = numero(valores.get(col_num))
        if k:
            na_planilha.setdefault(k, []).append(n)

    do_json: Dict[str, List[Dict[str, Any]]] = {}
    for r in cotacoes:
        k = numero(r.get("COTACAO"))
        if k:
            do_json.setdefault(k, []).append(r)

    novas: List[Dict[str, Any]] = []
    mudancas: Dict[int, Dict[str, str]] = {}
    exemplos: Dict[str, List[str]] = {"bloqueadas": [], "texto_livre": []}
    for k, rows in do_json.items():           # dict mantém a ordem do JSON
        if k not in na_planilha:
            # Todas as linhas da cotação com o mesmo VENDEDOR/RESPOSTA (a regra da atualização abaixo):
            # assim a próxima rodada não tem o que corrigir.
            comum = {campo: _valor_json(rows, campo) for campo in ATUALIZAVEIS}
            for r in rows:
                novas.append(dict(r, **{campo: v for campo, v in comum.items() if v}))
            continue
        for campo in ATUALIZAVEIS:
            if campo not in colunas:
                continue
            alvo = _valor_json(rows, campo)
            if not alvo:
                continue
            col = colunas[campo]
            for n in na_planilha[k]:
                atual = linhas[n].get(col)
                if campo == "RESPOSTA":
                    s = status(atual)
                    if s is None:
                        exemplos["texto_livre"].append("%s%s" % (col, n))
                        continue
                    if s == alvo or s == RESPONDIDO:
                        continue
                elif numero(atual).upper() == alvo.upper():
                    continue
                if "%s%s" % (col, n) in formulas:
                    exemplos["bloqueadas"].append("%s%s" % (col, n))
                    continue
                mudancas.setdefault(n, {})[campo] = alvo
    return {"novas": novas, "mudancas": mudancas, "cotacoes_novas": len({numero(r.get("COTACAO")) for r in novas}),
            "texto_livre": len(exemplos["texto_livre"]), "bloqueadas": exemplos["bloqueadas"][:20]}


# -- edição do XML ------------------------------------------------------------

def _celula(ref: str, estilo: Optional[str], campo: str, valor: Any, epoch: Any) -> str:
    s = ' s="%s"' % estilo if estilo is not None else ""
    if valor is None or str(valor).strip() == "":
        return '<c r="%s"%s/>' % (ref, s)
    if isinstance(valor, bool):
        valor = str(valor)
    if campo == "VENCIMENTO":
        d = data_vencimento(valor)
        if d is not None:
            return '<c r="%s"%s><v>%s</v></c>' % (ref, s, int(to_excel(dt.datetime(d.year, d.month, d.day), epoch)))
    if campo == "COTACAO":
        texto = numero(valor)
        if re.fullmatch(r"[1-9]\d{0,14}", texto):   # número de verdade, como as linhas antigas
            return '<c r="%s"%s><v>%s</v></c>' % (ref, s, texto)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return '<c r="%s"%s><v>%s</v></c>' % (ref, s, valor)
    return '<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (
        ref, s, escape(_texto_limpo(valor)))


def _celulas_da_linha(linha: str, n: int) -> Tuple[str, List[str]]:
    fim = linha.index(">") + 1
    abertura = linha[:fim]
    if abertura.endswith("/>"):
        return abertura[:-2].rstrip() + ">", []
    corpo = linha[fim:-len("</row>")]
    celulas = NP.CELL_RE.findall(corpo)
    if "".join(celulas) != corpo:
        raise NP.GravacaoRecusada("Formato inesperado na linha %s da aba COTAÇÃO; nada foi gravado." % n)
    return abertura, celulas


def _estilos(celulas: List[str]) -> Dict[str, Optional[str]]:
    saida = {}
    for c in celulas:
        m = NP.ESTILO_RE.search(c)
        saida[NP.REF_RE.search(c).group(1)] = m.group(1) if m else None
    return saida


def _por_coluna(celulas: List[str], novas: Dict[str, str]) -> List[str]:
    """Troca/insere as células `novas` (letra -> xml) mantendo a ordem das colunas."""
    atuais = [(NP._num_coluna(NP.REF_RE.search(c).group(1)), c) for c in celulas]
    trocadas = {NP._num_coluna(col): xml for col, xml in novas.items()}
    junto = {n: c for n, c in atuais}
    junto.update(trocadas)
    return [junto[n] for n in sorted(junto)]


def preparar(original: bytes, planilha: Dict[str, Any], plano: Dict[str, Any]) -> Tuple[bytes, Dict[str, Tuple[str, Any]], int]:
    """Devolve o xlsx novo, as células esperadas (ref -> (campo, valor)) e quantas linhas entraram."""
    colunas, epoch = planilha["colunas"], planilha["epoch"]
    parte = NP.parte_da_aba(original, planilha["aba"].strip().upper())
    with zipfile.ZipFile(io.BytesIO(original)) as z:
        xml = z.read(parte).decode("utf-8")
    if "</sheetData>" not in xml:
        raise NP.GravacaoRecusada("Aba COTAÇÃO sem linhas reconhecíveis.")
    linhas_xml = {int(m.group(1)): m.group(0) for m in NP.ROW_RE.finditer(xml)}
    esperadas: Dict[str, Tuple[str, Any]] = {}
    por_linha: Dict[int, Dict[str, str]] = {}

    for n, campos in plano["mudancas"].items():
        _ab, celulas = _celulas_da_linha(linhas_xml[n], n)
        estilos = _estilos(celulas)
        for campo, valor in campos.items():
            col = colunas[campo]
            ref = "%s%s" % (col, n)
            por_linha.setdefault(n, {})[col] = _celula(ref, estilos.get(col), campo, valor, epoch)
            esperadas[ref] = (campo, valor)

    novas_xml: Dict[int, str] = {}
    ultima = max(planilha["linhas"]) if planilha["linhas"] else 1
    if plano["novas"]:
        # Modelo de estilo: a última linha com VENCIMENTO em data (número); senão a última com valor.
        col_venc = colunas.get("VENCIMENTO")
        modelo = None
        if col_venc:
            modelo = next((n for n in sorted(planilha["linhas"], reverse=True)
                           if isinstance(planilha["linhas"][n].get(col_venc), (dt.date, dt.datetime))), None)
        modelo = modelo or ultima
        if modelo not in linhas_xml:
            raise NP.GravacaoRecusada("Não achei a linha modelo para acrescentar cotações.")
        abertura_modelo, celulas_modelo = _celulas_da_linha(linhas_xml[modelo], modelo)
        estilos = _estilos(celulas_modelo)
        abertura_modelo = re.sub(r'\s+(?:spans|hidden|ht|customHeight|collapsed|outlineLevel)="[^"]*"', "",
                                 abertura_modelo)
        for numero_linha, linha in enumerate(plano["novas"], ultima + 1):
            corpo = []
            for campo, col in sorted(colunas.items(), key=lambda x: NP._num_coluna(x[1])):
                ref = "%s%s" % (col, numero_linha)
                if ref in planilha["formulas"]:
                    raise NP.GravacaoRecusada("Não substituo fórmula em %s." % ref)
                valor = linha.get(campo)
                corpo.append(_celula(ref, estilos.get(col), campo, valor, epoch))
                esperadas[ref] = (campo, valor)
            abertura = re.sub(r'\br="\d+"', 'r="%s"' % numero_linha, abertura_modelo)
            novas_xml[numero_linha] = abertura + "".join(corpo) + "</row>"
        ultima_nova = ultima + len(plano["novas"])
        # Linhas vazias só formatadas depois da última com valor: a nova entra no lugar delas.
        ocupadas = [n for n in linhas_xml if ultima < n <= ultima_nova]
        for n in ocupadas:
            _ab, celulas = _celulas_da_linha(linhas_xml[n], n)
            if any(re.search(r"<(?:v|is|f)\b", c) for c in celulas):
                raise NP.GravacaoRecusada("Linha %s depois da última cotação tem valor; revisar a planilha." % n)

    def trocar(m: "re.Match[str]") -> str:
        n = int(m.group(1))
        if n in novas_xml:
            return novas_xml.pop(n)
        if n not in por_linha:
            return m.group(0)
        abertura, celulas = _celulas_da_linha(m.group(0), n)
        return abertura + "".join(_por_coluna(celulas, por_linha[n])) + "</row>"

    novo = NP.ROW_RE.sub(trocar, xml)
    if plano["novas"]:
        # Cada linha nova entra antes da primeira linha existente com número maior (ou no fim).
        restantes = sorted(novas_xml)
        depois = sorted(n for n in linhas_xml if restantes and n > restantes[0])
        for alvo in depois:
            grupo = [n for n in restantes if n < alvo]
            if grupo:
                marca = re.search(r'<row\b[^>]*?\br="%s"' % alvo, novo).start()
                novo = novo[:marca] + "".join(novas_xml[n] for n in grupo) + novo[marca:]
                restantes = [n for n in restantes if n >= alvo]
        if restantes:
            novo = novo.replace("</sheetData>", "".join(novas_xml[n] for n in restantes) + "</sheetData>", 1)
        fim = ultima + len(plano["novas"])

        def dimensao(m: "re.Match[str]") -> str:
            a, b, c, d = range_boundaries(m.group(1))
            return '<dimension ref="%s%s:%s%s"' % (get_column_letter(a), b, get_column_letter(c), max(d or 1, fim))
        novo = re.sub(r'<dimension ref="([^"]+)"', dimensao, novo, count=1)

    xlsx = NP._reempacotar(original, {parte: novo.encode("utf-8")})
    return xlsx, esperadas, len(plano["novas"])


def conferir(original: bytes, novo: bytes, planilha: Dict[str, Any], esperadas: Dict[str, Tuple[str, Any]],
             acrescentadas: int) -> None:
    """Partes fora da aba iguais; células antigas não autorizadas iguais; esperadas com o valor certo."""
    parte = NP.parte_da_aba(original, planilha["aba"].strip().upper())
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(novo)) as d:
        if a.namelist() != d.namelist():
            raise NP.GravacaoRecusada("Partes do XLSX mudaram.")
        for nome in a.namelist():
            if nome != parte and a.read(nome) != d.read(nome):
                raise NP.GravacaoRecusada("Parte não autorizada mudou: %s" % nome)
        xa, xd = a.read(parte).decode("utf-8"), d.read(parte).decode("utf-8")
    fora = lambda x: re.sub(r"<dimension\b[^>]*/>", "", NP.ROW_RE.sub("", x))
    if fora(xa) != fora(xd):
        raise NP.GravacaoRecusada("Metadados da aba COTAÇÃO mudaram.")
    ca = {NP.REF_RE.search(c).group(0): c for c in NP.CELL_RE.findall(xa)}
    cd = {NP.REF_RE.search(c).group(0): c for c in NP.CELL_RE.findall(xd)}
    for ref, c in ca.items():
        if ref[3:-1] not in esperadas and cd.get(ref) != c:
            raise NP.GravacaoRecusada("Célula não autorizada mudou: %s" % ref[3:-1])
    if len(NP.ROW_RE.findall(xd)) < len(NP.ROW_RE.findall(xa)):
        raise NP.GravacaoRecusada("Linhas sumiram da aba COTAÇÃO.")
    depois = ler_planilha(novo)
    if len(depois["linhas"]) != len(planilha["linhas"]) + acrescentadas:
        raise NP.GravacaoRecusada("Número de linhas diferente do plano.")
    for ref, (campo, valor) in esperadas.items():
        col, n = re.match(r"([A-Z]+)(\d+)", ref).groups()
        lido = depois["linhas"].get(int(n), {}).get(col)
        if not _igual(campo, lido, valor):
            raise NP.GravacaoRecusada("Célula diferente do esperado: %s" % ref)


def _igual(campo: str, lido: Any, valor: Any) -> bool:
    if valor is None or str(valor).strip() == "":
        return lido is None or str(lido).strip() == ""
    if campo == "VENCIMENTO" and data_vencimento(valor) is not None:
        if isinstance(lido, dt.datetime):
            lido = lido.date()
        return lido == data_vencimento(valor)
    if campo == "COTACAO":
        return numero(lido) == numero(valor)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return lido == valor
    return str(lido) == _texto_limpo(valor)


# -- rodada -------------------------------------------------------------------

def _guardar_backup(dados: bytes, pasta: str) -> str:
    os.makedirs(pasta, exist_ok=True)
    arq = os.path.join(pasta, "%s %s.xlsx" % (PREFIXO_BACKUP, dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")))
    with open(arq, "wb") as f:
        f.write(dados)
    for velho in sorted(glob.glob(os.path.join(pasta, PREFIXO_BACKUP + " *.xlsx")))[:-MANTER_BACKUPS]:
        os.remove(velho)
    return arq


def _ler_relatorio(pasta: str) -> Dict[str, Any]:
    try:
        return json.loads((Path(pasta) / ARQ_RELATORIO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _salvar_relatorio(pasta: str, dados: Dict[str, Any]) -> None:
    os.makedirs(pasta, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sync_cotacoes_", dir=pasta)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(pasta, ARQ_RELATORIO))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def atualizar_cotacoes(planilha: str, caminho_cotacoes: str, pasta_dados: str, gravar: bool = False,
                       antes_de_trocar: Any = None) -> Dict[str, Any]:
    """Uma rodada. Sem `gravar` só calcula (prévia)."""
    from cruzar_nf.sincronizar import trava
    cotacoes = ler_json(caminho_cotacoes)
    assinatura = NP._assinatura(planilha)
    original = Path(planilha).read_bytes()
    if NP._assinatura(planilha) != assinatura:
        raise Adiado("Planilha mudou durante a leitura.")
    lida = ler_planilha(original)
    plano = planejar(cotacoes, lida)
    r = {"cotacoes_novas": plano["cotacoes_novas"], "linhas_novas": len(plano["novas"]),
         "celulas_atualizadas": sum(len(v) for v in plano["mudancas"].values()),
         "resposta_texto_livre_mantida": plano["texto_livre"], "bloqueadas_formula": plano["bloqueadas"],
         "exemplos_novas": [numero(x.get("COTACAO")) for x in plano["novas"][:10]], "gravou": False}
    if not plano["novas"] and not plano["mudancas"]:
        return r
    novo, esperadas, acrescentadas = preparar(original, lida, plano)
    conferir(original, novo, lida, esperadas, acrescentadas)
    if not gravar:
        return r
    os.makedirs(pasta_dados, exist_ok=True)
    with trava(pasta_dados, "Cotações na planilha", arquivo=NP.ARQ_TRAVA):
        aberta = NP.esta_aberta(planilha)
        if aberta:
            raise Adiado(aberta)
        if NP._assinatura(planilha) != assinatura:
            raise Adiado("Planilha mudou antes de gravar; tento de novo na próxima rodada.")
        r["backup_planilha"] = _guardar_backup(original, os.path.join(pasta_dados, NP.PASTA_BACKUPS))
        fd, tmp = tempfile.mkstemp(prefix="~sync_cotacoes_", suffix=".tmp", dir=str(Path(planilha).resolve().parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(novo)
            if antes_de_trocar:
                antes_de_trocar()
            if NP.esta_aberta(planilha) or NP._assinatura(planilha) != assinatura:
                raise Adiado("Planilha mudou ou foi aberta antes da troca.")
            NP._trocar(tmp, planilha)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if Path(planilha).read_bytes() != novo:
            raise NP.GravacaoRecusada("Planilha mudou logo depois da troca; confira o backup %s." % r["backup_planilha"])
    r["gravou"] = True
    return r


def rodar(planilha: str, caminho_cotacoes: str, caminho_pedidos: str, pasta_dados: str, gravar: bool,
          diario: bool, pedidos_tambem: bool, agora: Optional[dt.datetime] = None) -> Dict[str, Any]:
    agora = agora or dt.datetime.now()
    hoje = agora.strftime("%d/%m/%Y")
    rel = _ler_relatorio(pasta_dados) if gravar else {}
    if diario and (agora.time() < HORA_DIARIO or (
            rel.get("cotacoes", {}).get("concluido_em", "").startswith(hoje)
            and (not pedidos_tambem or rel.get("pedidos", {}).get("concluido_em", "").startswith(hoje)))):
        return {"sem_mudanca": True}
    saida: Dict[str, Any] = {"em": agora.strftime("%d/%m/%Y %H:%M:%S")}
    partes = [("cotacoes", lambda: atualizar_cotacoes(planilha, caminho_cotacoes, pasta_dados, gravar))]
    if pedidos_tambem:
        partes.append(("pedidos", lambda: _pedidos(planilha, caminho_pedidos, pasta_dados, gravar)))
    for nome, fazer in partes:
        if diario and rel.get(nome, {}).get("concluido_em", "").startswith(hoje):
            saida[nome] = rel[nome]
            continue
        try:
            res = fazer()
            if res.pop("adiado", False):
                res = {"adiado": True, "aviso": res.get("aviso")}
            else:
                res["concluido_em"] = agora.strftime("%d/%m/%Y %H:%M:%S")
        except Adiado as e:
            res = {"adiado": True, "aviso": str(e)}
        except Exception as e:   # uma parte com erro não impede a outra
            res = {"erro": "%s: %s" % (type(e).__name__, e)}
        saida[nome] = res
    if gravar:
        _salvar_relatorio(pasta_dados, saida)
    return saida


def _pedidos(planilha: str, caminho_pedidos: str, pasta_dados: str, gravar: bool) -> Dict[str, Any]:
    """Segunda passada da sincronização de pedidos que já existe (a tarefa das 12:30 continua)."""
    from cruzar_nf import sync_planilha_portal as SP
    r = SP.sincronizar(planilha, caminho_pedidos, pasta_dados, gravar)
    return {"gravou": bool(r.get("gravou")), "adiado": bool(r.get("adiado")), "aviso": r.get("aviso"),
            "contagens": {k: len(r.get(k, [])) for k in SP.LISTAS}}


def main(argv: Optional[List[str]] = None) -> int:
    from dotenv import load_dotenv
    from cruzar_nf.cadastro_pedidos import PLANILHA_PADRAO
    from cruzar_nf.sincronizar import DADOS_PADRAO, PEDIDOS_PADRAO
    load_dotenv()
    pedidos = os.environ.get("SYNC_NF_PEDIDOS") or PEDIDOS_PADRAO
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--planilha", default=os.environ.get("CADASTRO_PLANILHA") or PLANILHA_PADRAO)
    ap.add_argument("--cotacoes", default=os.environ.get("SYNC_NF_COTACOES")
                    or os.path.join(os.path.dirname(pedidos), "COTAÇÕES.json"))
    ap.add_argument("--pedidos", default=pedidos)
    ap.add_argument("--dados", default=os.environ.get("SYNC_NF_DADOS") or DADOS_PADRAO)
    ap.add_argument("--gravar", action="store_true", help="sem isto é só prévia")
    ap.add_argument("--diario", action="store_true", help="só depois das 18:00, uma rodada concluída por dia")
    ap.add_argument("--pedidos-tambem", action="store_true", help="depois roda a sincronização de pedidos")
    a = ap.parse_args(argv)
    r = rodar(a.planilha, a.cotacoes, a.pedidos, a.dados, a.gravar, a.diario, a.pedidos_tambem)
    if r.get("sem_mudanca"):
        return 0
    print(json.dumps(r, ensure_ascii=False, indent=1))
    partes = [v for k, v in r.items() if isinstance(v, dict)]
    if any(p.get("erro") for p in partes):
        return 1
    return 3 if any(p.get("adiado") for p in partes) else 0


if __name__ == "__main__":
    raise SystemExit(main())

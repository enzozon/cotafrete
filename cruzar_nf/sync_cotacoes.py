"""Aba COTAÇÃO da planilha dos estagiários ⇄ COTAÇÕES.json do portal.

Botão "Atualizar Excel" da planilha_vale.html (serviços `previa_excel` e
`atualizar_excel` em maestro.py). Sem foto de três pontas: a regra é só
completar, nunca sobrescrever.

- cotação que só existe de um lado é acrescentada no outro;
- campo vazio de um lado e preenchido do outro é copiado;
- campo preenchido dos dois lados com valores diferentes vira conflito
  (aparece no resumo, ninguém é sobrescrito).

Par: número da COTAÇÃO + começo do ITEM (sem acento, maiúsculo). Números
repetidos casam na ordem em que aparecem. Sobrou um de cada lado com o mesmo
número (o item foi reescrito)? Casam também.

Excel: edição cirúrgica do XML da aba (mesmo cuidado do planilha_edicao, que é
só da aba PEDIDOS). Planilha aberta no Excel = a parte do Excel fica para
depois; o portal é atualizado mesmo assim. Portal: mesma trava de arquivo do
gerenciador (`COTAÇÕES.json.lock`) e conferência de que ninguém gravou no meio.

    python -m cruzar_nf.sync_cotacoes [--gravar]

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
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
from openpyxl.utils.datetime import to_excel

from cruzar_nf import nf_planilha as NP
from cruzar_nf.arquivo_pedidos import ConflitoGravacao, _assinatura, trava_pedidos

ABA = 'COTAÇÃO'
CAMPOS = ('COTAÇÃO', 'VENCIMENTO', 'ITEM', 'QUANTIDADE', 'LOCALIDADE', 'VENDEDOR', 'MODELOS', 'MARCAS ', 'RESPOSTA')
TAM_CHAVE_ITEM = 40
PASTA_BACKUPS = 'backups_cotacoes'
MANTER_BACKUPS = 20
MAX_LISTA = 200
FMT_DATA = '%d/%m/%Y'


# -- normalização ---------------------------------------------------------------

def vazio(v: Any) -> bool:
    return v is None or str(v).strip() == ''


def texto(v: Any) -> str:
    """Valor como o portal guarda: texto, data dd/mm/aaaa, número sem '.0'."""
    if vazio(v):
        return ''
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime(FMT_DATA)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _simples(v: Any) -> str:
    s = unicodedata.normalize('NFKD', texto(v)).encode('ascii', 'ignore').decode().upper()
    return re.sub(r'[^A-Z0-9]+', ' ', s).strip()


def _data(v: Any) -> Optional[dt.date]:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    m = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{4})', texto(v))
    if m:
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _datas_possiveis(v: Any) -> set:
    """O JSON antigo tem datas americanas (5/27/2025): vale dd/mm ou mm/dd."""
    if isinstance(v, (dt.date, dt.datetime)):
        return {_data(v)}
    m = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{4})', texto(v))
    if not m:
        return set()
    a, b, ano = int(m.group(1)), int(m.group(2)), int(m.group(3))
    saida = set()
    for dia, mes in ((a, b), (b, a)):
        try:
            saida.add(dt.date(ano, mes, dia))
        except ValueError:
            pass
    return saida


def iguais(campo: str, a: Any, b: Any) -> bool:
    if campo == 'VENCIMENTO':
        da, db = _datas_possiveis(a), _datas_possiveis(b)
        if da and db:
            return bool(da & db)
    return _simples(a) == _simples(b)


def chave(cotacao: Any, item: Any) -> Tuple[str, str]:
    return texto(cotacao), _simples(item)[:TAM_CHAVE_ITEM]


def _campo(registro: Dict[str, Any], nome: str) -> Any:
    """Nome tolerante a espaço sobrando ('MARCAS ' x 'MARCAS')."""
    if nome in registro:
        return registro[nome]
    alvo = nome.strip().upper()
    return next((v for k, v in registro.items() if str(k).strip().upper() == alvo), None)


def eh_cotacao(registro: Dict[str, Any]) -> bool:
    numero = _campo(registro, 'COTAÇÃO')
    if vazio(numero) or isinstance(numero, (dt.date, dt.datetime)):
        return False
    # Data colada no lugar do número (o Excel transformou "19/11" em data): não é cotação.
    return not re.fullmatch(r'\d{1,2}[-/](?:[A-Za-z]{3}|\d{1,2})(?:[-/]\d{2,4})?(?: 00:00:00)?', texto(numero))


# -- comparação -----------------------------------------------------------------

def comparar(linhas: List[Tuple[int, Dict[str, Any]]], portal: List[Any]) -> Dict[str, Any]:
    """linhas: (nº da linha no Excel, campos); portal: lista do COTAÇÕES.json."""
    por_chave_excel: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    por_chave_portal: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    excel = dict(linhas)
    ignoradas = []
    for n, r in linhas:
        if eh_cotacao(r):
            por_chave_excel[chave(_campo(r, 'COTAÇÃO'), _campo(r, 'ITEM'))].append(n)
        elif any(not vazio(v) for v in r.values()):
            ignoradas.append(n)
    for i, r in enumerate(portal):
        if isinstance(r, dict) and eh_cotacao(r):
            por_chave_portal[chave(_campo(r, 'COTAÇÃO'), _campo(r, 'ITEM'))].append(i)
    pares, sobra_excel, sobra_portal = [], [], []
    for k in set(por_chave_excel) | set(por_chave_portal):
        a, b = por_chave_excel.get(k, []), por_chave_portal.get(k, [])
        pares.extend(zip(a, b))
        sobra_excel.extend(a[len(b):])
        sobra_portal.extend(b[len(a):])
    # O item foi reescrito de um lado: sobrou exatamente um de cada com o mesmo número.
    num_e: Dict[str, List[int]] = defaultdict(list)
    num_p: Dict[str, List[int]] = defaultdict(list)
    for n in sobra_excel:
        num_e[texto(_campo(excel[n], 'COTAÇÃO'))].append(n)
    for i in sobra_portal:
        num_p[texto(_campo(portal[i], 'COTAÇÃO'))].append(i)
    for numero, ns in num_e.items():
        if len(ns) == 1 and len(num_p.get(numero, [])) == 1:
            pares.append((ns[0], num_p[numero][0]))
            sobra_excel.remove(ns[0])
            sobra_portal.remove(num_p[numero][0])

    preencher_excel: Dict[int, Dict[str, Any]] = {}
    preencher_portal: Dict[int, Dict[str, str]] = {}
    conflitos = []
    for n, i in sorted(pares):
        e, p = excel[n], portal[i]
        for campo in CAMPOS:
            ve, vp = _campo(e, campo), _campo(p, campo)
            if vazio(ve) and not vazio(vp):
                preencher_excel.setdefault(n, {})[campo] = vp
            elif vazio(vp) and not vazio(ve):
                preencher_portal.setdefault(i, {})[campo] = texto(ve)
            elif not vazio(ve) and not iguais(campo, ve, vp):
                conflitos.append({'cotacao': texto(_campo(e, 'COTAÇÃO')), 'linha': n, 'campo': campo.strip(),
                                  'excel': texto(ve), 'portal': texto(vp)})
    return {
        'pares': len(pares),
        'so_no_portal': sorted(sobra_portal),          # índices do portal: entram no Excel
        'so_no_excel': sorted(sobra_excel),            # linhas do Excel: entram no portal
        'preencher_excel': preencher_excel,
        'preencher_portal': preencher_portal,
        'conflitos': conflitos,
        'ignoradas': ignoradas,
    }


# -- leitura --------------------------------------------------------------------

def ler_excel(original: bytes) -> Tuple[List[Tuple[int, Dict[str, Any]]], Dict[str, str], set]:
    """Linhas (com número), coluna de cada campo e células com fórmula."""
    w = openpyxl.load_workbook(io.BytesIO(original), read_only=True, data_only=False)
    try:
        titulo = next((t for t in w.sheetnames if t.strip().upper() == ABA), None)
        if titulo is None:
            raise NP.GravacaoRecusada('A planilha não tem a aba %s.' % ABA)
        s = w[titulo]
        cab = next(s.iter_rows(max_row=1, values_only=True))
        nomes = {}
        for idx, c in enumerate(cab, 1):
            if c is None or str(c).strip() == '':
                continue
            nome = next((x for x in CAMPOS if x.strip().upper() == str(c).strip().upper()), None)
            if nome:
                if nome in nomes:
                    raise NP.GravacaoRecusada('Coluna repetida na aba %s: %s' % (ABA, nome.strip()))
                nomes[nome] = idx
        faltam = [c.strip() for c in CAMPOS if c not in nomes]
        if faltam:
            raise NP.GravacaoRecusada('Faltam colunas na aba %s: %s' % (ABA, ', '.join(faltam)))
        colunas = {nome: get_column_letter(idx) for nome, idx in nomes.items()}
        ultima_col = max(nomes.values())
        linhas, formulas = [], set()
        for row in s.iter_rows(min_row=2, max_col=ultima_col):
            n = next((c.row for c in row if getattr(c, 'row', None)), None)
            if n is None:
                continue
            campos = {}
            for nome, idx in nomes.items():
                c = row[idx - 1] if idx - 1 < len(row) else None
                v = getattr(c, 'value', None)
                if getattr(c, 'data_type', None) == 'f':
                    formulas.add('%s%s' % (colunas[nome], n))
                    v = None
                campos[nome] = v
            if any(not vazio(v) for v in campos.values()):
                linhas.append((n, campos))
        return linhas, colunas, formulas
    finally:
        w.close()


def ler_portal(caminho: str) -> Tuple[Dict[str, Any], bytes]:
    for _ in range(10):   # o gerenciador grava sem temporário: JSON cortado = espera e lê de novo
        antes = _assinatura(caminho)
        original = Path(caminho).read_bytes()
        try:
            banco = json.loads(original.decode('utf-8-sig'))
        except ValueError:
            import time
            time.sleep(1)
            continue
        if _assinatura(caminho) == antes:
            if not isinstance(banco, dict) or not isinstance(banco.get('COTAÇÃO'), list):
                raise ValueError('Estrutura inválida: %s' % caminho)
            return banco, original
    raise ConflitoGravacao('Não consegui ler o %s inteiro (alguém gravando).' % os.path.basename(caminho))


# -- edição do Excel ------------------------------------------------------------

def _valor_excel(nome: str, valor: Any, epoch: Any, data_como_numero: bool = True) -> Any:
    v = texto(valor)
    if nome == 'COTAÇÃO' and re.fullmatch(r'[1-9]\d{0,14}', v):
        return int(v)
    if nome == 'VENCIMENTO' and data_como_numero and _data(v):
        d = _data(v)
        return to_excel(dt.datetime(d.year, d.month, d.day), epoch)
    return v


def _celula(ref: str, valor: Any, estilo: Optional[str]) -> str:
    s = ' s="%s"' % estilo if estilo is not None else ''
    if vazio(valor):
        return '<c r="%s"%s/>' % (ref, s)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return '<c r="%s"%s><v>%s</v></c>' % (ref, s, valor)
    t = str(valor)
    t = ''.join(ch for ch in t if ord(ch) >= 32 or ch in '\t\n\r')
    from xml.sax.saxutils import escape
    return '<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, s, escape(t))


def _celulas_da_linha(linha: str) -> Tuple[str, List[str]]:
    fim = linha.index('>') + 1
    abertura = linha[:fim]
    if abertura.endswith('/>'):
        return abertura[:-2].rstrip() + '>', []
    corpo = linha[fim:-len('</row>')]
    celulas = NP.CELL_RE.findall(corpo)
    if ''.join(celulas) != corpo:
        raise NP.GravacaoRecusada('Formato inesperado numa linha da aba %s.' % ABA)
    return abertura, celulas


def _montar_linha(abertura: str, celulas: Dict[str, str]) -> str:
    ordem = sorted(celulas, key=column_index_from_string)
    abertura = re.sub(r'\s+spans="[^"]*"', '', abertura)
    return abertura + ''.join(celulas[c] for c in ordem) + '</row>'


def preparar_excel(original: bytes, colunas: Dict[str, str], formulas: set,
                   mudancas: Dict[int, Dict[str, Any]], novas: List[Dict[str, Any]],
                   data_como_numero: bool = True) -> Tuple[bytes, Dict[str, Tuple[str, Any]]]:
    """Devolve o xlsx novo e as células esperadas (ref -> (campo, valor gravado)).
    data_como_numero: o VENCIMENTO entra como data de verdade (estilo da última linha)
    só se a última linha preenchida também tem data; senão vai como texto dd/mm/aaaa."""
    parte = NP.parte_da_aba(original, ABA)
    with zipfile.ZipFile(io.BytesIO(original)) as z:
        xml0 = z.read(parte).decode('utf-8')
        nomes_zip = z.namelist()
        rels = parte.rsplit('/', 1)[0] + '/_rels/' + parte.rsplit('/', 1)[1] + '.rels'
        tem_tabela = rels in nomes_zip and any(
            r.get('Type', '').endswith('/table') for r in ET.fromstring(z.read(rels)))
    if novas and tem_tabela:
        raise NP.GravacaoRecusada('A aba %s tem tabela do Excel; acrescentar linhas exige revisão.' % ABA)
    w = openpyxl.load_workbook(io.BytesIO(original), read_only=True)
    epoch = w.epoch
    w.close()
    linhas = {int(m.group(1)): m.group(0) for m in NP.ROW_RE.finditer(xml0)}
    if not linhas or '</sheetData>' not in xml0:
        raise NP.GravacaoRecusada('Estrutura de linhas não reconhecida na aba %s.' % ABA)
    com_valor = [n for n, l in linhas.items() if re.search(r'<(?:v|is|f)\b', l)]
    modelo = max(com_valor) if com_valor else None
    estilos_modelo = {}
    if modelo:
        for c in _celulas_da_linha(linhas[modelo])[1]:
            ref = NP.REF_RE.search(c).group(1)
            m = NP.ESTILO_RE.search(c)
            estilos_modelo[ref] = m.group(1) if m else None
    esperadas: Dict[str, Tuple[str, Any]] = {}
    novas_linhas: Dict[int, str] = {}

    def aplicar(numero: int, campos: Dict[str, Any], existente: Optional[str]) -> str:
        if existente is not None:
            abertura, lista = _celulas_da_linha(existente)
        else:
            base = linhas[modelo].split('>', 1)[0] + '>' if modelo else '<row r="0">'
            abertura = re.sub(r'\br="\d+"', 'r="%s"' % numero, base)
            abertura = re.sub(r'\s+(?:hidden|ht|customHeight|spans)="[^"]*"', '', abertura)
            if abertura.endswith('/>'):
                abertura = abertura[:-2].rstrip() + '>'
            lista = []
        celulas = {NP.REF_RE.search(c).group(1): c for c in lista}
        for nome, valor in campos.items():
            col = colunas[nome]
            ref = '%s%s' % (col, numero)
            if ref in formulas:
                raise NP.GravacaoRecusada('Não substituo fórmula em %s.' % ref)
            atual = celulas.get(col)
            m = NP.ESTILO_RE.search(atual) if atual else None
            estilo = m.group(1) if m else estilos_modelo.get(col)
            gravado = _valor_excel(nome, valor, epoch, data_como_numero)
            celulas[col] = _celula(ref, gravado, estilo)
            esperadas[ref] = (nome, gravado)
        return _montar_linha(abertura, celulas)

    trocadas = {n: aplicar(n, campos, linhas[n]) for n, campos in mudancas.items()}
    proxima = (max(com_valor) if com_valor else 1) + 1
    ultima = proxima + len(novas) - 1
    for numero, registro in enumerate(novas, proxima):
        campos = {nome: _campo(registro, nome) for nome in CAMPOS if not vazio(_campo(registro, nome))}
        if numero in linhas:
            trocadas[numero] = aplicar(numero, campos, linhas[numero])
        else:
            novas_linhas[numero] = aplicar(numero, campos, None)
    xml = NP.ROW_RE.sub(lambda m: trocadas.get(int(m.group(1)), m.group(0)), xml0)
    if novas_linhas:
        # Cada linha nova entra antes da próxima linha já existente (só formatada) ou no fim.
        existentes = sorted(n for n in linhas if n > proxima - 1)
        blocos: Dict[Optional[int], List[str]] = defaultdict(list)
        for numero in sorted(novas_linhas):
            seguinte = next((n for n in existentes if n > numero), None)
            blocos[seguinte].append(novas_linhas[numero])
        for seguinte, lista in blocos.items():
            alvo = trocadas.get(seguinte, linhas[seguinte]) if seguinte else '</sheetData>'
            xml = xml.replace(alvo, ''.join(lista) + alvo, 1)

        def dimension(m: 're.Match[str]') -> str:
            a, b, c, d = range_boundaries(m.group(1))
            return '<dimension ref="%s%s:%s%s"' % (get_column_letter(a), b, get_column_letter(c), max(d, ultima))
        xml = re.sub(r'<dimension ref="([^"]+)"', dimension, xml, count=1)
        from cruzar_nf.planilha_edicao import _intervalos
        xml = _intervalos(xml, ultima)
        ns = {'m': NP.NS_MAIN}
        for mescla in ET.fromstring(xml0).findall('m:mergeCells/m:mergeCell', ns):
            if range_boundaries(mescla.get('ref'))[3] >= proxima:
                raise NP.GravacaoRecusada('Mesclagem alcança as linhas novas.')
    from cruzar_nf.planilha_edicao import _remover_links
    xml = _remover_links(xml, esperadas)
    novo = NP._reempacotar(original, {parte: xml.encode('utf-8')})
    conferir_excel(original, novo, parte, esperadas)
    return novo, esperadas


def conferir_excel(antes: bytes, depois: bytes, parte: str, esperadas: Dict[str, Tuple[str, Any]]) -> None:
    """Só a aba COTAÇÃO muda, e nela só as células esperadas."""
    with zipfile.ZipFile(io.BytesIO(antes)) as a, zipfile.ZipFile(io.BytesIO(depois)) as d:
        if a.namelist() != d.namelist():
            raise NP.GravacaoRecusada('Partes do XLSX mudaram.')
        for nome in a.namelist():
            if nome != parte and a.read(nome) != d.read(nome):
                raise NP.GravacaoRecusada('Parte não autorizada mudou: %s' % nome)

    def valores(dados: bytes) -> Dict[str, Any]:
        w = openpyxl.load_workbook(io.BytesIO(dados), read_only=True, data_only=False)
        try:
            s = w[next(t for t in w.sheetnames if t.strip().upper() == ABA)]
            return {c.coordinate: c.value for row in s.iter_rows() for c in row
                    if getattr(c, 'coordinate', None) and c.value is not None}
        finally:
            w.close()
    va, vd = valores(antes), valores(depois)
    for ref in set(va) | set(vd):
        if ref in esperadas:
            continue
        if va.get(ref) != vd.get(ref):
            raise NP.GravacaoRecusada('Célula não autorizada mudou: %s' % ref)
    for ref, (nome, valor) in esperadas.items():
        lido = vd.get(ref)
        if isinstance(lido, dt.datetime) and isinstance(valor, (int, float)):
            continue   # data gravada como número de série: o openpyxl devolve datetime
        if texto(lido) != texto(valor) and not (vazio(lido) and vazio(valor)):
            raise NP.GravacaoRecusada('Célula diferente do esperado: %s' % ref)


# -- rodada ---------------------------------------------------------------------

def _backup(dados: bytes, pasta: Path, prefixo: str, sufixo: str) -> str:
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / ('%s %s%s' % (prefixo, dt.datetime.now().strftime('%Y-%m-%d_%H-%M-%S'), sufixo))
    arq.write_bytes(dados)
    for velho in sorted(glob.glob(str(pasta / ('%s *%s' % (prefixo, sufixo)))))[:-MANTER_BACKUPS]:
        os.remove(velho)
    return str(arq)


def _novo_portal(registro: Dict[str, Any]) -> Dict[str, str]:
    return {nome: texto(_campo(registro, nome)) for nome in CAMPOS}


def gravar_portal(caminho: str, original: bytes, banco: Dict[str, Any], plano: Dict[str, Any],
                  linhas: Dict[int, Dict[str, Any]], pasta: Path) -> int:
    """Aplica o plano no JSON. Falha se alguém gravou desde a leitura (nada é perdido)."""
    lista = banco['COTAÇÃO']
    n = 0
    for i, campos in plano['preencher_portal'].items():
        for nome, valor in campos.items():
            alvo = next((k for k in lista[i] if str(k).strip().upper() == nome.strip().upper()), nome)
            lista[i][alvo] = valor
            n += 1
    for linha in plano['so_no_excel']:
        lista.append(_novo_portal(linhas[linha]))
        n += 1
    if not n:
        return 0
    novo = json.dumps(banco, indent=1, ensure_ascii=False).encode('utf-8')
    _backup(original, pasta / PASTA_BACKUPS, 'COTACOES antes do Excel', '.json')
    fd, tmp = tempfile.mkstemp(prefix='maestro-', suffix='.tmp', dir=os.path.dirname(os.path.abspath(caminho)))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(novo)
            f.flush()
            os.fsync(f.fileno())
        with trava_pedidos(caminho):
            if Path(caminho).read_bytes() != original:
                raise ConflitoGravacao('O portal gravou cotações enquanto eu comparava; clique de novo.')
            os.replace(tmp, caminho)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return n


def sincronizar(planilha: str, caminho_cotacoes: str, pasta_dados: str, gravar: bool = False,
                progresso: Callable[[str], None] = lambda _m: None) -> Dict[str, Any]:
    pasta = Path(pasta_dados)
    progresso('Lendo a aba COTAÇÃO da planilha...')
    assinatura = os.stat(planilha).st_mtime_ns, os.stat(planilha).st_size
    original = Path(planilha).read_bytes()
    linhas, colunas, formulas = ler_excel(original)
    progresso('Lendo as cotações do portal...')
    banco, original_portal = ler_portal(caminho_cotacoes)
    plano = comparar(linhas, banco['COTAÇÃO'])
    por_linha = dict(linhas)
    portal = banco['COTAÇÃO']
    bloqueadas = []
    for n in list(plano['preencher_excel']):
        campos = plano['preencher_excel'][n]
        for nome in list(campos):
            if '%s%s' % (colunas[nome], n) in formulas:
                bloqueadas.append('%s%s' % (colunas[nome], n))
                del campos[nome]
        if not campos:
            del plano['preencher_excel'][n]
    r = {
        'excel_linhas': len(linhas), 'portal_cotacoes': len(portal), 'pares': plano['pares'],
        'faltam_no_excel': len(plano['so_no_portal']), 'faltam_no_portal': len(plano['so_no_excel']),
        'campos_no_excel': sum(len(c) for c in plano['preencher_excel'].values()),
        'campos_no_portal': sum(len(c) for c in plano['preencher_portal'].values()),
        'conflitos': len(plano['conflitos']), 'formulas': len(bloqueadas), 'ignoradas': len(plano['ignoradas']),
        'gravou_excel': False, 'gravou_portal': False, 'adiado_excel': None,
        'listas': {
            'faltam_no_excel': [texto(_campo(portal[i], 'COTAÇÃO')) for i in plano['so_no_portal'][:MAX_LISTA]],
            'faltam_no_portal': [texto(_campo(por_linha[n], 'COTAÇÃO')) for n in plano['so_no_excel'][:MAX_LISTA]],
            'conflitos': plano['conflitos'][:MAX_LISTA],
        },
    }
    if not gravar:
        return r
    novas = [portal[i] for i in plano['so_no_portal']]
    if plano['preencher_excel'] or novas:
        aberta = NP.esta_aberta(planilha)
        if aberta:
            r['adiado_excel'] = aberta
        else:
            progresso('Preparando a planilha (%s linha(s) nova(s), %s campo(s))...' % (len(novas), r['campos_no_excel']))
            ultima_data = next((_campo(c, 'VENCIMENTO') for _n, c in reversed(linhas)
                                if not vazio(_campo(c, 'VENCIMENTO'))), None)
            novo, _esperadas = preparar_excel(original, colunas, formulas, plano['preencher_excel'], novas,
                                              isinstance(ultima_data, (dt.date, dt.datetime)))
            _backup(original, pasta / PASTA_BACKUPS, 'PLANILHA antes das cotacoes', '.xlsx')
            fd, tmp = tempfile.mkstemp(prefix='~sync_cotacoes_', suffix='.tmp',
                                       dir=str(Path(planilha).resolve().parent))
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(novo)
                if NP.esta_aberta(planilha) or (os.stat(planilha).st_mtime_ns, os.stat(planilha).st_size) != assinatura:
                    raise NP.GravacaoRecusada('A planilha mudou ou foi aberta enquanto eu preparava; clique de novo.')
                NP._trocar(tmp, planilha)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            if Path(planilha).read_bytes() != novo:
                raise NP.GravacaoRecusada('A planilha mudou logo depois de gravar; confira o backup em %s.' % PASTA_BACKUPS)
            r['gravou_excel'] = True
    if plano['preencher_portal'] or plano['so_no_excel']:
        progresso('Gravando no portal...')
        r['gravou_portal'] = gravar_portal(caminho_cotacoes, original_portal, banco, plano, por_linha, pasta) > 0
    return r


def resumo(r: Dict[str, Any], gravou: bool) -> str:
    if gravou:
        partes = []
        if r['gravou_excel']:
            partes.append('Excel: +%s cotação(ões), %s campo(s) preenchido(s)' % (r['faltam_no_excel'], r['campos_no_excel']))
        elif r.get('adiado_excel'):
            partes.append('Excel NÃO atualizado: %s' % r['adiado_excel'])
        if r['gravou_portal']:
            partes.append('portal: +%s cotação(ões), %s campo(s) preenchido(s)' % (r['faltam_no_portal'], r['campos_no_portal']))
        if not partes:
            partes.append('nada a copiar')
    else:
        partes = ['faltam no Excel: %s cotação(ões) e %s campo(s)' % (r['faltam_no_excel'], r['campos_no_excel']),
                  'faltam no portal: %s cotação(ões) e %s campo(s)' % (r['faltam_no_portal'], r['campos_no_portal'])]
    if r['conflitos']:
        partes.append('%s divergência(s) não mexida(s)' % r['conflitos'])
    if r['formulas']:
        partes.append('%s célula(s) com fórmula puladas' % r['formulas'])
    return 'Cotações — ' + '; '.join(partes)


def main(argv: Optional[List[str]] = None) -> int:
    from cruzar_nf.cadastro_pedidos import PLANILHA_PADRAO
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--planilha', default=os.environ.get('CADASTRO_PLANILHA') or PLANILHA_PADRAO)
    ap.add_argument('--cotacoes', required=True, help='caminho do COTAÇÕES.json')
    ap.add_argument('--dados', default='.')
    ap.add_argument('--gravar', action='store_true')
    a = ap.parse_args(argv)
    r = sincronizar(a.planilha, a.cotacoes, a.dados, gravar=a.gravar, progresso=print)
    print(resumo(r, a.gravar))
    print(json.dumps(r['listas'], ensure_ascii=False, indent=1)[:4000])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

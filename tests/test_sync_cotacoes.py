"""Aba COTAÇÃO ⇄ COTAÇÕES.json sobre arquivos sintéticos, nunca produção."""
import datetime as dt
import json

import openpyxl
import pytest

from cruzar_nf import sync_cotacoes as SC
from cruzar_nf.nf_planilha import GravacaoRecusada

CAB = list(SC.CAMPOS)


def cot(n, item='ITEM', resposta='', vendedor='ANA', venc='10/11/2026'):
    return dict(zip(CAB, [str(n), venc, item, '1 UN', 'ITABIRA', vendedor, '', '', resposta]))


@pytest.fixture
def cenario(tmp_path):
    def montar(excel, portal):
        w = openpyxl.Workbook()
        p = w.active
        p.title = 'PEDIDOS'
        p.append(['PEDIDO'])
        s = w.create_sheet('COTAÇÃO')
        s.append(CAB)
        for linha in excel:
            s.append([linha.get(c) for c in CAB])
        xlsx = tmp_path / 'planilha.xlsx'
        w.save(xlsx)
        js = tmp_path / 'COTAÇÕES.json'
        js.write_text(json.dumps({'COTAÇÃO': portal}, ensure_ascii=False), encoding='utf-8')
        dados = tmp_path / 'dados'
        dados.mkdir(exist_ok=True)
        return str(xlsx), str(js), str(dados)
    return montar


def ler_excel(xlsx):
    w = openpyxl.load_workbook(xlsx)
    s = w['COTAÇÃO']
    return [dict(zip(CAB, r)) for r in s.iter_rows(min_row=2, values_only=True)]


def test_previa_nao_grava(cenario):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A'}], [cot(1, 'A'), cot(2, 'B')])
    antes = (open(xlsx, 'rb').read(), open(js, 'rb').read())
    r = SC.sincronizar(xlsx, js, dados)
    assert r['faltam_no_excel'] == 1 and r['faltam_no_portal'] == 0
    assert (open(xlsx, 'rb').read(), open(js, 'rb').read()) == antes


def test_completa_os_dois_lados_sem_sobrescrever(cenario):
    excel = [{'COTAÇÃO': 1, 'ITEM': 'A', 'VENDEDOR': 'ANA', 'RESPOSTA': None},
             {'COTAÇÃO': 3, 'ITEM': 'C', 'VENDEDOR': 'BIA', 'MODELOS': 'M1'},
             {'COTAÇÃO': 4, 'ITEM': 'D', 'VENDEDOR': 'CAIO', 'VENCIMENTO': dt.datetime(2026, 11, 10)}]
    portal = [cot(1, 'A', resposta='RESPONDIDO'), cot(2, 'B'), cot(4, 'D', vendedor='DUDA')]
    portal[2]['MODELOS'] = ''
    xlsx, js, dados = cenario(excel, portal)
    r = SC.sincronizar(xlsx, js, dados, gravar=True)
    assert r['gravou_excel'] and r['gravou_portal']
    linhas = ler_excel(xlsx)
    assert linhas[0]['RESPOSTA'] == 'RESPONDIDO'                     # vazio no Excel: preenchido
    assert linhas[2]['VENDEDOR'] == 'CAIO'                           # divergente: Excel intacto
    assert [l['COTAÇÃO'] for l in linhas] == [1, 3, 4, 2]            # a 2 entrou no fim
    assert isinstance(linhas[3]['VENCIMENTO'], dt.datetime)
    banco = json.loads(open(js, encoding='utf-8').read())['COTAÇÃO']
    assert [c['COTAÇÃO'] for c in banco] == ['1', '2', '4', '3']     # a 3 entrou no portal
    assert banco[2]['VENDEDOR'] == 'DUDA'                            # divergente: portal intacto
    assert banco[3]['MODELOS'] == 'M1'
    assert r['conflitos'] == 1
    again = SC.sincronizar(xlsx, js, dados)
    assert (again['faltam_no_excel'], again['faltam_no_portal'], again['campos_no_excel'],
            again['campos_no_portal']) == (0, 0, 0, 0)


def test_data_americana_do_portal_nao_e_divergencia(cenario):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A', 'VENCIMENTO': dt.datetime(2025, 5, 27)}],
                              [cot(1, 'A', venc='5/27/2025')])
    assert SC.sincronizar(xlsx, js, dados)['conflitos'] == 0


def test_numero_repetido_casa_na_ordem_e_item_reescrito_casa_pelo_numero(cenario):
    excel = [{'COTAÇÃO': 7, 'ITEM': 'X'}, {'COTAÇÃO': 7, 'ITEM': 'X'}, {'COTAÇÃO': 8, 'ITEM': 'velho'}]
    xlsx, js, dados = cenario(excel, [cot(7, 'X'), cot(7, 'X'), cot(8, 'novo')])
    r = SC.sincronizar(xlsx, js, dados)
    assert (r['pares'], r['faltam_no_excel'], r['faltam_no_portal']) == (3, 0, 0)


def test_data_no_lugar_do_numero_e_ignorada(cenario):
    xlsx, js, dados = cenario([{'COTAÇÃO': dt.datetime(2025, 11, 19), 'ITEM': 'A'}], [cot('19-Nov', 'A')])
    r = SC.sincronizar(xlsx, js, dados)
    assert (r['faltam_no_excel'], r['faltam_no_portal'], r['ignoradas']) == (0, 0, 1)


def test_planilha_aberta_adia_so_o_excel(cenario, monkeypatch):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A', 'MODELOS': 'M'}], [cot(1, 'A'), cot(2, 'B')])
    antes = open(xlsx, 'rb').read()
    monkeypatch.setattr(SC.NP, 'esta_aberta', lambda _c: 'A planilha está aberta no Excel por ANA.')
    r = SC.sincronizar(xlsx, js, dados, gravar=True)
    assert r['adiado_excel'] and not r['gravou_excel'] and r['gravou_portal']
    assert open(xlsx, 'rb').read() == antes
    assert 'NÃO atualizado' in SC.resumo(r, True)


def test_portal_mudou_no_meio_nao_grava(cenario, monkeypatch):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A'}, {'COTAÇÃO': 3, 'ITEM': 'C'}], [cot(1, 'A')])
    original = SC.ler_portal

    def ler_e_mudar(caminho):
        banco, bruto = original(caminho)
        with open(caminho, 'a', encoding='utf-8') as f:
            f.write(' ')
        return banco, bruto
    monkeypatch.setattr(SC, 'ler_portal', ler_e_mudar)
    with pytest.raises(SC.ConflitoGravacao):
        SC.sincronizar(xlsx, js, dados, gravar=True)
    assert len(json.loads(open(js, encoding='utf-8').read())['COTAÇÃO']) == 1


def test_celula_com_formula_nao_e_tocada(cenario, tmp_path):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A'}], [cot(1, 'A', resposta='RESPONDIDO')])
    w = openpyxl.load_workbook(xlsx)
    w['COTAÇÃO']['I2'] = '=""'
    w.save(xlsx)
    r = SC.sincronizar(xlsx, js, dados, gravar=True)
    assert r['formulas'] == 1
    assert openpyxl.load_workbook(xlsx)['COTAÇÃO']['I2'].value == '=""'


def test_conferencia_recusa_celula_fora_do_plano(cenario):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A'}], [])
    original = open(xlsx, 'rb').read()
    linhas, colunas, formulas = SC.ler_excel(original)
    novo, esperadas = SC.preparar_excel(original, colunas, formulas, {2: {'MODELOS': 'M'}}, [])
    parte = SC.NP.parte_da_aba(original, SC.ABA)
    with pytest.raises(GravacaoRecusada):
        SC.conferir_excel(original, novo, parte, {})


def test_vencimento_vira_texto_quando_a_planilha_usa_texto(cenario):
    xlsx, js, dados = cenario([{'COTAÇÃO': 1, 'ITEM': 'A', 'VENCIMENTO': '01/02/2026'}], [cot(1, 'A'), cot(2, 'B')])
    SC.sincronizar(xlsx, js, dados, gravar=True)
    assert ler_excel(xlsx)[1]['VENCIMENTO'] == '10/11/2026'

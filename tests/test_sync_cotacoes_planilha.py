"""Aba COTAÇÃO da planilha antiga <- COTAÇÕES.json, sobre arquivos sintéticos (nunca produção)."""
import datetime as dt
import io
import json
import zipfile

import openpyxl
import pytest
from openpyxl.styles import Font

from cruzar_nf import nf_planilha as NP
from cruzar_nf import sync_cotacoes_planilha as SC

CAB = ['COTAÇÃO', 'VENCIMENTO', 'ITEM', 'QUANTIDADE', 'LOCALIDADE', 'VENDEDOR', 'MODELOS', 'MARCAS ', 'RESPOSTA']


def cot(n, venc='10/12/2026', item='ITEM', vendedor='', resposta='', **kw):
    d = {'COTAÇÃO': n, 'VENCIMENTO': venc, 'ITEM': item, 'QUANTIDADE': '1 UN', 'LOCALIDADE': 'ITABIRA MG',
         'VENDEDOR': vendedor, 'MODELOS': 'X1', 'MARCAS ': 'ACME', 'RESPOSTA': resposta}
    d.update(kw)
    return d


class Cenario:
    def __init__(self, pasta):
        self.xlsx = pasta / 'planilha.xlsx'
        self.json = pasta / 'COTAÇÕES.json'
        self.dados = pasta / 'dados'
        w = openpyxl.Workbook()
        p = w.active
        p.title = 'PEDIDOS'
        p.append(['CIDADE', 'PEDIDO'])
        p.append(['ITABIRA', 4500])
        s = w.create_sheet('COTAÇÃO')
        s.append(CAB)
        s.append([132691, dt.datetime(2025, 12, 23), 'CHAVE', None, None, 'GUSTAVO', None, None, 'RESPONDIDO'])
        s.append(['51895', dt.datetime(2026, 10, 2), 'MONITOR', '2 UN', 'RJ', None, None, None, 'NÃO RESPONDIDO'])
        s.append(['51895', dt.datetime(2026, 10, 2), 'MONITOR 2', '1 UN', 'RJ', None, None, None, 'NÃO RESPONDIDO'])
        s.append(['777', dt.datetime(2026, 10, 3), 'CABO', '1 UN', 'RJ', 'ANA', None, None, 'INST. VALE'])
        for c in s[5]:
            c.font = Font(bold=True)
        s['B5'].number_format = 'dd/mm/yyyy'
        s.auto_filter.ref = 'A1:I3'
        s['K1'] = '=1+2'
        s['C2'].hyperlink = 'https://exemplo.com'
        w.save(self.xlsx)
        self.portal([cot(132691, vendedor='GUSTAVO', resposta='RESPONDIDO'),
                     cot('51895'), cot('51895'), cot('777', vendedor='ANA')])

    def portal(self, linhas):
        self.json.write_text(json.dumps({'COTAÇÃO': linhas}, ensure_ascii=False), encoding='utf-8')

    def rodar(self, gravar=True, **kw):
        return SC.atualizar_cotacoes(str(self.xlsx), str(self.json), str(self.dados), gravar, **kw)

    def aba(self):
        return openpyxl.load_workbook(self.xlsx)['COTAÇÃO']


@pytest.fixture
def c(tmp_path):
    return Cenario(tmp_path)


def test_sem_diferenca_nao_grava(c):
    antes = c.xlsx.read_bytes()
    r = c.rodar()
    assert r['linhas_novas'] == 0 and r['celulas_atualizadas'] == 0 and not r['gravou']
    assert c.xlsx.read_bytes() == antes


def test_acrescenta_cotacao_nova_com_todas_as_linhas(c):
    c.portal([cot(132691), cot('51895'), cot('900', item='A', venc='05/12/2026'),
              cot('900', item='B', venc='5/13/2026'), cot('058 2026', venc='N/A', item='HD\x07 6TB')])
    r = c.rodar()
    assert r['gravou'] and r['cotacoes_novas'] == 2 and r['linhas_novas'] == 3
    s = c.aba()
    assert s.max_row == 8
    assert [s.cell(n, 1).value for n in (6, 7, 8)] == [900, 900, '058 2026']   # número de verdade quando dá
    assert s['C6'].value == 'A' and s['C7'].value == 'B'
    assert s['B6'].value == dt.datetime(2026, 12, 5) and s['B6'].number_format == 'dd/mm/yyyy'
    assert s['B7'].value == dt.datetime(2026, 5, 13)          # MM/DD só quando o segundo não cabe em mês
    assert s['B8'].value == 'N/A'
    assert s['C8'].value == 'HD  6TB'                          # caractere inválido no Excel vira espaço
    assert s['H6'].value == 'ACME' and s['A6'].font.bold       # estilo da última linha com data
    assert s['K1'].value == '=1+2' and s['C2'].hyperlink.target == 'https://exemplo.com'
    assert s.auto_filter.ref == 'A1:I3'


def test_outra_aba_e_partes_ficam_iguais(c):
    original = c.xlsx.read_bytes()
    c.portal([cot('900')])
    c.rodar()
    parte = NP.parte_da_aba(original, 'COTAÇÃO')
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(c.xlsx) as d:
        assert a.namelist() == d.namelist()
        for nome in a.namelist():
            if nome != parte:
                assert a.read(nome) == d.read(nome), nome


def test_atualiza_resposta_e_vendedor_sem_estragar_o_que_ja_tem(c):
    c.portal([cot(132691, vendedor='', resposta='NÃO RESPONDIDO'),       # vazio não apaga; RESPONDIDO não volta
              cot('51895', vendedor='LEANDRO', resposta='NÃO RESPONDIDO'),
              cot('51895', vendedor='LEANDRO', resposta='RESPONDIDO'),   # uma linha respondida = cotação respondida
              cot('777', vendedor='ANA', resposta='RESPONDIDO')])        # texto livre na planilha fica
    r = c.rodar()
    assert r['gravou'] and r['linhas_novas'] == 0 and r['celulas_atualizadas'] == 4
    assert r['resposta_texto_livre_mantida'] == 1
    s = c.aba()
    assert (s['F2'].value, s['I2'].value) == ('GUSTAVO', 'RESPONDIDO')
    assert [s['F3'].value, s['F4'].value, s['I3'].value, s['I4'].value] == ['LEANDRO', 'LEANDRO', 'RESPONDIDO', 'RESPONDIDO']
    assert (s['F5'].value, s['I5'].value) == ('ANA', 'INST. VALE')
    assert c.rodar()['celulas_atualizadas'] == 0                          # segunda rodada não muda nada


def test_previa_nao_grava(c):
    antes = c.xlsx.read_bytes()
    c.portal([cot('900')])
    r = c.rodar(gravar=False)
    assert r['linhas_novas'] == 1 and not r['gravou']
    assert c.xlsx.read_bytes() == antes and not c.dados.exists()


def test_planilha_aberta_adia_sem_gravar(c, monkeypatch):
    antes = c.xlsx.read_bytes()
    c.portal([cot('900')])
    monkeypatch.setattr(NP, 'esta_aberta', lambda caminho: 'A planilha está aberta no Excel')
    with pytest.raises(SC.Adiado):
        c.rodar()
    assert c.xlsx.read_bytes() == antes


def test_planilha_mudou_antes_da_troca_adia(c):
    antes = c.xlsx.read_bytes()
    c.portal([cot('900')])

    def mexer():
        c.xlsx.write_bytes(antes + b'')
        import os
        os.utime(c.xlsx, (1, 1))
    with pytest.raises(SC.Adiado):
        c.rodar(antes_de_trocar=mexer)
    assert c.xlsx.read_bytes() == antes


def test_formula_no_destino_nao_e_trocada(c):
    w = openpyxl.load_workbook(c.xlsx)
    w['COTAÇÃO']['F3'] = '="X"'
    w.save(c.xlsx)
    c.portal([cot(132691, vendedor='GUSTAVO'), cot('51895', vendedor='LEANDRO'), cot('51895', vendedor='LEANDRO'),
              cot('777', vendedor='ANA')])
    r = c.rodar()
    assert r['bloqueadas_formula'] == ['F3']
    s = c.aba()
    assert s['F3'].value == '="X"' and s['F4'].value == 'LEANDRO'


def test_backup_antes_de_gravar(c):
    antes = c.xlsx.read_bytes()
    c.portal([cot('900')])
    r = c.rodar()
    with open(r['backup_planilha'], 'rb') as f:
        assert f.read() == antes


def test_diario_so_depois_das_18_e_uma_vez(c):
    c.portal([cot(132691), cot('900')])
    args = (str(c.xlsx), str(c.json), 'x', str(c.dados), True, True, False)
    assert SC.rodar(*args, agora=dt.datetime(2026, 12, 1, 17, 59)) == {'sem_mudanca': True}
    r = SC.rodar(*args, agora=dt.datetime(2026, 12, 1, 18, 5))
    assert r['cotacoes']['gravou'] and r['cotacoes']['concluido_em'].startswith('01/12/2026')
    c.portal([cot(132691), cot('900'), cot('901')])
    assert SC.rodar(*args, agora=dt.datetime(2026, 12, 1, 18, 20)) == {'sem_mudanca': True}
    assert SC.rodar(*args, agora=dt.datetime(2026, 12, 2, 18, 0))['cotacoes']['linhas_novas'] == 1


def test_diario_adiado_tenta_de_novo(c, monkeypatch):
    c.portal([cot('900')])
    args = (str(c.xlsx), str(c.json), 'x', str(c.dados), True, True, False)
    monkeypatch.setattr(NP, 'esta_aberta', lambda caminho: 'aberta por ANA')
    r = SC.rodar(*args, agora=dt.datetime(2026, 12, 1, 18, 0))
    assert r['cotacoes'] == {'adiado': True, 'aviso': 'aberta por ANA'}
    monkeypatch.setattr(NP, 'esta_aberta', lambda caminho: None)
    assert SC.rodar(*args, agora=dt.datetime(2026, 12, 1, 18, 15))['cotacoes']['gravou']


def test_erro_nos_pedidos_nao_impede_cotacoes(c, monkeypatch):
    c.portal([cot('900')])
    monkeypatch.setattr(SC, '_pedidos', lambda *a: (_ for _ in ()).throw(RuntimeError('portal fora')))
    r = SC.rodar(str(c.xlsx), str(c.json), 'x', str(c.dados), True, False, True)
    assert r['cotacoes']['gravou'] and 'portal fora' in r['pedidos']['erro']

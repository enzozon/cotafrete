"""Banco: conta criada pelo Maestro, nonce de uso único e vínculo maestro:*."""
import time

import pytest

from core import sessao
from core.banco import Banco, ContaAmbigua


@pytest.fixture
def banco(tmp_path):
    return Banco(tmp_path / "t.db")


def test_acha_conta_sem_caixa_e_acento(banco):
    banco.criar_conta("Michéli")
    achadas = banco.contas_por_nome_solto("MICHELI")
    assert len(achadas) == 1
    assert achadas[0]["nome"] == "Michéli"


def test_garantir_cria_conta_com_senha(banco):
    assert banco.garantir_conta_maestro("ARTHUR") == ("ARTHUR", True)
    c = banco.conta("ARTHUR")
    assert c["senha_hash"] is not None
    assert c["definida_em"] is not None


def test_garantir_usa_existente(banco):
    banco.criar_conta("arthur")
    assert banco.garantir_conta_maestro("ARTHUR") == ("arthur", False)
    assert len(banco.contas()) == 1


def test_garantir_fecha_convite_aberto(banco):
    banco.criar_conta("renata")
    assert banco.conta("renata")["senha_hash"] is None
    banco.garantir_conta_maestro("RENATA")
    assert banco.conta("renata")["senha_hash"] is not None


def test_garantir_nao_troca_senha_existente(banco):
    banco.criar_conta("bia")
    banco.definir_senha("bia", sessao.hash_senha("minha-senha"))
    antes = banco.conta("bia")["senha_hash"]
    banco.garantir_conta_maestro("BIA")
    assert banco.conta("bia")["senha_hash"] == antes


def test_conta_ambigua(banco):
    banco.criar_conta("Ana")
    banco.criar_conta("ANA")
    with pytest.raises(ContaAmbigua):
        banco.garantir_conta_maestro("ana")


def test_nonce_uso_unico(banco):
    agora = int(time.time())
    assert banco.usar_nonce("n1", agora + 60) is True
    assert banco.usar_nonce("n1", agora + 60) is False
    assert banco.usar_nonce("n2", agora - 1) is True
    # o vencido foi apagado na chamada seguinte: pode valer de novo
    assert banco.usar_nonce("n2", agora + 60) is True


def test_vincular_transfere_davs(banco):
    banco.criar_conta("micheli")
    a = banco.dav_criar("maestro:MICHELI", "a.xlsx", "h1", "Cli A")
    b = banco.dav_criar("maestro:m@x.com", "b.xlsx", "h2", "Cli B")
    o = banco.dav_criar("outro", "c.xlsx", "h3", "Cli C")
    assert banco.vincular_maestro(
        "micheli", ["maestro:MICHELI", "maestro:m@x.com"]) == 2
    assert banco.dav(a, "micheli") is not None
    assert banco.dav(b, "micheli") is not None
    assert banco.dav(o, "outro") is not None
    assert banco.dav(o, "micheli") is None
    assert banco.conta_do_dono_maestro("maestro:MICHELI") == "micheli"
    assert banco.conta_do_dono_maestro("maestro:nao-existe") is None


def test_remover_conta_limpa_vinculos(banco):
    banco.criar_conta("carla")
    banco.vincular_maestro("carla", ["maestro:CARLA"])
    assert banco.conta_do_dono_maestro("maestro:CARLA") == "carla"
    assert banco.remover_conta("carla") is True
    assert banco.conta_do_dono_maestro("maestro:CARLA") is None

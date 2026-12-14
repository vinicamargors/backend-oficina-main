"""Orçamento recusado (migration 107). Integração: só empresa_teste=true; cada teste apaga o que criou."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.conftest import integracao
from tests.homologacao import client_admin

MIGRATION = Path(__file__).resolve().parent.parent / "migrations" / "107_orcamento_recusado.sql"


def test_migration_107_declara_status_coluna_e_funcoes():
    sql = MIGRATION.read_text(encoding="utf-8")
    for trecho in ("ORCAMENTO_RECUSADO", "orcamento_desde", "recusar_orcamento(", "reabrir_orcamento(",
                   "recusar_orcamentos_vencidos()", "interval '90 days'", "estoque_id IS NOT NULL", "FOR UPDATE"):
        assert trecho in sql, trecho


def _rpc(nome, **args):
    return client_admin().rpc(nome, args).execute().data


@pytest.fixture
def cenario(admin, seed_ids):
    """OS ORCAMENTO com peça de estoque (qtd 3), peça avulsa, mão de obra e terceirizado. Apaga tudo no fim."""
    a = seed_ids["a"]
    est = admin.table("estoque").insert({"empresa_id": a["empresa"], "nome": "Peça orc-recusado", "categoria": "PECAS",
                                         "quantidade": 10, "minimo_alerta": 0, "custo": 1, "venda": 2}).execute().data[0]["id"]
    os_id = admin.table("ordens_servico").insert({"empresa_id": a["empresa"], "cliente_id": a["cliente"], "veiculo_id": a["veiculo"],
                                                  "status": "ORCAMENTO", "descricao_problema": "OS temporária recusado"}).execute().data[0]["id"]
    itens = [
        {"tipo": "PECA", "nome_item": "do estoque", "quantidade": 3, "estoque_id": est},
        {"tipo": "PECA", "nome_item": "avulsa", "quantidade": 5, "estoque_id": None},
        {"tipo": "MAO_OBRA", "nome_item": "serviço", "quantidade": 1, "estoque_id": None},
        {"tipo": "TERCEIRIZADO", "nome_item": "terceiro", "quantidade": 2, "estoque_id": None},
    ]
    admin.table("os_itens").insert([{"empresa_id": a["empresa"], "os_id": os_id, "custo_unitario": 1, "venda_unitario": 2, **i} for i in itens]).execute()
    admin.table("estoque").update({"quantidade": 7}).eq("id", est).execute()  # o item de 3 já baixou do saldo de 10
    ctx = {"empresa": a["empresa"], "os": os_id, "estoque": est}
    yield ctx
    admin.table("os_itens").delete().eq("os_id", os_id).execute()
    admin.table("os_historico").delete().eq("os_id", os_id).execute()
    admin.table("ordens_servico").delete().eq("id", os_id).execute()
    admin.table("estoque").delete().eq("id", est).execute()


def _saldo(admin, est):
    return admin.table("estoque").select("quantidade").eq("id", est).execute().data[0]["quantidade"]


def _status(admin, os_id):
    return admin.table("ordens_servico").select("status, orcamento_desde").eq("id", os_id).execute().data[0]


def _recusar(c):
    return _rpc("recusar_orcamento", p_os=c["os"], p_empresa=c["empresa"], p_usuario=None, p_autor="Teste", p_motivo="teste")


@integracao
def test_recusar_devolve_so_itens_de_estoque(admin, cenario):
    _recusar(cenario)
    assert _saldo(admin, cenario["estoque"]) == 10  # +3 do item de estoque; avulso, mão de obra e terceirizado não entram
    assert _status(admin, cenario["os"])["status"] == "ORCAMENTO_RECUSADO"


@integracao
def test_recusar_so_aceita_orcamento(admin, cenario):
    admin.table("ordens_servico").update({"status": "EXECUCAO"}).eq("id", cenario["os"]).execute()
    with pytest.raises(Exception, match="OS_NAO_E_ORCAMENTO"):
        _recusar(cenario)
    assert _saldo(admin, cenario["estoque"]) == 7


@integracao
def test_reabrir_baixa_de_novo_e_renova_90_dias(admin, cenario):
    _recusar(cenario)
    _rpc("reabrir_orcamento", p_os=cenario["os"], p_empresa=cenario["empresa"], p_usuario=None, p_autor="Teste")
    st = _status(admin, cenario["os"])
    assert st["status"] == "ORCAMENTO" and st["orcamento_desde"] is not None
    assert _saldo(admin, cenario["estoque"]) == 7


@integracao
def test_reabrir_sem_saldo_falha_inteiro(admin, cenario):
    _recusar(cenario)
    admin.table("estoque").update({"quantidade": 1}).eq("id", cenario["estoque"]).execute()
    with pytest.raises(Exception, match="ESTOQUE_INSUFICIENTE"):
        _rpc("reabrir_orcamento", p_os=cenario["os"], p_empresa=cenario["empresa"], p_usuario=None, p_autor="Teste")
    assert _status(admin, cenario["os"])["status"] == "ORCAMENTO_RECUSADO"
    assert _saldo(admin, cenario["estoque"]) == 1


@integracao
def test_varredura_recusa_so_vencidos(admin, cenario, seed_ids):
    a = seed_ids["a"]
    velho = "2026-01-01T00:00:00+00:00"
    admin.table("ordens_servico").update({"data_abertura": velho}).eq("id", cenario["os"]).execute()
    reaberta = admin.table("ordens_servico").insert({"empresa_id": a["empresa"], "status": "ORCAMENTO", "data_abertura": velho,
                                                     "orcamento_desde": "2099-01-01T00:00:00+00:00", "descricao_problema": "OS temporária recusado"}).execute().data[0]["id"]
    recente = admin.table("ordens_servico").insert({"empresa_id": a["empresa"], "status": "ORCAMENTO", "descricao_problema": "OS temporária recusado"}).execute().data[0]["id"]
    try:
        _rpc("recusar_orcamentos_vencidos")
        assert _status(admin, cenario["os"])["status"] == "ORCAMENTO_RECUSADO"
        assert _status(admin, reaberta)["status"] == "ORCAMENTO"   # orcamento_desde renovado vence data_abertura antiga
        assert _status(admin, recente)["status"] == "ORCAMENTO"
    finally:
        for i in (reaberta, recente):
            admin.table("os_historico").delete().eq("os_id", i).execute()
            admin.table("ordens_servico").delete().eq("id", i).execute()


@integracao
def test_duas_recusas_concorrentes_devolvem_uma_vez(admin, cenario):
    def tentar(_):
        try:
            _recusar(cenario)
            return "ok"
        except Exception:
            return "erro"
    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = sorted(pool.map(tentar, range(2)))
    assert resultados == ["erro", "ok"]
    assert _saldo(admin, cenario["estoque"]) == 10


@integracao
def test_excluir_os_recusada_nao_devolve_estoque_de_novo(admin, cenario):
    _recusar(cenario)
    _rpc("deletar_os_com_estorno", p_os=cenario["os"], p_empresa=cenario["empresa"], p_motivo="teste")
    assert _saldo(admin, cenario["estoque"]) == 10

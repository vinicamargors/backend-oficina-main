"""Número sequencial da OS por oficina (migration 106). Integração: só empresa_teste=true; cada teste apaga o que criou."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.conftest import integracao
from tests.homologacao import client_admin

MIGRATION = Path(__file__).resolve().parent.parent / "migrations" / "106_numero_os.sql"


def test_migration_106_cobre_coluna_unique_trigger_e_view():
    """Offline: a migration declara o que o plano exige (a execução real é nos testes de integração)."""
    sql = MIGRATION.read_text(encoding="utf-8")
    for trecho in ("proximo_numero_os", "ordens_servico_empresa_numero_key", "UNIQUE (empresa_id, numero)",
                   "BEFORE INSERT", "row_number()", "o.numero"):
        assert trecho in sql, trecho


def _nova_os(admin, empresa, **extra):
    return admin.table("ordens_servico").insert({"empresa_id": empresa, "status": "ORCAMENTO",
                                                 "descricao_problema": "OS temporária numero", **extra}).execute().data[0]


def _apagar(admin, *ids):
    for i in ids:
        admin.table("ordens_servico").delete().eq("id", i).execute()


@integracao
def test_primeira_os_da_empresa_e_1(admin):
    emp = admin.table("empresas").insert({"nome_fantasia": "Oficina numero-os", "empresa_teste": True}).execute().data[0]["id"]
    try:
        os1 = _nova_os(admin, emp)
        assert os1["numero"] == 1
    finally:  # a empresa nova gera assinatura e audit_logs: sem apagar os dois, o delete da empresa viola a FK
        for tabela in ("ordens_servico", "audit_logs", "assinaturas"):
            admin.table(tabela).delete().eq("empresa_id", emp).execute()
        admin.table("empresas").delete().eq("id", emp).execute()


@integracao
def test_numeros_consecutivos_em_paralelo(admin, seed_ids):
    emp = seed_ids["a"]["empresa"]
    criadas = []
    try:
        with ThreadPoolExecutor(max_workers=10) as pool:  # um client por chamada: o httpx compartilhado entre threads falha no Windows
            criadas = list(pool.map(lambda _: _nova_os(client_admin(), emp), range(20)))
        numeros = sorted(o["numero"] for o in criadas)
        assert numeros == list(range(numeros[0], numeros[0] + 20))
    finally:
        _apagar(admin, *[o["id"] for o in criadas])


@integracao
def test_numero_nao_reaproveita_apos_exclusao(admin, seed_ids):
    emp = seed_ids["a"]["empresa"]
    a = _nova_os(admin, emp)
    _apagar(admin, a["id"])
    b = _nova_os(admin, emp)
    try:
        assert b["numero"] == a["numero"] + 1
    finally:
        _apagar(admin, b["id"])


@integracao
def test_numero_enviado_pelo_cliente_e_ignorado(admin, seed_ids):
    emp = seed_ids["a"]["empresa"]
    o = _nova_os(admin, emp, numero=999999)
    try:
        assert o["numero"] != 999999
    finally:
        _apagar(admin, o["id"])

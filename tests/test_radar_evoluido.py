"""Radar evoluído: carga por mecânico, folga de hoje e lotação do pátio (dashboard operacional)."""
from datetime import datetime

import pytest

from core.tempo import FUSO_BR
from modules.dashboards import service as dash
from tests.test_agenda_api import A, B, FakeDB, brt, cfg, evento

AGORA = datetime(2026, 12, 21, 10, 30, tzinfo=FUSO_BR)  # segunda-feira


def _os(i, status, mec=None, empresa=A):
    return {"id": f"os{i}", "empresa_id": empresa, "status": status, "mecanico_responsavel_id": mec,
            "data_abertura": brt(21, "08:00"), "total_geral": 0}


@pytest.fixture
def db(monkeypatch):
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [cfg(A, vagas=3), cfg(B)]
    db.tabelas["usuarios"] = [
        {"id": "m1", "empresa_id": A, "nome": "Carlos", "cargo": "MECANICO"},
        {"id": "m2", "empresa_id": A, "nome": "Ana", "cargo": "MECANICO"},
        {"id": "a1", "empresa_id": A, "nome": "Atendente", "cargo": "ATENDENTE"},
        {"id": "mb", "empresa_id": B, "nome": "De Outra", "cargo": "MECANICO"},
    ]
    db.tabelas["ordens_servico"] = [
        _os(1, "EXECUCAO", "m1"), _os(2, "EXECUCAO", "m1"), _os(3, "ORCAMENTO", "m1"),
        _os(4, "AGUARDANDO_PECA", "m2"), _os(5, "FINALIZADO"), _os(6, "PAGO", "m1"),
        _os(7, "EXECUCAO", "mb", empresa=B),
    ]
    monkeypatch.setattr(dash, "supabase", db)
    monkeypatch.setattr(dash, "agora_br", lambda: AGORA)
    return db


def test_carga_agrupa_por_mecanico_e_sem_mecanico(db):
    carga = dash.obter_dashboard_operacional(A)["carga_por_mecanico"]
    assert [c["nome"] for c in carga] == ["Ana", "Carlos", "Sem mecânico"]  # alfabética, "Sem mecânico" por último
    ana, carlos, sem = carga
    assert (carlos["total"], carlos["por_status"]) == (3, {"ORCAMENTO": 1, "AGUARDANDO_PECA": 0, "EXECUCAO": 2, "FINALIZADO": 0})
    assert ana["total"] == 1 and ana["por_status"]["AGUARDANDO_PECA"] == 1
    assert sem["usuario_id"] is None and sem["total"] == 1 and sem["por_status"]["FINALIZADO"] == 1
    # PAGO não conta, e a OS de outra oficina não vaza
    assert sum(c["total"] for c in carga) == 5
    assert "mb" not in [c["usuario_id"] for c in carga]


def test_folga_hoje_marcada(db):
    db.tabelas["escalas_folgas"] = [
        {"empresa_id": A, "usuario_id": "m2", "tipo": "FERIAS", "data_inicio": "2026-12-20", "data_fim": "2026-12-31"},
        {"empresa_id": A, "usuario_id": "m1", "tipo": "FOLGA", "data_inicio": "2026-12-22", "data_fim": "2026-12-22"},      # amanhã
        {"empresa_id": A, "usuario_id": "m1", "tipo": "PLANTAO", "data_inicio": "2026-12-21", "data_fim": "2026-12-21"},    # plantão é trabalho
        {"empresa_id": A, "usuario_id": "a1", "tipo": "FOLGA", "data_inicio": "2026-12-21", "data_fim": "2026-12-21"},      # não é mecânico
        {"empresa_id": B, "usuario_id": "mb", "tipo": "FOLGA", "data_inicio": "2026-12-21", "data_fim": "2026-12-21"},
    ]
    por_nome = {c["nome"]: c for c in dash.obter_dashboard_operacional(A)["carga_por_mecanico"]}
    assert por_nome["Ana"]["de_folga_hoje"] is True
    assert por_nome["Carlos"]["de_folga_hoje"] is False
    assert "Atendente" not in por_nome and "De Outra" not in por_nome


def test_mecanico_de_folga_sem_os_ainda_aparece(db):
    db.tabelas["ordens_servico"] = [_os(1, "EXECUCAO", "m1")]
    db.tabelas["escalas_folgas"] = [{"empresa_id": A, "usuario_id": "m2", "tipo": "ATESTADO", "data_inicio": "2026-12-21", "data_fim": "2026-12-21"}]
    carga = dash.obter_dashboard_operacional(A)["carga_por_mecanico"]
    ana = next(c for c in carga if c["nome"] == "Ana")
    assert ana["total"] == 0 and ana["de_folga_hoje"] is True


def test_lotacao_conta_reservas_ativas_agora(db):
    db.tabelas["agenda_eventos"] = [
        evento(inicio=brt(21, "09:00"), fim=brt(21, "10:00"), status="CHEGOU"),                  # chegou, já terminou o horário
        evento(inicio=brt(21, "10:00"), fim=brt(21, "11:00"), status="CHEGOU"),                  # chegou, ocupa agora
        evento(inicio=brt(21, "14:00"), fim=brt(21, "15:00")),                                   # agendado, ainda não chegou
        evento(inicio=brt(21, "10:00"), fim=brt(21, "11:00"), status="CANCELADO"),               # cancelado não conta
        evento(tipo="RESERVA", inicio=brt(21, "08:00"), fim=brt(21, "12:00")),                    # reserva ocupa agora
        evento(tipo="BLOQUEIO", inicio=brt(21, "10:00"), fim=brt(21, "11:00")),                  # bloqueio não é carro
        evento(inicio=brt(22, "10:00"), fim=brt(22, "11:00")),                                   # amanhã
        evento(empresa=B, inicio=brt(21, "10:00"), fim=brt(21, "11:00")),                        # outra oficina
    ]
    lot = dash.obter_dashboard_operacional(A)["lotacao"]
    assert lot == {"no_patio": 4, "agendados_hoje": 3, "chegaram_hoje": 2, "vagas_ocupadas_agora": 2, "vagas_total": 3}


def test_listagem_de_os_devolve_mecanico_e_tempo_na_etapa():
    """O response_model da listagem descartava esses campos: o Radar mostrava tudo como "Sem mecânico"."""
    from modules.os.schemas import OSPaginatedResponse
    linha = {"id": "6f0b1c2e-0000-4000-8000-000000000001", "status": "EXECUCAO",
             "etapa_alterada_em": "2026-12-20T12:00:00+00:00",
             "mecanico_responsavel_id": "6f0b1c2e-0000-4000-8000-0000000000aa"}
    item = OSPaginatedResponse(items=[linha], total=1, skip=0, limit=50).model_dump(mode="json")["items"][0]
    assert item["mecanico_responsavel_id"] == linha["mecanico_responsavel_id"]
    assert item["etapa_alterada_em"] == linha["etapa_alterada_em"]

"""Aviso de novos agendamentos do link público e revogação."""
import pytest
from fastapi.testclient import TestClient

import core.security as security
from main import app
from modules.agenda import service
from tests.test_agenda_api import A, B, FakeDB, brt, cfg, evento


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [cfg(A), cfg(B)]
    db.tabelas["agenda_eventos"] = [
        evento(origem="LINK_PUBLICO", cliente_nome="Ana", created_at="2026-12-20T10:00:00+00:00", visto_por=[]),
        evento(origem="LINK_PUBLICO", cliente_nome="Bia", created_at="2026-12-20T11:00:00+00:00", visto_por=[]),
        evento(origem="OFICINA", cliente_nome="Interno"),
        evento(origem="LINK_PUBLICO", cliente_nome="Cancelada", status="CANCELADO"),
        evento(empresa=B, origem="LINK_PUBLICO", cliente_nome="De B"),
    ]
    monkeypatch.setattr(service, "supabase", db)
    monkeypatch.setattr(security, "supabase", db)

    def logar(uid="u1", empresa=A):
        app.dependency_overrides[security.validar_passaporte] = lambda: {"id": uid, "cargo": "DONO", "empresa_id": empresa}
        return TestClient(app)
    logar.db = db
    yield logar
    app.dependency_overrides.clear()


def _nomes(r):
    return [e["cliente_nome"] for e in r.json()["eventos"]]


def test_novos_so_do_link_confirmados_e_da_propria_oficina(api):
    r = api().get(f"/api/v1/agenda/{A}/novos")
    assert r.json()["total"] == 2 and _nomes(r) == ["Ana", "Bia"]


def test_novos_some_depois_de_visto_so_para_esse_usuario(api):
    assert api("u1").post(f"/api/v1/agenda/{A}/novos/visto").json() == {"total": 0, "eventos": []}
    assert api("u1").get(f"/api/v1/agenda/{A}/novos").json()["total"] == 0
    assert api("u2").get(f"/api/v1/agenda/{A}/novos").json()["total"] == 2  # o aviso é por pessoa
    # visto duas vezes não duplica o usuário
    api("u1").post(f"/api/v1/agenda/{A}/novos/visto")
    assert all((e.get("visto_por") or []).count("u1") <= 1 for e in api.db.tabelas["agenda_eventos"])


def test_visto_nao_mexe_na_outra_oficina(api):
    api("u1").post(f"/api/v1/agenda/{A}/novos/visto")
    de_b = [e for e in api.db.tabelas["agenda_eventos"] if e["empresa_id"] == B][0]
    assert "u1" not in (de_b.get("visto_por") or [])


def test_revogar_libera_a_vaga(api):
    ev = evento(inicio=brt(22, "10:00"), fim=brt(22, "11:00"), origem="LINK_PUBLICO", cliente_nome="Zé")
    api.db.tabelas["agenda_eventos"].append(ev)
    r = api().put(f"/api/v1/agenda/{A}/eventos/{ev['id']}", json={"status": "REVOGADO"})
    assert r.status_code == 200 and r.json()["status"] == "REVOGADO"
    # fora dos ativos: a conta de vagas não o enxerga mais, e some dos "novos"
    assert ev["id"] not in [e["id"] for e in service.eventos_ativos(api.db.tabelas["agenda_eventos"])]
    assert "Zé" not in _nomes(api().get(f"/api/v1/agenda/{A}/novos"))

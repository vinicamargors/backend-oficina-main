"""Feriados na agenda: cruzamento por UF/cidade, calendário, link público e "Trabalhar neste feriado"."""
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

import core.security as security
from core import limite
from main import app
from modules.agenda import feriados, publico, service
from tests.test_agenda_api import A, B, FakeDB, cfg

AGORA = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)  # segunda 21/12, 10:00 em Brasília
BASE = "/api/v1/agenda/publico"
OSASCO, SAO_PAULO = "3534401", "3550308"


def feriado(dia, nome, tipo="NACIONAL", uf="", ibge=""):
    return {"data": dia, "ano": 2026, "nome": nome, "tipo": tipo, "uf": uf, "codigo_ibge": ibge}


@pytest.fixture
def db(monkeypatch):
    limite._acessos.clear()
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [cfg(A, link_publico_ativo=True, slug_publico="oficina-a"), cfg(B)]
    db.tabelas["empresas"] = [{"id": A, "nome_fantasia": "Oficina A", "telefone": "1", "ativo": True}]
    db.tabelas["agenda_tipos_atendimento"] = [{"id": "t1", "empresa_id": A, "nome": "Atendimento", "duracao_min": 60, "ativo": True, "ordem": 0}]
    db.tabelas["agenda_eventos"] = []
    db.tabelas["configuracoes_empresa"] = [{"empresa_id": A, "uf": "SP", "cidade_ibge": OSASCO}]
    db.tabelas["feriados_brasil"] = [
        feriado("2026-12-25", "Natal"),
        feriado("2026-12-22", "Dia estadual de SP", "ESTADUAL", "SP"),
        feriado("2026-12-22", "Dia estadual do RJ", "ESTADUAL", "RJ"),
        feriado("2026-12-23", "Aniversário de Osasco", "MUNICIPAL", "SP", OSASCO),
        feriado("2026-12-24", "Aniversário de São Paulo", "MUNICIPAL", "SP", SAO_PAULO),
    ]
    for m in (service, publico, feriados, security):
        monkeypatch.setattr(m, "supabase", db, raising=False)
    monkeypatch.setattr(publico, "agora_br", lambda: AGORA.astimezone(publico.FUSO_BR))
    return db


def logar(cargo="DONO"):
    app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": cargo, "empresa_id": A}
    return TestClient(app)


@pytest.fixture(autouse=True)
def _limpa():
    yield
    app.dependency_overrides.clear()


def test_feriado_municipal_so_da_cidade_da_oficina(db):
    achados = feriados.feriados_da_empresa(A, date(2026, 12, 21), date(2026, 12, 27))
    assert achados == {date(2026, 12, 22): "Dia estadual de SP", date(2026, 12, 23): "Aniversário de Osasco", date(2026, 12, 25): "Natal"}


def test_sem_cidade_aplica_nacional_e_estadual(db):
    db.tabelas["configuracoes_empresa"] = [{"empresa_id": A, "uf": "SP", "cidade_ibge": None}]
    achados = feriados.feriados_da_empresa(A, date(2026, 12, 21), date(2026, 12, 27))
    assert set(achados) == {date(2026, 12, 22), date(2026, 12, 25)}
    r = logar().get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-21&fim=2026-12-27").json()
    assert r["sem_cidade"] is True and [f["data"] for f in r["feriados"]] == ["2026-12-22", "2026-12-25"]


def test_calendario_traz_feriados_com_nome(db):
    r = logar().get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-21&fim=2026-12-27").json()
    assert r["sem_cidade"] is False
    assert {"data": "2026-12-25", "nome": "Natal", "aberto": False} in r["feriados"]


def test_link_nao_oferece_feriado(db):
    cliente = TestClient(app)
    assert cliente.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-25"}).json() == []
    assert cliente.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-28"}).json() != []
    assert cliente.get(f"{BASE}/oficina-a/dias", params={"mes": "2026-12"}).json()["2026-12-25"] == "FERIADO"
    corpo = {"data": "2026-12-25", "hora": "10:00", "cliente_nome": "Maria", "telefone": "(11) 98888-7777", "carro": "Gol", "problema": "Roda"}
    assert cliente.post(f"{BASE}/oficina-a/agendar", json=corpo).status_code == 409


def test_interno_avisa_feriado_mas_deixa_agendar_mesmo_assim(db):
    corpo = {"tipo": "CHEGADA", "inicio": "2026-12-25T09:00:00-03:00", "cliente_nome": "Maria", "carro": "Gol", "problema": "Roda"}
    r = logar().post(f"/api/v1/agenda/{A}/eventos", json=corpo)
    assert r.status_code == 409 and "FERIADO" in r.json()["detail"]["avisos"]
    assert logar().post(f"/api/v1/agenda/{A}/eventos", json={**corpo, "forcar": True}).status_code == 200


def test_abertura_em_feriado_oferece_horarios(db):
    c = logar()
    r = c.post(f"/api/v1/agenda/{A}/feriados/2026-12-25/trabalhar")
    assert r.status_code == 200 and r.json() == {"data": "2026-12-25", "nome": "Natal", "aberto": True}
    aberturas = db.tabelas["agenda_eventos"]
    assert [e["tipo"] for e in aberturas] == ["ABERTURA", "ABERTURA"]  # manhã e tarde: o almoço continua fechado
    assert all(e["motivo"] == "Feriado: Natal" and e["criado_por"] == "u1" for e in aberturas)

    horarios = TestClient(app).get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-25"}).json()
    assert horarios[0] == "08:00" and "12:00" not in horarios and "13:00" in horarios
    assert TestClient(app).get(f"{BASE}/oficina-a/dias", params={"mes": "2026-12"}).json()["2026-12-25"] == "LIVRE"
    assert {"data": "2026-12-25", "nome": "Natal", "aberto": True} in c.get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-21&fim=2026-12-27").json()["feriados"]

    assert len(c.post(f"/api/v1/agenda/{A}/feriados/2026-12-25/trabalhar").json()) == 3 and len(db.tabelas["agenda_eventos"]) == 2  # repetir não duplica

    assert c.delete(f"/api/v1/agenda/{A}/feriados/2026-12-25/trabalhar").json() == {"data": "2026-12-25", "aberto": False}
    assert TestClient(app).get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-25"}).json() == []


def test_trabalhar_no_feriado_so_dono_e_so_em_feriado(db):
    assert logar("MECANICO").post(f"/api/v1/agenda/{A}/feriados/2026-12-25/trabalhar").status_code == 403
    assert logar("MECANICO").delete(f"/api/v1/agenda/{A}/feriados/2026-12-25/trabalhar").status_code == 403
    assert logar().post(f"/api/v1/agenda/{A}/feriados/2026-12-28/trabalhar").status_code == 422  # segunda comum
    assert db.tabelas["agenda_eventos"] == []


def test_domingo_sem_grade_nao_abre(db):
    db.tabelas["feriados_brasil"].append(feriado("2026-12-27", "Feriado no domingo"))
    r = logar().post(f"/api/v1/agenda/{A}/feriados/2026-12-27/trabalhar")
    assert r.status_code == 422 and "Configurações" in r.json()["detail"]

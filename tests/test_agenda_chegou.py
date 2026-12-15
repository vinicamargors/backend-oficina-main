"""Chegou -> abrir OS (agenda), com supabase em memória (nenhum acesso ao banco real)."""
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import core.security as security
import modules.clientes.service as clientes_service
import modules.os.historico as os_historico
import modules.os.service as os_service
import modules.veiculos.service as veiculos_service
from core.tempo import FUSO_BR
from main import app
from modules.agenda import service
from tests.test_agenda_api import A, B, FakeDB, Query, _dt, brt, cfg, evento

MEC = str(uuid.uuid4())
C_A, C_B, C_DONO, V_A, V_B = (str(uuid.uuid4()) for _ in range(5))


class OSQuery(Query):
    def insert(self, p):  # defaults do banco: número, status e data de abertura
        return super().insert({"numero": 1000 + len(self.db.tabelas.get("ordens_servico", [])), "status": "ORCAMENTO", "data_abertura": datetime.now(FUSO_BR).isoformat(), **p})


class DB(FakeDB):
    def table(self, nome): return (OSQuery if nome == "ordens_servico" else Query)(self, nome)


@pytest.fixture
def api(monkeypatch):
    db = DB()
    db.tabelas["agenda_configuracoes"] = [cfg(A), cfg(B)]
    db.tabelas["usuarios"] = [{"id": MEC, "empresa_id": A}]
    for m in (service, security, clientes_service, os_service, os_historico, veiculos_service):
        monkeypatch.setattr(m, "supabase", db)
    # segunda 21/12/2026 14:07: a grade fecha às 18:00
    monkeypatch.setattr(service, "agora_br", lambda: datetime(2026, 12, 21, 14, 7, tzinfo=FUSO_BR))

    def logar(empresa=A):
        app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": "DONO", "empresa_id": empresa}
        return TestClient(app)
    logar.db = db
    yield logar
    app.dependency_overrides.clear()


def _evento(api, empresa=A, **extra):
    ev = evento(empresa=empresa, cliente_nome="Maria Souza", carro="Gol 2015", problema="Barulho na roda",
                mecanico_id=MEC, **extra)
    api.db.tabelas.setdefault("agenda_eventos", []).append(ev)
    return ev


def _chegou(api, ev, empresa=A, **corpo):
    corpo = {"telefone": "(11) 98888-7777", "placa": "abc-1d23", "ocupar_vaga": "NAO", **corpo}
    return api(empresa).post(f"/api/v1/agenda/{empresa}/eventos/{ev['id']}/chegou", json=corpo)


def test_chegou_cria_cliente_veiculo_e_os(api):
    ev = _evento(api)
    r = _chegou(api, ev)
    assert r.status_code == 200, r.text
    t = api.db.tabelas
    cli, vei, os_ = t["clientes"][0], t["veiculos"][0], t["ordens_servico"][0]
    assert cli["nome"] == "Maria Souza" and cli["telefone"] == "11988887777" and cli["empresa_id"] == A
    assert vei["placa"] == "ABC1D23" and vei["modelo"] == "Gol 2015" and vei["cliente_id"] == cli["id"] and vei["empresa_id"] == A
    assert os_["cliente_id"] == cli["id"] and os_["veiculo_id"] == vei["id"] and os_["empresa_id"] == A
    assert os_["descricao_problema"] == "Barulho na roda" and os_["mecanico_responsavel_id"] == MEC and os_["status"] == "ORCAMENTO"
    assert r.json() == {"os_id": os_["id"], "numero": os_["numero"]}
    e = t["agenda_eventos"][0]
    assert (e["status"], e["os_id"], e["cliente_id"], e["veiculo_id"]) == ("CHEGOU", os_["id"], cli["id"], vei["id"])
    assert len(t["agenda_eventos"]) == 1 and api.db.rpcs == []  # ocupar_vaga=NAO: nenhuma reserva


def test_chegou_reaproveita_cliente_pelo_telefone_e_veiculo_pela_placa(api):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_A, "empresa_id": A, "nome": "Maria", "telefone": "11988887777"},
                     {"id": C_B, "empresa_id": B, "nome": "Outra Oficina", "telefone": "11988887777"}]
    t["veiculos"] = [{"id": V_A, "empresa_id": A, "cliente_id": C_A, "placa": "ABC1D23", "modelo": "Gol"},
                     {"id": V_B, "empresa_id": B, "cliente_id": C_B, "placa": "ABC1D23", "modelo": "Gol"}]
    ev = _evento(api)
    assert _chegou(api, ev).status_code == 200
    assert len(t["clientes"]) == 2 and len(t["veiculos"]) == 2  # nada novo
    os_ = t["ordens_servico"][0]
    assert os_["cliente_id"] == C_A and os_["veiculo_id"] == V_A
    assert t["agenda_eventos"][0]["veiculo_id"] == V_A


def test_chegou_com_placa_de_outro_dono_nao_move_o_veiculo(api):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_DONO, "empresa_id": A, "nome": "Dono", "telefone": "11900000000"}]
    t["veiculos"] = [{"id": V_A, "empresa_id": A, "cliente_id": C_DONO, "placa": "ABC1D23", "modelo": "Gol"}]
    assert _chegou(api, _evento(api)).status_code == 200
    assert t["veiculos"][0]["cliente_id"] == C_DONO and len(t["clientes"]) == 1
    assert t["ordens_servico"][0]["cliente_id"] == C_DONO


@pytest.mark.parametrize("corpo", [{"placa": "  "}, {"placa": "ABC12"}, {"telefone": ""}, {"telefone": "sem numero"}])
def test_chegou_sem_placa_da_422(api, corpo):
    ev = _evento(api)
    assert _chegou(api, ev, **corpo).status_code == 422
    t = api.db.tabelas
    assert not t.get("ordens_servico") and not t.get("clientes") and t["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_chegou_com_fim_do_dia_cria_reserva_ligada_a_os(api):
    ev = _evento(api)
    r = _chegou(api, ev, ocupar_vaga="FIM_DO_DIA")
    assert r.status_code == 200, r.text
    nome, params = api.db.rpcs[0]
    assert nome == "agenda_inserir_evento" and params["p_recusar_lotado"] is False
    res = [e for e in api.db.tabelas["agenda_eventos"] if e["tipo"] == "RESERVA"][0]
    assert res["os_id"] == r.json()["os_id"] and res["empresa_id"] == A
    assert (res["cliente_nome"], res["carro"], res["placa"]) == ("Maria Souza", "Gol 2015", "ABC1D23")
    assert _dt(res["inicio"]) == datetime(2026, 12, 21, 14, 7, tzinfo=FUSO_BR)
    assert _dt(res["fim"]) == datetime(2026, 12, 21, 18, 0, tzinfo=FUSO_BR)


def test_chegou_reserva_mais_1_dia_e_oficina_ja_fechada(api, monkeypatch):
    ev = _evento(api)
    assert _chegou(api, ev, ocupar_vaga="MAIS_1_DIA").status_code == 200
    res = [e for e in api.db.tabelas["agenda_eventos"] if e["tipo"] == "RESERVA"][0]
    assert _dt(res["fim"]) == datetime(2026, 12, 22, 18, 0, tzinfo=FUSO_BR)

    monkeypatch.setattr(service, "agora_br", lambda: datetime(2026, 12, 21, 19, 30, tzinfo=FUSO_BR))  # já fechou
    ev2 = _evento(api)
    assert _chegou(api, ev2, placa="XYZ9K88", telefone="11977776666", ocupar_vaga="FIM_DO_DIA").status_code == 200
    res2 = [e for e in api.db.tabelas["agenda_eventos"] if e["tipo"] == "RESERVA"][-1]
    assert _dt(res2["fim"]) == datetime(2026, 12, 21, 20, 30, tzinfo=FUSO_BR)


def test_chegou_reserva_forca_mesmo_lotado(api):
    api.db.tabelas["agenda_eventos"] = [evento(tipo="CHEGADA", inicio=brt(21, "14:00"), fim=brt(21, "15:00"))]  # a vaga única já está ocupada
    ev = _evento(api, inicio=brt(21, "09:00"), fim=brt(21, "10:00"))
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    assert [e["tipo"] for e in api.db.tabelas["agenda_eventos"]].count("RESERVA") == 1


def test_chegou_duas_vezes_da_409(api):
    ev = _evento(api)
    primeira = _chegou(api, ev)
    assert primeira.status_code == 200
    r = _chegou(api, ev)
    assert r.status_code == 409
    assert r.json()["detail"] == f"Este cliente já chegou (OS #{primeira.json()['numero']})."
    assert len(api.db.tabelas["ordens_servico"]) == 1


@pytest.mark.parametrize("status", ["CANCELADO", "REVOGADO", "NAO_COMPARECEU"])
def test_chegou_em_evento_encerrado_da_409_sem_criar_nada(api, status):
    ev = _evento(api, status=status)
    r = _chegou(api, ev)
    assert r.status_code == 409 and "já chegou" not in r.json()["detail"]
    assert not api.db.tabelas.get("ordens_servico") and not api.db.tabelas.get("clientes")


def test_chegou_so_vale_para_chegada(api):
    ev = _evento(api, tipo="RESERVA")
    assert _chegou(api, ev).status_code == 422


def test_chegou_em_evento_de_outra_empresa_da_404(api):
    ev = _evento(api, empresa=B)
    assert _chegou(api, ev).status_code == 404
    t = api.db.tabelas
    assert not t.get("ordens_servico") and not t.get("clientes") and t["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_chegou_mecanico_de_outra_empresa_da_404_e_nao_marca_o_evento(api):
    api.db.tabelas["usuarios"] = [{"id": MEC, "empresa_id": B}]
    ev = _evento(api)
    assert _chegou(api, ev).status_code == 404
    assert not api.db.tabelas.get("ordens_servico") and api.db.tabelas["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_chegou_falha_ao_marcar_evento_avisa_o_numero_da_os_e_repetir_nao_duplica(api, monkeypatch):
    ev = _evento(api)
    original = Query.update
    monkeypatch.setattr(Query, "update", lambda self, p: (_ for _ in ()).throw(RuntimeError("banco caiu"))
                        if self.nome == "agenda_eventos" else original(self, p))
    r = _chegou(api, ev)
    assert r.status_code == 500 and f"OS #{api.db.tabelas['ordens_servico'][0]['numero']}" in r.json()["detail"]
    monkeypatch.setattr(Query, "update", original)
    assert _chegou(api, ev).status_code == 200
    assert len(api.db.tabelas["ordens_servico"]) == 1 and api.db.tabelas["agenda_eventos"][0]["status"] == "CHEGOU"

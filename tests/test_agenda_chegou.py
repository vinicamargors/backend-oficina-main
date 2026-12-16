"""Chegou -> abrir OS (agenda), com supabase em memória (nenhum acesso ao banco real)."""
import re
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import core.security as security
import modules.clientes.service as clientes_service
import modules.os.historico as os_historico
import modules.os.service as os_service
import modules.veiculos.service as veiculos_service
from core.tempo import FUSO_BR
from main import app
from modules.agenda import disponibilidade as disp, feriados, service
from postgrest.exceptions import APIError
from tests.test_agenda_api import A, B, FakeDB, Query, _dt, brt, cfg, evento

MEC = str(uuid.uuid4())
C_A, C_B, C_DONO, V_A, V_B = (str(uuid.uuid4()) for _ in range(5))


class ClienteQuery(Query):
    def ilike(self, c, v): return self._add("ilike", c, v)

    def _casa(self, row):  # ilike com % (PostgREST); o resto das operações é do Query base
        todos, self.filtros = self.filtros, [f for f in self.filtros if f[0] != "ilike"]
        try:
            return all(re.fullmatch(".*".join(map(re.escape, v.split("%"))), str(row.get(c)), re.I)
                       for op, c, v in todos if op == "ilike") and super()._casa(row)
        finally:
            self.filtros = todos


class OSQuery(Query):
    def insert(self, p):  # defaults do banco: número, status e data de abertura
        return super().insert({"numero": 1000 + len(self.db.tabelas.get("ordens_servico", [])), "status": "ORCAMENTO", "data_abertura": datetime.now(FUSO_BR).isoformat(), **p})


class DB(FakeDB):
    def table(self, nome): return {"ordens_servico": OSQuery, "clientes": ClienteQuery}.get(nome, Query)(self, nome)


@pytest.fixture
def api(monkeypatch):
    db = DB()
    db.tabelas["agenda_configuracoes"] = [cfg(A), cfg(B)]
    db.tabelas["usuarios"] = [{"id": MEC, "empresa_id": A}]
    for m in (service, feriados, security, clientes_service, os_service, os_historico, veiculos_service):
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
    assert r.json() == {"os_id": os_["id"], "numero": os_["numero"], "reaproveitada": False, "aviso": None}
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
    r = _chegou(api, _evento(api))
    assert r.status_code == 200
    assert r.json()["aviso"] == "Veículo cadastrado em nome de Dono"
    assert t["veiculos"][0]["cliente_id"] == C_DONO and len(t["clientes"]) == 1
    assert t["ordens_servico"][0]["cliente_id"] == C_DONO


def test_chegou_com_o_mesmo_dono_nao_da_aviso(api):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_DONO, "empresa_id": A, "nome": "Dono", "telefone": "(11) 98888-7777"}]
    t["veiculos"] = [{"id": V_A, "empresa_id": A, "cliente_id": C_DONO, "placa": "ABC1D23", "modelo": "Gol"}]
    assert _chegou(api, _evento(api)).json()["aviso"] is None


@pytest.mark.parametrize("guardado", ["(11) 98888-7777", "11 98888-7777", "+55 (11) 98888-7777", "5511988887777"])
def test_chegou_reaproveita_cliente_com_telefone_formatado(api, guardado):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_A, "empresa_id": A, "nome": "Maria", "telefone": guardado},
                     {"id": C_B, "empresa_id": B, "nome": "Outra Oficina", "telefone": guardado}]
    assert _chegou(api, _evento(api)).status_code == 200
    assert len(t["clientes"]) == 2 and t["ordens_servico"][0]["cliente_id"] == C_A


def test_chegou_telefone_parecido_mas_diferente_cria_cliente(api):
    api.db.tabelas["clientes"] = [{"id": C_A, "empresa_id": A, "nome": "Outro", "telefone": "(11) 98888-77770"}]  # 12 dígitos: não é o mesmo
    assert _chegou(api, _evento(api)).status_code == 200
    assert len(api.db.tabelas["clientes"]) == 2 and api.db.tabelas["ordens_servico"][0]["cliente_id"] != C_A


def test_chegou_com_dois_clientes_no_mesmo_telefone_pega_o_mais_antigo(api):
    api.db.tabelas["clientes"] = [
        {"id": C_B, "empresa_id": A, "nome": "Novo", "telefone": "(11) 98888-7777", "criado_em": "2026-05-01T10:00:00+00:00"},
        {"id": C_A, "empresa_id": A, "nome": "Antigo", "telefone": "(11) 98888-7777", "criado_em": "2025-01-01T10:00:00+00:00"},
    ]
    assert _chegou(api, _evento(api)).status_code == 200
    assert api.db.tabelas["ordens_servico"][0]["cliente_id"] == C_A and len(api.db.tabelas["clientes"]) == 2


def test_chegou_modelo_longo_e_cortado_em_100(api):
    ev = _evento(api)
    ev["carro"] = "X" * 120
    assert _chegou(api, ev).status_code == 200
    assert api.db.tabelas["veiculos"][0]["modelo"] == "X" * 100


@pytest.mark.parametrize("corpo", [{"placa": "  "}, {"placa": "ABC12"}, {"telefone": ""}, {"telefone": "sem numero"}, {"telefone": "1198887"}])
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


def test_chegou_falha_ao_vincular_evento_volta_para_confirmado_e_repetir_nao_duplica(api, monkeypatch):
    ev = _evento(api)
    original = Query.update

    def falha(self, p):  # só a gravação do vínculo (os_id preenchido) cai
        if self.nome == "agenda_eventos" and p.get("os_id"):
            raise RuntimeError("banco caiu")
        return original(self, p)

    monkeypatch.setattr(Query, "update", falha)
    r = _chegou(api, ev)
    t = api.db.tabelas
    assert r.status_code == 500 and f"OS #{t['ordens_servico'][0]['numero']}" in r.json()["detail"]
    assert (t["agenda_eventos"][0]["status"], t["agenda_eventos"][0].get("os_id")) == ("CONFIRMADO", None)  # voltou
    monkeypatch.setattr(Query, "update", original)
    r2 = _chegou(api, ev)
    assert r2.status_code == 200 and r2.json()["reaproveitada"] is True
    assert len(t["ordens_servico"]) == 1 and len(t["clientes"]) == 1 and len(t["veiculos"]) == 1
    assert t["agenda_eventos"][0]["status"] == "CHEGOU"


def test_chegou_mecanico_valido_antes_de_reivindicar(api):
    api.db.tabelas["usuarios"] = []
    ev = _evento(api)
    assert _chegou(api, ev).status_code == 404
    assert api.db.tabelas["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_chegou_perdendo_a_corrida_da_409_sem_criar_nada(api, monkeypatch):
    ev = _evento(api)
    obsoleto = dict(ev)  # a leitura inicial ainda viu CONFIRMADO...
    ev["status"] = "CHEGOU"  # ...mas outra requisição já reivindicou o evento
    monkeypatch.setattr(service, "_unico", lambda *a, **k: obsoleto)
    r = _chegou(api, ev)
    t = api.db.tabelas
    assert r.status_code == 409 and r.json()["detail"] == "Este cliente já chegou."
    assert not t.get("ordens_servico") and not t.get("clientes") and not t.get("veiculos")


def test_chegou_placa_cadastrada_por_outra_requisicao_reaproveita_o_veiculo(api, monkeypatch):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_DONO, "empresa_id": A, "nome": "Dono", "telefone": "11900000000"}]

    def corrida(dados):  # a outra requisição gravou a placa entre a leitura e o insert
        t["veiculos"] = [{"id": V_A, "empresa_id": A, "cliente_id": C_DONO, "placa": dados.placa, "modelo": "Gol"}]
        raise APIError({"message": "duplicate key", "code": "23505", "hint": None, "details": None})

    monkeypatch.setattr(service, "criar_veiculo", corrida)
    r = _chegou(api, _evento(api))
    assert r.status_code == 200, r.text
    assert len(t["veiculos"]) == 1 and t["ordens_servico"][0]["veiculo_id"] == V_A and t["ordens_servico"][0]["cliente_id"] == C_DONO


def _os_aberta(api):
    t = api.db.tabelas
    t["clientes"] = [{"id": C_A, "empresa_id": A, "nome": "Maria", "telefone": "11988887777"}]
    t["veiculos"] = [{"id": V_A, "empresa_id": A, "cliente_id": C_A, "placa": "ABC1D23", "modelo": "Gol"}]
    os_id = str(uuid.uuid4())
    t["ordens_servico"] = [{"id": os_id, "numero": 77, "empresa_id": A, "veiculo_id": V_A, "cliente_id": C_A, "status": "ORCAMENTO",
                            "data_abertura": datetime.now(FUSO_BR).isoformat()}]
    return os_id


def test_chegou_com_orcamento_aberto_reaproveita_avisa_e_registra_historico(api):
    os_id = _os_aberta(api)
    r = _chegou(api, _evento(api))
    t = api.db.tabelas
    assert r.status_code == 200 and r.json() == {"os_id": os_id, "numero": 77, "reaproveitada": True, "aviso": None}
    assert len(t["ordens_servico"]) == 1 and t["agenda_eventos"][0]["os_id"] == os_id
    h = t["os_historico"][0]
    assert h["os_id"] == os_id and h["empresa_id"] == A and "Barulho na roda" in h["descricao"]


def test_chegou_nao_duplica_reserva_ativa_da_mesma_os(api):
    os_id = _os_aberta(api)
    api.db.tabelas["agenda_eventos"] = [evento(tipo="RESERVA", os_id=os_id, inicio=brt(21, "13:00"), fim=brt(21, "18:00"))]
    ev = _evento(api)
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    assert [e["tipo"] for e in api.db.tabelas["agenda_eventos"]].count("RESERVA") == 1 and api.db.rpcs == []


def test_chegou_com_reserva_a_chegada_encerra_agora_e_o_carro_nao_conta_duas_vezes(api):
    api.db.tabelas["agenda_configuracoes"][0]["vagas"] = 2
    ev = _evento(api, inicio=brt(21, "14:00"), fim=brt(21, "15:00"))  # em andamento às 14:07
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    agora = datetime(2026, 12, 21, 14, 7, tzinfo=FUSO_BR)
    eventos = service._calculo(service.eventos_ativos(api.db.tabelas["agenda_eventos"]))
    assert disp.pico_ocupacao(agora, agora + timedelta(minutes=1), eventos) == 1
    chegada = [e for e in api.db.tabelas["agenda_eventos"] if e["tipo"] == "CHEGADA"][0]
    assert _dt(chegada["fim"]) == agora and _dt(chegada["inicio"]) == datetime(2026, 12, 21, 14, 0, tzinfo=FUSO_BR)


def test_chegou_antes_da_hora_com_reserva_mantem_fim_maior_que_inicio(api):
    ev = _evento(api, inicio=brt(21, "16:00"), fim=brt(21, "17:00"))  # chegou cedo, às 14:07
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    c = api.db.tabelas["agenda_eventos"][0]
    assert _dt(c["fim"]) == datetime(2026, 12, 21, 14, 7, tzinfo=FUSO_BR) and _dt(c["inicio"]) < _dt(c["fim"])


def test_chegou_sem_reserva_a_chegada_mantem_a_vaga(api):
    ev = _evento(api, inicio=brt(21, "14:00"), fim=brt(21, "15:00"))
    assert _chegou(api, ev, ocupar_vaga="NAO").status_code == 200
    assert _dt(api.db.tabelas["agenda_eventos"][0]["fim"]) == datetime(2026, 12, 21, 15, 0, tzinfo=FUSO_BR)


def test_chegou_se_o_revert_falha_orienta_reabrir_e_o_retry_recebe_a_mesma_orientacao(api, monkeypatch):
    ev = _evento(api)
    original = Query.update

    def falha(self, p):  # cai o vínculo (os_id) e também o revert (volta para CONFIRMADO)
        if self.nome == "agenda_eventos" and (p.get("os_id") or p.get("status") == "CONFIRMADO"):
            raise RuntimeError("banco caiu")
        return original(self, p)

    monkeypatch.setattr(Query, "update", falha)
    r = _chegou(api, ev)
    t = api.db.tabelas
    assert r.status_code == 500
    assert r.json()["detail"] == f"{service._CHEGOU_SEM_OS} A OS #{t['ordens_servico'][0]['numero']} já foi aberta."
    assert t["agenda_eventos"][0]["status"] == "CHEGOU" and not t["agenda_eventos"][0].get("os_id")
    r2 = _chegou(api, ev)
    assert r2.status_code == 409 and r2.json()["detail"] == service._CHEGOU_EM_ANDAMENTO
    assert len(t["ordens_servico"]) == 1


def test_chegou_revert_nao_ressuscita_evento_cancelado_em_paralelo(api, monkeypatch):
    ev = _evento(api)
    original = Query.update

    def falha(self, p):
        if self.nome == "agenda_eventos" and p.get("os_id"):
            api.db.tabelas["agenda_eventos"][0]["status"] = "CANCELADO"  # alguém cancelou no meio
            raise RuntimeError("banco caiu")
        return original(self, p)

    monkeypatch.setattr(Query, "update", falha)
    assert _chegou(api, ev).status_code == 500
    assert api.db.tabelas["agenda_eventos"][0]["status"] == "CANCELADO"


def test_chegou_vinculo_nao_sobrescreve_evento_cancelado_em_paralelo(api, monkeypatch):
    ev = _evento(api)
    original = Query.update

    def cancela_antes(self, p):
        if self.nome == "agenda_eventos" and p.get("os_id"):
            api.db.tabelas["agenda_eventos"][0]["status"] = "CANCELADO"
        return original(self, p)

    monkeypatch.setattr(Query, "update", cancela_antes)
    r = _chegou(api, ev)
    e = api.db.tabelas["agenda_eventos"][0]
    assert r.status_code == 409 and e["status"] == "CANCELADO" and not e.get("os_id")


def test_chegou_cedo_com_reserva_guarda_o_horario_marcado_no_motivo(api):
    ev = _evento(api, inicio=brt(21, "16:00"), fim=brt(21, "17:00"))
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    assert api.db.tabelas["agenda_eventos"][0]["motivo"] == "Agendado para 16:00"


def test_chegou_cedo_nao_sobrescreve_motivo_existente_nem_mexe_sem_reserva(api):
    ev = _evento(api, inicio=brt(21, "16:00"), fim=brt(21, "17:00"), motivo="Cliente avisou")
    assert _chegou(api, ev, ocupar_vaga="FIM_DO_DIA").status_code == 200
    assert api.db.tabelas["agenda_eventos"][0]["motivo"] == "Cliente avisou"
    ev2 = _evento(api, inicio=brt(21, "16:00"), fim=brt(21, "17:00"))
    assert _chegou(api, ev2, placa="XYZ9K88", telefone="11977776666", ocupar_vaga="NAO").status_code == 200
    assert not ev2.get("motivo") and _dt(ev2["inicio"]) == datetime(2026, 12, 21, 16, 0, tzinfo=FUSO_BR)  # NAO: nada muda

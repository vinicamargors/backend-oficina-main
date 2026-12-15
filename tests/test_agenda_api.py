"""API interna da agenda, com supabase em memória (nenhum acesso ao banco real)."""
import os
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SUPABASE_URL", "http://localhost")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")

import pytest
from fastapi.testclient import TestClient

import core.security as security
from core.tempo import FUSO_BR
from main import app
from modules.agenda import service

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
GRADE = {str(d): {"ativo": True, "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"} for d in range(1, 6)}
GRADE["0"] = {"ativo": False, "inicio": "08:00", "fim": "12:00", "almoco_inicio": None, "almoco_fim": None}
GRADE["6"] = {"ativo": True, "inicio": "08:00", "fim": "12:00", "almoco_inicio": None, "almoco_fim": None}


def cfg(empresa=A, **extra):
    return {"empresa_id": empresa, "vagas": 1, "grade_semanal": GRADE, "exibir_sabado": True, "exibir_domingo": False,
            "antecedencia_min_horas": 2, "janela_max_dias": 45, "trabalhar_feriados": False,
            "link_publico_ativo": False, "slug_publico": None, "mensagem_confirmacao": None,
            "tv_token_hash": "SEGREDO", **extra}


def brt(dia, hhmm):
    """Segunda 2026-12-21 + horário de Brasília -> ISO em UTC, como o banco devolve."""
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, dia, h, m, tzinfo=FUSO_BR).astimezone(timezone.utc).isoformat()


def evento(empresa=A, tipo="CHEGADA", inicio=None, fim=None, status="CONFIRMADO", **extra):
    return {"id": str(uuid.uuid4()), "empresa_id": empresa, "tipo": tipo, "status": status,
            "inicio": inicio or brt(21, "09:00"), "fim": fim or brt(21, "10:00"), **extra}


def _dt(v):
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if isinstance(v, str) and "T" in v else v


class Query:
    def __init__(self, db, nome):
        self.db, self.nome, self.filtros, self.acao, self.payload, self.cols = db, nome, [], "select", None, None

    def _add(self, op, col, val):
        self.filtros.append((op, col, val))
        return self

    def select(self, cols="*", *a, **k):
        self.cols = None if cols.strip() == "*" else {c.strip().split("(")[0] for c in cols.split(", ")}
        return self

    def order(self, *a, **k): return self
    def limit(self, *a, **k): return self
    def eq(self, c, v): return self._add("eq", c, v)
    def in_(self, c, v): return self._add("in", c, v)
    def gte(self, c, v): return self._add("gte", c, v)
    def lte(self, c, v): return self._add("lte", c, v)
    def gt(self, c, v): return self._add("gt", c, v)
    def lt(self, c, v): return self._add("lt", c, v)
    def insert(self, p): self.acao, self.payload = "insert", p; return self
    def update(self, p): self.acao, self.payload = "update", p; return self
    def upsert(self, p, **k): self.acao, self.payload = "upsert", p; return self

    def _casa(self, row):
        for op, c, v in self.filtros:
            x = row.get(c)
            ok = {"eq": lambda: str(x) == str(v), "in": lambda: str(x) in [str(i) for i in v],
                  "gte": lambda: _dt(x) >= _dt(v), "lte": lambda: _dt(x) <= _dt(v),
                  "gt": lambda: _dt(x) > _dt(v), "lt": lambda: _dt(x) < _dt(v)}[op]()
            if not ok:
                return False
        return True

    def execute(self):
        rows = self.db.tabelas.setdefault(self.nome, [])
        if self.acao == "insert" or self.acao == "upsert":
            novo = {"id": str(uuid.uuid4()), **self.payload}
            self.db.escritas.append((self.nome, self.acao, self.payload))
            rows.append(novo)
            return type("R", (), {"data": [novo]})
        achadas = [r for r in rows if self._casa(r)]
        if self.acao == "update":
            for r in achadas:
                r.update(self.payload)
        if self.cols:  # só devolve as colunas pedidas, como o PostgREST
            achadas = [{c: v for c, v in r.items() if c in self.cols} for r in achadas]
        return type("R", (), {"data": [dict(r) for r in achadas]})


class FakeDB:
    def __init__(self):
        self.tabelas, self.escritas, self.rpcs = {}, [], []

    def table(self, nome): return Query(self, nome)

    def rpc(self, nome, params):
        self.rpcs.append((nome, params))
        ev = {"id": str(uuid.uuid4()), **params["p_evento"], "status": "CONFIRMADO", "empresa_id": params["p_empresa"]}
        self.tabelas.setdefault("agenda_eventos", []).append(ev)
        return type("Q", (), {"execute": lambda s: type("R", (), {"data": {"ok": True, "id": ev["id"]}})})()


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [cfg(A), cfg(B)]
    monkeypatch.setattr(service, "supabase", db)
    monkeypatch.setattr(security, "supabase", db)

    def logar(cargo="DONO", empresa=A):
        app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": cargo, "empresa_id": empresa}
        return TestClient(app)
    logar.db = db
    yield logar
    app.dependency_overrides.clear()


NOVA = {"tipo": "CHEGADA", "inicio": "2026-12-21T09:00:00-03:00", "cliente_nome": "Maria Souza",
        "carro": "Gol 2015", "problema": "Barulho na roda"}


def test_criar_chegada_sem_aviso_grava(api):
    r = api().post(f"/api/v1/agenda/{A}/eventos", json=NOVA)
    assert r.status_code == 200, r.text
    nome, params = api.db.rpcs[0]
    assert nome == "agenda_inserir_evento"
    assert params["p_empresa"] == A and params["p_vagas"] == 1 and params["p_recusar_lotado"] is False
    ev = params["p_evento"]
    assert ev["tipo"] == "CHEGADA" and ev["cliente_nome"] == "Maria Souza" and ev["criado_por"] == "u1"
    # sem fim, usa a duração do tipo padrão (60 min quando a empresa não tem tipo)
    assert _dt(ev["fim"]) - _dt(ev["inicio"]) == timedelta(minutes=60)
    assert r.json()["cliente_nome"] == "Maria Souza"


def test_criar_chegada_lotada_sem_forcar_da_409_com_avisos(api):
    api.db.tabelas["agenda_eventos"] = [evento()]
    r = api().post(f"/api/v1/agenda/{A}/eventos", json=NOVA)
    assert r.status_code == 409
    assert r.json()["detail"] == {"avisos": ["LOTADO"], "mensagem": "Este horário já tem 1 carro. Agendar mesmo assim?"}
    assert api.db.rpcs == []


def test_forcar_grava_mesmo_lotado(api):
    api.db.tabelas["agenda_eventos"] = [evento()]
    r = api().post(f"/api/v1/agenda/{A}/eventos", json={**NOVA, "forcar": True})
    assert r.status_code == 200, r.text
    assert api.db.rpcs[0][1]["p_recusar_lotado"] is False
    assert len(api.db.tabelas["agenda_eventos"]) == 2


def test_mecanico_nao_altera_config(api):
    assert api("MECANICO").put(f"/api/v1/agenda/{A}/config", json={"vagas": 5}).status_code == 403
    assert api.db.tabelas["agenda_configuracoes"][0]["vagas"] == 1
    assert api("DONO").put(f"/api/v1/agenda/{A}/config", json={"vagas": 5}).status_code == 200
    assert api.db.tabelas["agenda_configuracoes"][0]["vagas"] == 5
    assert api.db.tabelas["agenda_configuracoes"][1]["vagas"] == 1  # outra empresa intacta


def test_calendario_rejeita_mais_de_62_dias(api):
    c = api()
    assert c.get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-01&fim=2027-01-31").status_code == 200  # 62 dias
    assert c.get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-01&fim=2027-02-01").status_code == 422  # 63 dias
    assert c.get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-05&fim=2026-12-01").status_code == 422


def test_liberar_reserva_agora_poe_fim_no_agora(api, monkeypatch):
    agora = datetime(2026, 12, 21, 14, 7, tzinfo=FUSO_BR)
    monkeypatch.setattr(service, "agora_br", lambda: agora)
    ev = evento(tipo="RESERVA", inicio=brt(21, "09:00"), fim=brt(23, "18:00"), os_id=str(uuid.uuid4()))
    api.db.tabelas["agenda_eventos"] = [ev]
    r = api().put(f"/api/v1/agenda/{A}/eventos/{ev['id']}", json={"liberar_agora": True})
    assert r.status_code == 200, r.text
    assert _dt(api.db.tabelas["agenda_eventos"][0]["fim"]) == agora
    assert api.db.tabelas["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_liberar_reserva_que_nao_comecou_cancela(api, monkeypatch):
    monkeypatch.setattr(service, "agora_br", lambda: datetime(2026, 12, 20, 10, 0, tzinfo=FUSO_BR))
    ev = evento(tipo="RESERVA", os_id=str(uuid.uuid4()))
    api.db.tabelas["agenda_eventos"] = [ev]
    assert api().put(f"/api/v1/agenda/{A}/eventos/{ev['id']}", json={"liberar_agora": True}).status_code == 200
    assert api.db.tabelas["agenda_eventos"][0]["status"] == "CANCELADO"


def test_evento_de_outra_empresa_da_404(api):
    ev = evento(empresa=B)
    api.db.tabelas["agenda_eventos"] = [ev]
    r = api().put(f"/api/v1/agenda/{A}/eventos/{ev['id']}", json={"status": "CANCELADO"})
    assert r.status_code == 404
    assert api.db.tabelas["agenda_eventos"][0]["status"] == "CONFIRMADO"


def test_remarcar_lotado_da_409_e_forcar_move_mantendo_duracao(api):
    outro = evento(inicio=brt(21, "14:00"), fim=brt(21, "15:00"))
    ev = evento(inicio=brt(21, "09:00"), fim=brt(21, "10:00"))
    api.db.tabelas["agenda_eventos"] = [outro, ev]
    url = f"/api/v1/agenda/{A}/eventos/{ev['id']}"
    r = api().put(url, json={"inicio": "2026-12-21T14:00:00-03:00"})
    assert r.status_code == 409 and r.json()["detail"]["avisos"] == ["LOTADO"]
    r = api().put(url, json={"inicio": "2026-12-21T14:00:00-03:00", "forcar": True})
    assert r.status_code == 200, r.text
    assert (_dt(ev["inicio"]), _dt(ev["fim"])) == (_dt(brt(21, "14:00")), _dt(brt(21, "15:00")))


def test_reserva_atravessando_almoco_so_avisa_lotado_e_bloqueado(api):
    os_id = str(uuid.uuid4())
    api.db.tabelas["ordens_servico"] = [{"id": os_id, "empresa_id": A}]
    corpo = {"tipo": "RESERVA", "os_id": os_id, "inicio": "2026-12-21T11:00:00-03:00", "fim": "2026-12-23T18:00:00-03:00"}
    assert api().post(f"/api/v1/agenda/{A}/eventos", json=corpo).status_code == 200  # cruza almoço e meia-noite: sem FECHADO
    api.db.tabelas["agenda_eventos"].append(evento(tipo="BLOQUEIO", inicio=brt(22, "08:00"), fim=brt(22, "09:00")))
    r = api().post(f"/api/v1/agenda/{A}/eventos", json=corpo)
    assert r.status_code == 409 and r.json()["detail"]["avisos"] == ["LOTADO", "BLOQUEADO"]


def test_bloqueio_grava_direto_sem_rpc(api):
    corpo = {"tipo": "BLOQUEIO", "inicio": "2026-12-21T08:00:00-03:00", "fim": "2026-12-21T12:00:00-03:00", "motivo": "Curso"}
    assert api().post(f"/api/v1/agenda/{A}/eventos", json=corpo).status_code == 200
    assert api.db.rpcs == []
    assert api.db.escritas[0][2]["empresa_id"] == A and api.db.escritas[0][2]["tipo"] == "BLOQUEIO"


def test_chegada_sem_campos_obrigatorios_da_422(api):
    r = api().post(f"/api/v1/agenda/{A}/eventos", json={"tipo": "CHEGADA", "inicio": "2026-12-21T09:00:00-03:00"})
    assert r.status_code == 422


def test_config_cria_padrao_quando_empresa_nao_tem(api):
    api.db.tabelas["agenda_configuracoes"] = []
    api.db.tabelas["agenda_tipos_atendimento"] = []
    seeded = []
    original = FakeDB.table

    def table(self, nome):  # a linha nova passa a existir depois do insert, como no banco
        q = original(self, nome)
        execute = q.execute

        def executar():
            r = execute()
            if nome == "agenda_configuracoes" and q.acao == "upsert":
                seeded.append(1)
                self.tabelas[nome][-1].update(cfg(A))
            return r
        q.execute = executar
        return q
    FakeDB.table = table
    try:
        r = api().get(f"/api/v1/agenda/{A}/config")
    finally:
        FakeDB.table = original
    assert r.status_code == 200, r.text
    assert seeded and r.json()["config"]["vagas"] == 1
    assert [(t["nome"], t["duracao_min"]) for t in r.json()["tipos"]] == [("Atendimento", 60)]
    assert "tv_token_hash" not in r.json()["config"]


def test_calendario_devolve_so_a_empresa_e_sem_campos_financeiros(api):
    os_com = str(uuid.uuid4())
    os_sem = str(uuid.uuid4())
    api.db.tabelas["agenda_eventos"] = [
        evento(inicio=brt(21, "09:00"), fim=brt(21, "10:00"), os_id=os_com),
        evento(empresa=B, inicio=brt(21, "09:00"), fim=brt(21, "10:00")),
        evento(tipo="RESERVA", inicio=brt(19, "08:00"), fim=brt(22, "18:00")),  # começa antes e cruza o período
        evento(inicio=brt(28, "09:00"), fim=brt(28, "10:00")),  # fora do período
    ]
    base = {"numero": 1, "status": "EXECUCAO", "data_abertura": brt(21, "08:00"), "total_geral": 999, "lucro_estimado": 5,
            "clientes": {"nome": "Ana"}, "veiculos": {"placa": "ABC1234", "modelo": "Gol"}}
    api.db.tabelas["ordens_servico"] = [
        {"id": os_com, "empresa_id": A, **base}, {"id": os_sem, "empresa_id": A, **base, "numero": 2},
        {"id": str(uuid.uuid4()), "empresa_id": B, **base, "numero": 3},
    ]
    api.db.tabelas["escalas_folgas"] = [
        {"id": "f1", "empresa_id": A, "usuario_id": "u9", "tipo": "FERIAS", "data_inicio": "2026-12-20", "data_fim": "2026-12-30",
         "observacoes": "laudo", "usuarios": {"nome": "Beto"}},
        {"id": "f2", "empresa_id": B, "usuario_id": "u8", "tipo": "FOLGA", "data_inicio": "2026-12-21", "data_fim": "2026-12-21",
         "usuarios": {"nome": "Outro"}},
    ]
    r = api().get(f"/api/v1/agenda/{A}/calendario?inicio=2026-12-21&fim=2026-12-27")
    assert r.status_code == 200, r.text
    j = r.json()
    assert len(j["eventos"]) == 2 and {e["empresa_id"] for e in j["eventos"]} == {A}
    assert j["feriados"] == []
    assert [o["numero"] for o in j["sem_agendamento"]] == [2]
    assert set(j["sem_agendamento"][0]) == {"id", "numero", "placa", "modelo", "cliente_nome", "status", "data_abertura"}
    assert j["sem_agendamento"][0]["placa"] == "ABC1234" and j["sem_agendamento"][0]["cliente_nome"] == "Ana"
    assert [(f["usuario_nome"], f["tipo"]) for f in j["folgas"]] == [("Beto", "FERIAS")]
    assert "observacoes" not in j["folgas"][0]


def test_tipos_crud_e_delete_desativa(api):
    c = api()
    r = c.post(f"/api/v1/agenda/{A}/tipos", json={"nome": "Revisão", "duracao_min": 120})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert api.db.tabelas["agenda_tipos_atendimento"][0]["empresa_id"] == A
    assert c.put(f"/api/v1/agenda/{A}/tipos/{tid}", json={"duracao_min": 90}).json()["duracao_min"] == 90
    assert c.delete(f"/api/v1/agenda/{A}/tipos/{tid}").status_code == 200
    assert api.db.tabelas["agenda_tipos_atendimento"][0]["ativo"] is False
    assert api("MECANICO").post(f"/api/v1/agenda/{A}/tipos", json={"nome": "X1", "duracao_min": 30}).status_code == 403


def test_reserva_com_os_de_outra_empresa_da_404(api):
    os_b = str(uuid.uuid4())
    api.db.tabelas["ordens_servico"] = [{"id": os_b, "empresa_id": B}]
    corpo = {"tipo": "RESERVA", "os_id": os_b, "inicio": "2026-12-21T09:00:00-03:00", "fim": "2026-12-21T11:00:00-03:00"}
    assert api().post(f"/api/v1/agenda/{A}/eventos", json=corpo).status_code == 404
    assert api.db.rpcs == []

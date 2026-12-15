"""Modo TV por pareamento (código de 4 dígitos) e payload em lista branca, sem financeiro nem contato."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import core.security as security
from main import app
from modules.agenda import service, tv
from tests.test_agenda_api import A, B, FakeDB, Query, cfg, evento

AGORA = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)  # seg 21/12, 10:00 em Brasília
PROIBIDOS = ["total_geral", "custo", "lucro", "forma_pagamento", "cpf", "cnpj", "telefone", "observacao", "valor"]


class Q(Query):
    def delete(self):
        self.acao = "delete"
        return self

    def _casa(self, row):
        # colunas nulas nunca casam com lt/gt (como no Postgres)
        if any(op in ("lt", "gt", "lte", "gte") and row.get(c) is None for op, c, _ in self.filtros):
            return False
        return super()._casa(row)

    def execute(self):
        if self.acao == "delete":
            rows = self.db.tabelas.setdefault(self.nome, [])
            self.db.tabelas[self.nome] = [r for r in rows if not self._casa(r)]
            return type("R", (), {"data": []})
        return super().execute()


class DB(FakeDB):
    def table(self, nome):
        return Q(self, nome)


def _iso(dt):
    return dt.isoformat()


@pytest.fixture
def api(monkeypatch):
    db = DB()
    db.tabelas["agenda_configuracoes"] = [cfg(A, vagas=4), cfg(B)]
    db.tabelas["empresas"] = [{"id": A, "nome_fantasia": "Oficina A", "cnpj": "00.000.000/0001-00", "ativo": True},
                              {"id": B, "nome_fantasia": "Oficina B", "ativo": True}]
    db.tabelas["clientes"] = [{"id": "c1", "empresa_id": A, "nome": "Maria Souza Lima", "telefone": "11999990000", "cpf": "123"},
                              {"id": "c2", "empresa_id": B, "nome": "Zé de B", "telefone": "1"}]
    db.tabelas["veiculos"] = [{"id": "v1", "empresa_id": A, "placa": "ABC1D23", "modelo": "Gol"},
                              {"id": "v2", "empresa_id": B, "placa": "BBB2B22", "modelo": "Uno"}]
    db.tabelas["usuarios"] = [{"id": "m1", "empresa_id": A, "nome": "Carlos Mecânico Silva", "telefone": "1"}]
    db.tabelas["ordens_servico"] = [
        {"id": "o1", "empresa_id": A, "numero": 1042, "status": "EXECUCAO", "cliente_id": "c1", "veiculo_id": "v1",
         "mecanico_responsavel_id": "m1", "data_abertura": _iso(AGORA - timedelta(hours=3)), "total_geral": 950.0,
         "lucro_estimado": 300.0, "forma_pagamento": "PIX", "descricao_problema": "observacao interna"},
        {"id": "o2", "empresa_id": A, "numero": 1000, "status": "PAGO", "cliente_id": "c1", "veiculo_id": "v1"},
        {"id": "o3", "empresa_id": B, "numero": 7, "status": "ORCAMENTO", "cliente_id": "c2", "veiculo_id": "v2"},
    ]
    db.tabelas["agenda_eventos"] = [
        evento(inicio=_iso(AGORA + timedelta(hours=2)), fim=_iso(AGORA + timedelta(hours=3)), cliente_nome="João Pedro Alves",
               carro="Onix", problema="Freio", placa="XYZ9A88", telefone="11988887777", origem="OFICINA",
               created_at=_iso(AGORA - timedelta(days=2))),
        evento(inicio=_iso(AGORA + timedelta(days=2)), fim=_iso(AGORA + timedelta(days=2, hours=1)), cliente_nome="Ana Paula",
               carro="HB20", problema="Revisão", origem="LINK_PUBLICO", created_at=_iso(AGORA - timedelta(hours=1))),
        evento(tipo="RESERVA", inicio=_iso(AGORA - timedelta(hours=1)), fim=_iso(AGORA + timedelta(hours=5)), status="CHEGOU"),
        evento(inicio=_iso(AGORA + timedelta(hours=4)), fim=_iso(AGORA + timedelta(hours=5)), cliente_nome="Cancelado", status="CANCELADO"),
        evento(empresa=B, inicio=_iso(AGORA + timedelta(hours=1)), fim=_iso(AGORA + timedelta(hours=2)), cliente_nome="Cliente de B"),
    ]
    relogio = {"agora": AGORA}
    for m in (service, security, tv):
        monkeypatch.setattr(m, "supabase", db, raising=False)
    monkeypatch.setattr(tv, "agora_br", lambda: relogio["agora"])

    def logar(cargo="DONO", empresa=A):
        app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": cargo, "empresa_id": empresa}
        return TestClient(app)
    logar.db, logar.relogio = db, relogio
    yield logar
    app.dependency_overrides.clear()


publico = lambda: TestClient(app)
ver = lambda token: publico().get("/api/v1/tv/sessao", headers={"X-TV-Token": token})


def _parear(api, empresa=A, cargo="DONO"):
    p = publico().post("/api/v1/tv/pareamento").json()
    r = api(cargo, empresa).post(f"/api/v1/agenda/{empresa}/tv/parear", json={"codigo": p["codigo"]})
    return p, r


def _chaves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _chaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _chaves(v)


def test_tv_pede_codigo_e_fica_pendente_ate_parear(api):
    p = publico().post("/api/v1/tv/pareamento").json()
    assert len(p["codigo"]) == 4 and p["codigo"].isdigit() and len(p["token"]) > 30
    r = ver(p["token"]).json()
    assert r == {"estado": "PENDENTE", "codigo": p["codigo"], "expira_em": p["expira_em"]}
    linha = api.db.tabelas["agenda_tv_sessoes"][0]
    assert p["token"] not in json.dumps(linha)  # só o hash fica no banco


def test_parear_liga_a_tv_a_oficina_e_mostra_o_painel(api):
    p, r = _parear(api)
    assert r.status_code == 200, r.text
    d = ver(p["token"]).json()
    assert d["estado"] == "CONECTADA"
    assert d["dados"]["oficina"] == {"nome": "Oficina A"}
    assert d["dados"]["vagas"] == {"ocupadas": 1, "total": 4}
    [c] = d["dados"]["patio"]["EXECUCAO"]
    assert c == {"numero": 1042, "placa": "ABC1D23", "modelo": "Gol", "cliente_primeiro_nome": "Maria", "mecanico_nome": "Carlos", "desde": c["desde"]}
    assert [x["cliente_primeiro_nome"] for x in d["dados"]["hoje"]] == ["João"]
    assert len(d["dados"]["semana"]) == 6 and d["dados"]["semana"][0]["dia"] == "2026-12-22"
    assert [x["cliente_primeiro_nome"] for x in d["dados"]["novos"]] == ["Ana"]
    # o código foi usado: não serve para parear outra vez
    assert api().post(f"/api/v1/agenda/{A}/tv/parear", json={"codigo": p["codigo"]}).status_code == 404


def test_tv_payload_nao_tem_campos_proibidos(api):
    p, _ = _parear(api)
    corpo = ver(p["token"]).json()
    chaves = " ".join(_chaves(corpo)).lower()
    texto = json.dumps(corpo, ensure_ascii=False).lower()
    for x in PROIBIDOS:
        assert x not in chaves, x
    for vazado in ["950", "pix", "11988887777", "11999990000", "observacao interna", "00.000.000"]:
        assert vazado not in texto, vazado


def test_tv_so_primeiro_nome():
    assert tv.primeiro_nome("Maria Souza Lima") == "Maria"
    assert tv.primeiro_nome("  ") is None and tv.primeiro_nome(None) is None


def test_codigo_vencido_nao_pareia_e_a_tv_pede_outro(api):
    p = publico().post("/api/v1/tv/pareamento").json()
    api.relogio["agora"] = AGORA + timedelta(minutes=11)
    assert api().post(f"/api/v1/agenda/{A}/tv/parear", json={"codigo": p["codigo"]}).status_code == 404
    assert ver(p["token"]).status_code == 410


def test_codigo_errado_ou_mal_formado(api):
    assert api().post(f"/api/v1/agenda/{A}/tv/parear", json={"codigo": "0000"}).status_code == 404
    assert api().post(f"/api/v1/agenda/{A}/tv/parear", json={"codigo": "12a4"}).status_code == 422


def test_lista_e_revoga_todas_as_tvs(api):
    p1, _ = _parear(api)
    p2, _ = _parear(api)
    pb, _ = _parear(api, empresa=B)
    s = api().get(f"/api/v1/agenda/{A}/tv/sessoes").json()["sessoes"]
    assert len(s) == 2 and set(s[0]) == {"id", "pareado_em", "ultimo_acesso"}
    assert api().post(f"/api/v1/agenda/{A}/tv/revogar", json={}).json() == {"sessoes": []}
    assert ver(p1["token"]).status_code == 404 and ver(p2["token"]).status_code == 404
    assert ver(pb["token"]).json()["estado"] == "CONECTADA"  # outra oficina intacta


def test_revoga_uma_tv(api):
    p1, r1 = _parear(api)
    p2, _ = _parear(api)
    restantes = api().post(f"/api/v1/agenda/{A}/tv/revogar", json={"sessao_id": r1.json()["id"]}).json()["sessoes"]
    assert len(restantes) == 1
    assert ver(p1["token"]).status_code == 404 and ver(p2["token"]).status_code == 200


def test_tv_de_outra_empresa_nao_vaza(api):
    pb, _ = _parear(api, empresa=B)
    texto = json.dumps(ver(pb["token"]).json(), ensure_ascii=False)
    assert "Oficina B" in texto and "Maria" not in texto and "ABC1D23" not in texto
    assert ver("token-inexistente").status_code == 404 and ver("").status_code == 404


def test_mecanico_pareia(api):
    _, r = _parear(api, cargo="MECANICO")
    assert r.status_code == 200


def test_atendente_e_financeiro_nao_pareiam(api):
    for cargo in ("ATENDENTE", "FINANCEIRO"):
        _, r = _parear(api, cargo=cargo)
        assert r.status_code == 403
        assert api(cargo).get(f"/api/v1/agenda/{A}/tv/sessoes").status_code == 403


def test_pedidos_de_codigo_abandonados_somem(api):
    for _ in range(3):
        publico().post("/api/v1/tv/pareamento")
    api.relogio["agora"] = AGORA + timedelta(hours=2)
    publico().post("/api/v1/tv/pareamento")
    assert len(api.db.tabelas["agenda_tv_sessoes"]) == 1


def test_patio_da_tv_segue_o_periodo_padrao_do_radar(monkeypatch):
    from modules.agenda import tv
    chamadas = []

    class Q:
        def __getattr__(self, nome):
            def f(*a, **k):
                chamadas.append((nome, a))
                return self
            return f

        def execute(self):
            return type("R", (), {"data": []})()

    monkeypatch.setattr(tv, "supabase", type("S", (), {"table": lambda self, t: Q()})())
    tv.payload("emp")
    hoje = tv.agora_br().astimezone(tv.FUSO_BR).date()
    inicio = tv.datetime.combine(hoje - tv.timedelta(days=6), tv.datetime.min.time(), tv.FUSO_BR)
    assert ("gte", ("data_abertura", inicio.isoformat())) in chamadas


def test_tv_conta_o_tempo_desde_que_a_os_entrou_na_etapa(api):
    os_ = api.db.tabelas["ordens_servico"][0]  # aberta há 3h
    os_["etapa_alterada_em"] = _iso(AGORA - timedelta(minutes=20))
    p, _ = _parear(api)
    [c] = ver(p["token"]).json()["dados"]["patio"]["EXECUCAO"]
    assert c["desde"] == _iso(AGORA - timedelta(minutes=20))
    del os_["etapa_alterada_em"]  # OS antiga sem a coluna preenchida: cai na abertura
    [c] = ver(p["token"]).json()["dados"]["patio"]["EXECUCAO"]
    assert c["desde"] == os_["data_abertura"]

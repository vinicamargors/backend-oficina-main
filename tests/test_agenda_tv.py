"""Modo TV: token (hash) e payload em lista branca, sem nenhum dado financeiro ou de contato."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import core.security as security
from main import app
from modules.agenda import service, tv
from tests.test_agenda_api import A, B, FakeDB, cfg, evento

AGORA = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)  # seg 21/12, 10:00 em Brasília
PROIBIDOS = ["total_geral", "custo", "lucro", "forma_pagamento", "cpf", "cnpj", "telefone", "observacao", "valor"]


def _hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def _iso(dt):
    return dt.isoformat()


@pytest.fixture
def api(monkeypatch):
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [cfg(A, vagas=4, tv_token_hash=_hash("tok-a"), tv_ativo=True),
                                          cfg(B, tv_token_hash=_hash("tok-b"), tv_ativo=True)]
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
        evento(inicio=_iso(AGORA + timedelta(hours=4)), fim=_iso(AGORA + timedelta(hours=5)), cliente_nome="Cancelado",
               status="CANCELADO"),
        evento(empresa=B, inicio=_iso(AGORA + timedelta(hours=1)), fim=_iso(AGORA + timedelta(hours=2)), cliente_nome="Cliente de B"),
    ]
    for m in (service, security, tv):
        monkeypatch.setattr(m, "supabase", db, raising=False)
    monkeypatch.setattr(tv, "agora_br", lambda: AGORA)

    def logar(cargo="DONO", empresa=A):
        app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": cargo, "empresa_id": empresa}
        return TestClient(app)
    logar.db = db
    yield logar
    app.dependency_overrides.clear()


def _chaves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _chaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _chaves(v)


def test_tv_payload_nao_tem_campos_proibidos(api):
    r = TestClient(app).get("/api/v1/tv/tok-a")
    assert r.status_code == 200, r.text
    corpo = r.json()
    chaves = " ".join(_chaves(corpo)).lower()
    texto = json.dumps(corpo, ensure_ascii=False).lower()
    for p in PROIBIDOS:
        assert p not in chaves, p
    for vazado in ["950", "pix", "11988887777", "11999990000", "observacao interna", "00.000.000"]:
        assert vazado not in texto, vazado


def test_tv_payload_formato(api):
    d = TestClient(app).get("/api/v1/tv/tok-a").json()
    assert d["oficina"] == {"nome": "Oficina A"}
    assert d["vagas"] == {"ocupadas": 1, "total": 4}
    assert set(d["patio"]) == {"ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO"}
    [c] = d["patio"]["EXECUCAO"]
    assert c == {"numero": 1042, "placa": "ABC1D23", "modelo": "Gol", "cliente_primeiro_nome": "Maria",
                 "mecanico_nome": "Carlos", "desde": c["desde"]}
    assert [x["cliente_primeiro_nome"] for x in d["hoje"]] == ["João"]  # cancelado fica fora
    assert set(d["hoje"][0]) == {"inicio", "cliente_primeiro_nome", "carro", "problema", "placa", "status", "origem"}
    assert len(d["semana"]) == 6 and d["semana"][0]["dia"] == "2026-12-22"
    assert [x["cliente_primeiro_nome"] for x in d["semana"][1]["chegadas"]] == ["Ana"]
    assert [x["cliente_primeiro_nome"] for x in d["novos"]] == ["Ana"]


def test_tv_so_primeiro_nome(api):
    assert tv.primeiro_nome("Maria Souza Lima") == "Maria"
    assert tv.primeiro_nome("  ") is None and tv.primeiro_nome(None) is None


def test_token_revogado_da_404(api):
    c = api("DONO")
    assert c.post(f"/api/v1/agenda/{A}/tv-token", json={"acao": "revogar"}).status_code == 200
    r = TestClient(app).get("/api/v1/tv/tok-a")
    assert r.status_code == 404 and "expirado" in r.json()["detail"].lower()
    assert api.db.tabelas["agenda_configuracoes"][0]["tv_token_hash"] is None


def test_token_de_outra_empresa_nao_vaza(api):
    d = TestClient(app).get("/api/v1/tv/tok-b").json()
    texto = json.dumps(d, ensure_ascii=False)
    assert d["oficina"]["nome"] == "Oficina B"
    assert "Maria" not in texto and "João" not in texto and "ABC1D23" not in texto
    assert "Zé" in texto and "Cliente" in texto
    assert TestClient(app).get("/api/v1/tv/tok-inexistente").status_code == 404


def test_mecanico_gera_token(api):
    r = api("MECANICO").post(f"/api/v1/agenda/{A}/tv-token", json={"acao": "gerar"})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert "?modo=tv&token=" in url
    token = url.split("token=")[1]
    linha = api.db.tabelas["agenda_configuracoes"][0]
    assert linha["tv_token_hash"] == _hash(token) and linha["tv_ativo"] is True
    assert TestClient(app).get(f"/api/v1/tv/{token}").status_code == 200
    assert TestClient(app).get("/api/v1/tv/tok-a").status_code == 404  # gerar de novo invalida o anterior


def test_atendente_nao_gera_token(api):
    assert api("ATENDENTE").post(f"/api/v1/agenda/{A}/tv-token", json={"acao": "gerar"}).status_code == 403
    assert api("FINANCEIRO").post(f"/api/v1/agenda/{A}/tv-token", json={"acao": "gerar"}).status_code == 403

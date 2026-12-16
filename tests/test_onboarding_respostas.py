"""Onboarding em botões: empresa nova nasce pendente; respostas gravam nas configurações normais (supabase em memória)."""
import os

os.environ.setdefault("SUPABASE_URL", "http://localhost")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import core.security as security
from main import app
from modules.agenda import feriados, service as agenda
from modules.empresas import onboarding
from modules.usuarios import service as usuarios
from tests.test_agenda_api import A, B, FakeDB, cfg


@pytest.fixture
def db(monkeypatch):
    db = FakeDB()
    db.tabelas["empresas"] = [{"id": A, "nome_fantasia": "Funilaria do Zé", "onboarding_pendente": True, "ativo": True},
                              {"id": B, "nome_fantasia": "Autotec", "onboarding_pendente": False, "ativo": True}]
    db.tabelas["configuracoes_empresa"] = [{"empresa_id": A}, {"empresa_id": B}]
    db.tabelas["agenda_configuracoes"] = [cfg(A), cfg(B)]
    db.tabelas["agenda_tipos_atendimento"] = [{"empresa_id": A, "nome": "Atendimento", "duracao_min": 60, "ordem": 0, "ativo": True}]
    for m in (agenda, onboarding, usuarios, security, feriados):
        monkeypatch.setattr(m, "supabase", db)
    return db


def chamar(cargo="DONO", empresa=A, corpo=None, alvo=None):
    app.dependency_overrides[security.validar_passaporte] = lambda: {"id": "u1", "cargo": cargo, "empresa_id": empresa}
    try:
        return TestClient(app).post(f"/api/v1/empresas/{alvo or empresa}/onboarding", json=corpo or {})
    finally:
        app.dependency_overrides.clear()


def linha(db, tabela, empresa=A):
    return next(r for r in db.tabelas[tabela] if r.get("empresa_id", r.get("id")) == empresa)


def test_empresa_nova_nasce_pendente_com_config_padrao(db, monkeypatch):
    db.tabelas = {"empresas": [], "configuracoes_empresa": [], "usuarios": [], "agenda_configuracoes": [], "agenda_tipos_atendimento": []}
    monkeypatch.setattr(usuarios, "gravar_plano", lambda *_: None)
    auth = SimpleNamespace(id="auth-1", email="novo@exemplo.com", user_metadata={"nome": "Zé", "nome_fantasia": "Oficina do Zé"})
    perfil = usuarios.onboarding_oficina(auth)
    empresa = db.tabelas["empresas"][0]
    assert empresa["onboarding_pendente"] is True and perfil["onboarding_pendente"] is True
    assert [t["nome"] for t in db.tabelas["agenda_tipos_atendimento"]] == ["Atendimento"]
    assert db.tabelas["agenda_configuracoes"][0]["empresa_id"] == empresa["id"]


def test_respostas_gravam_config_e_preset_funilaria(db):
    r = chamar(corpo={"tipo_oficina": "FUNILARIA", "vagas": 3, "dias": "SEG_SAB", "horario": {"inicio": "07:00", "fim": "17:00"},
                      "almoco": {"inicio": "12:00", "fim": "13:00"}, "trabalhar_feriados": True, "link_publico": True})
    assert r.status_code == 200, r.text
    c = linha(db, "agenda_configuracoes")
    assert c["vagas"] == 3 and c["trabalhar_feriados"] is True and c["link_publico_ativo"] is True
    assert c["slug_publico"] == "funilaria-do-ze"
    assert c["exibir_sabado"] is True and c["exibir_domingo"] is False
    assert c["grade_semanal"]["6"] == {"ativo": True, "inicio": "07:00", "fim": "17:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"}
    assert c["grade_semanal"]["0"]["ativo"] is False
    assert linha(db, "configuracoes_empresa")["tipo_oficina"] == "FUNILARIA"
    assert [t["nome"] for t in db.tabelas["agenda_tipos_atendimento"]] == ["Atendimento", "Orçamento de funilaria", "Martelinho"]
    assert [x["duracao_min"] for x in db.tabelas["agenda_tipos_atendimento"]] == [60, 30, 120]
    assert {c["nome"] for c in db.tabelas["categorias_estoque"]} == {"TINTAS", "FUNILARIA"}
    assert linha(db, "empresas", A)["onboarding_pendente"] is False


def test_pular_tudo_mantem_padroes_e_conclui(db):
    antes = dict(linha(db, "agenda_configuracoes"))
    r = chamar(corpo={})
    assert r.status_code == 200 and r.json()["concluido"] is True
    assert linha(db, "agenda_configuracoes") == antes
    assert "categorias_estoque" not in db.tabelas or not db.tabelas["categorias_estoque"]
    assert linha(db, "empresas", A)["onboarding_pendente"] is False


def test_slug_unico_com_sufixo(db):
    db.tabelas["agenda_configuracoes"].append(cfg("33333333-3333-3333-3333-333333333333", slug_publico="funilaria-do-ze"))
    r = chamar(corpo={"link_publico": True})
    assert r.json()["slug_publico"] == "funilaria-do-ze-2"


def test_empresa_existente_nao_fica_pendente(db):
    r = chamar(empresa=B, corpo={"tipo_oficina": "ESTETICA", "vagas": 9})
    assert r.status_code == 200 and r.json()["ja_concluido"] is True
    assert linha(db, "agenda_configuracoes", B)["vagas"] == 1  # nada foi regravado
    assert linha(db, "empresas", B)["onboarding_pendente"] is False


def test_almoco_null_tira_o_almoco_e_varias_une_os_presets(db):
    chamar(corpo={"tipo_oficina": "VARIAS", "almoco": None})
    assert all(d["almoco_inicio"] is None for d in linha(db, "agenda_configuracoes")["grade_semanal"].values())
    nomes = [t["nome"] for t in db.tabelas["agenda_tipos_atendimento"]]
    assert nomes[0] == "Atendimento" and len(nomes) == len(set(n.lower() for n in nomes)) == 10


def test_idempotente_nao_duplica_tipos(db):
    corpo = {"tipo_oficina": "ESTETICA"}
    chamar(corpo=corpo)
    n = len(db.tabelas["agenda_tipos_atendimento"])
    linha(db, "empresas")["onboarding_pendente"] = True  # repetição antes de concluir (queda de rede)
    chamar(corpo=corpo)
    assert len(db.tabelas["agenda_tipos_atendimento"]) == n


def test_so_dono_responde_e_horario_ruim_e_422(db):
    assert chamar(cargo="MECANICO", corpo={}).status_code == 403
    assert chamar(corpo={"horario": {"inicio": "18:00", "fim": "08:00"}}).status_code == 422
    # almoço fora do expediente: a validação da agenda recusa e a empresa continua pendente
    r = chamar(corpo={"horario": {"inicio": "07:00", "fim": "11:00"}})
    assert r.status_code == 422 and linha(db, "empresas", A)["onboarding_pendente"] is True


def test_gerar_slug():
    assert onboarding.gerar_slug("Auto Peças & Cia São José!") == "auto-pecas-cia-sao-jose"
    assert onboarding.gerar_slug("Ó") == "oficina"

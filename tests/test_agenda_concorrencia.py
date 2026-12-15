"""Integração: duas pessoas pegando a última vaga pelo link ao mesmo tempo. Só empresa de teste."""
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from main import app
from tests.conftest import integracao
from tests.homologacao import EMPRESA_A, garantir_empresa_teste

pytestmark = integracao
SLUG = "teste-concorrencia"


@pytest.fixture
def link(admin):
    garantir_empresa_teste(admin, EMPRESA_A)
    antes = admin.table("agenda_configuracoes").select("*").eq("empresa_id", EMPRESA_A).execute().data
    admin.table("agenda_configuracoes").upsert(
        {"empresa_id": EMPRESA_A, "vagas": 1, "link_publico_ativo": True, "slug_publico": SLUG,
         "antecedencia_min_horas": 0, "janela_max_dias": 45, "trabalhar_feriados": True,
         "grade_semanal": {str(d): {"ativo": True, "inicio": "08:00", "fim": "18:00", "almoco_inicio": None, "almoco_fim": None} for d in range(7)}},
        on_conflict="empresa_id").execute()
    if not admin.table("agenda_tipos_atendimento").select("id").eq("empresa_id", EMPRESA_A).eq("ativo", True).execute().data:
        admin.table("agenda_tipos_atendimento").insert({"empresa_id": EMPRESA_A, "nome": "Atendimento", "duracao_min": 60}).execute()
    yield
    admin.table("agenda_eventos").delete().eq("empresa_id", EMPRESA_A).eq("origem", "LINK_PUBLICO").eq("carro", "Carro Concorrência").execute()
    if antes:
        admin.table("agenda_configuracoes").update(
            {k: antes[0][k] for k in ("vagas", "link_publico_ativo", "slug_publico", "antecedencia_min_horas", "janela_max_dias",
                                      "trabalhar_feriados", "grade_semanal")}).eq("empresa_id", EMPRESA_A).execute()
    else:
        admin.table("agenda_configuracoes").update({"link_publico_ativo": False, "slug_publico": None}).eq("empresa_id", EMPRESA_A).execute()


def test_duas_pessoas_na_ultima_vaga_so_uma_grava(link, admin):
    dia = date.today() + timedelta(days=10)
    barreira, respostas = threading.Barrier(2), []

    def tentar(i):
        cliente = TestClient(app)
        corpo = {"data": dia.isoformat(), "hora": "10:00", "cliente_nome": f"Cliente {i}", "telefone": f"1190000000{i}",
                 "carro": "Carro Concorrência", "problema": "Teste de concorrência"}
        barreira.wait()
        respostas.append(cliente.post(f"/api/v1/agenda/publico/{SLUG}/agendar", json=corpo, headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code)

    fios = [threading.Thread(target=tentar, args=(i,)) for i in (1, 2)]
    [f.start() for f in fios]
    [f.join() for f in fios]

    assert sorted(respostas) == [200, 409]
    gravados = admin.table("agenda_eventos").select("id").eq("empresa_id", EMPRESA_A).eq("carro", "Carro Concorrência").execute().data
    assert len(gravados) == 1

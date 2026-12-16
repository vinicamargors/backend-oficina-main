"""Link público: só mostra o necessário, recusa lotado/fechado e limita abuso."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from core import limite
from main import app
from modules.agenda import feriados, publico, service
from tests.test_agenda_api import A, B, FakeDB, brt, cfg, evento

AGORA = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)  # seg 21/12, 10:00 em Brasília
BASE = "/api/v1/agenda/publico"
CORPO = {"data": "2026-12-22", "hora": "10:00", "cliente_nome": "Maria Souza", "telefone": "(11) 98888-7777",
         "carro": "Gol 2015", "problema": "Barulho na roda"}


@pytest.fixture
def pub(monkeypatch):
    limite._acessos.clear()
    db = FakeDB()
    db.tabelas["agenda_configuracoes"] = [
        cfg(A, link_publico_ativo=True, slug_publico="oficina-a", mensagem_confirmacao="Traga o documento do carro."),
        cfg(B, link_publico_ativo=False, slug_publico="oficina-b"),
    ]
    db.tabelas["empresas"] = [{"id": A, "nome_fantasia": "Oficina A", "telefone": "(11) 3000-1000", "endereco": "Rua 1", "ativo": True, "cnpj": "x"},
                              {"id": B, "nome_fantasia": "Oficina B", "telefone": "1", "ativo": True}]
    db.tabelas["agenda_tipos_atendimento"] = [
        {"id": "t1", "empresa_id": A, "nome": "Atendimento", "duracao_min": 60, "ativo": True, "ordem": 0},
        {"id": "t2", "empresa_id": B, "nome": "Do B", "duracao_min": 30, "ativo": True, "ordem": 0},
    ]
    db.tabelas["agenda_eventos"] = []
    for m in (service, publico, feriados):
        monkeypatch.setattr(m, "supabase", db, raising=False)
    monkeypatch.setattr(publico, "agora_br", lambda: AGORA.astimezone(publico.FUSO_BR))
    db.client = TestClient(app)
    return db


def _ocupar(db, empresa, de, ate, dia=22, **extra):
    db.tabelas["agenda_eventos"].append(evento(empresa=empresa, tipo="RESERVA", inicio=brt(dia, de), fim=brt(dia, ate), **extra))


def test_link_desligado_da_404(pub):
    assert pub.client.get(f"{BASE}/oficina-b").status_code == 404
    assert pub.client.get(f"{BASE}/nao-existe").status_code == 404
    assert pub.client.get(f"{BASE}/oficina-b/horarios", params={"data": "2026-12-22"}).status_code == 404
    assert pub.client.post(f"{BASE}/oficina-b/agendar", json=CORPO).status_code == 404


def test_oficina_so_devolve_o_que_o_cliente_precisa(pub):
    r = pub.client.get(f"{BASE}/oficina-a")
    assert r.status_code == 200
    assert r.json() == {"nome": "Oficina A", "endereco": "Rua 1", "whatsapp": "1130001000",
                        "tipos": [{"id": "t1", "nome": "Atendimento", "duracao_min": 60}], "janela_max_dias": 45}


def test_horarios_respeitam_vagas_reservas_e_almoco(pub):
    _ocupar(pub, A, "09:00", "10:00")
    r = pub.client.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-22"})
    # 08:30 e 09:00/09:30 encostam na reserva; 11:30 invade o almoço (12–13); 17:00 ainda fecha às 18:00
    assert r.json() == ["08:00", "10:00", "10:30", "11:00", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00", "16:30", "17:00"]


def test_horarios_nao_oferecem_o_que_a_antecedencia_minima_barra(pub):
    r = pub.client.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-21"})
    assert r.json()[0] == "13:00"  # agora 10:00 + 2 h = 12:00, e o almoço vai até 13:00


def test_dias_marca_livre_lotado_e_fechado(pub):
    for de, ate in (("08:00", "12:00"), ("13:00", "18:00")):
        _ocupar(pub, A, de, ate, dia=23)
    r = pub.client.get(f"{BASE}/oficina-a/dias", params={"mes": "2026-12"}).json()
    assert (r["2026-12-20"], r["2026-12-22"], r["2026-12-23"], r["2026-12-27"]) == ("FECHADO", "LIVRE", "LOTADO", "FECHADO")
    assert pub.client.get(f"{BASE}/oficina-a/dias", params={"mes": "2026-13"}).status_code == 422


def test_agendar_grava_chegada_do_link_com_trava(pub):
    r = pub.client.post(f"{BASE}/oficina-a/agendar", json=CORPO)
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["oficina_whatsapp"] == "1130001000" and corpo["mensagem_confirmacao"] == "Traga o documento do carro."
    assert corpo["inicio"].startswith("2026-12-22T10:00") and corpo["fim"].startswith("2026-12-22T11:00")
    nome, params = pub.rpcs[0]
    assert nome == "agenda_inserir_evento" and params["p_recusar_lotado"] is True and params["p_empresa"] == A
    ev = params["p_evento"]
    assert (ev["tipo"], ev["origem"], ev["status"], ev["telefone"]) == ("CHEGADA", "LINK_PUBLICO", "CONFIRMADO", "11988887777")


def test_agendar_horario_ja_lotado_da_409(pub):
    _ocupar(pub, A, "10:00", "11:00")
    r = pub.client.post(f"{BASE}/oficina-a/agendar", json=CORPO)
    assert (r.status_code, r.json()["detail"]) == (409, "Esse horário acabou de ser preenchido. Escolha outro.")
    assert pub.rpcs == []


def test_agendar_quando_a_trava_recusa_da_409(pub):
    # outra pessoa levou a vaga entre a conferência e a gravação: quem decide é a função do banco
    pub.rpc = lambda nome, params: type("Q", (), {"execute": lambda s: type("R", (), {"data": {"ok": False}})})()
    r = pub.client.post(f"{BASE}/oficina-a/agendar", json=CORPO)
    assert (r.status_code, r.json()["detail"]) == (409, "Esse horário acabou de ser preenchido. Escolha outro.")


def test_agendar_fora_da_janela_da_422(pub):
    for data in ("2027-03-01", "2026-12-20"):
        r = pub.client.post(f"{BASE}/oficina-a/agendar", json={**CORPO, "data": data})
        assert r.status_code == 422, data


def test_agendar_horario_fechado_ou_no_almoco_nao_passa(pub):
    for hora in ("11:30", "07:00", "18:00"):
        assert pub.client.post(f"{BASE}/oficina-a/agendar", json={**CORPO, "hora": hora}).status_code == 409, hora


def test_limite_por_telefone_da_429_no_4o(pub):
    horas = ["08:00", "10:00", "13:00", "15:00"]
    codigos = [pub.client.post(f"{BASE}/oficina-a/agendar", json={**CORPO, "hora": h}).status_code for h in horas]
    assert codigos == [200, 200, 200, 429]


def test_limite_por_ip_no_agendar_e_nas_leituras(pub):
    codigos = [pub.client.post(f"{BASE}/oficina-a/agendar", json={**CORPO, "telefone": f"1190000000{i}"}).status_code
               for i in range(6)]
    assert codigos[5] == 429 and 429 not in codigos[:5]
    limite._acessos.clear()
    leituras = [pub.client.get(f"{BASE}/oficina-a").status_code for _ in range(31)]
    assert leituras[29] == 200 and leituras[30] == 429


def test_ip_vem_do_fim_do_x_forwarded_for(pub):
    # o que o cliente escreve vem antes; o Caddy acrescenta o IP real no fim
    for i in range(30):
        pub.client.get(f"{BASE}/oficina-a", headers={"X-Forwarded-For": f"9.9.9.{i}, 5.5.5.5"})
    assert pub.client.get(f"{BASE}/oficina-a", headers={"X-Forwarded-For": "1.1.1.1, 5.5.5.5"}).status_code == 429
    assert pub.client.get(f"{BASE}/oficina-a", headers={"X-Forwarded-For": "5.5.5.5, 6.6.6.6"}).status_code == 200


def test_slug_de_outra_oficina_nao_mostra_eventos(pub):
    pub.tabelas["agenda_configuracoes"][1]["link_publico_ativo"] = True
    pub.tabelas["agenda_tipos_atendimento"][1]["duracao_min"] = 60
    _ocupar(pub, B, "10:00", "11:00", cliente_nome="Cliente de B")
    a = pub.client.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-22"}).json()
    b = pub.client.get(f"{BASE}/oficina-b/horarios", params={"data": "2026-12-22"}).json()
    assert "10:00" in a and "10:00" not in b
    # tipo de outra oficina não vale
    assert pub.client.get(f"{BASE}/oficina-a/horarios", params={"data": "2026-12-22", "tipo_id": "e0000000-0000-0000-0000-000000000002"}).status_code == 422
    assert "Cliente de B" not in pub.client.get(f"{BASE}/oficina-a").text


def test_limitar_libera_depois_da_janela(monkeypatch):
    limite._acessos.clear()
    t = {"v": 1000.0}
    monkeypatch.setattr(limite.time, "monotonic", lambda: t["v"])
    limite.limitar("k", 2, 60)
    limite.limitar("k", 2, 60)
    with pytest.raises(Exception) as e:
        limite.limitar("k", 2, 60)
    assert e.value.status_code == 429
    t["v"] += 61
    limite.limitar("k", 2, 60)

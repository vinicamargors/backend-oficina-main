"""Apagar a OS tira da agenda a chegada e a reserva dela (senão seguem ocupando vaga)."""
from modules.os import service as os_service
from tests.test_agenda_api import A, B, FakeDB, evento


def _db(monkeypatch):
    db = FakeDB()
    db.rpc = lambda nome, params: type("Q", (), {"execute": lambda s: type("R", (), {"data": None})})()
    db.tabelas["agenda_eventos"] = [
        evento(tipo="CHEGADA", status="CHEGOU", os_id="os-1"),
        evento(tipo="RESERVA", status="CONFIRMADO", os_id="os-1"),
        evento(tipo="RESERVA", status="CONFIRMADO", os_id="os-2"),          # outra OS
        evento(empresa=B, tipo="RESERVA", status="CONFIRMADO", os_id="os-1"),  # outra oficina, mesmo id
        evento(tipo="CHEGADA", status="CANCELADO", os_id="os-1"),          # já cancelada: não mexe
    ]
    monkeypatch.setattr(os_service, "supabase", db)
    monkeypatch.setattr(os_service, "_garantir_os_editavel", lambda *a, **k: None)
    return db


def _status(db):
    return [(e["empresa_id"][:1], e["os_id"], e["status"]) for e in db.tabelas["agenda_eventos"]]


def test_apagar_os_cancela_chegada_e_reserva_dela(monkeypatch):
    db = _db(monkeypatch)
    os_service.deletar_os("os-1", A, "teste")
    assert _status(db) == [("1", "os-1", "CANCELADO"), ("1", "os-1", "CANCELADO"), ("1", "os-2", "CONFIRMADO"),
                           ("2", "os-1", "CONFIRMADO"), ("1", "os-1", "CANCELADO")]


def test_os_nao_encontrada_nao_mexe_na_agenda(monkeypatch):
    import pytest
    from postgrest.exceptions import APIError
    db = _db(monkeypatch)

    def falha(nome, params):
        raise APIError({"message": "OS_NAO_ENCONTRADA", "code": "P0001", "details": "", "hint": ""})
    db.rpc = falha
    with pytest.raises(Exception) as e:
        os_service.deletar_os("os-1", A, "teste")
    assert e.value.status_code == 404
    assert [s for *_, s in _status(db)] == ["CHEGOU", "CONFIRMADO", "CONFIRMADO", "CONFIRMADO", "CANCELADO"]

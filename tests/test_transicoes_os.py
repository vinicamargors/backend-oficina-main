"""Matriz de transições da OS (modules/os/transicoes.py) e as regras de OS recusada no service. Sem rede."""
import os

os.environ.setdefault("SUPABASE_URL", "http://localhost")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")

import pytest
from fastapi import HTTPException
from postgrest.exceptions import APIError

from modules.os import service as os_service
from modules.os.schemas import OSUpdate
from modules.os.transicoes import validar_transicao

PERMITIDAS = [
    ("ORCAMENTO", "EXECUCAO"), ("ORCAMENTO", "AGUARDANDO_PECA"), ("ORCAMENTO", "ORCAMENTO_RECUSADO"),
    ("AGUARDANDO_PECA", "EXECUCAO"),
    ("EXECUCAO", "AGUARDANDO_PECA"), ("EXECUCAO", "FINALIZADO"),
    ("FINALIZADO", "PAGO"),
    ("ORCAMENTO_RECUSADO", "ORCAMENTO"),
    ("ORCAMENTO", "ORCAMENTO"), ("EXECUCAO", "EXECUCAO"), ("PAGO", "PAGO"), ("FINALIZADO", "FINALIZADO"),
]
PROIBIDAS = [
    ("ORCAMENTO", "FINALIZADO"), ("ORCAMENTO", "PAGO"),
    ("AGUARDANDO_PECA", "FINALIZADO"), ("AGUARDANDO_PECA", "ORCAMENTO"), ("AGUARDANDO_PECA", "ORCAMENTO_RECUSADO"),
    ("EXECUCAO", "ORCAMENTO"), ("EXECUCAO", "ORCAMENTO_RECUSADO"), ("EXECUCAO", "PAGO"),
    ("FINALIZADO", "EXECUCAO"), ("FINALIZADO", "ORCAMENTO"), ("FINALIZADO", "AGUARDANDO_PECA"), ("FINALIZADO", "ORCAMENTO_RECUSADO"),
    ("PAGO", "FINALIZADO"), ("PAGO", "EXECUCAO"), ("PAGO", "ORCAMENTO"),
    ("ORCAMENTO_RECUSADO", "EXECUCAO"), ("ORCAMENTO_RECUSADO", "AGUARDANDO_PECA"), ("ORCAMENTO_RECUSADO", "FINALIZADO"), ("ORCAMENTO_RECUSADO", "PAGO"),
]
FINALIZADA = "Ordem de Serviço finalizada não pode ser reaberta. Caso haja necessidade, abra outra Ordem de Serviço."
E, OS = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


@pytest.mark.parametrize("de,para", PERMITIDAS)
def test_transicao_permitida(de, para):
    validar_transicao(de, para)


@pytest.mark.parametrize("de,para", PROIBIDAS)
def test_transicao_proibida_409(de, para):
    with pytest.raises(HTTPException) as erro:
        validar_transicao(de, para)
    assert erro.value.status_code == 409


def test_finalizada_usa_a_mensagem_pedida():
    with pytest.raises(HTTPException) as erro:
        validar_transicao("FINALIZADO", "EXECUCAO")
    assert erro.value.detail == FINALIZADA


class _Q:
    def __init__(self, linhas=()):
        self.linhas, self.chamadas = list(linhas), []
    def __getattr__(self, nome):
        def f(*a, **k):
            self.chamadas.append((nome, a, k))
            return self
        return f
    def execute(self):
        from types import SimpleNamespace
        return SimpleNamespace(data=self.linhas, count=len(self.linhas))


def _banco(monkeypatch, status, rpc_erro=None):
    q = _Q([{"id": OS, "empresa_id": E, "status": status, "veiculo_id": None}])
    chamadas = []
    monkeypatch.setattr(os_service.supabase, "table", lambda n: q)
    def rpc(nome, args):
        chamadas.append((nome, args))
        if rpc_erro:
            raise APIError({"message": rpc_erro, "code": "P0001", "hint": None, "details": None})
        return _Q([{"status": "sucesso"}])
    monkeypatch.setattr(os_service.supabase, "rpc", rpc)
    return q, chamadas


def test_orcamento_para_recusado_chama_a_funcao_sql(monkeypatch):
    q, chamadas = _banco(monkeypatch, "ORCAMENTO")
    os_service.atualizar_os(OS, E, OSUpdate(status="ORCAMENTO_RECUSADO"), {"id": "u1", "nome": "Ana", "cargo": "DONO"})
    assert [c[0] for c in chamadas] == ["recusar_orcamento"]
    assert chamadas[0][1]["p_os"] == OS and chamadas[0][1]["p_autor"] == "Ana"
    assert not [c for c in q.chamadas if c[0] == "update"]  # nada de update direto: estoque e status andam juntos na função


def test_recusado_para_orcamento_chama_reabrir(monkeypatch):
    _, chamadas = _banco(monkeypatch, "ORCAMENTO_RECUSADO")
    os_service.atualizar_os(OS, E, OSUpdate(status="ORCAMENTO"), {"id": "u1", "nome": "Ana", "cargo": "DONO"})
    assert [c[0] for c in chamadas] == ["reabrir_orcamento"]


def test_reabrir_sem_saldo_vira_409_legivel(monkeypatch):
    _banco(monkeypatch, "ORCAMENTO_RECUSADO", rpc_erro="ESTOQUE_INSUFICIENTE:1")
    with pytest.raises(HTTPException) as erro:
        os_service.atualizar_os(OS, E, OSUpdate(status="ORCAMENTO"), {"id": "u1", "nome": "Ana", "cargo": "DONO"})
    assert erro.value.status_code == 409 and "Estoque insuficiente" in erro.value.detail


def test_transicao_invalida_pelo_service(monkeypatch):
    _banco(monkeypatch, "EXECUCAO")
    with pytest.raises(HTTPException) as erro:
        os_service.atualizar_os(OS, E, OSUpdate(status="ORCAMENTO"), None)
    assert erro.value.status_code == 409


def test_os_recusada_bloqueia_itens_e_campos(monkeypatch):
    _banco(monkeypatch, "ORCAMENTO_RECUSADO")
    with pytest.raises(HTTPException) as erro:
        os_service.atualizar_os(OS, E, OSUpdate(descricao_problema="novo"), None)
    assert erro.value.status_code == 409 and "Reabra o orçamento" in erro.value.detail
    with pytest.raises(HTTPException) as erro:
        os_service._garantir_os_editavel(OS, E)
    assert erro.value.status_code == 409 and "Reabra o orçamento" in erro.value.detail


def test_recusar_vencidos_chama_rpc_e_devolve_contagem(monkeypatch):
    chamadas = []
    from types import SimpleNamespace
    monkeypatch.setattr(os_service.supabase, "rpc",
                        lambda nome, args=None: chamadas.append(nome) or SimpleNamespace(execute=lambda: SimpleNamespace(data=3)))
    assert os_service.recusar_vencidos() == 3
    assert chamadas == ["recusar_orcamentos_vencidos"]

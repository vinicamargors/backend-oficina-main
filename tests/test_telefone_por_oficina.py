"""Telefone único por oficina (não no sistema todo) + bot ignora número ativo em mais de uma oficina."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import modules.bot.identidade as bot_id
import modules.usuarios.service as usu_svc


class _Tabela:
    """Fake mínimo do supabase: select/eq filtram de verdade, para provar o escopo da consulta."""
    def __init__(self, linhas):
        self.linhas, self.filtros = linhas, []

    def select(self, *_):
        return self

    def eq(self, col, val):
        self.filtros.append((col, val))
        return self

    @property
    def not_(self):  # só o '.not_.is_(col, "null")' que o bot usa
        return SimpleNamespace(is_=lambda col, _v: (self.filtros.append((col, lambda v: v is not None)), self)[1])

    def like(self, col, padrao):  # só o formato '%sufixo' que o bot usa
        self.filtros.append((col, lambda v: str(v or "").endswith(padrao.lstrip("%"))))
        return self

    def execute(self):
        dados = [r for r in self.linhas if all(v(r.get(c)) if callable(v) else r.get(c) == v for c, v in self.filtros)]
        return SimpleNamespace(data=dados)


def _fake(monkeypatch, modulo, linhas):
    monkeypatch.setattr(modulo, "supabase", SimpleNamespace(table=lambda _n: _Tabela(linhas)))


USUARIOS = [
    {"id": "u1", "empresa_id": "empA", "telefone": "11999998888", "ativo": True, "nome": "Zé"},
]


def test_mesmo_telefone_em_outra_oficina_e_aceito(monkeypatch):
    _fake(monkeypatch, usu_svc, USUARIOS)
    usu_svc._garantir_telefone_unico("11999998888", "empB")  # não levanta


def test_mesmo_telefone_na_mesma_oficina_e_recusado(monkeypatch):
    _fake(monkeypatch, usu_svc, USUARIOS)
    with pytest.raises(HTTPException) as exc:
        usu_svc._garantir_telefone_unico("11999998888", "empA")
    assert exc.value.status_code == 409
    assert "sua oficina" in exc.value.detail


def test_editar_o_proprio_usuario_nao_conflita(monkeypatch):
    _fake(monkeypatch, usu_svc, USUARIOS)
    usu_svc._garantir_telefone_unico("11999998888", "empA", "u1")


def test_bot_ignora_numero_ativo_em_duas_oficinas(monkeypatch):
    dois = USUARIOS + [{"id": "u2", "empresa_id": "empB", "telefone": "11999998888", "ativo": True, "nome": "Zé"}]
    _fake(monkeypatch, bot_id, dois)
    monkeypatch.setattr(bot_id, "_exigir_empresa_ativa", lambda *_: pytest.fail("não podia nem chegar na empresa"))
    assert bot_id.identificar("5511999998888") is None


def test_bot_segue_normal_com_uma_oficina(monkeypatch):
    import core.assinaturas as ass
    _fake(monkeypatch, bot_id, USUARIOS)
    monkeypatch.setattr(bot_id, "_exigir_empresa_ativa", lambda *_: None)
    monkeypatch.setattr(ass, "obter_contexto_limites", lambda _e: ({}, {"recursos": {"bot_whatsapp": True}}))
    monkeypatch.setattr(ass, "_exigir_assinatura_ativa", lambda _a: None)
    quem = bot_id.identificar("5511999998888")  # o WhatsApp entrega com 55; o cadastro guarda sem
    assert (quem["usuario_id"], quem["empresa_id"], quem["nome"], quem["chave"]) == ("u1", "empA", "Zé", "1199998888")


def test_bot_ignora_master_sem_oficina_com_o_mesmo_telefone(monkeypatch):
    import core.assinaturas as ass
    com_master = USUARIOS + [{"id": "m1", "empresa_id": None, "telefone": "11999998888", "ativo": True, "nome": "Master"}]
    _fake(monkeypatch, bot_id, com_master)
    monkeypatch.setattr(bot_id, "_exigir_empresa_ativa", lambda *_: None)
    monkeypatch.setattr(ass, "obter_contexto_limites", lambda _e: ({}, {"recursos": {"bot_whatsapp": True}}))
    monkeypatch.setattr(ass, "_exigir_assinatura_ativa", lambda _a: None)
    assert bot_id.identificar("5511999998888")["usuario_id"] == "u1"

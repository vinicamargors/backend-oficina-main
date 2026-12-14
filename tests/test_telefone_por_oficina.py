"""Telefone único por oficina (não no sistema todo) + bot recusa número ativo em mais de uma oficina."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import modules.bot.service as bot_svc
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

    def execute(self):
        dados = [r for r in self.linhas if all(r.get(c) == v for c, v in self.filtros)]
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


def test_bot_recusa_numero_ativo_em_duas_oficinas(monkeypatch):
    dois = USUARIOS + [{"id": "u2", "empresa_id": "empB", "telefone": "11999998888", "ativo": True, "nome": "Zé"}]
    _fake(monkeypatch, bot_svc, dois)
    with pytest.raises(HTTPException) as exc:
        bot_svc.identificar_mecanico("11999998888")
    assert exc.value.status_code == 403
    assert "mais de uma oficina" in exc.value.detail


def test_bot_segue_normal_com_uma_oficina(monkeypatch):
    _fake(monkeypatch, bot_svc, USUARIOS)
    monkeypatch.setattr(bot_svc, "_exigir_empresa_ativa", lambda *_: None)
    monkeypatch.setattr(bot_svc, "_exigir_recurso_bot", lambda *_: None)
    assert bot_svc.identificar_mecanico("11999998888") == {"mecanico_id": "u1", "empresa_id": "empA", "nome": "Zé"}

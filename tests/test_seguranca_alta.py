"""Testes unitários offline para as 5 correções de criticidade ALTA da auditoria."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import core.security as sec
import modules.bot.identidade as bot_id
import modules.empresas.service as emp_svc
import modules.usuarios.service as usu_svc
from modules.empresas.schemas import EmpresaUpdate
from services.fiscal.corvo import CorvoFiscalProvider
from services.fiscal.provider import EmitentePayload


def test_f100_atualizar_usuario_nao_reseta_senha_de_outro_usuario_via_email(monkeypatch):
    """F-100e7cc09f: dados.email não pode ser usado no fallback de senha nem atingir outro Auth user."""
    chamadas_update, criados = [], []

    class Admin:
        def update_user_by_id(self, uid, d):
            if uid == "id-atacante":
                raise Exception("User not found")
            chamadas_update.append((uid, d))

        def create_user(self, payload):
            criados.append(payload)

        def list_users(self, page=None, per_page=None):
            return [SimpleNamespace(id="id-master", email="master@mecanify.com")]

    monkeypatch.setattr(usu_svc, "supabase_admin", SimpleNamespace(auth=SimpleNamespace(admin=Admin())))

    def fake_table(nome):
        def execute():
            return SimpleNamespace(data=[{"id": "id-atacante", "email": "dono@atacante.com"}])

        t = SimpleNamespace(select=lambda *a: t, eq=lambda *a: t, update=lambda d: t, execute=execute)
        return t

    monkeypatch.setattr(usu_svc, "supabase", SimpleNamespace(table=fake_table))

    with pytest.raises(HTTPException) as exc:
        usu_svc.atualizar_usuario(
            "id-atacante",
            "emp-atacante",
            usu_svc.UsuarioUpdate(email="master@mecanify.com", senha="NovaSenha123!"),
        )
    assert exc.value.status_code == 400
    assert chamadas_update == []
    assert criados and criados[0]["email"] == "dono@atacante.com"


def test_x804_validar_passaporte_bloqueia_empresa_desativada(monkeypatch):
    """X-804edb9de2: empresa inativa bloqueia validar_passaporte e o bot (identificar devolve None = silêncio)."""
    def fake_table(nome):
        if nome == "usuarios":
            data = [{"id": "u1", "empresa_id": "emp1", "cargo": "DONO", "ativo": True, "nome": "João", "telefone": "11999998888"}]
        else:
            data = [{"id": "emp1", "ativo": False}]
        t = SimpleNamespace(select=lambda *a: t, eq=lambda *a: t, like=lambda *a: t, execute=lambda: SimpleNamespace(data=data))
        t.not_ = SimpleNamespace(is_=lambda *a: t)
        return t

    monkeypatch.setattr(sec, "supabase", SimpleNamespace(table=fake_table))
    monkeypatch.setattr(bot_id, "supabase", SimpleNamespace(table=fake_table))

    req = Request({"type": "http", "path_params": {}, "query_string": b""})
    with pytest.raises(HTTPException) as exc1:
        sec.validar_passaporte(req, auth_user=SimpleNamespace(id="u1"))
    assert exc1.value.status_code == 403

    assert bot_id.identificar("5511999998888") is None


def test_x378_atualizar_empresa_rejeita_cnpj_duplicado(monkeypatch):
    """X-378012446b: atualizar_empresa rejeita CNPJ já usado por outra empresa."""
    def fake_table(nome):
        t = SimpleNamespace(
            select=lambda *a: t,
            neq=lambda *a: t,
            execute=lambda: SimpleNamespace(data=[{"id": "emp-vitima", "cnpj": "12.345.678/0001-90"}]),
        )
        return t

    monkeypatch.setattr(emp_svc, "supabase", SimpleNamespace(table=fake_table))

    with pytest.raises(HTTPException) as exc:
        emp_svc.atualizar_empresa("emp-atacante", "DONO", EmpresaUpdate(cnpj="12345678000190"))
    assert exc.value.status_code == 409


def test_ffe1_corvo_nao_adota_empresa_de_outro_tenant_por_cnpj(monkeypatch):
    """F-fe1db395b6: CorvoFiscalProvider não adota company já vinculada a outra oficina (a Corvo não aceita externalId)."""
    provider = CorvoFiscalProvider(api_key="test-key")
    chamadas = []

    class FakeResp:
        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    def fake_request(method, path, **kwargs):
        chamadas.append((method, path, kwargs.get("json_body")))
        if method == "POST" and path == "/v1/companies":
            raise HTTPException(status_code=400, detail="CNPJ já cadastrado")
        if method == "GET" and path.startswith("/v1/companies"):
            return FakeResp({"data": [{"id": "corvo-vitima", "taxId": "12345678000190"}]})
        return FakeResp({"data": {"id": "ok"}})

    monkeypatch.setattr(provider, "_request", fake_request)

    payload = EmitentePayload(
        cnpj="12345678000190",
        razao_social="Oficina Atacante",
        inscricao_estadual=None,
        inscricao_municipal=None,
        regime_tributario=1,
        endereco={"city_code": "3550308"},
        empresa_id="emp-atacante",
        ids_em_uso=frozenset({"corvo-vitima"}),
    )

    with pytest.raises(HTTPException):
        provider.cadastrar_ou_atualizar_emitente(payload, provider_id=None)

    assert not any(m == "PATCH" for m, _, _ in chamadas)


def test_migrations_alta_seguranca_existem():
    """X-d355ddeb94 & X-378012446b: helpers RLS checam empresas.ativo e índice único de CNPJ existe."""
    raiz = Path(__file__).resolve().parent.parent / "migrations"
    rls_sql = (raiz / "001_fechar_rls.sql").read_text(encoding="utf-8")
    mig_103 = (raiz / "103_seguranca_alta.sql").read_text(encoding="utf-8")
    assert "e.ativo" in rls_sql
    assert "e.ativo" in mig_103
    assert "empresas_cnpj_digitos_uidx" in mig_103

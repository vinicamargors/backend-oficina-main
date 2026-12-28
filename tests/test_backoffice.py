"""Backoffice: perfis da equipe interna, trilha de auditoria e travas das rotas /admin."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from core import security
from modules.admin import auditoria, router as admin
from modules.assinaturas import service as ass_service

EMP, USU = str(uuid4()), str(uuid4())


class _Banco:
    """Só o que as dependências usam: select().eq().execute() e insert().execute()."""
    def __init__(self, equipe=None, usuario=None, trilha_falha=False):
        self.dados = {"admin_equipe": equipe or [], "usuarios": usuario or []}
        self.trilha, self.trilha_falha = [], trilha_falha

    def table(self, nome):
        banco = self

        class Q:
            linha = None
            def select(self, *_a): return self
            def eq(self, *_a): return self
            def insert(self, linha): self.linha = linha; return self
            def execute(self):
                if self.linha is None:
                    return SimpleNamespace(data=banco.dados[nome])
                if banco.trilha_falha:
                    raise RuntimeError("trilha fora do ar")
                banco.trilha.append(self.linha)
                return SimpleNamespace(data=[self.linha])
        return Q()


def _membro(perfil, ativo=True):
    return [{"email": "x@mecanify.com.br", "perfil": perfil, "ativo": ativo}]


@pytest.fixture
def cliente(monkeypatch):
    from main import app

    def montar(banco):
        monkeypatch.setattr(security, "supabase", banco)
        monkeypatch.setattr(auditoria, "supabase", banco)
        app.dependency_overrides[security.validar_token] = lambda: SimpleNamespace(id=str(uuid4()))
        return TestClient(app, raise_server_exceptions=False)
    yield montar
    app.dependency_overrides.clear()


def _perfil(monkeypatch, banco, *perfis):
    monkeypatch.setattr(security, "supabase", banco)
    return security.exigir_equipe(*perfis)(SimpleNamespace(id="u1"))


def test_super_admin_e_master_passam_sempre(monkeypatch):
    assert _perfil(monkeypatch, _Banco(_membro("SUPER_ADMIN")))["perfil"] == "SUPER_ADMIN"
    master = [{"email": "m@x", "cargo": "master", "ativo": True}]
    assert _perfil(monkeypatch, _Banco(usuario=master))["perfil"] == "SUPER_ADMIN"


@pytest.mark.parametrize("banco", [
    _Banco(),
    _Banco(_membro("SUPORTE")),
    _Banco(_membro("FINANCEIRO", ativo=False)),
    _Banco(usuario=[{"email": "d@x", "cargo": "DONO", "ativo": True}]),
    _Banco(usuario=[{"email": "m@x", "cargo": "master", "ativo": False}]),
    _Banco(_membro("SUPER_ADMIN", ativo=False), [{"email": "m@x", "cargo": "master", "ativo": True}]),  # desativado na equipe
])
def test_quem_nao_tem_o_perfil_leva_403(monkeypatch, banco):
    with pytest.raises(HTTPException) as e:
        _perfil(monkeypatch, banco, "FINANCEIRO")
    assert e.value.status_code == 403


def test_suporte_nao_mexe_em_cobranca_e_financeiro_nao_mexe_em_usuario(cliente):
    c = cliente(_Banco(_membro("SUPORTE")))
    assert c.get("/api/v1/admin/assinaturas").status_code == 403
    assert c.patch(f"/api/v1/admin/assinaturas/{EMP}", json={"dias_cortesia": 5}).status_code == 403
    c = cliente(_Banco(_membro("FINANCEIRO")))
    assert c.put(f"/api/v1/admin/empresas/{EMP}/usuarios/{USU}", json={"ativo": False}).status_code == 403
    assert c.put(f"/api/v1/admin/empresas/{EMP}", json={"ativo": False}).status_code == 403


def test_trilha_e_gravada_antes_e_sem_senha(cliente, monkeypatch):
    banco = _Banco(_membro("SUPORTE"))
    visto = {}

    def atualizar(uid, eid, dados, cargo_chamador):
        visto.update(cargo=cargo_chamador, trilha=len(banco.trilha))
        return {"id": uid, "nome": "N", "email": "n@x.com", "cargo": "DONO"}
    monkeypatch.setattr(admin.usuarios_service, "atualizar_usuario", atualizar)
    r = cliente(banco).put(f"/api/v1/admin/empresas/{EMP}/usuarios/{USU}", json={"senha": "segredo123"})
    assert r.status_code == 200, r.text
    assert visto == {"cargo": "equipe", "trilha": 1}  # SUPORTE nunca chega ao service como master
    assert banco.trilha[0]["acao"] == "USUARIO_EDITAR" and "segredo123" not in str(banco.trilha)


def test_criar_oficina_nao_grava_a_senha_do_dono_na_trilha(cliente, monkeypatch):
    banco = _Banco(_membro("COMERCIAL"))
    monkeypatch.setattr(admin.empresas_service, "criar_empresa",
                        lambda d: {"id": EMP, "nome_fantasia": d.nome_fantasia, "cnpj": None, "ativo": True, "plano": d.plano})
    r = cliente(banco).post("/api/v1/admin/empresas", json={"nome_fantasia": "O", "nome_dono": "D", "email_dono": "d@x.com", "senha_dono": "segredo123"})
    assert r.status_code == 200, r.text
    assert len(banco.trilha) == 1 and "segredo123" not in str(banco.trilha)


def test_sem_trilha_a_acao_nao_acontece(cliente, monkeypatch):
    chamou = []
    monkeypatch.setattr(ass_service, "admin_atualizar_assinatura", lambda *a: chamou.append(a))
    r = cliente(_Banco(_membro("FINANCEIRO"), trilha_falha=True)).patch(f"/api/v1/admin/assinaturas/{EMP}", json={"dias_cortesia": 5})
    assert r.status_code == 500 and chamou == []


def test_nao_promove_master_nem_troca_plano_por_fora(cliente):
    c = cliente(_Banco(_membro("SUPER_ADMIN")))
    assert c.put(f"/api/v1/admin/empresas/{EMP}/usuarios/{USU}", json={"cargo": "master"}).status_code == 422
    assert c.put(f"/api/v1/admin/empresas/{EMP}", json={"plano": "ultra"}).status_code == 400


def test_master_e_financeiro_listam_assinaturas(cliente, monkeypatch):
    monkeypatch.setattr(ass_service, "admin_listar_assinaturas", lambda: {"itens": [], "planos": []})
    master = _Banco(usuario=[{"email": "m@x", "cargo": "master", "ativo": True}])
    for banco in (master, _Banco(_membro("FINANCEIRO"))):
        assert cliente(banco).get("/api/v1/admin/assinaturas").status_code == 200
    dono = _Banco(usuario=[{"email": "d@x", "cargo": "DONO", "ativo": True}])
    assert cliente(dono).get("/api/v1/admin/assinaturas").status_code == 403

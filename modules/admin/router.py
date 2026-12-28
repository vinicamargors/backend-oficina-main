"""Ações do backoffice (admin.mecanify.com.br) sobre oficinas e usuários. Reaproveita os services do produto."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from core.security import exigir_equipe
from modules.admin.auditoria import registrar
from modules.empresas import schemas as empresas_schemas, service as empresas_service
from modules.usuarios import schemas as usuarios_schemas, service as usuarios_service

router = APIRouter()

_criar_oficina = exigir_equipe("SUPORTE", "COMERCIAL")
_suporte = exigir_equipe("SUPORTE")


class _UsuarioCriar(usuarios_schemas.UsuarioCreate):
    cargo: Literal["DONO", "MECANICO", "ATENDENTE", "FINANCEIRO"]  # master não se cria pelo backoffice


class _UsuarioEditar(usuarios_schemas.UsuarioUpdate):
    cargo: Literal["DONO", "MECANICO", "ATENDENTE", "FINANCEIRO"] | None = None


def _cargo_do(membro: dict) -> str:
    """Só SUPER_ADMIN mexe em conta master; para os services, o resto da equipe não é master."""
    return "master" if membro["perfil"] == "SUPER_ADMIN" else "equipe"


@router.post("/empresas", response_model=empresas_schemas.EmpresaResponse)
def post_empresa(dados: empresas_schemas.EmpresaCreate, membro: dict = Depends(_criar_oficina)):
    registrar(membro, "EMPRESA_CRIAR", "empresa", None, dados.model_dump(mode="json"))
    return empresas_service.criar_empresa(dados)


@router.put("/empresas/{empresa_id}")
def put_empresa(empresa_id: UUID, dados: empresas_schemas.EmpresaUpdate, membro: dict = Depends(_suporte)):
    campos = dados.model_dump(exclude_unset=True, mode="json")
    if "plano" in campos:  # plano é cobrança: só pela rota de assinaturas (SUPER_ADMIN/FINANCEIRO)
        raise HTTPException(status_code=400, detail="Troque o plano em Assinatura.")
    registrar(membro, "EMPRESA_EDITAR", "empresa", str(empresa_id), campos)
    return empresas_service.atualizar_empresa(str(empresa_id), "master", dados)


@router.post("/empresas/{empresa_id}/usuarios", response_model=usuarios_schemas.UsuarioResponse)
def post_usuario(empresa_id: UUID, dados: _UsuarioCriar, membro: dict = Depends(_suporte)):
    registrar(membro, "USUARIO_CRIAR", "usuario", None,
              {"empresa_id": str(empresa_id), "email": dados.email, "nome": dados.nome, "cargo": dados.cargo})
    return usuarios_service.criar_usuario(dados, str(empresa_id))


@router.put("/empresas/{empresa_id}/usuarios/{usuario_id}", response_model=usuarios_schemas.UsuarioResponse)
def put_usuario(empresa_id: UUID, usuario_id: UUID, dados: _UsuarioEditar, membro: dict = Depends(_suporte)):
    registrar(membro, "USUARIO_EDITAR", "usuario", str(usuario_id),
              {"empresa_id": str(empresa_id), **dados.model_dump(exclude_unset=True, mode="json")})
    return usuarios_service.atualizar_usuario(str(usuario_id), str(empresa_id), dados, cargo_chamador=_cargo_do(membro))

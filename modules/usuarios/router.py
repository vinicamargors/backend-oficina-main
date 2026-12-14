from fastapi import APIRouter, Depends, HTTPException
from typing import List
from uuid import UUID
from . import schemas, service, convites
from core.security import validar_passaporte, exigir_cargos, validar_token

router = APIRouter(dependencies=[Depends(validar_passaporte)])

# Sem validar_passaporte: o usuário ainda não tem perfil. Registrado antes de `router` em main.py.
onboarding_router = APIRouter()

@onboarding_router.post("/onboarding", response_model=schemas.UsuarioResponse)
def post_onboarding(auth_user=Depends(validar_token)):
    return service.onboarding_oficina(auth_user)

# Públicas (sem login): o token do link é a credencial. Registrado antes de `router` em main.py.
convite_publico_router = APIRouter()

@convite_publico_router.get("/convites/{token}")
def get_convite_publico(token: str):
    return convites.obter_convite(token)

@convite_publico_router.post("/convites/{token}/aceitar")
def post_aceitar_convite(token: str, dados: schemas.ConviteAceitar):
    return convites.aceitar_convite(token, dados)

def _bloquear_promocao_master(logado: dict, cargo_novo):
    if cargo_novo == "master" and logado.get("cargo") != "master":
        raise HTTPException(status_code=403, detail="Só o master pode criar ou promover master.")

@router.get("/me", response_model=schemas.UsuarioResponse)
def get_me(usuario_logado: dict = Depends(validar_passaporte)):
    return usuario_logado

@router.get("/{empresa_id}/equipe", response_model=List[schemas.UsuarioEquipeResponse])
def get_equipe(empresa_id: UUID):
    return service.listar_equipe(str(empresa_id))

@router.get("/{empresa_id}", response_model=List[schemas.UsuarioResponse], dependencies=[Depends(exigir_cargos("DONO", "master"))])
def get_usuarios(empresa_id: UUID):
    return service.listar_usuarios(str(empresa_id))

@router.post("/{empresa_id}", response_model=schemas.UsuarioResponse)
def post_usuario(empresa_id: UUID, usuario: schemas.UsuarioCreate, logado: dict = Depends(exigir_cargos("DONO", "master"))):
    _bloquear_promocao_master(logado, usuario.cargo)
    return service.criar_usuario(usuario, str(empresa_id))

@router.post("/{empresa_id}/convites")
def post_convite(empresa_id: UUID, dados: schemas.ConviteCreate, logado: dict = Depends(exigir_cargos("DONO", "master"))):
    return convites.gerar_convite(str(empresa_id), dados, str(logado["id"]))

@router.put("/{empresa_id}/{usuario_id}", response_model=schemas.UsuarioResponse)
def put_usuario(empresa_id: UUID, usuario_id: UUID, usuario: schemas.UsuarioUpdate, logado: dict = Depends(exigir_cargos("DONO", "master"))):
    _bloquear_promocao_master(logado, usuario.cargo)
    return service.atualizar_usuario(str(usuario_id), str(empresa_id), usuario, cargo_chamador=logado.get("cargo"))

@router.delete("/{empresa_id}/{usuario_id}")
def delete_usuario(empresa_id: UUID, usuario_id: UUID, logado: dict = Depends(exigir_cargos("DONO", "master"))):
    return service.desativar_usuario(str(usuario_id), str(empresa_id), cargo_chamador=logado.get("cargo"))

@router.patch("/{empresa_id}/{usuario_id}/reativar")
def patch_reativar_usuario(empresa_id: UUID, usuario_id: UUID, logado: dict = Depends(exigir_cargos("DONO", "master"))):
    return service.reativar_usuario(str(usuario_id), str(empresa_id), cargo_chamador=logado.get("cargo"))


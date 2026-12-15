from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from core.security import exigir_cargos, validar_passaporte
from . import schemas, service, tv

router = APIRouter()
tv_publico_router = APIRouter()
_so_dono = Depends(exigir_cargos("DONO", "master"))
_MAX_DIAS = 62


@router.get("/{empresa_id}/config", dependencies=[Depends(validar_passaporte)])
def get_config(empresa_id: UUID):
    return service.obter_config_e_tipos(str(empresa_id))


@router.put("/{empresa_id}/config", dependencies=[_so_dono])
def put_config(empresa_id: UUID, dados: schemas.ConfigUpdate):
    return service.atualizar_config(str(empresa_id), dados)


@router.post("/{empresa_id}/tipos", dependencies=[_so_dono])
def post_tipo(empresa_id: UUID, dados: schemas.TipoCreate):
    return service.criar_tipo(str(empresa_id), dados)


@router.put("/{empresa_id}/tipos/{tipo_id}", dependencies=[_so_dono])
def put_tipo(empresa_id: UUID, tipo_id: UUID, dados: schemas.TipoUpdate):
    return service.atualizar_tipo(str(empresa_id), str(tipo_id), dados)


@router.delete("/{empresa_id}/tipos/{tipo_id}", dependencies=[_so_dono])
def delete_tipo(empresa_id: UUID, tipo_id: UUID):
    return service.desativar_tipo(str(empresa_id), str(tipo_id))


@router.get("/{empresa_id}/calendario", dependencies=[Depends(validar_passaporte)])
def get_calendario(empresa_id: UUID, inicio: date, fim: date):
    if fim < inicio or (fim - inicio).days + 1 > _MAX_DIAS:
        raise HTTPException(status_code=422, detail=f"Informe um período de 1 a {_MAX_DIAS} dias.")
    return service.calendario(str(empresa_id), inicio, fim)


@router.post("/{empresa_id}/eventos")
def post_evento(empresa_id: UUID, dados: schemas.EventoCreate, usuario: dict = Depends(validar_passaporte)):
    return service.criar_evento(str(empresa_id), usuario, dados)


@router.put("/{empresa_id}/eventos/{evento_id}", dependencies=[Depends(validar_passaporte)])
def put_evento(empresa_id: UUID, evento_id: UUID, dados: schemas.EventoUpdate):
    return service.atualizar_evento(str(empresa_id), str(evento_id), dados)


@router.post("/{empresa_id}/eventos/{evento_id}/chegou")
def post_chegou(empresa_id: UUID, evento_id: UUID, dados: schemas.ChegouRequest, usuario: dict = Depends(validar_passaporte)):
    return service.chegou(str(empresa_id), str(evento_id), usuario, dados)


@router.post("/{empresa_id}/tv-token", dependencies=[Depends(exigir_cargos("DONO", "master", "MECANICO"))])
def post_tv_token(empresa_id: UUID, dados: schemas.TvTokenRequest):
    return tv.gerar_token(str(empresa_id)) if dados.acao == "gerar" else tv.revogar_token(str(empresa_id))


@tv_publico_router.get("/{token}")
def get_tv(token: str):
    if len(token) > 100:
        raise HTTPException(status_code=404, detail="Link da TV expirado. Gere um novo na Agenda.")
    return tv.payload(token)

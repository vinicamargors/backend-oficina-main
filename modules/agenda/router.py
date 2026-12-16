from datetime import date
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from core.security import exigir_cargos, validar_passaporte
from . import publico, schemas, service, tv

router = APIRouter()
tv_publico_router = APIRouter()
agenda_publico_router = APIRouter()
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


@router.post("/{empresa_id}/feriados/{dia}/trabalhar")
def post_trabalhar_feriado(empresa_id: UUID, dia: date, usuario: dict = _so_dono):
    return service.abrir_feriado(str(empresa_id), usuario, dia)


@router.delete("/{empresa_id}/feriados/{dia}/trabalhar", dependencies=[_so_dono])
def delete_trabalhar_feriado(empresa_id: UUID, dia: date):
    return service.fechar_feriado(str(empresa_id), dia)


@router.post("/{empresa_id}/eventos")
def post_evento(empresa_id: UUID, dados: schemas.EventoCreate, usuario: dict = Depends(validar_passaporte)):
    return service.criar_evento(str(empresa_id), usuario, dados)


@router.put("/{empresa_id}/eventos/{evento_id}", dependencies=[Depends(validar_passaporte)])
def put_evento(empresa_id: UUID, evento_id: UUID, dados: schemas.EventoUpdate):
    return service.atualizar_evento(str(empresa_id), str(evento_id), dados)


@router.post("/{empresa_id}/eventos/{evento_id}/chegou")
def post_chegou(empresa_id: UUID, evento_id: UUID, dados: schemas.ChegouRequest, usuario: dict = Depends(validar_passaporte)):
    return service.chegou(str(empresa_id), str(evento_id), usuario, dados)


_tv = Depends(exigir_cargos("DONO", "master", "MECANICO"))


@router.post("/{empresa_id}/tv/parear")
def post_tv_parear(empresa_id: UUID, dados: schemas.TvParearRequest, usuario: dict = _tv):
    return tv.parear(str(empresa_id), usuario, dados.codigo)


@router.get("/{empresa_id}/tv/sessoes", dependencies=[_tv])
def get_tv_sessoes(empresa_id: UUID):
    return {"sessoes": tv.listar_sessoes(str(empresa_id))}


@router.post("/{empresa_id}/tv/revogar", dependencies=[_tv])
def post_tv_revogar(empresa_id: UUID, dados: schemas.TvRevogarRequest):
    return tv.revogar(str(empresa_id), str(dados.sessao_id) if dados.sessao_id else None)


@tv_publico_router.post("/pareamento")
def post_tv_pareamento():
    return tv.novo_pareamento()


@tv_publico_router.get("/sessao")
def get_tv_sessao(x_tv_token: str = Header("", max_length=100)):
    return tv.sessao(x_tv_token)


@router.get("/{empresa_id}/novos")
def get_novos(empresa_id: UUID, usuario: dict = Depends(validar_passaporte)):
    return service.novos(str(empresa_id), usuario)


@router.post("/{empresa_id}/novos/visto")
def post_novos_visto(empresa_id: UUID, usuario: dict = Depends(validar_passaporte)):
    return service.marcar_novos_vistos(str(empresa_id), usuario)


@agenda_publico_router.get("/{slug}")
def get_publico(slug: str, request: Request):
    return publico.oficina(slug, request)


@agenda_publico_router.get("/{slug}/dias")
def get_publico_dias(slug: str, request: Request, mes: str, tipo_id: Optional[UUID] = None):
    return publico.dias(slug, mes, tipo_id, request)


@agenda_publico_router.get("/{slug}/horarios")
def get_publico_horarios(slug: str, request: Request, data: date, tipo_id: Optional[UUID] = None):
    return publico.horarios(slug, data, tipo_id, request)


@agenda_publico_router.post("/{slug}/agendar")
def post_publico_agendar(slug: str, dados: schemas.AgendarPublicoRequest, request: Request):
    return publico.agendar(slug, dados, request)

from fastapi import APIRouter, Depends

from typing import Optional
from uuid import UUID

from fastapi import Query

from core.security import exigir_cargos, validar_chave_bot

from . import consumo, schemas, service

# Só o container whatsapp-bot chama estas rotas (rede interna do compose), sempre com X-Bot-Key.
router = APIRouter(dependencies=[Depends(validar_chave_bot)])


@router.post("/evento", response_model=schemas.EventoResponse)
def evento(req: schemas.EventoRequest):
    """Uma mensagem recebida no chip do bot. `ignorar` = o bot não responde nem marca como lida."""
    return service.processar_evento(req)


@router.post("/alerta")
def alerta(req: schemas.AlertaRequest):
    """O container avisa que perdeu a sessão do WhatsApp; a API manda o e-mail."""
    return {"enviado": service.alertar(req)}


# Painel do fundador (cargo master): quanto o bot consumiu e se o WhatsApp está conectado.
admin_router = APIRouter(dependencies=[Depends(exigir_cargos("master"))])


@admin_router.get("")
def get_admin_bot(dias: int = Query(7, ge=1, le=31), empresa_id: Optional[UUID] = None):
    return {"conexao": consumo.status_conexao(), "consumo": consumo.consumo(dias, str(empresa_id) if empresa_id else None)}

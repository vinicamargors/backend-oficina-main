from fastapi import APIRouter, Depends

from core.security import validar_chave_bot

from . import schemas, service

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

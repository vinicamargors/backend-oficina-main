from typing import Literal, Optional

from pydantic import BaseModel, Field


class EventoRequest(BaseModel):
    """Mensagem já normalizada pelo container whatsapp-bot (Baileys)."""
    wamid: str = Field(..., min_length=1, max_length=128)
    telefone: str = Field(..., min_length=1, max_length=32)
    tipo: Literal["texto", "audio", "imagem"]
    texto: Optional[str] = Field(default=None, max_length=4000)
    midia_base64: Optional[str] = Field(default=None, max_length=7_000_000)  # 5 MB de mídia ≈ 6,7 M de caracteres
    midia_mimetype: Optional[str] = Field(default=None, max_length=100)
    timestamp_epoch: Optional[int] = None


class EventoResponse(BaseModel):
    acao: Literal["responder", "ignorar"]
    texto: Optional[str] = None


class AlertaRequest(BaseModel):
    tipo: Literal["logged_out", "reconectando_ha_10min"]
    detalhe: Optional[str] = Field(default=None, max_length=500)

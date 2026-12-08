from datetime import date, datetime
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

CicloAssinatura = Literal["MENSAL", "ANUAL"]
FormaCheckout = Literal["CARTAO", "PIX"]


class PlanoResponse(BaseModel):
    id: Optional[UUID] = None
    slug: str
    nome: str
    descricao: Optional[str] = None
    valor_mensal: float
    valor_anual: Optional[float] = None
    dias_gratis: int = 30
    dias_carencia: int = 5
    max_funcionarios: Optional[int] = None
    max_notas_mes: Optional[int] = 0
    max_os_mes: Optional[int] = None
    recursos: dict[str, Any] = {}
    visivel_publico: bool = True
    padrao_onboarding: bool = False


class PagamentoAssinaturaResponse(BaseModel):
    id: UUID
    competencia: date
    valor: float
    status: str
    forma_pagamento: Optional[str] = None
    ciclo: Optional[str] = None
    checkout_url: Optional[str] = None
    pago_em: Optional[datetime] = None
    created_at: datetime


class CheckoutAssinaturaRequest(BaseModel):
    plano_slug: str = Field(..., min_length=1, max_length=50)
    ciclo: CicloAssinatura = "MENSAL"
    forma_pagamento: FormaCheckout = "CARTAO"


class ConfirmarSessaoRequest(BaseModel):
    session_id: str = Field(..., min_length=5, max_length=200)


class ConfirmarPagamentoRequest(BaseModel):
    payment_id: str = Field(..., min_length=5, max_length=200)
    confirmation_token: str = Field(..., min_length=5, max_length=200)


class TrocarPlanoRequest(BaseModel):
    plano_slug: str = Field(..., min_length=1, max_length=50)
    ciclo: CicloAssinatura = "MENSAL"


class CancelarAssinaturaRequest(BaseModel):
    motivo_principal: str = Field(..., min_length=2, max_length=120)
    submotivo: Optional[str] = Field(None, max_length=200)
    o_que_faltou: Optional[str] = Field(None, max_length=500)
    comentario: Optional[str] = Field(None, max_length=1000)
    aceita_contato: bool = True


class AdminAtualizarAssinaturaRequest(BaseModel):
    plano_slug: Optional[str] = Field(None, min_length=1, max_length=50)
    ciclo: Optional[CicloAssinatura] = None
    status: Optional[Literal["TESTE", "ATIVA", "ATRASADA", "CANCELADA"]] = None
    dias_cortesia: Optional[int] = Field(None, ge=1, le=365)
    limites_override: Optional[dict[str, Any]] = None


class AdminLinkCobrancaRequest(BaseModel):
    valor: float = Field(..., gt=0)
    descricao: str = Field(..., min_length=3, max_length=200)
    forma_pagamento: FormaCheckout = "CARTAO"
    vencimento: Optional[date] = None

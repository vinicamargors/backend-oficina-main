"""Abstração de provedores de billing recorrente."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional

CicloAssinatura = Literal["MENSAL", "ANUAL"]
FormaCheckout = Literal["CARTAO", "PIX"]


@dataclass
class ClienteBilling:
    empresa_id: str
    nome: str
    cpf_cnpj: str
    email: Optional[str] = None
    telefone: Optional[str] = None


@dataclass
class ResultadoAssinatura:
    customer_id: str
    subscription_id: str
    checkout_url: Optional[str] = None
    client_secret: Optional[str] = None
    payment_id: Optional[str] = None
    status: str = "PENDENTE"


@dataclass
class ResultadoCobranca:
    customer_id: str
    payment_id: str
    checkout_url: Optional[str] = None
    client_secret: Optional[str] = None
    status: str = "PENDENTE"


@dataclass
class EventoWebhookBilling:
    event_type: str
    payment_id: Optional[str]
    subscription_id: Optional[str]
    empresa_id: Optional[str]
    valor: Optional[float]
    forma_pagamento: Optional[str]
    checkout_url: Optional[str]
    pago_em: Optional[str]
    vencimento: Optional[str]
    raw: dict[str, Any]


class BillingProvider(ABC):
    nome: str

    @abstractmethod
    def garantir_cliente(self, cliente: ClienteBilling) -> str:
        """Retorna o ID do cliente no gateway (criando se ainda não existir)."""

    @abstractmethod
    def criar_assinatura(
        self,
        *,
        customer_id: str,
        empresa_id: str,
        plano_nome: str,
        valor: float,
        ciclo: CicloAssinatura,
        forma_pagamento: FormaCheckout,
        primeiro_vencimento: str,
    ) -> ResultadoAssinatura:
        """Cria assinatura recorrente e retorna a URL da fatura hospedada."""

    @abstractmethod
    def atualizar_assinatura(
        self,
        *,
        subscription_id: str,
        valor: float,
        ciclo: CicloAssinatura,
        descricao: Optional[str] = None,
    ) -> None:
        """Atualiza valor/ciclo da recorrência a partir do próximo vencimento."""

    @abstractmethod
    def cancelar_assinatura(self, subscription_id: str) -> None:
        """Cancela a recorrência no gateway."""

    @abstractmethod
    def criar_cobranca_avulsa(
        self,
        *,
        customer_id: str,
        empresa_id: str,
        descricao: str,
        valor: float,
        forma_pagamento: FormaCheckout,
        vencimento: str,
    ) -> ResultadoCobranca:
        """Gera uma fatura avulsa (Cartão ou PIX) no gateway."""

    @abstractmethod
    def validar_webhook(self, headers: Mapping[str, str], raw_body: bytes = b"") -> None:
        """Valida autenticidade da requisição de webhook."""

    @abstractmethod
    def interpretar_evento(self, payload: dict[str, Any]) -> EventoWebhookBilling:
        """Converte o JSON bruto do gateway em evento normalizado."""

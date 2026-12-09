import os

from .asaas import AsaasProvider
from .provider import BillingProvider
from .stripe_provider import StripeProvider


def obter_provedor_billing(provedor: str | None = None) -> BillingProvider:
    nome = (provedor or os.getenv("BILLING_PROVIDER") or "stripe").strip().lower()
    if nome == "stripe":
        return StripeProvider()
    if nome == "asaas":
        return AsaasProvider()
    raise ValueError(f"Provedor de cobrança não suportado: {nome}")

from .asaas import AsaasProvider
from .provider import BillingProvider


def obter_provedor_billing(provedor: str = "asaas") -> BillingProvider:
    if provedor == "asaas":
        return AsaasProvider()
    raise ValueError(f"Provedor de cobrança não suportado: {provedor}")

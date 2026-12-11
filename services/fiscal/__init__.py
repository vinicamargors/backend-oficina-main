import os

from .corvo import CorvoFiscalProvider
from .mock_provider import MockFiscalProvider
from .provider import FiscalProvider


def obter_provedor_fiscal(provedor: str | None = None) -> FiscalProvider:
    """Seleciona o provedor fiscal (`mock` por padrão quando CORVO_API_KEY não estiver configurada)."""
    nome = (provedor or os.getenv("FISCAL_PROVIDER") or "").strip().lower()
    if not nome:
        nome = "corvo" if os.getenv("CORVO_API_KEY", "").strip() else "mock"
    if nome == "corvo":
        return CorvoFiscalProvider()
    if nome == "mock":
        return MockFiscalProvider()
    raise ValueError(f"Provedor fiscal não suportado: {nome}")

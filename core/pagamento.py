"""Formas de pagamento aceitas, definidas UMA vez. O front lê a lista em GET /api/v1/formas-pagamento."""
from typing import Annotated, Optional

from pydantic import AfterValidator

FORMAS_PAGAMENTO = ["PIX", "Cartão de Crédito", "Cartão de Débito", "Dinheiro", "Boleto / Faturado", "TED / Transferência"]


def _valida(v: Optional[str]) -> Optional[str]:
    if v is not None and v not in FORMAS_PAGAMENTO:
        raise ValueError("Forma de pagamento inválida. Use: " + ", ".join(FORMAS_PAGAMENTO) + ".")
    return v


# Só em corpos de ENTRADA: linhas antigas do banco com outra forma continuam sendo lidas sem erro.
FormaPagamento = Annotated[Optional[str], AfterValidator(_valida)]


CREDITO, DEBITO = "Cartão de Crédito", "Cartão de Débito"


def calcular_taxa_cartao(forma: Optional[str], parcelas: Optional[int], total: float, config: Optional[dict]) -> dict:
    """{parcelas, taxa_cartao_pct, valor_taxa_cartao} a gravar na OS ao marcar PAGO.

    Crédito: % da tabela da oficina para o nº de parcelas (1 se não informado). Débito: % único, 1 parcela.
    Outras formas: sem taxa. Sem taxa configurada: 0 (o pagamento não é bloqueado).
    """
    config = config or {}
    if forma == CREDITO:
        n = parcelas or 1
        pct = float((config.get("taxas_credito_pct") or {}).get(str(n)) or 0)
    elif forma == DEBITO:
        n, pct = 1, float(config.get("taxa_debito_pct") or 0)
    else:
        return {"parcelas": None, "taxa_cartao_pct": 0, "valor_taxa_cartao": 0}
    return {"parcelas": n, "taxa_cartao_pct": pct, "valor_taxa_cartao": round(float(total or 0) * pct / 100, 2)}

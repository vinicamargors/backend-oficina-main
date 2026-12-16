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
    """{parcelas, taxa_cartao_pct, valor_taxa_cartao, taxa_paga_pelo_cliente} a gravar na OS ao marcar PAGO.

    Crédito até `parcelas_sem_juros` (padrão 12) e débito: a oficina paga a taxa (total x %), que sai do lucro.
    Crédito acima disso (com juros): o cliente paga a taxa; ele paga total / (1 - %) e a oficina recebe o total.
    Outras formas ou sem taxa configurada: 0 (o pagamento não é bloqueado).
    """
    config = config or {}
    total = float(total or 0)
    if forma == CREDITO:
        n = parcelas or 1
        pct = float((config.get("taxas_credito_pct") or {}).get(str(n)) or 0)
        sem_juros = config.get("parcelas_sem_juros")
        cliente_paga = n > (12 if sem_juros is None else int(sem_juros))
    elif forma == DEBITO:
        n, pct, cliente_paga = 1, float(config.get("taxa_debito_pct") or 0), False
    else:
        return {"parcelas": None, "taxa_cartao_pct": 0, "valor_taxa_cartao": 0, "taxa_paga_pelo_cliente": False}
    if cliente_paga and 0 < pct < 100:
        valor = round(total / (1 - pct / 100) - total, 2)
    else:
        valor = round(total * pct / 100, 2)
    return {"parcelas": n, "taxa_cartao_pct": pct, "valor_taxa_cartao": valor, "taxa_paga_pelo_cliente": cliente_paga and pct > 0}


def valor_pago_pelo_cliente(total: float, taxa: dict) -> float:
    return round(float(total or 0) + (taxa["valor_taxa_cartao"] if taxa["taxa_paga_pelo_cliente"] else 0), 2)

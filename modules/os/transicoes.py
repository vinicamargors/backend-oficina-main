"""Matriz de transições do status da OS. O front espelha esta tabela em src/pages/ordens/etapas.ts (mesmo teste nos dois lados)."""
from fastapi import HTTPException

TRANSICOES: dict[str, frozenset[str]] = {
    "ORCAMENTO": frozenset({"EXECUCAO", "AGUARDANDO_PECA", "ORCAMENTO_RECUSADO"}),
    "AGUARDANDO_PECA": frozenset({"EXECUCAO"}),
    "EXECUCAO": frozenset({"AGUARDANDO_PECA", "FINALIZADO"}),
    "FINALIZADO": frozenset({"PAGO"}),
    "PAGO": frozenset(),
    "ORCAMENTO_RECUSADO": frozenset({"ORCAMENTO"}),
}

ROTULOS = {
    "ORCAMENTO": "Orçamento", "AGUARDANDO_PECA": "Aguardando peça", "EXECUCAO": "Em execução",
    "FINALIZADO": "Finalizada", "PAGO": "Paga", "ORCAMENTO_RECUSADO": "Orçamento recusado",
}


def validar_transicao(de: str, para: str) -> None:
    """Mesmo status é aceito (sem efeito). Qualquer outra fora da matriz é 409."""
    if de == para or para in TRANSICOES.get(de, frozenset()):
        return
    if de == "FINALIZADO":
        raise HTTPException(status_code=409, detail="Ordem de Serviço finalizada não pode ser reaberta. Caso haja necessidade, abra outra Ordem de Serviço.")
    if de == "PAGO":
        raise HTTPException(status_code=409, detail="Ordem de Serviço paga não pode ser alterada.")
    raise HTTPException(status_code=409, detail=f"Uma Ordem de Serviço em {ROTULOS.get(de, de)} não pode ir para {ROTULOS.get(para, para)}.")

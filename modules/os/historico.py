"""Timeline de atividades humanas da Ordem de Serviço (`os_historico`, sem expor custos)."""
from __future__ import annotations

import logging
from typing import Any, Optional

from core.database import supabase
from core.security import garantir_da_empresa

_log = logging.getLogger("mecanify.os")

ROTULO_STATUS = {
    "ORCAMENTO": "Orçamento",
    "AGUARDANDO_PECA": "Aguardando peça",
    "EXECUCAO": "Em execução",
    "FINALIZADO": "Finalizada",
    "PAGO": "Paga",
    "ORCAMENTO_RECUSADO": "Orçamento recusado",
}


def registrar_historico(
    *,
    empresa_id: str,
    os_id: str,
    tipo: str,
    descricao: str,
    usuario: Optional[dict[str, Any]] = None,
    detalhes: Optional[dict[str, Any]] = None,
) -> None:
    """Grava evento humano em `os_historico` sem interromper a operação em caso de falha transitória."""
    autor_id = str(usuario["id"]) if usuario and usuario.get("id") else None
    autor_nome = (usuario.get("nome") if usuario else None) or "Sistema"
    try:
        supabase.table("os_historico").insert(
            {
                "empresa_id": str(empresa_id),
                "os_id": str(os_id),
                "usuario_id": autor_id,
                "autor_nome": str(autor_nome)[:120],
                "tipo": tipo,
                "descricao": str(descricao)[:400],
                "detalhes": detalhes,
            }
        ).execute()
    except Exception as exc:
        _log.warning("Falha ao registrar os_historico (%s / %s): %r", os_id, tipo, exc)


def listar_historico(empresa_id: str, os_id: str) -> list[dict[str, Any]]:
    garantir_da_empresa("ordens_servico", os_id, empresa_id, "OS")
    return (
        supabase.table("os_historico")
        .select("id, empresa_id, os_id, usuario_id, autor_nome, tipo, descricao, detalhes, created_at")
        .eq("empresa_id", str(empresa_id))
        .eq("os_id", str(os_id))
        .order("created_at", desc=True)
        .order("id", desc=True)
        .execute()
        .data
        or []
    )

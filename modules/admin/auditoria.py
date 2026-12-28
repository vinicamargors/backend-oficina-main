"""Trilha imutável das ações da equipe interna (admin_audit_logs)."""
from typing import Any, Optional

from core.database import supabase

# Nunca vão para a trilha.
_SIGILOSOS = {"senha", "senha_dono"}


def registrar(membro: dict, acao: str, alvo_tipo: str, alvo_id: Optional[str], detalhes: Optional[dict[str, Any]] = None) -> None:
    """Grava ANTES da ação: se a trilha falhar, a exceção sobe e a ação não acontece."""
    limpo = {k: ("•••" if k in _SIGILOSOS else v) for k, v in (detalhes or {}).items()}
    supabase.table("admin_audit_logs").insert({
        "admin_user_id": membro["id"], "admin_email": membro["email"], "admin_perfil": membro["perfil"],
        "acao": acao, "alvo_tipo": alvo_tipo, "alvo_id": alvo_id, "detalhes": limpo,
    }).execute()

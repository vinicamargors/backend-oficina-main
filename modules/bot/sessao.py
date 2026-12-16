"""Sessão do colaborador no banco (bot_sessoes): estado da conversa, rascunho de 30 min e OS em foco."""
from datetime import datetime, timedelta, timezone
from typing import Optional

from core.database import supabase

TTL = timedelta(minutes=30)
_CAMPOS = "estado, rascunho_payload, rascunho_expira_em, ultima_ajuda_em, os_em_foco_id, os_em_foco_expira_em"


def agora() -> datetime:
    return datetime.now(timezone.utc)


def parse(ts: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def ler(chave: str) -> Optional[dict]:
    rows = supabase.table("bot_sessoes").select(_CAMPOS).eq("telefone", chave).execute().data
    return rows[0] if rows else None


def pendente_valido(sessao: Optional[dict]) -> bool:
    if not sessao or sessao["estado"] == "OCIOSO":
        return False
    expira = parse(sessao.get("rascunho_expira_em"))
    return bool(expira and expira > agora())


def _base(quem: dict) -> dict:
    return {"telefone": quem["chave"], "empresa_id": quem["empresa_id"], "usuario_id": quem["usuario_id"], "updated_at": agora().isoformat()}


def definir_estado(quem: dict, estado: str, payload: dict) -> None:
    supabase.table("bot_sessoes").upsert(
        {**_base(quem), "estado": estado, "rascunho_payload": payload, "rascunho_expira_em": (agora() + TTL).isoformat()},
        on_conflict="telefone",
    ).execute()


def limpar(chave: str) -> None:
    supabase.table("bot_sessoes").update(
        {"estado": "OCIOSO", "rascunho_payload": {}, "rascunho_expira_em": None, "updated_at": agora().isoformat()}
    ).eq("telefone", chave).execute()


def reivindicar(chave: str, estado: str) -> Optional[dict]:
    """Confirmação atômica: só UMA chamada recebe o rascunho (UPDATE ... WHERE estado = X AND não expirou).

    O segundo '1' (toque duplo, reenvio) volta vazio e nada é lançado duas vezes.
    """
    linhas = supabase.table("bot_sessoes").update({"estado": "OCIOSO", "updated_at": agora().isoformat()}) \
        .eq("telefone", chave).eq("estado", estado).gt("rascunho_expira_em", agora().isoformat()).execute().data
    return (linhas[0].get("rascunho_payload") or {}) if linhas else None


def focar(quem: dict, os_id: str) -> None:
    """OS em foco por 30 min; cada ação nela renova o prazo."""
    supabase.table("bot_sessoes").upsert(
        {**_base(quem), "os_em_foco_id": str(os_id), "os_em_foco_expira_em": (agora() + TTL).isoformat()}, on_conflict="telefone"
    ).execute()


def foco_valido(sessao: Optional[dict]) -> Optional[str]:
    if not sessao or not sessao.get("os_em_foco_id"):
        return None
    expira = parse(sessao.get("os_em_foco_expira_em"))
    return sessao["os_em_foco_id"] if expira and expira > agora() else None


def desfocar(chave: str) -> None:
    supabase.table("bot_sessoes").update({"os_em_foco_id": None, "os_em_foco_expira_em": None, "updated_at": agora().isoformat()}).eq("telefone", chave).execute()

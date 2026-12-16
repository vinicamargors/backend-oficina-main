"""Quem está falando com o bot: telefone do WhatsApp → colaborador ativo de uma oficina com o recurso `bot_whatsapp`."""
import logging
import re
from typing import Any, Optional

from fastapi import HTTPException

from core.database import supabase

_log = logging.getLogger("mecanify.bot")


def chave_telefone(telefone: Any) -> Optional[str]:
    """DDD + 8 últimos dígitos (ex.: 1199998888), ou None se não for um telefone brasileiro.

    O WhatsApp entrega 5511999998888 ou 551199998888 e o cadastro guarda 11999998888: as três formas
    (com/sem 55, com/sem o 9 depois do DDD) viram a mesma chave.
    """
    d = re.sub(r"\D", "", str(telefone or ""))
    if len(d) in (12, 13) and d.startswith("55"):
        d = d[2:]
    if len(d) == 11 and d[2] == "9":
        d = d[:2] + d[3:]
    return d if re.fullmatch(r"[1-9][1-9]\d{8}", d) else None


def _exigir_empresa_ativa(empresa_id: str) -> None:
    empresa = supabase.table("empresas").select("ativo").eq("id", str(empresa_id)).execute().data
    if not empresa or not empresa[0].get("ativo"):
        raise HTTPException(status_code=403, detail="Empresa inativa ou suspensa.")


def identificar(telefone: Any) -> Optional[dict]:
    """Colaborador ativo dono do número, ou None (o bot fica em silêncio).

    None cobre: telefone inválido, número desconhecido, número ativo em mais de um cadastro (não adivinha a oficina),
    empresa inativa, assinatura vencida e plano sem `bot_whatsapp`.
    """
    chave = chave_telefone(telefone)
    if not chave:
        return None
    linhas = (
        supabase.table("usuarios")
        .select("id, empresa_id, nome, cargo, telefone")
        .eq("ativo", True)
        .not_.is_("empresa_id", "null")  # master não tem oficina: não usa o bot nem "empata" o telefone de outro cadastro
        .like("telefone", f"%{chave[-8:]}")
        .execute()
        .data
        or []
    )
    achados = [u for u in linhas if chave_telefone(u.get("telefone")) == chave]
    if not achados:
        return None
    if len(achados) > 1:
        _log.warning("bot: telefone final %s ativo em %d cadastros; ignorado", chave[-4:], len(achados))
        return None
    usuario = achados[0]
    from core.assinaturas import _exigir_assinatura_ativa, obter_contexto_limites
    try:
        _exigir_empresa_ativa(usuario["empresa_id"])
        assinatura, limites = obter_contexto_limites(str(usuario["empresa_id"]))
        _exigir_assinatura_ativa(assinatura)
    except HTTPException:
        return None
    recursos = limites.get("recursos") or {}
    if not recursos.get("bot_whatsapp"):
        return None
    return {
        "usuario_id": usuario["id"],
        "empresa_id": usuario["empresa_id"],
        "nome": usuario.get("nome") or "",
        "cargo": usuario.get("cargo"),
        "chave": chave,
        "recursos": recursos,
        "plano_nome": (assinatura.get("_plano") or {}).get("nome") or "atual",
    }

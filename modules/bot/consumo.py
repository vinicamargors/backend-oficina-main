"""Observabilidade do bot (admin/master): consumo de IA por oficina e dia, e se o container está conectado ao WhatsApp."""
import os
from collections import defaultdict
from datetime import timedelta
from typing import Optional

import httpx

from core import tempo
from core.consulta import todas
from core.database import supabase


def resumir(linhas: list[dict]) -> list[dict]:
    """Uma linha por (oficina, dia, tipo de entrada): chamadas, falhas e latência média."""
    grupos: dict[tuple, list[dict]] = defaultdict(list)
    for r in linhas:
        dia = str(r["created_at"])[:10]
        grupos[(str(r["empresa_id"]), dia, r["tipo_entrada"])].append(r)
    return [
        {"empresa_id": e, "dia": d, "tipo_entrada": t, "chamadas": len(rs), "falhas": sum(1 for r in rs if not r["sucesso"]),
         "latencia_media_ms": round(sum(r.get("latencia_ms") or 0 for r in rs) / len(rs)),
         "tokens": sum((r.get("tokens_entrada") or 0) + (r.get("tokens_saida") or 0) for r in rs)}
        for (e, d, t), rs in sorted(grupos.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2]), reverse=True)
    ]


def consumo(dias: int = 7, empresa_id: Optional[str] = None) -> list[dict]:
    desde = (tempo.agora_br() - timedelta(days=max(1, min(dias, 31)) - 1)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    q = supabase.table("bot_consumo_ia").select("empresa_id, tipo_entrada, tokens_entrada, tokens_saida, latencia_ms, sucesso, created_at").gte("created_at", desde)
    if empresa_id:
        q = q.eq("empresa_id", empresa_id)
    return resumir(todas(q.order("created_at").order("id")))


def status_conexao() -> dict:
    """{conectado: bool | None}. None = esta API não alcança o container (ele roda na outra VM ou está desligado).

    shortcut: só responde na VM que roda o bot; apontar BOT_HEALTH_URL para o IP privado da VM do bot se precisar ver de fora.
    """
    url = os.getenv("BOT_HEALTH_URL", "http://whatsapp-bot:3000/health")
    try:
        d = httpx.get(url, timeout=2.0).json()
        return {"conectado": bool(d.get("conectado")), "estado": d.get("estado"), "desde": d.get("desde")}
    except Exception:
        return {"conectado": None, "estado": "inalcançável", "desde": None}

"""Token assinado HMAC-SHA256 com expiração para o link do contador preencher os dados fiscais."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from typing import Optional
from uuid import UUID


def _chave() -> bytes:
    base = os.getenv("FISCAL_CONTADOR_SECRET") or os.getenv("AVALIACAO_SECRET") or os.getenv("SUPABASE_SERVICE_KEY") or ""
    if not base:
        raise RuntimeError("SUPABASE_SERVICE_KEY ou FISCAL_CONTADOR_SECRET precisa estar definida.")
    return hashlib.sha256(b"fiscal-contador:" + base.encode()).digest()


def _assinar(corpo: str) -> str:
    mac = hmac.new(_chave(), corpo.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def gerar_token_contador(empresa_id: str, dias_validade: int = 7) -> tuple[str, int]:
    exp_ts = int(time.time()) + dias_validade * 86400
    corpo = f"{empresa_id}.{exp_ts}"
    return f"{corpo}.{_assinar(corpo)}", exp_ts


def ler_token_contador(token: str) -> Optional[str]:
    partes = (token or "").split(".")
    if len(partes) != 3:
        return None
    empresa_id, exp_str, assinatura = partes
    try:
        UUID(empresa_id)
        exp_ts = int(exp_str)
    except ValueError:
        return None
    corpo = f"{empresa_id}.{exp_str}"
    if not hmac.compare_digest(assinatura.encode(), _assinar(corpo).encode()):
        return None
    if time.time() > exp_ts:
        return None
    return empresa_id

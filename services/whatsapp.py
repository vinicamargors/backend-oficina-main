"""Envio de mensagens WhatsApp via Evolution API (Baileys) com suporte a modo mock."""
from __future__ import annotations

import logging
import os
import re

import httpx

_log = logging.getLogger("mecanify.whatsapp")


def _normalizar_numero_br(telefone: str) -> str:
    digitos = re.sub(r"\D", "", telefone or "")
    if not digitos:
        return ""
    if not digitos.startswith("55") and len(digitos) in (10, 11):
        digitos = f"55{digitos}"
    return digitos


def enviar_mensagem_whatsapp(telefone: str, mensagem: str) -> dict:
    """
    Envia mensagem via Evolution API (Baileys).
    Enquanto EVOLUTION_API_URL / EVOLUTION_API_KEY / EVOLUTION_INSTANCE não estiverem
    configuradas (ou se WHATSAPP_MODE=mock), registra em log em modo mock.
    """
    numero = _normalizar_numero_br(telefone)
    if not numero:
        return {"ok": False, "modo": "invalido", "motivo": "Telefone inválido"}

    modo = os.getenv("WHATSAPP_MODE", "").strip().lower()
    url_base = os.getenv("EVOLUTION_API_URL", "").strip().rstrip("/")
    api_key = os.getenv("EVOLUTION_API_KEY", "").strip()
    instancia = os.getenv("EVOLUTION_INSTANCE", "").strip()

    if modo == "mock" or not (url_base and api_key and instancia):
        msg_segura = re.sub(r"[\r\n\x00-\x1f\x7f]", " ", str(mensagem or ""))
        _log.info("[WHATSAPP MOCK - Evolution/Baileys] para=%s | texto=%s", numero, msg_segura)
        return {"ok": True, "modo": "mock", "destino": numero}

    endpoint = f"{url_base}/message/sendText/{instancia}"
    try:
        with httpx.Client(timeout=15.0) as cli:
            resp = cli.post(
                endpoint,
                headers={"apikey": api_key, "Content-Type": "application/json"},
                json={"number": numero, "text": mensagem},
            )
        if resp.status_code < 400:
            return {"ok": True, "modo": "evolution", "destino": numero}
        _log.error("Evolution API retornou erro (%s): %s", resp.status_code, resp.text[:200])
        return {"ok": False, "modo": "evolution", "status": resp.status_code}
    except Exception as exc:
        _log.error("Falha HTTP ao enviar WhatsApp via Evolution API: %r", exc)
        return {"ok": False, "modo": "evolution", "erro": repr(exc)}

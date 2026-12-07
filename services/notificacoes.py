"""Alertas operacionais enviados ao fundador (ex.: pedido de cancelamento)."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Any, Optional

import httpx

_log = logging.getLogger("mecanify.notificacoes")


def enviar_alerta_cancelamento(
    *,
    empresa_id: str,
    nome_fantasia: str,
    plano: str,
    email_oficina: Optional[str],
    telefone_oficina: Optional[str],
    motivo_principal: str,
    submotivo: Optional[str],
    o_que_faltou: Optional[str],
    comentario: Optional[str],
    aceita_contato: bool,
    acesso_ate: Optional[str],
) -> bool:
    """Envia alerta de cancelamento para ALERTA_CANCELAMENTO_EMAIL via Resend ou SMTP."""
    destino = os.getenv("ALERTA_CANCELAMENTO_EMAIL", "").strip()
    remetente = os.getenv("EMAIL_REMETENTE", "Mecanify <nao-responder@mecanify.com.br>").strip()

    assunto = f"[Mecanify] Cancelamento solicitado — {nome_fantasia} ({plano})"
    corpo = "\n".join(
        [
            f"Oficina: {nome_fantasia} ({empresa_id})",
            f"Plano: {plano}",
            f"Acesso mantido até: {acesso_ate or 'fim do ciclo'}",
            f"E-mail da oficina: {email_oficina or 'não informado'}",
            f"Telefone / WhatsApp: {telefone_oficina or 'não informado'}",
            f"Aceita contato para retenção: {'Sim' if aceita_contato else 'Não'}",
            "",
            f"Motivo principal: {motivo_principal}",
            f"Detalhe / submotivo: {submotivo or '—'}",
            f"O que faltou no sistema: {o_que_faltou or '—'}",
            f"Comentário do cliente: {comentario or '—'}",
        ]
    )

    _log.warning("CANCELAMENTO SOLICITADO: %s | motivo=%s | contato=%s", nome_fantasia, motivo_principal, aceita_contato)

    if not destino:
        return False

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        try:
            with httpx.Client(timeout=10.0) as cli:
                resp = cli.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {resend_key}"},
                    json={"from": remetente, "to": [destino], "subject": assunto, "text": corpo},
                )
            if resp.status_code < 400:
                return True
            _log.error("Resend falhou ao enviar alerta (%s): %s", resp.status_code, resp.text[:200])
        except Exception as exc:
            _log.error("Erro HTTP ao enviar alerta via Resend: %r", exc)
        return False

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if smtp_host:
        try:
            porta = int(os.getenv("SMTP_PORT", "587"))
            usuario = os.getenv("SMTP_USER", "").strip()
            senha = os.getenv("SMTP_PASS", "").strip()
            msg = EmailMessage()
            msg["Subject"] = assunto
            msg["From"] = remetente
            msg["To"] = destino
            msg.set_content(corpo)
            with smtplib.SMTP(smtp_host, porta, timeout=10) as srv:
                srv.starttls()
                if usuario and senha:
                    srv.login(usuario, senha)
                srv.send_message(msg)
            return True
        except Exception as exc:
            _log.error("Erro SMTP ao enviar alerta de cancelamento: %r", exc)
        return False

    return False

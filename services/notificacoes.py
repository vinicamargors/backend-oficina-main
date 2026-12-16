"""Alertas operacionais enviados ao fundador (ex.: pedido de cancelamento)."""
from __future__ import annotations

import logging
import os
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Optional

import httpx

_log = logging.getLogger("mecanify.notificacoes")


def _sanitizar_log(valor: Any) -> str:
    return re.sub(r"[\r\n\x00-\x1f\x7f]", " ", str(valor or ""))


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

    _log.warning(
        "CANCELAMENTO SOLICITADO: %s | motivo=%s | contato=%s",
        _sanitizar_log(nome_fantasia),
        _sanitizar_log(motivo_principal),
        aceita_contato,
    )

    return _enviar_email_fundador(destino, remetente, assunto, corpo)


def _enviar_email_fundador(destino: str, remetente: str, assunto: str, corpo: str) -> bool:
    """Texto simples via Resend ou SMTP. False se não há destino/canal configurado ou se o envio falhou."""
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
            _log.error("Erro SMTP ao enviar alerta: %r", exc)
        return False

    return False


_ALERTAS_BOT = {
    "logged_out": "O WhatsApp derrubou a sessão do bot (logged out). O bot está parado até parear de novo: "
                  "veja deploy/RUNBOOK.md, seção Bot WhatsApp.",
    "limite_ia_dia": "Uma oficina atingiu o limite diário de chamadas de IA do bot (BOT_LIMITE_IA_DIA). Veja bot_consumo_ia.",
    "reconectando_ha_10min": "O bot não consegue reconectar ao WhatsApp há mais de 10 minutos. Veja os logs do container whatsapp-bot.",
}


def enviar_alerta_bot(*, tipo: str, detalhe: Optional[str] = None) -> bool:
    """Avisa o fundador que o bot de WhatsApp caiu. Destino: ALERTA_BOT_EMAIL (ou o e-mail de alertas de cancelamento)."""
    destino = (os.getenv("ALERTA_BOT_EMAIL") or os.getenv("ALERTA_CANCELAMENTO_EMAIL") or "").strip()
    remetente = os.getenv("EMAIL_REMETENTE", "Mecanify <nao-responder@mecanify.com.br>").strip()
    corpo = _ALERTAS_BOT.get(tipo, tipo) + (f"\n\nDetalhe: {_sanitizar_log(detalhe)[:300]}" if detalhe else "")
    _log.warning("BOT WHATSAPP: %s | %s", _sanitizar_log(tipo), _sanitizar_log(detalhe)[:200])
    return _enviar_email_fundador(destino, remetente, f"[Mecanify] Bot WhatsApp: {tipo}", corpo)


def enviar_email_avaliacao(
    *,
    destino: str,
    nome_cliente: str,
    nome_oficina: str,
    veiculo: str,
    link: str,
) -> tuple[bool, str]:
    """Envia convite de avaliação ao cliente via Brevo (ou SMTP / mock)."""
    remetente_email = os.getenv("BREVO_SENDER_EMAIL", "").strip() or "nao-responder@mecanify.com.br"
    remetente_nome = os.getenv("BREVO_SENDER_NAME", "").strip() or nome_oficina or "Mecanify"
    assunto = f"{nome_oficina}: conte como foi o atendimento do seu {veiculo or 'veículo'}"
    corpo_texto = "\n".join(
        [
            f"Olá, {nome_cliente}!",
            "",
            f"Obrigado por escolher a {nome_oficina}.",
            f"Queremos saber como foi a experiência com o serviço do seu {veiculo or 'veículo'}.",
            "Leva menos de 1 minuto para avaliar:",
            link,
            "",
            "Este link fica disponível por 7 dias.",
        ]
    )

    brevo_key = os.getenv("BREVO_API_KEY", "").strip()
    if brevo_key:
        try:
            with httpx.Client(timeout=12.0) as cli:
                resp = cli.post(
                    "https://api.brevo.com/v3/smtp/email",
                    headers={"api-key": brevo_key, "Content-Type": "application/json"},
                    json={
                        "sender": {"name": remetente_nome, "email": remetente_email},
                        "to": [{"email": destino, "name": nome_cliente}],
                        "subject": assunto,
                        "textContent": corpo_texto,
                    },
                )
            if resp.status_code < 400:
                return True, "brevo"
            _log.error("Brevo falhou ao enviar e-mail de avaliação (%s): %s", resp.status_code, resp.text[:200])
            return False, "erro_brevo"
        except Exception as exc:
            _log.error("Erro HTTP ao enviar via Brevo: %r", exc)
            return False, "erro_brevo"

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    if smtp_host:
        destino_limpo = (destino or "").strip()
        if not destino_limpo or any(c in destino_limpo for c in ",;\r\n\x00"):
            return False, "email_invalido"
        try:
            porta = int(os.getenv("SMTP_PORT", "587"))
            usuario = os.getenv("SMTP_USER", "").strip()
            senha = os.getenv("SMTP_PASS", "").strip()
            msg = EmailMessage()
            msg["Subject"] = _sanitizar_log(assunto)
            msg["From"] = formataddr((_sanitizar_log(remetente_nome), remetente_email.strip()))
            msg["To"] = formataddr(("", destino_limpo))
            msg.set_content(corpo_texto)
            with smtplib.SMTP(smtp_host, porta, timeout=10) as srv:
                srv.starttls()
                if usuario and senha:
                    srv.login(usuario, senha)
                srv.send_message(msg)
            return True, "smtp"
        except Exception as exc:
            _log.error("Erro SMTP ao enviar avaliação: %r", exc)
            return False, "erro_smtp"

    _log.info("[EMAIL MOCK - Brevo] para=%s | link=%s", _sanitizar_log(destino), _sanitizar_log(link))
    return True, "mock"

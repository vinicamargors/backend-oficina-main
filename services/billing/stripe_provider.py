"""Integração com o gateway Stripe Brasil (Checkout hospedado com nome da marca, cartão recorrente)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from typing import Any, Mapping, Optional

import httpx
from fastapi import HTTPException

from .provider import (
    BillingProvider,
    CicloAssinatura,
    ClienteBilling,
    EventoWebhookBilling,
    FormaCheckout,
    ResultadoAssinatura,
    ResultadoCobranca,
)

_log = logging.getLogger("mecanify.billing")


def _apenas_digitos(valor: Optional[str]) -> str:
    return re.sub(r"\D", "", valor or "")


class StripeProvider(BillingProvider):
    nome = "stripe"

    def __init__(
        self,
        secret_key: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        return_url: Optional[str] = None,
    ):
        self.secret_key = (secret_key if secret_key is not None else os.getenv("STRIPE_SECRET_KEY", "")).strip()
        self.webhook_secret = (
            webhook_secret if webhook_secret is not None else os.getenv("STRIPE_WEBHOOK_SECRET", "")
        ).strip()
        frontend_base = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
        self.return_url = (
            return_url
            or os.getenv("STRIPE_RETURN_URL")
            or os.getenv("STRIPE_SUCCESS_URL")
            or f"{frontend_base}/?tab=checkout&checkout=sucesso&session_id={{CHECKOUT_SESSION_ID}}"
        ).strip()
        self.base_url = "https://api.stripe.com/v1"

    def _headers(self) -> dict[str, str]:
        if not self.secret_key:
            raise HTTPException(
                status_code=503,
                detail="Gateway de pagamento Stripe não configurado no servidor (STRIPE_SECRET_KEY ausente).",
            )
        return {
            "Authorization": f"Bearer {self.secret_key}",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=20.0) as cli:
                resp = cli.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._headers(),
                    data=data,
                    params=params,
                )
        except httpx.HTTPError as exc:
            _log.warning("Falha HTTP ao falar com a Stripe (%s %s): %r", method, path, exc)
            raise HTTPException(
                status_code=502,
                detail="Não foi possível conectar ao gateway de pagamento. Tente novamente.",
            )

        if resp.status_code >= 400:
            try:
                msg = (resp.json().get("error") or {}).get("message") or resp.text[:200]
            except Exception:
                msg = resp.text[:200]
            _log.error("Stripe rejeitou %s %s (%s): %s", method, path, resp.status_code, msg)
            if "legal entity tax id" in msg.lower():
                raise HTTPException(
                    status_code=400,
                    detail="No Boleto, o CPF ou CNPJ do pagador não pode ser o mesmo documento titular da conta Stripe recebedora. Use outro CPF/CNPJ ou pague com Cartão ou Pix.",
                )
            raise HTTPException(
                status_code=502,
                detail=f"Gateway recusou a operação: {msg or 'erro desconhecido'}.",
            )
        return resp.json() if resp.content else {}

    def garantir_cliente(self, cliente: ClienteBilling) -> str:
        busca = self._request(
            "GET",
            "/customers/search",
            params={"query": f"metadata['empresa_id']:'{cliente.empresa_id}'", "limit": 1},
        )
        existentes = busca.get("data") or []
        if existentes:
            return existentes[0]["id"]

        payload: dict[str, Any] = {
            "name": cliente.nome[:100],
            "metadata[empresa_id]": cliente.empresa_id,
            "metadata[cpf_cnpj]": _apenas_digitos(cliente.cpf_cnpj),
        }
        if cliente.email:
            payload["email"] = cliente.email
        if cliente.telefone:
            payload["phone"] = cliente.telefone

        criado = self._request("POST", "/customers", data=payload)
        return criado["id"]

    def criar_assinatura(
        self,
        *,
        customer_id: str,
        empresa_id: str,
        plano_nome: str,
        valor: float,
        ciclo: CicloAssinatura,
        forma_pagamento: FormaCheckout,
        primeiro_vencimento: str,
    ) -> ResultadoAssinatura:
        interval = "year" if ciclo == "ANUAL" else "month"
        centavos = int(round(float(valor) * 100))

        session = self._request(
            "POST",
            "/checkout/sessions",
            data={
                "ui_mode": "form",
                "mode": "subscription",
                "billing_address_collection": "auto",
                "phone_number_collection[enabled]": "false",
                "automatic_tax[enabled]": "false",
                "payment_method_collection": "always",
                "submit_type": "auto",
                "integration_identifier": "custom_embedded_web_0001",
                "customer": customer_id,
                "client_reference_id": empresa_id,
                "line_items[0][price_data][currency]": "brl",
                "line_items[0][price_data][product_data][name]": f"Mecanify — Plano {plano_nome}",
                "line_items[0][price_data][unit_amount]": str(centavos),
                "line_items[0][price_data][recurring][interval]": interval,
                "line_items[0][quantity]": "1",
                "subscription_data[description]": f"Mecanify — Plano {plano_nome} ({'Anual' if ciclo == 'ANUAL' else 'Mensal'})",
                "subscription_data[metadata][empresa_id]": empresa_id,
                "subscription_data[metadata][plano_nome]": plano_nome,
                "subscription_data[metadata][ciclo]": ciclo,
                "return_url": self.return_url,
            },
        )
        return ResultadoAssinatura(
            customer_id=customer_id,
            subscription_id=session.get("subscription") or "",
            checkout_url=session.get("url"),
            client_secret=session.get("client_secret"),
            payment_id=session.get("id"),
            status="PENDENTE",
        )

    def atualizar_assinatura(
        self,
        *,
        subscription_id: str,
        valor: float,
        ciclo: CicloAssinatura,
        descricao: Optional[str] = None,
    ) -> None:
        if not subscription_id or not subscription_id.startswith("sub_"):
            return
        sub = self._request("GET", f"/subscriptions/{subscription_id}")
        items = ((sub.get("items") or {}).get("data") or [])
        if not items:
            return
        item_id = items[0]["id"]
        centavos = int(round(float(valor) * 100))
        interval = "year" if ciclo == "ANUAL" else "month"

        preco = self._request(
            "POST",
            "/prices",
            data={
                "currency": "brl",
                "unit_amount": str(centavos),
                "recurring[interval]": interval,
                "product_data[name]": (descricao or "Assinatura Mecanify")[:120],
            },
        )
        self._request(
            "POST",
            f"/subscriptions/{subscription_id}",
            data={
                "items[0][id]": item_id,
                "items[0][price]": preco["id"],
                "proration_behavior": "none",
            },
        )

    def cancelar_assinatura(self, subscription_id: str) -> None:
        if not subscription_id or not subscription_id.startswith("sub_"):
            return
        self._request(
            "POST",
            f"/subscriptions/{subscription_id}",
            data={"cancel_at_period_end": "true"},
        )

    def criar_cobranca_avulsa(
        self,
        *,
        customer_id: str,
        empresa_id: str,
        descricao: str,
        valor: float,
        forma_pagamento: FormaCheckout,
        vencimento: str,
    ) -> ResultadoCobranca:
        centavos = int(round(float(valor) * 100))
        rodape = os.getenv(
            "STRIPE_INVOICE_FOOTER",
            "Mecanify Gestão Automotiva — Liberação automática após confirmação do pagamento.",
        ).strip()[:500]
        session = self._request(
            "POST",
            "/checkout/sessions",
            data={
                "ui_mode": "form",
                "mode": "payment",
                "billing_address_collection": "auto",
                "phone_number_collection[enabled]": "false",
                "automatic_tax[enabled]": "false",
                "submit_type": "auto",
                "integration_identifier": "custom_embedded_web_0001",
                "customer": customer_id,
                "client_reference_id": empresa_id,
                "line_items[0][price_data][currency]": "brl",
                "line_items[0][price_data][product_data][name]": descricao[:120],
                "line_items[0][price_data][unit_amount]": str(centavos),
                "line_items[0][quantity]": "1",
                "payment_intent_data[description]": descricao[:200],
                "invoice_creation[enabled]": "true",
                "invoice_creation[invoice_data][description]": descricao[:200],
                "invoice_creation[invoice_data][footer]": rodape,
                "metadata[empresa_id]": empresa_id,
                "return_url": self.return_url,
            },
        )
        return ResultadoCobranca(
            customer_id=customer_id,
            payment_id=session["id"],
            checkout_url=session.get("url"),
            client_secret=session.get("client_secret"),
            status="PENDING",
        )

    def expirar_sessao_checkout(self, session_id: str) -> None:
        if not session_id or not str(session_id).startswith("cs_"):
            return
        try:
            self._request("POST", f"/checkout/sessions/{session_id}/expire")
        except HTTPException:
            # Sessão já concluída ou expirada anteriormente — nada a fazer
            pass

    def consultar_sessao_checkout(self, session_id: str) -> dict[str, Any]:
        sess = self._request(
            "GET",
            f"/checkout/sessions/{session_id}",
            params={"expand[]": ["payment_intent", "subscription"]},
        )
        pi = sess.get("payment_intent")
        pi_obj = pi if isinstance(pi, dict) else {}
        sub = sess.get("subscription")
        sub_id = sub.get("id") if isinstance(sub, dict) else sub

        next_action = pi_obj.get("next_action") or {}
        boleto_raw = next_action.get("boleto_display_details") or None
        pix_raw = next_action.get("pix_display_qr_code") or None

        boleto = None
        if isinstance(boleto_raw, dict):
            boleto = {
                "linha_digitavel": boleto_raw.get("number"),
                "pdf_url": boleto_raw.get("pdf"),
                "hosted_url": boleto_raw.get("hosted_voucher_url"),
                "expira_em": boleto_raw.get("expires_at"),
            }

        pix = None
        if isinstance(pix_raw, dict):
            pix = {
                "copia_cola": pix_raw.get("data"),
                "qr_code_url": pix_raw.get("image_url_png") or pix_raw.get("image_url_svg"),
                "hosted_url": pix_raw.get("hosted_instructions_url"),
                "expira_em": pix_raw.get("expires_at"),
            }

        forma = "CARTAO"
        if boleto:
            forma = "BOLETO"
        elif pix:
            forma = "PIX"
        else:
            pm_types = [str(m).lower() for m in (pi_obj.get("payment_method_types") or sess.get("payment_method_types") or [])]
            if pm_types == ["pix"]:
                forma = "PIX"
            elif pm_types == ["boleto"]:
                forma = "BOLETO"

        meta = sess.get("metadata") or {}
        sub_meta = (sub.get("metadata") or {}) if isinstance(sub, dict) else {}
        empresa_id = sess.get("client_reference_id") or meta.get("empresa_id") or sub_meta.get("empresa_id")
        amount_total = sess.get("amount_total")

        return {
            "session_id": sess.get("id") or session_id,
            "empresa_id": empresa_id,
            "status": sess.get("status"),
            "payment_status": sess.get("payment_status"),
            "subscription_id": sub_id,
            "payment_id": pi_obj.get("id") or sess.get("id") or session_id,
            "valor": float(amount_total) / 100.0 if amount_total is not None else None,
            "forma_pagamento": forma,
            "boleto": boleto,
            "pix": pix,
        }

    def validar_webhook(self, headers: Mapping[str, str], raw_body: bytes = b"") -> None:
        if not self.webhook_secret:
            raise HTTPException(
                status_code=503,
                detail="Segredo do webhook Stripe não configurado (STRIPE_WEBHOOK_SECRET).",
            )
        sig_header = ""
        for k, v in headers.items():
            if k.lower() == "stripe-signature":
                sig_header = v.strip()
                break
        if not sig_header:
            raise HTTPException(status_code=401, detail="Cabeçalho Stripe-Signature ausente.")

        partes: dict[str, list[str]] = {}
        for item in sig_header.split(","):
            if "=" in item:
                k, v = item.split("=", 1)
                partes.setdefault(k.strip(), []).append(v.strip())

        ts_list = partes.get("t") or []
        v1_list = partes.get("v1") or []
        if not ts_list or not v1_list:
            raise HTTPException(status_code=401, detail="Assinatura Stripe inválida.")

        assinado = f"{ts_list[0]}.".encode("utf-8") + raw_body
        esperado = hmac.new(self.webhook_secret.encode("utf-8"), assinado, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(esperado, v1) for v1 in v1_list):
            raise HTTPException(status_code=401, detail="Assinatura do webhook Stripe não confere.")

    def interpretar_evento(self, payload: dict[str, Any]) -> EventoWebhookBilling:
        tipo = str(payload.get("type") or "").strip()
        obj = ((payload.get("data") or {}).get("object") or {})
        meta = obj.get("metadata") or {}

        subscription_id = obj.get("subscription")
        if not subscription_id and tipo.startswith("customer.subscription."):
            subscription_id = obj.get("id")

        empresa_id = (
            obj.get("client_reference_id")
            or meta.get("empresa_id")
            or (((obj.get("parent") or {}).get("subscription_details") or {}).get("metadata") or {}).get("empresa_id")
        )

        if tipo in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            status_pag = obj.get("payment_status")
            event_type = (
                "PAYMENT_CONFIRMED"
                if (tipo == "checkout.session.async_payment_succeeded" or status_pag == "paid")
                else "CHECKOUT_COMPLETED"
            )
            valor_cents = obj.get("amount_total")
            payment_id = obj.get("payment_intent") or obj.get("invoice") or obj.get("id")
        elif tipo in ("invoice.paid", "invoice.payment_succeeded"):
            event_type = "PAYMENT_CONFIRMED"
            valor_cents = obj.get("amount_paid")
            payment_id = obj.get("id")
        elif tipo in ("invoice.payment_failed", "checkout.session.async_payment_failed"):
            event_type = "PAYMENT_OVERDUE"
            valor_cents = obj.get("amount_due") or obj.get("amount_total")
            payment_id = obj.get("id")
        elif tipo == "charge.refunded":
            event_type = "PAYMENT_REFUNDED"
            valor_cents = obj.get("amount_refunded")
            payment_id = obj.get("payment_intent") or obj.get("id")
        else:
            event_type = tipo.upper()
            valor_cents = obj.get("amount_total") or obj.get("amount_paid")
            payment_id = obj.get("id")

        valor = float(valor_cents) / 100.0 if valor_cents is not None else None
        metodos = [str(m).lower() for m in (obj.get("payment_method_types") or [])]
        forma = "PIX" if metodos == ["pix"] else ("BOLETO" if metodos == ["boleto"] else "CARTAO")

        return EventoWebhookBilling(
            event_type=event_type,
            payment_id=payment_id,
            subscription_id=subscription_id,
            empresa_id=empresa_id,
            valor=valor,
            forma_pagamento=forma,
            checkout_url=obj.get("hosted_invoice_url") or obj.get("url"),
            pago_em=None,
            vencimento=None,
            raw=payload,
        )

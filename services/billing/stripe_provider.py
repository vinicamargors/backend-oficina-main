"""Integração com o gateway Stripe Brasil (Checkout hospedado com nome da marca, cartão recorrente)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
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
            or f"{frontend_base}/?tab=checkout&checkout=sucesso"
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
        plano_slug: Optional[str] = None,
    ) -> ResultadoAssinatura:
        interval = "year" if ciclo == "ANUAL" else "month"
        centavos = int(round(float(valor) * 100))

        preco = self._request(
            "POST",
            "/prices",
            data={
                "currency": "brl",
                "unit_amount": str(centavos),
                "recurring[interval]": interval,
                "product_data[name]": f"Mecanify — Plano {plano_nome}",
            },
        )
        sub_data: dict[str, Any] = {
            "customer": customer_id,
            "items[0][price]": preco["id"],
            "payment_behavior": "default_incomplete",
            "payment_settings[save_default_payment_method]": "on_subscription",
            "description": f"Mecanify — Plano {plano_nome} ({'Anual' if ciclo == 'ANUAL' else 'Mensal'})",
            "metadata[empresa_id]": empresa_id,
            "metadata[plano_nome]": plano_nome,
            "metadata[ciclo]": ciclo,
            "expand[]": "latest_invoice.confirmation_secret",
        }
        if plano_slug:
            sub_data["metadata[plano_slug]"] = plano_slug

        sub = self._request("POST", "/subscriptions", data=sub_data)
        inv = sub.get("latest_invoice") or {}
        conf = inv.get("confirmation_secret") or {}
        client_secret = conf.get("client_secret") or ""
        pi_id = client_secret.split("_secret_")[0] if "_secret_" in client_secret else ""

        if pi_id:
            pi_meta: dict[str, Any] = {
                "metadata[empresa_id]": empresa_id,
                "metadata[plano_nome]": plano_nome,
                "metadata[ciclo]": ciclo,
                "metadata[subscription_id]": sub.get("id") or "",
            }
            if plano_slug:
                pi_meta["metadata[plano_slug]"] = plano_slug
            self._request("POST", f"/payment_intents/{pi_id}", data=pi_meta)

        return ResultadoAssinatura(
            customer_id=customer_id,
            subscription_id=sub.get("id") or "",
            checkout_url=inv.get("hosted_invoice_url"),
            client_secret=client_secret or None,
            payment_id=pi_id or sub.get("id"),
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
        plano_slug: Optional[str] = None,
        ciclo: Optional[CicloAssinatura] = None,
    ) -> ResultadoCobranca:
        centavos = int(round(float(valor) * 100))
        data: dict[str, Any] = {
            "amount": str(centavos),
            "currency": "brl",
            "customer": customer_id,
            "automatic_payment_methods[enabled]": "true",
            "description": descricao[:200],
            "metadata[empresa_id]": empresa_id,
        }
        if plano_slug:
            data["metadata[plano_slug]"] = plano_slug
        if ciclo:
            data["metadata[ciclo]"] = ciclo

        pi = self._request("POST", "/payment_intents", data=data)
        return ResultadoCobranca(
            customer_id=customer_id,
            payment_id=pi["id"],
            checkout_url=None,
            client_secret=pi.get("client_secret"),
            status="PENDENTE",
        )

    def expirar_sessao_checkout(self, payment_ou_session_id: str) -> None:
        if not payment_ou_session_id:
            return
        ref = str(payment_ou_session_id)
        try:
            if ref.startswith("cs_"):
                self._request("POST", f"/checkout/sessions/{ref}/expire")
            elif ref.startswith("pi_"):
                pi = self._request("GET", f"/payment_intents/{ref}")
                sub_id = (pi.get("metadata") or {}).get("subscription_id")
                if pi.get("status") not in ("succeeded", "canceled"):
                    self._request("POST", f"/payment_intents/{ref}/cancel")
                if sub_id and str(sub_id).startswith("sub_"):
                    sub = self._request("GET", f"/subscriptions/{sub_id}")
                    if sub.get("status") in ("incomplete", "incomplete_expired"):
                        self._request("DELETE", f"/subscriptions/{sub_id}")
        except HTTPException:
            # Já concluída ou expirada anteriormente — nada a fazer
            pass

    def _formatar_payment_intent(self, pi: dict[str, Any]) -> dict[str, Any]:
        next_action = pi.get("next_action") or {}
        boleto_raw = next_action.get("boleto_display_details") or None
        pix_raw = next_action.get("pix_display_qr_code") or None
        redirect_raw = next_action.get("redirect_to_url") or None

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
            charge_pm = ((pi.get("latest_charge") or {}).get("payment_method_details") or {}) if isinstance(pi.get("latest_charge"), dict) else {}
            tipo_pm = str(charge_pm.get("type") or "").lower()
            if tipo_pm == "pix":
                forma = "PIX"
            elif tipo_pm == "boleto":
                forma = "BOLETO"

        meta = pi.get("metadata") or {}
        amt = pi.get("amount")
        status_pi = pi.get("status")

        return {
            "session_id": pi.get("id"),
            "empresa_id": meta.get("empresa_id"),
            "plano_slug": meta.get("plano_slug"),
            "ciclo": meta.get("ciclo"),
            "status": status_pi,
            "payment_status": "paid" if status_pi == "succeeded" else "unpaid",
            "subscription_id": meta.get("subscription_id"),
            "payment_id": pi.get("id"),
            "valor": float(amt) / 100.0 if amt is not None else None,
            "forma_pagamento": forma,
            "boleto": boleto,
            "pix": pix,
            "redirect_url": redirect_raw.get("url") if isinstance(redirect_raw, dict) else None,
        }

    @staticmethod
    def _validar_id(valor: str, padrao: str, nome: str) -> str:
        v = str(valor or "").strip()
        if not re.fullmatch(padrao, v):
            raise HTTPException(status_code=400, detail=f"{nome} inválido.")
        return v

    def confirmar_payment_intent(self, payment_intent_id: str, confirmation_token: str) -> dict[str, Any]:
        pid = self._validar_id(payment_intent_id, r"pi_[A-Za-z0-9_]+", "payment_intent_id")
        pi = self._request(
            "POST",
            f"/payment_intents/{pid}/confirm",
            data={
                "confirmation_token": confirmation_token,
                "return_url": self.return_url,
                "expand[]": "latest_charge",
            },
        )
        return self._formatar_payment_intent(pi)

    def consultar_sessao_checkout(self, session_ou_pi_id: str) -> dict[str, Any]:
        sid = self._validar_id(session_ou_pi_id, r"(?:pi|cs)_[A-Za-z0-9_]+", "session_id")
        if sid.startswith("pi_"):
            pi = self._request(
                "GET",
                f"/payment_intents/{sid}",
                params={"expand[]": "latest_charge"},
            )
            return self._formatar_payment_intent(pi)

        sess = self._request(
            "GET",
            f"/checkout/sessions/{sid}",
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
            "session_id": sess.get("id") or session_ou_pi_id,
            "empresa_id": empresa_id,
            "plano_slug": meta.get("plano_slug") or sub_meta.get("plano_slug"),
            "ciclo": meta.get("ciclo") or sub_meta.get("ciclo"),
            "status": sess.get("status"),
            "payment_status": sess.get("payment_status"),
            "subscription_id": sub_id,
            "payment_id": pi_obj.get("id") or sess.get("id") or session_ou_pi_id,
            "valor": float(amount_total) / 100.0 if amount_total is not None else None,
            "forma_pagamento": forma,
            "boleto": boleto,
            "pix": pix,
            "redirect_url": None,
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
        try:
            ts_int = int(ts_list[0])
        except ValueError:
            raise HTTPException(status_code=401, detail="Timestamp da assinatura Stripe inválido.")
        if abs(int(time.time()) - ts_int) > 300:
            raise HTTPException(status_code=401, detail="Assinatura do webhook Stripe expirada.")

        assinado = f"{ts_list[0]}.".encode("utf-8") + raw_body
        esperado = hmac.new(self.webhook_secret.encode("utf-8"), assinado, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(esperado, v1) for v1 in v1_list):
            raise HTTPException(status_code=401, detail="Assinatura do webhook Stripe não confere.")

    def interpretar_evento(self, payload: dict[str, Any]) -> EventoWebhookBilling:
        tipo = str(payload.get("type") or "").strip()
        obj = ((payload.get("data") or {}).get("object") or {})
        meta = obj.get("metadata") or {}

        subscription_id = obj.get("subscription") or meta.get("subscription_id")
        if not subscription_id and tipo.startswith("customer.subscription."):
            subscription_id = obj.get("id")

        empresa_id = (
            obj.get("client_reference_id")
            or meta.get("empresa_id")
            or (((obj.get("parent") or {}).get("subscription_details") or {}).get("metadata") or {}).get("empresa_id")
        )

        if tipo == "payment_intent.succeeded":
            event_type = "PAYMENT_CONFIRMED"
            valor_cents = obj.get("amount_received") or obj.get("amount")
            payment_id = obj.get("id")
        elif tipo == "payment_intent.payment_failed":
            event_type = "PAYMENT_OVERDUE"
            valor_cents = obj.get("amount")
            payment_id = obj.get("id")
        elif tipo in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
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
            payment_id = obj.get("payment_intent") or obj.get("id")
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

"""Integração com o gateway Asaas (Cartão recorrente + PIX, boleto desligado para PF)."""
from __future__ import annotations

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

_CICLO_ASAAS = {"MENSAL": "MONTHLY", "ANUAL": "YEARLY"}
_FORMA_ASAAS = {"PIX": "PIX", "CARTAO": "CREDIT_CARD"}


def _apenas_digitos(valor: Optional[str]) -> str:
    return re.sub(r"\D", "", valor or "")


class AsaasProvider(BillingProvider):
    nome = "asaas"

    def __init__(
        self,
        api_key: Optional[str] = None,
        webhook_token: Optional[str] = None,
        env: Optional[str] = None,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("ASAAS_API_KEY", "")).strip()
        self.webhook_token = (
            webhook_token if webhook_token is not None else os.getenv("ASAAS_WEBHOOK_TOKEN", "")
        ).strip()
        ambiente = (env if env is not None else os.getenv("ASAAS_ENV", "sandbox")).strip().lower()
        self.base_url = (
            "https://api.asaas.com/v3" if ambiente in ("prod", "production") else "https://sandbox.asaas.com/api/v3"
        )

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise HTTPException(
                status_code=503,
                detail="Gateway de pagamento não configurado no servidor (ASAAS_API_KEY ausente).",
            )
        return {
            "access_token": self.api_key,
            "Content-Type": "application/json",
            "User-Agent": "Mecanify-Billing/1.0",
        }

    def _request(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=20.0) as cli:
                resp = cli.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._headers(),
                    json=json,
                    params=params,
                )
        except httpx.HTTPError as exc:
            _log.warning("Falha HTTP ao falar com o Asaas (%s %s): %r", method, path, exc)
            raise HTTPException(status_code=502, detail="Não foi possível conectar ao gateway de pagamento. Tente novamente.")

        if resp.status_code >= 400:
            try:
                body = resp.json()
                erros = body.get("errors") or []
                msg = "; ".join(e.get("description", "") for e in erros if e.get("description"))
            except Exception:
                msg = resp.text[:200]
            _log.error("Asaas rejeitou %s %s (%s): %s", method, path, resp.status_code, msg)
            raise HTTPException(
                status_code=502,
                detail=f"Gateway recusou a operação: {msg or 'erro desconhecido'}.",
            )
        return resp.json() if resp.content else {}

    def garantir_cliente(self, cliente: ClienteBilling) -> str:
        doc = _apenas_digitos(cliente.cpf_cnpj)
        if len(doc) not in (11, 14):
            raise HTTPException(
                status_code=400,
                detail="CPF ou CNPJ válido é obrigatório nos Dados da Oficina para gerar cobrança.",
            )

        busca = self._request("GET", "/customers", params={"cpfCnpj": doc, "externalReference": cliente.empresa_id})
        existentes = [
            c for c in (busca.get("data") or [])
            if str(c.get("externalReference") or "") == str(cliente.empresa_id)
        ]
        if existentes:
            return existentes[0]["id"]

        payload: dict[str, Any] = {
            "name": cliente.nome[:100],
            "cpfCnpj": doc,
            "externalReference": cliente.empresa_id,
            "notificationDisabled": False,
        }
        if cliente.email:
            payload["email"] = cliente.email
        tel = _apenas_digitos(cliente.telefone)
        if len(tel) in (10, 11):
            payload["mobilePhone"] = tel

        criado = self._request("POST", "/customers", json=payload)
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
        billing_type = _FORMA_ASAAS.get(forma_pagamento, "PIX")
        cycle = _CICLO_ASAAS.get(ciclo, "MONTHLY")
        criada = self._request(
            "POST",
            "/subscriptions",
            json={
                "customer": customer_id,
                "billingType": billing_type,
                "value": round(float(valor), 2),
                "nextDueDate": primeiro_vencimento,
                "cycle": cycle,
                "description": f"Assinatura Mecanify — Plano {plano_nome} ({ciclo.lower()})",
                "externalReference": empresa_id,
            },
        )
        sub_id = criada["id"]

        cobrancas = self._request("GET", f"/subscriptions/{sub_id}/payments", params={"limit": 1})
        primeira = (cobrancas.get("data") or [{}])[0]

        return ResultadoAssinatura(
            customer_id=customer_id,
            subscription_id=sub_id,
            checkout_url=primeira.get("invoiceUrl") or primeira.get("bankSlipUrl"),
            payment_id=primeira.get("id"),
            status=criada.get("status") or "ACTIVE",
        )

    def atualizar_assinatura(
        self,
        *,
        subscription_id: str,
        valor: float,
        ciclo: CicloAssinatura,
        descricao: Optional[str] = None,
    ) -> None:
        payload: dict[str, Any] = {
            "value": round(float(valor), 2),
            "cycle": _CICLO_ASAAS.get(ciclo, "MONTHLY"),
            "updatePendingPayments": False,
        }
        if descricao:
            payload["description"] = descricao
        self._request("PUT", f"/subscriptions/{subscription_id}", json=payload)

    def cancelar_assinatura(self, subscription_id: str) -> None:
        self._request("DELETE", f"/subscriptions/{subscription_id}")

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
        billing_type = _FORMA_ASAAS.get(forma_pagamento, "PIX")
        criada = self._request(
            "POST",
            "/payments",
            json={
                "customer": customer_id,
                "billingType": billing_type,
                "value": round(float(valor), 2),
                "dueDate": vencimento,
                "description": descricao,
                "externalReference": empresa_id,
            },
        )
        return ResultadoCobranca(
            customer_id=customer_id,
            payment_id=criada["id"],
            checkout_url=criada.get("invoiceUrl"),
            status=criada.get("status") or "PENDING",
        )

    def validar_webhook(self, headers: Mapping[str, str], raw_body: bytes = b"") -> None:
        if not self.webhook_token:
            raise HTTPException(
                status_code=503,
                detail="Token de webhook do gateway não configurado (ASAAS_WEBHOOK_TOKEN).",
            )
        recebido = ""
        for k, v in headers.items():
            if k.lower() == "asaas-access-token":
                recebido = v.strip()
                break
        if not recebido or not hmac.compare_digest(recebido, self.webhook_token):
            raise HTTPException(status_code=401, detail="Webhook não autorizado.")

    def interpretar_evento(self, payload: dict[str, Any]) -> EventoWebhookBilling:
        event_type = str(payload.get("event") or "").strip().upper()
        payment = payload.get("payment") or {}
        sub_obj = payload.get("subscription") or {}

        subscription_id = payment.get("subscription") or sub_obj.get("id")
        empresa_id = payment.get("externalReference") or sub_obj.get("externalReference")
        valor_bruto = payment.get("value")
        valor = float(valor_bruto) if valor_bruto is not None else None

        return EventoWebhookBilling(
            event_type=event_type,
            payment_id=payment.get("id"),
            subscription_id=subscription_id,
            empresa_id=empresa_id,
            valor=valor,
            forma_pagamento=payment.get("billingType"),
            checkout_url=payment.get("invoiceUrl"),
            pago_em=payment.get("confirmedDate") or payment.get("paymentDate"),
            vencimento=payment.get("dueDate"),
            raw=payload,
        )

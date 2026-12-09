"""Adapter para o gateway fiscal Corvo (corvo.tech) — NF-e Modelo 55 e NFS-e Padrão Nacional."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from typing import Mapping, Optional

import httpx
from fastapi import HTTPException

from .provider import EmitentePayload, FiscalProvider, ResultadoEmissao

_log = logging.getLogger("mecanify.fiscal")


def traduzir_rejeicao_sefaz(msg: str) -> str:
    """Traduz rejeições fiscais comuns para linguagem direta ao usuário."""
    texto = (msg or "").strip()
    low = texto.lower()
    if "certificad" in low or "pfx" in low:
        return f"Verifique o certificado digital e-CNPJ A1 nas configurações fiscais. ({texto})"
    if "ie" in low or "inscrição estadual" in low or "inscricao estadual" in low:
        return f"Confira a Inscrição Estadual (IE) e o credenciamento da oficina na SEFAZ. ({texto})"
    if "ncm" in low:
        return f"Uma ou mais peças estão com NCM inválido ou ausente. ({texto})"
    if "cep" in low or "ibge" in low or "munic" in low:
        return f"Verifique o CEP e o código IBGE do endereço antes de emitir. ({texto})"
    if "cpf" in low or "cnpj" in low:
        return f"Verifique o CPF/CNPJ do destinatário ou da oficina. ({texto})"
    return texto or "O provedor fiscal rejeitou a operação. Confira os dados e tente novamente."


class CorvoFiscalProvider(FiscalProvider):
    nome = "corvo"

    def __init__(
        self,
        api_key: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("CORVO_API_KEY", "")).strip()
        self.webhook_secret = (
            webhook_secret if webhook_secret is not None else os.getenv("CORVO_WEBHOOK_SECRET", "")
        ).strip()
        self.base_url = (base_url or os.getenv("CORVO_API_URL") or "https://api.corvo.tech").strip().rstrip("/")

    def _headers(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        if not self.api_key:
            raise HTTPException(
                status_code=503,
                detail="Provedor fiscal Corvo não configurado no servidor (CORVO_API_KEY ausente).",
            )
        h = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if extra:
            h.update(extra)
        return h

    def _request(self, method: str, path: str, *, json_body: dict | None = None, headers: dict | None = None) -> httpx.Response:
        try:
            with httpx.Client(timeout=25.0) as cli:
                resp = cli.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._headers(headers),
                    json=json_body,
                )
        except httpx.HTTPError as exc:
            _log.warning("Erro HTTP ao comunicar com Corvo (%s %s): %r", method, path, exc)
            raise HTTPException(status_code=502, detail="Falha de comunicação com o provedor fiscal Corvo.")

        if resp.status_code >= 400:
            try:
                err_msg = (resp.json().get("message") or resp.json().get("error") or resp.text)[:300]
            except Exception:
                err_msg = resp.text[:300]
            raise HTTPException(status_code=502 if resp.status_code >= 500 else 400, detail=traduzir_rejeicao_sefaz(err_msg))
        return resp

    def cadastrar_ou_atualizar_emitente(self, dados: EmitentePayload, provider_id: Optional[str] = None) -> str:
        body = {
            "document": dados.cnpj,
            "legal_name": dados.razao_social,
            "state_registration": dados.inscricao_estadual,
            "municipal_registration": dados.inscricao_municipal,
            "tax_regime": dados.regime_tributario,
            "address": dados.endereco,
        }
        if provider_id:
            resp = self._request("PUT", f"/v1/companies/{provider_id}", json_body=body)
            return resp.json().get("id") or provider_id
        resp = self._request("POST", "/v1/companies", json_body=body)
        return str(resp.json()["id"])

    def enviar_certificado_a1(self, provider_id: str, pfx_bytes: bytes, senha: str) -> dict:
        body = {
            "pfx_base64": base64.b64encode(pfx_bytes).decode("ascii"),
            "password": senha,
        }
        return self._request("POST", f"/v1/companies/{provider_id}/certificate", json_body=body).json()

    def _mapear_resultado(self, data: dict) -> ResultadoEmissao:
        st_raw = str(data.get("status") or "").lower()
        if st_raw in ("authorized", "autorizada", "issued"):
            st = "AUTORIZADA"
        elif st_raw in ("rejected", "error", "rejeitada", "failed"):
            st = "REJEITADA"
        elif st_raw in ("canceled", "cancelled", "cancelada"):
            st = "CANCELADA"
        else:
            st = "PROCESSANDO"

        return ResultadoEmissao(
            provider_doc_id=str(data.get("id") or ""),
            status=st,
            numero=data.get("number"),
            serie=str(data.get("series")) if data.get("series") is not None else None,
            chave_acesso=data.get("access_key"),
            codigo_verificacao=data.get("verification_code"),
            protocolo=data.get("protocol"),
            xml_conteudo=data.get("xml"),
            motivo_rejeicao=traduzir_rejeicao_sefaz(data.get("rejection_reason") or "") if st == "REJEITADA" else None,
        )

    def emitir_nfe(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        data = self._request(
            "POST",
            "/v1/invoices",
            json_body={"type": "nfe", "company_id": provider_id, **payload},
            headers={"Idempotency-Key": idempotency_key},
        ).json()
        return self._mapear_resultado(data)

    def emitir_nfse(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        data = self._request(
            "POST",
            "/v1/invoices",
            json_body={"type": "nfse", "company_id": provider_id, **payload},
            headers={"Idempotency-Key": idempotency_key},
        ).json()
        return self._mapear_resultado(data)

    def consultar_nota(self, provider_doc_id: str) -> ResultadoEmissao:
        data = self._request("GET", f"/v1/invoices/{provider_doc_id}").json()
        return self._mapear_resultado(data)

    def baixar_pdf(self, provider_doc_id: str) -> bytes:
        return self._request("GET", f"/v1/invoices/{provider_doc_id}/pdf").content

    def baixar_xml(self, provider_doc_id: str) -> str:
        return self._request("GET", f"/v1/invoices/{provider_doc_id}/xml").text

    def cancelar_nota(self, provider_doc_id: str, motivo: str) -> dict:
        return self._request("POST", f"/v1/invoices/{provider_doc_id}/cancel", json_body={"reason": motivo}).json()

    def validar_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> None:
        if not self.webhook_secret:
            raise HTTPException(status_code=503, detail="CORVO_WEBHOOK_SECRET não configurado no servidor.")
        sig = ""
        for k, v in headers.items():
            if k.lower() in ("x-corvo-signature", "corvo-signature"):
                sig = v.strip()
                break
        if not sig:
            raise HTTPException(status_code=401, detail="Assinatura do webhook Corvo ausente.")
        esperado = hmac.new(self.webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        sig_limpa = sig.replace("sha256=", "")
        if not hmac.compare_digest(esperado, sig_limpa):
            raise HTTPException(status_code=401, detail="Assinatura do webhook Corvo inválida.")

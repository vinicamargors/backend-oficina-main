"""Adapter para o gateway fiscal Corvo (api.corvo.tech/v1) — NFS-e Padrão Nacional e NF-e Modelo 55."""
from __future__ import annotations

import hashlib
import hmac
import time
import logging
import os
import re
from typing import Any, Mapping, Optional

import httpx
from fastapi import HTTPException

from .provider import EmitentePayload, FiscalProvider, ResultadoEmissao

_log = logging.getLogger("mecanify.fiscal")


def _so_digitos(v: Optional[str]) -> str:
    return re.sub(r"\D", "", v or "")


def traduzir_rejeicao_sefaz(msg: str) -> str:
    """Traduz rejeições fiscais comuns para linguagem direta ao usuário."""
    texto = (msg or "").strip()
    low = texto.lower()
    if "certificad" in low or "certificate" in low or "pfx" in low:
        return f"Verifique o certificado digital e-CNPJ A1 nas configurações fiscais. ({texto})"
    if "state_registration" in low or "inscricao estadual" in low or "inscrição estadual" in low or "ie " in low:
        return f"Confira a Inscrição Estadual (IE) e o credenciamento da oficina na SEFAZ. ({texto})"
    if "ncm" in low:
        return f"Uma ou mais peças estão com NCM inválido ou ausente (8 dígitos). ({texto})"
    if "cep" in low or "ibge" in low or "municipality" in low or "city" in low:
        return f"Verifique o CEP e a cidade do endereço antes de emitir. ({texto})"
    if "tax_regime" in low or "simples" in low or "regime" in low:
        return f"A Corvo atende empresas MEI ou Simples Nacional. Confira o regime tributário. ({texto})"
    if "cpf" in low or "cnpj" in low or "taxid" in low or "tax_id" in low:
        return f"Verifique o CPF/CNPJ do destinatário ou da oficina. ({texto})"
    return texto or "O provedor fiscal rejeitou a operação. Confira os dados e tente novamente."


def _normalizar_base_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]
    return url


def _formatar_aliquota(valor) -> str:
    """Alíquota do Simples em %, 2 casas. Sem valor informado, mantém o padrão histórico de 6%."""
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "6.00"
    return f"{v:.2f}" if 0 < v <= 33 else "6.00"


def _normalizar_codigo_servico_6d(codigo: Optional[str]) -> str:
    d = _so_digitos(codigo)
    if len(d) == 6:
        return d
    if len(d) == 4:
        return f"{d}01"
    return "140101"


def chave_corvo() -> str:
    """CORVO_API_KEY explícita; senão produção (se preenchida); senão homologação."""
    for nome in ("CORVO_API_KEY", "CORVO_KEY_PROD", "CORVO_KEY_HOMOL"):
        v = os.getenv(nome, "").strip()
        if v:
            return v
    return ""


class CorvoFiscalProvider(FiscalProvider):
    nome = "corvo"

    def __init__(
        self,
        api_key: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.api_key = (api_key if api_key is not None else chave_corvo()).strip()
        self.webhook_secret = (
            webhook_secret if webhook_secret is not None else os.getenv("CORVO_WEBHOOK_SECRET", "")
        ).strip()
        self.base_url = _normalizar_base_url(base_url or os.getenv("CORVO_API_URL") or "https://api.corvo.tech")

    @property
    def eh_sandbox(self) -> bool:
        return self.api_key.startswith("corvo_test_")

    @property
    def ambiente(self) -> str:
        # O ambiente é definido pela chave: só corvo_live_ emite com valor fiscal.
        return "PRODUCAO" if self.api_key.startswith("corvo_live_") else "HOMOLOGACAO"

    def _headers(self, extra: Optional[dict[str, str]] = None, json_req: bool = True) -> dict[str, str]:
        if not self.api_key:
            raise HTTPException(
                status_code=503,
                detail="Provedor fiscal Corvo não configurado no servidor (CORVO_API_KEY ausente).",
            )
        h = {"X-API-Key": self.api_key}
        if json_req:
            h["Content-Type"] = "application/json"
        if extra:
            h.update(extra)
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        files: dict | None = None,
        data: dict | None = None,
        headers: dict | None = None,
    ) -> httpx.Response:
        is_json = files is None
        # Repete só chamadas seguras: leituras, ou POST com Idempotency-Key (a Corvo deduplica).
        seguro = method.upper() == "GET" or bool(headers and "Idempotency-Key" in headers)
        tentativas = (2 if method.upper() == "GET" else 3) if seguro else 1
        resp = None
        for tentativa in range(1, tentativas + 1):
            try:
                with httpx.Client(timeout=25.0) as cli:
                    resp = cli.request(
                        method,
                        f"{self.base_url}{path}",
                        headers=self._headers(headers, json_req=is_json),
                        json=json_body if is_json else None,
                        files=files,
                        data=data,
                    )
            except httpx.HTTPError as exc:
                _log.warning("Erro HTTP ao comunicar com Corvo (%s %s) tentativa %s: %r", method, path, tentativa, exc)
                if tentativa == tentativas:
                    raise HTTPException(status_code=502, detail="Falha de comunicação com o provedor fiscal Corvo.")
                time.sleep(0.5 * tentativa)
                continue
            if resp.status_code in (429, 502, 503, 504) and tentativa < tentativas:
                time.sleep(0.5 * tentativa)
                continue
            break

        if resp.status_code >= 400:
            _log.warning("Corvo %s %s -> %s: %s", method, path, resp.status_code, resp.text[:500])
            err_msg = resp.text[:300]
            try:
                body = resp.json()
                code = str(body.get("code") or "")
                if code in ("ERROR_CERTIFICATE_NOT_FOUND", "CERTIFICATE_NOT_FOUND"):
                    err_msg = "Certificado digital e-CNPJ A1 não cadastrado para esta oficina. Envie o arquivo .pfx em Dados da oficina → Fiscal e certificado."
                elif "CNPJ" in code.upper() or "MISMATCH" in code.upper():
                    err_msg = f"O CNPJ do certificado digital não confere com o CNPJ cadastrado na oficina. ({code})"
                elif "EXPIRED" in code.upper():
                    err_msg = f"O certificado digital enviado está vencido. ({code})"
                elif "PASSWORD" in code.upper():
                    err_msg = f"A senha informada para o certificado digital está incorreta. ({code})"
                else:
                    msg = body.get("message") or body.get("error") or err_msg
                    detalhes = body.get("details")
                    if isinstance(detalhes, list) and detalhes:
                        primeiro = detalhes[0]
                        if isinstance(primeiro, dict) and primeiro.get("message"):
                            campo = primeiro.get("field")
                            msg = f"{campo}: {primeiro['message']}" if campo else str(primeiro["message"])
                    err_msg = f"{msg} [{code}]" if code and code not in str(msg) else str(msg)
            except Exception:
                pass
            erro = HTTPException(status_code=502 if resp.status_code >= 500 else 400, detail=traduzir_rejeicao_sefaz(err_msg))
            erro.corvo_status = resp.status_code
            raise erro
        return resp

    @staticmethod
    def _unwrap(resp: httpx.Response) -> Any:
        body = resp.json()
        return body["data"] if isinstance(body, dict) and "data" in body else body

    def _buscar_company_por_cnpj(self, cnpj: str, ids_em_uso: frozenset) -> Optional[str]:
        # A Corvo não aceita externalId em companies: adota pelo CNPJ (único por oficina no nosso banco),
        # exceto companies já vinculadas a outra oficina.
        resp = self._request("GET", "/v1/companies?limit=200")
        itens = self._unwrap(resp) or []
        achadas = [c for c in itens if _so_digitos(c.get("taxId")) == cnpj and str(c.get("id")) not in ids_em_uso]
        return str(achadas[0]["id"]) if len(achadas) == 1 else None

    def cadastrar_ou_atualizar_emitente(self, dados: EmitentePayload, provider_id: Optional[str] = None) -> str:
        if dados.regime_tributario == 4:
            tax_regime = "MEI"
        elif dados.regime_tributario in (1, 2):
            tax_regime = "Simples Nacional"
        else:
            raise HTTPException(
                status_code=422,
                detail="A Corvo atende apenas oficinas enquadradas como MEI ou Simples Nacional.",
            )

        addr = dados.endereco or {}
        address_obj: dict[str, Any] = {}
        if addr.get("street"):
            address_obj["street"] = str(addr["street"])[:200]
        if addr.get("number"):
            address_obj["number"] = str(addr["number"])[:20]
        if addr.get("complement"):
            address_obj["complement"] = str(addr["complement"])[:100]
        if addr.get("neighborhood"):
            address_obj["district"] = str(addr["neighborhood"])[:100]
        if addr.get("city") and addr.get("state"):
            address_obj["city"] = str(addr["city"])[:100]
            address_obj["state"] = str(addr["state"]).upper()[:2]
        if _so_digitos(addr.get("zip_code")) and len(_so_digitos(addr.get("zip_code"))) == 8:
            address_obj["zip"] = _so_digitos(addr.get("zip_code"))

        cnpj = _so_digitos(dados.cnpj)
        city_code = _so_digitos(addr.get("city_code"))
        base_payload: dict[str, Any] = {
            "legalName": (dados.razao_social or "Oficina")[:200],
            "municipalityCode": city_code,
            "defaultServiceCode": _normalizar_codigo_servico_6d(None),
        }
        if dados.inscricao_municipal:
            base_payload["municipalReg"] = dados.inscricao_municipal.strip()
        if address_obj:
            base_payload["address"] = address_obj

        cid = provider_id
        if cid:
            try:
                resp = self._request("PATCH", f"/v1/companies/{cid}", json_body=base_payload)
                cid = str((self._unwrap(resp) or {}).get("id") or cid)
            except HTTPException as exc:
                if getattr(exc, "corvo_status", None) == 404:
                    cid = None
                else:
                    raise

        if not cid:
            create_payload = {
                **base_payload,
                "taxId": cnpj,
                "taxRegime": tax_regime,
                **({"simplesRate": _formatar_aliquota(dados.aliquota_simples)} if tax_regime == "Simples Nacional" else {}),
            }
            try:
                resp = self._request("POST", "/v1/companies", json_body=create_payload)
                cid = str(self._unwrap(resp)["id"])
            except HTTPException:
                existente = self._buscar_company_por_cnpj(cnpj, dados.ids_em_uso)
                if not existente:
                    raise
                cid = existente
                self._request("PATCH", f"/v1/companies/{cid}", json_body=base_payload)

        ie_digitos = _so_digitos(dados.inscricao_estadual)
        if ie_digitos:
            try:
                self._request(
                    "PUT",
                    f"/v1/companies/{cid}/nfe-settings",
                    json_body={
                        "stateRegistration": ie_digitos,
                        "defaultSeries": max(0, int(dados.serie_nfe or 1)),
                    },
                )
            except HTTPException as exc:
                _log.warning("Aviso ao atualizar nfe-settings na Corvo (%s): %s", cid, exc.detail)

        return cid

    def enviar_certificado_a1(self, provider_id: str, pfx_bytes: bytes, senha: str) -> dict:
        resp = self._request(
            "POST",
            f"/v1/companies/{provider_id}/certificates",
            files={"file": ("certificado.pfx", pfx_bytes, "application/x-pkcs12")},
            data={"password": senha or ""},
        )
        return self._unwrap(resp) or {}

    def _mapear_resultado(self, data: dict) -> ResultadoEmissao:
        d = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
        st_raw = str(d.get("status") or "").lower()
        if st_raw in ("authorized", "autorizada", "issued"):
            st = "AUTORIZADA"
        elif st_raw in ("rejected", "denied", "failed", "discarded", "error", "rejeitada"):
            st = "REJEITADA"
        elif st_raw in ("canceled", "cancelled", "cancelling", "cancelada"):
            st = "CANCELADA"
        else:
            st = "PROCESSANDO"

        last_err = d.get("lastError") if isinstance(d.get("lastError"), dict) else {}
        motivo_bruto = d.get("lastErrorMessage") or last_err.get("message") or d.get("rejectionReason") or ""
        return ResultadoEmissao(
            provider_doc_id=str(d.get("documentId") or d.get("invoiceId") or d.get("id") or ""),
            status=st,
            numero=d.get("nfseNumber") or d.get("nfeNumber") or d.get("number") or d.get("dpsNumber"),
            serie=str(d.get("dpsSeries") or d.get("series")) if (d.get("dpsSeries") or d.get("series")) is not None else None,
            chave_acesso=d.get("accessKey"),
            codigo_verificacao=d.get("verificationCode") or d.get("dpsId"),
            protocolo=d.get("protocol"),
            xml_conteudo=d.get("xml"),
            motivo_rejeicao=traduzir_rejeicao_sefaz(str(motivo_bruto)) if st == "REJEITADA" else None,
        )

    @staticmethod
    def _endereco_tomador_corvo(addr: dict) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if addr.get("street"):
            out["street"] = str(addr["street"])[:200]
        if addr.get("number"):
            out["number"] = str(addr["number"])[:20]
        if addr.get("complement"):
            out["complement"] = str(addr["complement"])[:100]
        if addr.get("neighborhood"):
            out["district"] = str(addr["neighborhood"])[:100]
        zip_c = _so_digitos(addr.get("zip_code"))
        if len(zip_c) == 8:
            out["zip"] = zip_c
        city_c = _so_digitos(addr.get("city_code"))
        if len(city_c) == 7:
            out["cityCode"] = city_c
        if addr.get("city") and addr.get("state"):
            out["city"] = str(addr["city"])[:100]
            out["state"] = str(addr["state"]).upper()[:2]
        return out

    def emitir_nfse(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        cli = payload.get("customer") or {}
        srv = payload.get("service") or {}
        addr_obj = self._endereco_tomador_corvo(cli.get("address") or {})
        customer_body: dict[str, Any] = {
            "taxId": _so_digitos(cli.get("document") or cli.get("taxId")),
            "name": (cli.get("name") or "Consumidor")[:200],
        }
        if cli.get("email"):
            customer_body["email"] = cli["email"]
        if addr_obj:
            customer_body["address"] = addr_obj

        service_body: dict[str, Any] = {
            "code": _normalizar_codigo_servico_6d(srv.get("code")),
            "description": (srv.get("description") or "Serviços automotivos")[:1000],
        }
        if srv.get("municipality_code"):
            service_body["municipalityCode"] = _so_digitos(srv["municipality_code"])

        body = {
            "companyId": provider_id,
            "customer": customer_body,
            "service": service_body,
            "amount": round(float(srv.get("amount") or payload.get("amount") or 0), 2),
            "competenceDate": payload.get("competence_date"),
        }
        resp = self._request(
            "POST",
            "/v1/invoices",
            json_body=body,
            headers={"Idempotency-Key": idempotency_key},
        )
        return self._mapear_resultado(self._unwrap(resp))

    def emitir_nfe(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        cli = payload.get("customer") or {}
        addr_obj = self._endereco_tomador_corvo(cli.get("address") or {})
        doc = _so_digitos(cli.get("document") or cli.get("taxId"))
        ind_ie = 9 if len(doc) != 14 else int(cli.get("indIeDest") or 9)
        recipient_body: dict[str, Any] = {
            "taxId": doc,
            "name": (cli.get("name") or "Consumidor")[:200],
            "indIeDest": ind_ie,
            "address": addr_obj,
        }
        ie_dest = _so_digitos(cli.get("state_registration"))
        if ind_ie == 1 and ie_dest:
            recipient_body["stateRegistration"] = ie_dest
        if cli.get("email"):
            recipient_body["email"] = cli["email"]

        itens_corvo = []
        total = 0.0
        for item in payload.get("items") or []:
            qtd = float(item.get("quantity") or 1)
            unit_p = round(float(item.get("unit_price") or 0), 2)
            total += round(qtd * unit_p, 2)
            csosn = str(item.get("csosn") or "102")
            if csosn not in ("101", "102", "400", "500"):
                csosn = "102"
            itens_corvo.append(
                {
                    "code": str(item.get("code") or "ITEM")[:60],
                    "description": str(item.get("description") or "Peça automotiva")[:120],
                    "ncm": _so_digitos(item.get("ncm")),
                    "cfop": _so_digitos(item.get("cfop")) or "5102",
                    "unit": str(item.get("unit") or "UN")[:6],
                    "quantity": qtd,
                    "unitPrice": unit_p,
                    "tax": {"csosn": csosn},
                }
            )

        t_pag = str(payload.get("tPag") or "17")
        body = {
            "type": "nfe",
            "companyId": provider_id,
            "recipient": recipient_body,
            "items": itens_corvo,
            "payments": [{"tPag": t_pag, "amount": round(total, 2)}],
        }
        resp = self._request(
            "POST",
            "/v1/invoices",
            json_body=body,
            headers={"Idempotency-Key": idempotency_key},
        )
        return self._mapear_resultado(self._unwrap(resp))

    def consultar_nota(self, provider_doc_id: str) -> ResultadoEmissao:
        resp = self._request("GET", f"/v1/invoices/{provider_doc_id}")
        return self._mapear_resultado(self._unwrap(resp))

    def baixar_pdf(self, provider_doc_id: str) -> bytes:
        return self._request("GET", f"/v1/invoices/{provider_doc_id}/pdf").content

    def baixar_xml(self, provider_doc_id: str) -> str:
        return self._request("GET", f"/v1/invoices/{provider_doc_id}/xml").text

    def cancelar_nota(self, provider_doc_id: str, motivo: str, tipo: str = "NFSE") -> dict:
        if tipo.upper() == "NFE":
            body = {"justification": motivo}
        else:
            body = {"reason": "other", "description": motivo}
        resp = self._request("POST", f"/v1/invoices/{provider_doc_id}/cancel", json_body=body)
        return self._unwrap(resp) or {}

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

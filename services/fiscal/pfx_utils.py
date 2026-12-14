"""Leitura e validação de certificado digital e-CNPJ A1 (.pfx / .p12) em memória (read-only safe)."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

from fastapi import HTTPException


def ler_metadados_pfx(pfx_bytes: bytes, senha: str, cnpj_esperado: str | None = None) -> dict:
    """Valida a senha do arquivo .pfx e extrai titular, CNPJ e data de validade."""
    if not pfx_bytes or len(pfx_bytes) < 64:
        raise HTTPException(status_code=400, detail="Arquivo de certificado (.pfx/.p12) inválido ou vazio.")

    try:
        from cryptography.hazmat.primitives.serialization import pkcs12
        from cryptography.x509.oid import NameOID
    except ImportError:
        return {"titular": "Certificado A1", "validade": None, "cnpj": None}

    try:
        _, cert, _ = pkcs12.load_key_and_certificates(pfx_bytes, (senha or "").encode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Senha incorreta ou arquivo .pfx/.p12 corrompido.")

    if cert is None:
        raise HTTPException(status_code=400, detail="O arquivo enviado não contém um certificado digital válido.")

    cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    titular = str(cn_attrs[0].value) if cn_attrs else cert.subject.rfc4514_string()
    validade_dt = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
    if validade_dt < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Este certificado digital A1 está vencido. Envie um certificado válido.")

    # ICP-Brasil: o CNPJ vem após ":" no CN; fora disso, 14 dígitos exatos (sem juntar números do nome).
    m = re.search(r":\s*(\d{14})\b", titular) or re.search(r"(?<!\d)(\d{14})(?!\d)", titular)
    cnpj_cert = m.group(1) if m else None
    cnpj_oficina = re.sub(r"\D", "", cnpj_esperado or "")
    if cnpj_cert and len(cnpj_oficina) == 14 and cnpj_cert != cnpj_oficina:
        raise HTTPException(
            status_code=400,
            detail=f"O CNPJ do certificado ({cnpj_cert}) não corresponde ao CNPJ da oficina ({cnpj_oficina}).",
        )

    return {
        "titular": titular[:160],
        "validade": validade_dt.date().isoformat() if isinstance(validade_dt, datetime) else date.today().isoformat(),
        "cnpj": cnpj_cert,
    }

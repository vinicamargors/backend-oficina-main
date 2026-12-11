"""Provedor fiscal simulado (homologação sem API externa / desenvolvimento)."""
from __future__ import annotations

import hashlib
from typing import Optional

from .provider import EmitentePayload, FiscalProvider, ResultadoEmissao


def _gerar_pdf_minimo(texto: str) -> bytes:
    """Gera um PDF 1.4 válido mínimo em memória (sem dependências externas)."""
    seguro = texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 40 760 Td ({seguro}) Tj ET".encode("latin-1", errors="replace")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for o in objs:
        offsets.append(len(out))
        out.extend(o)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


class MockFiscalProvider(FiscalProvider):
    nome = "mock"

    def cadastrar_ou_atualizar_emitente(self, dados: EmitentePayload, provider_id: Optional[str] = None) -> str:
        return provider_id or f"mock_emp_{dados.cnpj}"

    def enviar_certificado_a1(self, provider_id: str, pfx_bytes: bytes, senha: str) -> dict:
        return {"ok": True, "provider_id": provider_id, "tamanho": len(pfx_bytes)}

    def emitir_nfe(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()
        numero = int(digest[:6], 16) % 900000 + 100
        chave = "35" + "".join(str(int(c, 16) % 10) for c in digest[:42])
        xml = (
            f"<nfeProc><NFe><infNFe Id=\"NFe{chave}\"><ide><nNF>{numero}</nNF><serie>1</serie></ide>"
            f"<dest><xNome>{(payload.get('customer') or {}).get('name', 'Cliente')}</xNome></dest>"
            f"</infNFe></NFe></nfeProc>"
        )
        return ResultadoEmissao(
            provider_doc_id=f"mock_nfe_{digest[:12]}",
            status="AUTORIZADA",
            numero=numero,
            serie="1",
            chave_acesso=chave,
            protocolo=f"135{digest[:12]}",
            xml_conteudo=xml,
            pdf_bytes=_gerar_pdf_minimo(f"DANFE MOCK NFe {numero} - Chave {chave[:20]}..."),
        )

    def emitir_nfse(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()
        numero = int(digest[:6], 16) % 900000 + 100
        verif = digest[:8].upper()
        xml = (
            f"<NFSe><infNFSe><nNFSe>{numero}</nNFSe><cVerif>{verif}</cVerif>"
            f"<xDescServ>{(payload.get('service') or {}).get('description', 'Servico')}</xDescServ>"
            f"</infNFSe></NFSe>"
        )
        return ResultadoEmissao(
            provider_doc_id=f"mock_nfse_{digest[:12]}",
            status="AUTORIZADA",
            numero=numero,
            serie="1",
            codigo_verificacao=verif,
            protocolo=f"NFS{digest[:10]}",
            xml_conteudo=xml,
            pdf_bytes=_gerar_pdf_minimo(f"DANFSe MOCK NFSe {numero} - Codigo {verif}"),
        )

    def consultar_nota(self, provider_doc_id: str) -> ResultadoEmissao:
        return ResultadoEmissao(provider_doc_id=provider_doc_id, status="AUTORIZADA")

    def baixar_pdf(self, provider_doc_id: str) -> bytes:
        return _gerar_pdf_minimo(f"Documento Fiscal Mock {provider_doc_id}")

    def baixar_xml(self, provider_doc_id: str) -> str:
        return f"<docMock id=\"{provider_doc_id}\" />"

    def cancelar_nota(self, provider_doc_id: str, motivo: str, tipo: str = "NFSE") -> dict:
        return {"ok": True, "provider_doc_id": provider_doc_id, "status": "CANCELADA", "motivo": motivo, "tipo": tipo}

"""Interface abstrata para provedores fiscais (NF-e Modelo 55 e NFS-e Padrão Nacional)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass
class EmitentePayload:
    cnpj: str
    razao_social: str
    inscricao_estadual: Optional[str]
    inscricao_municipal: Optional[str]
    regime_tributario: int
    endereco: dict
    serie_nfe: int = 1
    empresa_id: Optional[str] = None
    aliquota_simples: Optional[float] = None
    # IDs de company da Corvo já vinculados a OUTRAS oficinas: nunca adotar por CNPJ.
    ids_em_uso: frozenset = frozenset()


@dataclass
class ResultadoEmissao:
    provider_doc_id: str
    status: str  # PROCESSANDO | AUTORIZADA | REJEITADA
    numero: Optional[int] = None
    serie: Optional[str] = None
    chave_acesso: Optional[str] = None
    codigo_verificacao: Optional[str] = None
    protocolo: Optional[str] = None
    xml_conteudo: Optional[str] = None
    pdf_bytes: Optional[bytes] = None
    motivo_rejeicao: Optional[str] = None


class FiscalProvider(ABC):
    nome: str = "base"

    @property
    def ambiente(self) -> str:
        """Ambiente real em que o provedor emite: HOMOLOGACAO | PRODUCAO."""
        return "HOMOLOGACAO"

    @abstractmethod
    def cadastrar_ou_atualizar_emitente(self, dados: EmitentePayload, provider_id: Optional[str] = None) -> str:
        ...

    @abstractmethod
    def enviar_certificado_a1(self, provider_id: str, pfx_bytes: bytes, senha: str) -> dict:
        ...

    @abstractmethod
    def emitir_nfe(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        ...

    @abstractmethod
    def emitir_nfse(self, provider_id: str, payload: dict, idempotency_key: str) -> ResultadoEmissao:
        ...

    @abstractmethod
    def consultar_nota(self, provider_doc_id: str) -> ResultadoEmissao:
        ...

    @abstractmethod
    def baixar_pdf(self, provider_doc_id: str) -> bytes:
        ...

    @abstractmethod
    def baixar_xml(self, provider_doc_id: str) -> str:
        ...

    @abstractmethod
    def cancelar_nota(self, provider_doc_id: str, motivo: str, tipo: str = "NFSE") -> dict:
        ...

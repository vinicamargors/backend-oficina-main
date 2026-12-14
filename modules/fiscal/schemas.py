from datetime import date, datetime
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class FiscalConfigUpdate(BaseModel):
    inscricao_estadual: Optional[str] = Field(None, max_length=50)
    inscricao_municipal: Optional[str] = Field(None, max_length=50)
    regime_tributario: Optional[int] = Field(None, ge=1, le=3)
    cep: Optional[str] = Field(None, max_length=12)
    logradouro: Optional[str] = Field(None, max_length=200)
    numero_endereco: Optional[str] = Field(None, max_length=30)
    complemento: Optional[str] = Field(None, max_length=100)
    bairro: Optional[str] = Field(None, max_length=100)
    cidade_ibge: Optional[str] = Field(None, max_length=10)
    uf: Optional[str] = Field(None, max_length=2)
    cnae_principal: Optional[str] = Field(None, max_length=20)
    item_lista_servico: Optional[str] = Field(None, max_length=20)
    serie_nfe: Optional[int] = Field(None, ge=1, le=999)
    proximo_numero_nfe: Optional[int] = Field(None, ge=1)
    serie_nfse: Optional[str] = Field(None, max_length=10)
    proximo_numero_nfse: Optional[int] = Field(None, ge=1)
    fiscal_ambiente: Optional[Literal["HOMOLOGACAO", "PRODUCAO"]] = None  # ignorado: vem da chave da Corvo
    aliquota_simples: Optional[float] = Field(None, gt=0, le=33)


class ContadorOnboardingSubmit(FiscalConfigUpdate):
    certificado_pfx_base64: Optional[str] = Field(None, max_length=2_000_000)
    certificado_senha: Optional[str] = Field(None, max_length=120)


class EmitirOSRequest(BaseModel):
    emitir_nfe: bool = True
    emitir_nfse: bool = True
    confirmar_sem_lastro: bool = False


class CancelarNotaRequest(BaseModel):
    motivo: str = Field(..., min_length=15, max_length=255)


class NotaFiscalResponse(BaseModel):
    id: UUID
    empresa_id: UUID
    os_id: Optional[UUID] = None
    cliente_id: Optional[UUID] = None
    tipo: Literal["NFE", "NFSE"]
    ambiente: str
    status: str
    numero: Optional[int] = None
    serie: Optional[str] = None
    chave_acesso: Optional[str] = None
    codigo_verificacao: Optional[str] = None
    protocolo: Optional[str] = None
    valor_total: float
    motivo_rejeicao: Optional[str] = None
    motivo_cancelamento: Optional[str] = None
    tem_pdf: bool = False
    tem_xml: bool = False
    autorizada_em: Optional[datetime] = None
    cancelada_em: Optional[datetime] = None
    created_at: datetime
    cliente_nome: Optional[str] = None
    veiculo_placa: Optional[str] = None


class XmlItemConfirmacao(BaseModel):
    selecionado: bool = True
    codigo: Optional[str] = Field(None, max_length=50)
    ean: Optional[str] = Field(None, max_length=14)
    nome: str = Field(..., min_length=1, max_length=200)
    categoria: str = Field(default="PECAS", max_length=30)
    ncm: Optional[str] = Field(None, max_length=8)
    cest: Optional[str] = Field(None, max_length=7)
    cfop: Optional[str] = Field(default="5405", max_length=4)
    csosn_cst: Optional[str] = Field(default="500", max_length=4)
    origem: int = Field(default=0, ge=0, le=8)
    unidade: str = Field(default="UN", max_length=6)
    quantidade: int = Field(..., gt=0)
    custo_unitario: float = Field(..., ge=0)
    venda_unitario: float = Field(..., ge=0)
    estoque_id_vinculado: Optional[UUID] = None
    minimo_alerta: Optional[int] = Field(None, ge=0)


class XmlImportarRequest(BaseModel):
    chave_acesso: str = Field(..., min_length=44, max_length=44)
    numero: str
    serie: str = "1"
    fornecedor_cnpj: str
    fornecedor_nome: str
    data_emissao: str
    valor_total: float = 0.0
    xml_conteudo: Optional[str] = Field(None, max_length=2_000_000)
    itens: list[XmlItemConfirmacao] = Field(..., max_length=500)

    # Sem XML (nota de compra digitada do papel) a chave é a única prova da nota: exige dígito verificador válido.
    @field_validator("chave_acesso", mode="before")
    @classmethod
    def _chave_valida(cls, v: str) -> str:
        v = "".join(ch for ch in str(v) if ch.isdigit())
        if not chave_acesso_valida(v):
            raise ValueError("Chave de acesso inválida: confira os 44 números impressos na nota.")
        return v

    @field_validator("fornecedor_cnpj", mode="before")
    @classmethod
    def _cnpj_fornecedor(cls, v: str) -> str:
        v = "".join(ch for ch in str(v) if ch.isdigit())
        if len(v) not in (11, 14):
            raise ValueError("CNPJ do fornecedor deve ter 14 números (ou CPF com 11).")
        return v


def chave_acesso_valida(chave: str) -> bool:
    """44 dígitos com DV módulo 11 (pesos 2..9 da direita para a esquerda), padrão da NF-e."""
    if len(chave) != 44 or not chave.isdigit():
        return False
    soma = sum(int(d) * (2 + i % 8) for i, d in enumerate(reversed(chave[:43])))
    resto = soma % 11
    return int(chave[43]) == (0 if resto < 2 else 11 - resto)

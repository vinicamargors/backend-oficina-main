import re
from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional, Literal
from uuid import UUID
from datetime import datetime

class EmpresaCreate(BaseModel):
    nome_fantasia: str = Field(..., min_length=1, max_length=150)
    razao_social: Optional[str] = Field(None, max_length=150)
    cnpj: Optional[str] = Field(None, max_length=20)
    email: Optional[EmailStr] = Field(None, max_length=255)
    telefone: Optional[str] = Field(None, max_length=30)
    endereco: Optional[str] = Field(None, max_length=300)
    observacoes_os: Optional[str] = Field(None, max_length=1000)
    plano: str = Field("basico", min_length=1, max_length=50)
    # Dados obrigatórios do Dono
    nome_dono: str = Field(..., min_length=1, max_length=100)  # usuarios.nome é varchar(100)
    email_dono: EmailStr = Field(..., max_length=255)
    senha_dono: str = Field(..., min_length=6, max_length=72)  # o Auth só lê até 72 bytes

class EmpresaUpdate(BaseModel):
    nome_fantasia: Optional[str] = Field(None, min_length=1, max_length=150)
    razao_social: Optional[str] = Field(None, max_length=150)
    cnpj: Optional[str] = Field(None, max_length=20)
    email: Optional[EmailStr] = Field(None, max_length=255)
    telefone: Optional[str] = Field(None, max_length=30)
    endereco: Optional[str] = Field(None, max_length=300)
    observacoes_os: Optional[str] = Field(None, max_length=1000)
    plano: Optional[str] = Field(None, min_length=1, max_length=50)
    ativo: Optional[bool] = None

class ConfigUpdate(BaseModel):
    nome_exibicao: Optional[str] = Field(None, max_length=150)
    cor_primaria: Optional[str] = Field(None, max_length=20)
    cor_secundaria: Optional[str] = Field(None, max_length=20)
    logo_b64: Optional[str] = Field(None, max_length=250_000)

    @field_validator("logo_b64")
    @classmethod
    def validar_logo_b64(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return v
        if not re.match(r"^data:image/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]+$", v):
            raise ValueError("logo_b64 deve ser uma imagem base64 válida (png, jpeg ou webp).")
        return v
    inscricao_estadual: Optional[str] = Field(None, max_length=50)
    whatsapp: Optional[str] = Field(None, max_length=30)
    chave_pix: Optional[str] = Field(None, max_length=100)
    latitude_gps: Optional[float] = None
    longitude_gps: Optional[float] = None
    raio_gps_metros: Optional[int] = None
    dia_pagamento_folha: Optional[int] = None
    dia_adiantamento_folha: Optional[int] = None
    comissao_global_servico_pct: Optional[float] = None
    comissao_global_peca_pct: Optional[float] = None
    paga_hora_extra_padrao: Optional[bool] = None
    valor_hora_extra_padrao: Optional[float] = None
    margem_padrao_pct: Optional[float] = Field(None, ge=0, le=1000)
    taxa_debito_pct: Optional[float] = Field(None, ge=0, le=100)
    parcelas_sem_juros: Optional[int] = Field(None, ge=0, le=12)  # acima disso o cliente paga a taxa (com juros)
    taxas_credito_pct: Optional[dict[str, float]] = None  # {"1": 3.19, ..., "12": 12.9}

    @field_validator("taxas_credito_pct")
    @classmethod
    def validar_taxas_credito(cls, v: Optional[dict]) -> Optional[dict]:
        if v is None:
            return v
        for k, pct in v.items():
            if k not in {str(n) for n in range(1, 13)} or pct is None or not 0 <= float(pct) <= 100:
                raise ValueError("Taxas do crédito: parcelas de 1 a 12, cada uma entre 0 e 100%.")
        return {k: float(p) for k, p in v.items()}

class ConfiguracoesResponse(ConfigUpdate):
    id: Optional[UUID] = None
    empresa_id: UUID

class EmpresaResponse(BaseModel):
    id: UUID
    nome_fantasia: str
    cnpj: Optional[str]
    ativo: bool
    plano: str

from pydantic import BaseModel, Field
from typing import Optional
from uuid import UUID

class ClienteBase(BaseModel):
    nome: str = Field(..., max_length=150)
    telefone: str = Field(..., max_length=20)
    email: Optional[str] = Field(None, max_length=255)
    cpf_cnpj: Optional[str] = Field(None, max_length=20)
    endereco: Optional[str] = None
    cep: Optional[str] = Field(None, max_length=12)
    logradouro: Optional[str] = Field(None, max_length=200)
    numero_endereco: Optional[str] = Field(None, max_length=30)
    complemento: Optional[str] = Field(None, max_length=100)
    bairro: Optional[str] = Field(None, max_length=100)
    cidade_ibge: Optional[str] = Field(None, max_length=10)
    uf: Optional[str] = Field(None, max_length=2)
    indicador_ie: Optional[int] = Field(9, ge=1, le=9)
    inscricao_estadual: Optional[str] = Field(None, max_length=30)
    empresa_id: UUID

class ClienteCreate(ClienteBase):
    pass

# Para o UPDATE, o usuário altera apenas o que quiser. Liberdade total.
class ClienteUpdate(BaseModel):
    nome: Optional[str] = Field(None, max_length=150)
    telefone: Optional[str] = Field(None, max_length=20)
    email: Optional[str] = Field(None, max_length=255)
    cpf_cnpj: Optional[str] = Field(None, max_length=20)
    endereco: Optional[str] = None
    cep: Optional[str] = Field(None, max_length=12)
    logradouro: Optional[str] = Field(None, max_length=200)
    numero_endereco: Optional[str] = Field(None, max_length=30)
    complemento: Optional[str] = Field(None, max_length=100)
    bairro: Optional[str] = Field(None, max_length=100)
    cidade_ibge: Optional[str] = Field(None, max_length=10)
    uf: Optional[str] = Field(None, max_length=2)
    indicador_ie: Optional[int] = Field(None, ge=1, le=9)
    inscricao_estadual: Optional[str] = Field(None, max_length=30)

class ClienteResponse(ClienteBase):
    id: UUID

class ClientePaginatedResponse(BaseModel):
    items: list[ClienteResponse]
    total: int
    skip: int
    limit: int

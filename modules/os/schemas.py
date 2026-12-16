from pydantic import BaseModel, Field
from typing import Optional, Literal, List, Any, Dict
from uuid import UUID
from core.pagamento import FormaPagamento
from datetime import datetime

class OSCreate(BaseModel):
    cliente_id: UUID
    veiculo_id: UUID
    mecanico_responsavel_id: Optional[UUID] = None
    descricao_problema: Optional[str] = ""
    km_atual: Optional[int] = None
    empresa_id: UUID

class OSUpdate(BaseModel):
    mecanico_responsavel_id: Optional[UUID] = None
    descricao_problema: Optional[str] = None
    km_atual: Optional[int] = None
    status: Optional[Literal['ORCAMENTO', 'AGUARDANDO_PECA', 'EXECUCAO', 'FINALIZADO', 'PAGO', 'ORCAMENTO_RECUSADO']] = None
    forma_pagamento: FormaPagamento = None
    parcelas: Optional[int] = Field(default=None, ge=1, le=12)  # só cartão de crédito

class OSItemCreate(BaseModel):
    estoque_id: Optional[UUID] = None
    tipo: Literal['PECA', 'MAO_OBRA', 'TERCEIRIZADO']
    nome_item: str = Field(..., max_length=200)
    quantidade: int = Field(default=1, gt=0)
    custo_unitario: Optional[float] = Field(default=None, ge=0)
    venda_unitario: float = Field(default=0.0, ge=0)

class OSItemUpdate(BaseModel):
    tipo: Optional[Literal['PECA', 'MAO_OBRA', 'TERCEIRIZADO']] = None
    nome_item: Optional[str] = Field(None, max_length=200)
    quantidade: Optional[int] = Field(default=None, gt=0)
    custo_unitario: Optional[float] = Field(default=None, ge=0)
    venda_unitario: Optional[float] = Field(default=None, ge=0)


class OSDossieResponse(BaseModel):
    ordem: dict  # Vai conter os dados da OS + Join do Cliente, Veículo e Mecânico
    itens: List[dict] # Lista de peças e serviços
    empresa: dict # Dados da oficina (CNPJ, endereço, etc) para o cabeçalho

class OSListResponse(BaseModel):
    id: UUID
    numero: Optional[int] = None
    cliente_id: Optional[UUID] = None
    veiculo_id: Optional[UUID] = None
    km_atual: Optional[int] = None
    status: str
    data_abertura: Optional[str] = None
    etapa_alterada_em: Optional[str] = None
    mecanico_responsavel_id: Optional[UUID] = None
    total_geral: Optional[float] = 0
    descricao_problema: Optional[str] = None
    clientes: Optional[Dict[str, Any]] = None
    veiculos: Optional[Dict[str, Any]] = None

class OSPaginatedResponse(BaseModel):
    items: List[OSListResponse]
    total: int
    skip: int
    limit: int
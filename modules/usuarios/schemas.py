from pydantic import BaseModel, EmailStr, Field
from typing import Optional, Literal
from uuid import UUID

class UsuarioBase(BaseModel):
    nome: str = Field(..., max_length=100)
    email: EmailStr = Field(..., max_length=255)
    telefone: Optional[str] = None
    cargo: Literal['master', 'DONO', 'MECANICO', 'ATENDENTE', 'FINANCEIRO']
    ativo: bool = True
    salario_base: Optional[float] = 0.0
    comissao_servico_pct: Optional[float] = 0.0
    comissao_peca_pct: Optional[float] = 0.0
    vale_transporte: Optional[float] = 0.0
    vale_refeicao: Optional[float] = 0.0
    paga_hora_extra: Optional[bool] = False
    valor_hora_extra: Optional[float] = 0.0
    bate_ponto: Optional[bool] = None
    estrelas_media: Optional[float] = None
    total_avaliacoes: Optional[int] = 0

class UsuarioCreate(UsuarioBase):
    senha: str = Field(..., min_length=6)

class UsuarioUpdate(BaseModel):
    nome: Optional[str] = Field(None, max_length=100)
    email: Optional[EmailStr] = Field(None, max_length=255)
    telefone: Optional[str] = None
    cargo: Optional[Literal['master', 'DONO', 'MECANICO', 'ATENDENTE', 'FINANCEIRO']] = None
    ativo: Optional[bool] = None
    senha: Optional[str] = Field(None, min_length=6)  # Só preenche se for trocar
    salario_base: Optional[float] = None
    comissao_servico_pct: Optional[float] = None
    comissao_peca_pct: Optional[float] = None
    vale_transporte: Optional[float] = None
    vale_refeicao: Optional[float] = None
    paga_hora_extra: Optional[bool] = None
    valor_hora_extra: Optional[float] = None
    bate_ponto: Optional[bool] = None
    estrelas_media: Optional[float] = None
    total_avaliacoes: Optional[int] = None

class UsuarioEquipeResponse(BaseModel):
    """Nomes e cargos da equipe, para qualquer perfil da empresa. Sem salário/comissão/vales (RH)."""
    id: UUID
    nome: str
    email: Optional[str] = None
    telefone: Optional[str] = None
    cargo: str
    ativo: bool = True
    bate_ponto: bool = True
    empresa_id: Optional[UUID] = None
    estrelas_media: Optional[float] = None
    total_avaliacoes: Optional[int] = None

class UsuarioResponse(UsuarioBase):
    id: UUID
    empresa_id: Optional[UUID] = None
    onboarding_pendente: bool = False  # da empresa: oficina recém-cadastrada que ainda não respondeu o onboarding


class ConviteCreate(BaseModel):
    nome: str = Field(..., min_length=2, max_length=100)
    email: Optional[EmailStr] = Field(None, max_length=255)
    telefone: Optional[str] = None
    cargo: Literal['DONO', 'MECANICO', 'ATENDENTE', 'FINANCEIRO']  # master nunca é convidado por link

class ConviteAceitar(BaseModel):
    nome: str = Field(..., min_length=2, max_length=100)
    email: EmailStr = Field(..., max_length=255)
    senha: str = Field(..., min_length=6)

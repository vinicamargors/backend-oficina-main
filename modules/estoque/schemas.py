from pydantic import BaseModel, Field, field_validator
from typing import Optional, Literal
from uuid import UUID


def normalizar_categoria(valor: str) -> str:
    """Categoria é texto livre da oficina: sem espaços nas pontas, MAIÚSCULAS, 1–30 caracteres (coluna estoque.categoria é varchar(30))."""
    nome = " ".join(str(valor).split()).upper()
    if not 1 <= len(nome) <= 30:
        raise ValueError("A categoria precisa ter de 1 a 30 caracteres.")
    return nome


class EstoqueBase(BaseModel):
    nome: str = Field(..., max_length=200)
    categoria: str = 'PECAS'
    quantidade: int = Field(default=0, ge=0)
    custo: float = Field(default=0.0, ge=0.0)
    venda: float = Field(default=0.0, ge=0.0)
    minimo_alerta: int = Field(default=5, ge=0)
    codigo: Optional[str] = Field(None, max_length=50)
    ncm: Optional[str] = Field(None, max_length=8)
    cest: Optional[str] = Field(None, max_length=7)
    cfop_padrao: Optional[str] = Field(None, max_length=4)
    csosn_cst: Optional[str] = Field(None, max_length=4)
    origem: Optional[int] = Field(default=0, ge=0, le=8)
    unidade: Optional[str] = Field(default='UN', max_length=6)
    ean: Optional[str] = Field(None, max_length=14)
    ultima_nota_entrada_id: Optional[UUID] = None
    empresa_id: UUID

    _categoria = field_validator("categoria")(normalizar_categoria)

class EstoqueCreate(EstoqueBase):
    pass

class EstoqueUpdate(BaseModel):
    nome: Optional[str] = Field(None, max_length=200)
    categoria: Optional[str] = None
    quantidade: Optional[int] = Field(None, ge=0)
    custo: Optional[float] = Field(None, ge=0.0)
    venda: Optional[float] = Field(None, ge=0.0)
    minimo_alerta: Optional[int] = Field(None, ge=0)
    codigo: Optional[str] = Field(None, max_length=50)
    ncm: Optional[str] = Field(None, max_length=8)
    cest: Optional[str] = Field(None, max_length=7)
    cfop_padrao: Optional[str] = Field(None, max_length=4)
    csosn_cst: Optional[str] = Field(None, max_length=4)
    origem: Optional[int] = Field(None, ge=0, le=8)
    unidade: Optional[str] = Field(None, max_length=6)
    ean: Optional[str] = Field(None, max_length=14)

    @field_validator("categoria")
    @classmethod
    def _categoria(cls, v):
        return v if v is None else normalizar_categoria(v)

class EstoqueAjuste(BaseModel):
    tipo: Literal['entrada', 'saida']
    quantidade: int = Field(..., gt=0) # Tem que ser maior que zero

class EstoqueResponse(EstoqueBase):
    id: UUID

class EstoqueStats(BaseModel):
    total_itens: int
    estoque_baixo: int
    valor_total_custo: float
    valor_total_venda: float # Bônus de visão de negócio: quanto esse estoque vale no preço final

class CategoriaCreate(BaseModel):
    nome: str

    _nome = field_validator("nome")(normalizar_categoria)

class CategoriaResponse(BaseModel):
    nome: str

class EstoqueListResponse(BaseModel):
    itens: list[EstoqueResponse]
    stats: EstoqueStats

class EstoquePaginatedResponse(BaseModel):
    items: list[EstoqueResponse]
    total: int
    skip: int
    limit: int

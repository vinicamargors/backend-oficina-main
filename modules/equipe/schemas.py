from pydantic import BaseModel, EmailStr, Field, model_validator
from typing import Optional, Literal
from uuid import UUID
from datetime import date, datetime

# Escalas e Folgas
TipoEscala = Literal['FERIAS', 'FOLGA', 'ATESTADO', 'PLANTAO']

class EscalaFolgaBase(BaseModel):
    usuario_id: UUID
    tipo: TipoEscala
    data_inicio: date
    data_fim: date
    observacoes: Optional[str] = Field(None, max_length=500)

class EscalaFolgaCreate(EscalaFolgaBase):
    # Só na entrada: a resposta lê linhas antigas do banco e não pode quebrar por causa delas.
    @model_validator(mode="after")
    def _periodo_valido(self):
        if self.data_fim < self.data_inicio:
            raise ValueError("A data final não pode ser antes da data inicial.")
        return self

class EscalaFolgaResponse(EscalaFolgaBase):
    id: UUID
    empresa_id: UUID
    usuario_nome: Optional[str] = None
    created_at: Optional[datetime] = None


# Ponto Eletrônico
TipoPonto = Literal['ENTRADA', 'ALMOCO_SAIDA', 'ALMOCO_RETORNO', 'SAIDA']

class PontoEletronicoCreate(BaseModel):
    # Quem bate o ponto é o usuário do token e data/hora são do servidor: nada disso vem do cliente.
    tipo: TipoPonto
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)

class PontoEletronicoResponse(BaseModel):
    id: UUID
    empresa_id: UUID
    usuario_id: UUID
    usuario_nome: Optional[str] = None
    data: date
    hora: str
    tipo: TipoPonto
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    dentro_raio: bool
    distancia_metros: Optional[float] = None
    created_at: Optional[datetime] = None


# Avaliação Pública OS (NPS & 5 Estrelas em 3 categorias)
class AvaliacaoPublicaCreate(BaseModel):
    """O cliente manda só o token e as notas; empresa, mecânico, cliente e placa vêm da OS."""
    token: str
    nota_servico: Optional[int] = Field(None, ge=1, le=5)
    nota_atendimento: Optional[int] = Field(None, ge=1, le=5)
    nota_prazo: Optional[int] = Field(None, ge=1, le=5)
    nota: Optional[float] = Field(None, ge=1, le=5)
    comentario: Optional[str] = Field(None, max_length=1000)

    @model_validator(mode="after")
    def _validar_categorias_e_detalhes(self):
        cats = [self.nota_servico, self.nota_atendimento, self.nota_prazo]
        preenchidas = [c for c in cats if c is not None]
        if preenchidas and len(preenchidas) < 3:
            raise ValueError("Avalie as 3 categorias: Serviço, Atendimento e Prazo de entrega.")
        if not preenchidas and self.nota is None:
            raise ValueError("Informe a avaliação do serviço.")
        if preenchidas and any(c <= 2 for c in preenchidas) and not (self.comentario or "").strip():
            raise ValueError("Quando alguma nota for 1 ou 2, conte brevemente o que aconteceu para podermos melhorar.")
        return self

class AvaliacaoPublicaInfo(BaseModel):
    cliente_nome: str = ""
    veiculo_modelo: str
    veiculo_placa: str
    mecanico_nome: Optional[str] = None
    ja_avaliada: bool
    expirada: bool = False
    expira_em: Optional[datetime] = None

class LinkAvaliacaoResponse(BaseModel):
    token: str
    caminho: str  # relativo à origem do app: "/?modo=avaliar&token=..."
    expira_em: Optional[datetime] = None

class EnviarAvaliacaoRequest(BaseModel):
    canal: Literal["WHATSAPP", "EMAIL"]
    email_destino: Optional[EmailStr] = Field(None, max_length=255)

class EnviarAvaliacaoResponse(BaseModel):
    sucesso: bool
    canal: str
    caminho: str
    expira_em: datetime
    mensagem: str

class AvaliacaoOSResponse(BaseModel):
    id: UUID
    empresa_id: UUID
    os_id: UUID
    mecanico_id: Optional[UUID] = None
    mecanico_nome: Optional[str] = None
    cliente_nome: str
    veiculo_modelo: str
    veiculo_placa: str
    nota: float
    nota_servico: Optional[int] = None
    nota_atendimento: Optional[int] = None
    nota_prazo: Optional[int] = None
    comentario: Optional[str] = None
    data: Optional[date] = None
    created_at: Optional[datetime] = None


# Lançamento Automático da Folha no Contas a Pagar
class LancarFolhaInput(BaseModel):
    mes_referencia: str = Field(..., pattern=r"^(0[1-9]|1[0-2])/(20\d\d|21\d\d)$")  # MM/AAAA, ex.: "10/2026"
    data_vencimento: Optional[date] = None
    incluir_vales: bool = True
    descricao_custom: Optional[str] = None

class FolhaColaboradorPrevia(BaseModel):
    usuario_id: UUID
    nome: str
    cargo: Optional[str] = None
    salario_base: float
    vale_transporte: float
    vale_refeicao: float
    comissao_servico_pct: float
    comissao_peca_pct: float
    comissao_servico: float
    comissao_peca: float
    total_comissoes: float
    horas_extras: float
    valor_horas_extras: float
    total_liquido: float

class FolhaPreviaResponse(BaseModel):
    mes_referencia: str
    total_funcionarios: int
    valor_total_folha: float
    colaboradores: list[FolhaColaboradorPrevia]

class LancarFolhaResponse(BaseModel):
    sucesso: bool
    total_funcionarios: int
    valor_total_folha: float
    transacao_id: UUID
    mensagem: str


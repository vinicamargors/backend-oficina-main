from pydantic import BaseModel
from typing import List, Dict, Optional, Any

class ItemCriticoResponse(BaseModel):
    id: str
    nome: str
    quantidade: int
    minimo_alerta: Optional[int] = 5
    categoria: Optional[str] = None

class UltimaOSResponse(BaseModel):
    id: str
    status: str
    data_abertura: Optional[str] = None
    total_geral: Optional[float] = 0
    descricao_problema: Optional[str] = None
    clientes: Optional[Dict[str, Any]] = None # nome, telefone
    veiculos: Optional[Dict[str, Any]] = None # placa, modelo

class CargaMecanicoResponse(BaseModel):
    usuario_id: Optional[str] = None  # null = "Sem mecânico"
    nome: str
    total: int
    por_status: Dict[str, int]
    de_folga_hoje: bool = False

class LotacaoResponse(BaseModel):
    no_patio: int
    agendados_hoje: int
    chegaram_hoje: int
    vagas_ocupadas_agora: int
    vagas_total: int

class DashboardOperacionalResponse(BaseModel):
    total_abertas: int
    estoque_critico_count: int
    status_counts: Dict[str, int]
    ultimas_os: List[UltimaOSResponse]
    itens_criticos: List[ItemCriticoResponse]
    carga_por_mecanico: List[CargaMecanicoResponse] = []
    lotacao: LotacaoResponse
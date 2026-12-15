import re
from datetime import date, datetime
from typing import Literal, Optional
from uuid import UUID

from core.security import limpar_telefone
from core.tempo import FUSO_BR
from pydantic import BaseModel, Field, field_validator, model_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _aware(dt: datetime) -> datetime:
    """Sem fuso = Brasília (mesma regra do service), para comparar início e fim sem depender do relógio da máquina."""
    return dt.replace(tzinfo=FUSO_BR) if dt.tzinfo is None else dt


def _placa(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = re.sub(r"[^A-Za-z0-9]", "", v).upper()
    if not v:
        return None
    if len(v) != 7:
        raise ValueError("A placa deve ter 7 caracteres.")
    return v


class DiaGrade(BaseModel):
    ativo: bool
    inicio: Optional[str] = None
    fim: Optional[str] = None
    almoco_inicio: Optional[str] = None
    almoco_fim: Optional[str] = None

    @field_validator("inicio", "fim", "almoco_inicio", "almoco_fim")
    @classmethod
    def _hhmm(cls, v):
        if v is not None and not _HHMM.match(v):
            raise ValueError("Horário inválido, use HH:MM.")
        return v

    @model_validator(mode="after")
    def _coerente(self):
        if self.ativo and not (self.inicio and self.fim and self.inicio < self.fim):
            raise ValueError("Dia aberto precisa de início antes do fim.")
        if bool(self.almoco_inicio) != bool(self.almoco_fim):
            raise ValueError("Informe o início e o fim do almoço.")
        if self.almoco_inicio and not (
            self.inicio and self.fim and self.inicio <= self.almoco_inicio < self.almoco_fim <= self.fim
        ):
            raise ValueError("O almoço deve ficar dentro do expediente.")
        return self


class ConfigUpdate(BaseModel):
    vagas: Optional[int] = Field(None, ge=1, le=50)
    grade_semanal: Optional[dict[str, DiaGrade]] = None
    exibir_sabado: Optional[bool] = None
    exibir_domingo: Optional[bool] = None
    antecedencia_min_horas: Optional[int] = Field(None, ge=0, le=720)
    janela_max_dias: Optional[int] = Field(None, ge=1, le=365)
    trabalhar_feriados: Optional[bool] = None
    link_publico_ativo: Optional[bool] = None
    slug_publico: Optional[str] = Field(None, pattern=r"^[a-z0-9-]{3,60}$")
    mensagem_confirmacao: Optional[str] = Field(None, max_length=500)

    @field_validator("grade_semanal")
    @classmethod
    def _dias(cls, v):
        if v is not None and set(v) != {"0", "1", "2", "3", "4", "5", "6"}:
            raise ValueError("A grade semanal precisa dos dias 0 a 6.")
        return v


class TipoCreate(BaseModel):
    nome: str = Field(..., min_length=2, max_length=60)
    duracao_min: int = Field(..., ge=15, le=1440)
    ordem: int = Field(0, ge=0, le=1000)


class TipoUpdate(BaseModel):
    nome: Optional[str] = Field(None, min_length=2, max_length=60)
    duracao_min: Optional[int] = Field(None, ge=15, le=1440)
    ordem: Optional[int] = Field(None, ge=0, le=1000)
    ativo: Optional[bool] = None


class EventoCreate(BaseModel):
    tipo: Literal["CHEGADA", "RESERVA", "BLOQUEIO", "ABERTURA"]
    inicio: datetime
    fim: Optional[datetime] = None
    tipo_atendimento_id: Optional[UUID] = None
    cliente_nome: Optional[str] = Field(None, max_length=120)
    carro: Optional[str] = Field(None, max_length=120)
    problema: Optional[str] = Field(None, max_length=500)
    telefone: Optional[str] = Field(None, max_length=30)
    placa: Optional[str] = None
    mecanico_id: Optional[UUID] = None
    os_id: Optional[UUID] = None
    motivo: Optional[str] = Field(None, max_length=300)
    forcar: bool = False

    _norm_placa = field_validator("placa")(lambda cls, v: _placa(v))

    @model_validator(mode="after")
    def _exigencias(self):
        faltando = []
        if self.tipo == "CHEGADA":
            faltando = [c for c in ("cliente_nome", "carro", "problema") if not (getattr(self, c) or "").strip()]
        elif self.tipo == "RESERVA":
            faltando = [c for c in ("os_id", "fim") if getattr(self, c) is None]
        elif self.fim is None:
            faltando = ["fim"]
        if faltando:
            raise ValueError(f"Campos obrigatórios para {self.tipo}: {', '.join(faltando)}.")
        if self.fim is not None and _aware(self.fim) <= _aware(self.inicio):
            raise ValueError("O fim deve ser depois do início.")
        return self


class EventoUpdate(BaseModel):
    inicio: Optional[datetime] = None
    fim: Optional[datetime] = None
    status: Optional[Literal["CONFIRMADO", "CHEGOU", "CANCELADO", "NAO_COMPARECEU", "REVOGADO"]] = None
    cliente_nome: Optional[str] = Field(None, max_length=120)
    carro: Optional[str] = Field(None, max_length=120)
    problema: Optional[str] = Field(None, max_length=500)
    telefone: Optional[str] = Field(None, max_length=30)
    placa: Optional[str] = None
    mecanico_id: Optional[UUID] = None
    tipo_atendimento_id: Optional[UUID] = None
    motivo: Optional[str] = Field(None, max_length=300)
    liberar_agora: bool = False  # fim = relógio do servidor (se ainda não começou, cancela)
    forcar: bool = False

    _norm_placa = field_validator("placa")(lambda cls, v: _placa(v))

    @model_validator(mode="after")
    def _periodo(self):
        if self.inicio and self.fim and _aware(self.fim) <= _aware(self.inicio):
            raise ValueError("O fim deve ser depois do início.")
        return self


class ChegouRequest(BaseModel):
    telefone: str
    placa: str
    ocupar_vaga: Literal["FIM_DO_DIA", "MAIS_1_DIA", "NAO"] = "NAO"

    @field_validator("telefone")
    @classmethod
    def _telefone(cls, v):
        v = limpar_telefone(v)
        if not 10 <= len(v) <= 20:
            raise ValueError("Informe o telefone do cliente com DDD (mínimo 10 dígitos).")
        return v

    @field_validator("placa")
    @classmethod
    def _placa_obrigatoria(cls, v):  # os 7 caracteres são conferidos em normalizar_placa (veículos)
        if not v.strip():
            raise ValueError("Informe a placa do carro.")
        return v


class TvParearRequest(BaseModel):
    codigo: str = Field(..., pattern=r"^[0-9]{4}$")


class TvRevogarRequest(BaseModel):
    sessao_id: Optional[UUID] = None  # sem id: desconecta todas as TVs da oficina


class AgendarPublicoRequest(BaseModel):
    tipo_id: Optional[UUID] = None
    data: date
    hora: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    cliente_nome: str = Field(..., min_length=2, max_length=120)
    telefone: str
    carro: str = Field(..., min_length=2, max_length=120)
    problema: str = Field(..., min_length=3, max_length=500)
    placa: Optional[str] = None

    _norm_placa = field_validator("placa")(lambda cls, v: _placa(v))

    @field_validator("cliente_nome", "carro", "problema")
    @classmethod
    def _sem_espacos(cls, v):
        v = v.strip()
        if len(v) < 2:
            raise ValueError("Preencha o campo.")
        return v

    @field_validator("telefone")
    @classmethod
    def _telefone(cls, v):
        v = limpar_telefone(v)
        if not 10 <= len(v) <= 13:
            raise ValueError("Informe o WhatsApp com DDD.")
        return v

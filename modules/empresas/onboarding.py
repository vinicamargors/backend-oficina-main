"""Onboarding em botões: grava as respostas da oficina nova nas configurações normais e semeia o preset do ramo."""
import re
import unicodedata
from typing import Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from core.database import supabase
from modules.agenda import service as agenda
from modules.agenda.schemas import ConfigUpdate

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
TIPOS_OFICINA = ("MECANICA", "FUNILARIA", "ESTETICA", "ELETRICA", "VARIAS")

# Revisados no plano (Tarefa 21): nome e duração (min) dos tipos de atendimento; categorias de estoque em maiúsculas.
PRESETS: dict[str, dict] = {
    "MECANICA": {"tipos": [("Atendimento", 60), ("Diagnóstico", 30), ("Revisão", 120)], "categorias": []},
    "FUNILARIA": {"tipos": [("Orçamento de funilaria", 30), ("Martelinho", 120)], "categorias": ["TINTAS", "FUNILARIA"]},
    "ESTETICA": {"tipos": [("Avaliação", 30), ("Lavagem detalhada", 120), ("Polimento", 240)], "categorias": ["PRODUTOS DE ESTÉTICA"]},
    "ELETRICA": {"tipos": [("Diagnóstico elétrico", 60), ("Instalação de acessório", 120)], "categorias": ["ELÉTRICA"]},
}
_DIAS_ABERTOS = {"SEG_SEX": {1, 2, 3, 4, 5}, "SEG_SAB": {1, 2, 3, 4, 5, 6}, "TODOS": {0, 1, 2, 3, 4, 5, 6}}


class Faixa(BaseModel):
    inicio: str
    fim: str

    @field_validator("inicio", "fim")
    @classmethod
    def _hhmm(cls, v):
        if not _HHMM.match(v):
            raise ValueError("Horário inválido, use HH:MM.")
        return v

    @model_validator(mode="after")
    def _ordem(self):
        if self.inicio >= self.fim:
            raise ValueError("O início precisa ser antes do fim.")
        return self


class OnboardingRespostas(BaseModel):
    """Tudo é opcional: cada pergunta pode ser pulada e a oficina fica com o padrão."""
    tipo_oficina: Optional[Literal["MECANICA", "FUNILARIA", "ESTETICA", "ELETRICA", "VARIAS"]] = None
    vagas: Optional[int] = Field(None, ge=1, le=50)
    dias: Optional[Literal["SEG_SEX", "SEG_SAB", "TODOS"]] = None
    horario: Optional[Faixa] = None
    almoco: Optional[Faixa] = None  # enviado como null = "sem almoço"; omitido = não mexe
    trabalhar_feriados: Optional[bool] = None
    link_publico: Optional[bool] = None


def tipos_e_categorias(tipo_oficina: str) -> tuple[list[tuple[str, int]], list[str]]:
    ramos = list(PRESETS) if tipo_oficina == "VARIAS" else [tipo_oficina]
    tipos, categorias = [], []
    for r in ramos:
        tipos += [t for t in PRESETS[r]["tipos"] if t[0].lower() not in {n.lower() for n, _ in tipos}]
        categorias += [c for c in PRESETS[r]["categorias"] if c not in categorias]
    return tipos, categorias


def gerar_slug(nome: str) -> str:
    base = unicodedata.normalize("NFD", nome).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:56].strip("-")
    return base if len(base) >= 3 else "oficina"


def _slug_livre(nome: str) -> str:
    base = gerar_slug(nome)
    n, candidato = 1, base
    while supabase.table("agenda_configuracoes").select("empresa_id").eq("slug_publico", candidato).execute().data:
        n += 1
        candidato = f"{base}-{n}"
    return candidato


def _grade(atual: dict, r: OnboardingRespostas) -> Optional[dict]:
    """Nova grade semanal a partir das respostas, mantendo o que não foi respondido. None = nada a mudar."""
    if r.dias is None and r.horario is None and "almoco" not in r.model_fields_set:
        return None
    abertos = _DIAS_ABERTOS[r.dias] if r.dias else {int(d) for d, v in atual.items() if v.get("ativo")}
    nova = {}
    for d in range(7):
        antigo = atual.get(str(d), {})
        if d not in abertos:
            nova[str(d)] = {**antigo, "ativo": False}
            continue
        inicio = r.horario.inicio if r.horario else antigo.get("inicio") or "08:00"
        fim = r.horario.fim if r.horario else antigo.get("fim") or "18:00"
        if "almoco" in r.model_fields_set:
            al = (r.almoco.inicio, r.almoco.fim) if r.almoco else (None, None)
        else:
            al = (antigo.get("almoco_inicio"), antigo.get("almoco_fim"))
        nova[str(d)] = {"ativo": True, "inicio": inicio, "fim": fim, "almoco_inicio": al[0], "almoco_fim": al[1]}
    return nova


def _semear(empresa_id: str, tipo_oficina: str) -> None:
    tipos, categorias = tipos_e_categorias(tipo_oficina)
    existentes = supabase.table("agenda_tipos_atendimento").select("nome, ordem").eq("empresa_id", empresa_id).execute().data or []
    nomes = {t["nome"].lower() for t in existentes}
    ordem = max([t["ordem"] for t in existentes], default=-1) + 1
    for nome, duracao in tipos:
        if nome.lower() in nomes:
            continue
        supabase.table("agenda_tipos_atendimento").insert({"empresa_id": empresa_id, "nome": nome, "duracao_min": duracao, "ordem": ordem}).execute()
        ordem += 1
    ja = {c["nome"] for c in (supabase.table("categorias_estoque").select("nome").eq("empresa_id", empresa_id).execute().data or [])}
    for nome in categorias:
        if nome not in ja:
            supabase.table("categorias_estoque").insert({"empresa_id": empresa_id, "nome": nome}).execute()


def aplicar(empresa_id: str, r: OnboardingRespostas) -> dict:
    empresa = (supabase.table("empresas").select("nome_fantasia, onboarding_pendente").eq("id", empresa_id).execute().data or [None])[0]
    if not empresa:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    if not empresa.get("onboarding_pendente"):
        return {"concluido": True, "ja_concluido": True}  # oficina existente (ou repetição): nada é regravado

    config = agenda.obter_config(empresa_id)
    campos: dict = {}
    if r.vagas is not None:
        campos["vagas"] = r.vagas
    grade = _grade(config["grade_semanal"], r)
    if grade is not None:
        campos["grade_semanal"] = grade
        if r.dias:
            campos["exibir_sabado"] = 6 in _DIAS_ABERTOS[r.dias]
            campos["exibir_domingo"] = 0 in _DIAS_ABERTOS[r.dias]
    if r.trabalhar_feriados is not None:
        campos["trabalhar_feriados"] = r.trabalhar_feriados
    if r.link_publico:
        campos["link_publico_ativo"] = True
        if not config.get("slug_publico"):
            campos["slug_publico"] = _slug_livre(empresa["nome_fantasia"])
    if campos:
        try:
            config = agenda.atualizar_config(empresa_id, ConfigUpdate(**campos))
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=e.errors()[0]["msg"])
    if r.tipo_oficina:
        supabase.table("configuracoes_empresa").update({"tipo_oficina": r.tipo_oficina}).eq("empresa_id", empresa_id).execute()
        _semear(empresa_id, r.tipo_oficina)
    supabase.table("empresas").update({"onboarding_pendente": False}).eq("id", empresa_id).execute()
    return {"concluido": True, "link_publico_ativo": config["link_publico_ativo"], "slug_publico": config["slug_publico"]}

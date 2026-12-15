"""Modo TV: link por token (só o hash fica no banco) e payload montado em lista branca, sem financeiro nem contato."""
import hashlib
import os
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import HTTPException

from core.database import supabase
from core.tempo import FUSO_BR, agora_br
from .service import obter_config

ETAPAS = ["ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO"]
_ATIVOS = {"CONFIRMADO", "CHEGOU"}
_EXPIRADO = "Link da TV expirado. Gere um novo na Agenda."


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def primeiro_nome(nome: Optional[str]) -> Optional[str]:
    partes = (nome or "").split()
    return partes[0] if partes else None


def gerar_token(empresa_id: str) -> dict:
    obter_config(empresa_id)  # garante a linha da configuração
    token = secrets.token_urlsafe(32)
    supabase.table("agenda_configuracoes").update({"tv_token_hash": _hash(token), "tv_ativo": True}).eq("empresa_id", empresa_id).execute()
    base = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    return {"url": f"{base}/?modo=tv&token={token}"}


def revogar_token(empresa_id: str) -> dict:
    supabase.table("agenda_configuracoes").update({"tv_token_hash": None, "tv_ativo": False}).eq("empresa_id", empresa_id).execute()
    return {"ok": True}


def _dt(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _por_id(tabela: str, cols: str, ids: set, empresa_id: str) -> dict:
    ids = {str(i) for i in ids if i}
    if not ids:
        return {}
    rows = supabase.table(tabela).select(cols).eq("empresa_id", empresa_id).in_("id", sorted(ids)).execute().data or []
    return {str(r["id"]): r for r in rows}


def _chegada(e: dict) -> dict:
    return {"inicio": e["inicio"], "cliente_primeiro_nome": primeiro_nome(e.get("cliente_nome")), "carro": e.get("carro"),
            "problema": e.get("problema"), "placa": e.get("placa"), "status": e["status"], "origem": e.get("origem") or "OFICINA"}


def payload(token: str) -> dict:
    cfgs = (supabase.table("agenda_configuracoes").select("empresa_id, vagas, tv_ativo")
            .eq("tv_token_hash", _hash(token)).execute().data or [])
    if not cfgs or not cfgs[0].get("tv_ativo"):
        raise HTTPException(status_code=404, detail=_EXPIRADO)
    cfg = cfgs[0]
    empresa_id = str(cfg["empresa_id"])
    emp = supabase.table("empresas").select("nome_fantasia, ativo").eq("id", empresa_id).execute().data or []
    if not emp or not emp[0].get("ativo"):
        raise HTTPException(status_code=404, detail=_EXPIRADO)

    agora = agora_br()
    hoje = agora.astimezone(FUSO_BR).date()
    ini = datetime.combine(hoje, datetime.min.time(), FUSO_BR)
    fim = ini + timedelta(days=7)

    oss = (supabase.table("ordens_servico").select("id, numero, status, cliente_id, veiculo_id, mecanico_responsavel_id, data_abertura")
           .eq("empresa_id", empresa_id).in_("status", ETAPAS).order("data_abertura").execute().data or [])
    clientes = _por_id("clientes", "id, nome", {o.get("cliente_id") for o in oss}, empresa_id)
    veiculos = _por_id("veiculos", "id, placa, modelo", {o.get("veiculo_id") for o in oss}, empresa_id)
    mecs = _por_id("usuarios", "id, nome", {o.get("mecanico_responsavel_id") for o in oss}, empresa_id)
    patio = {s: [] for s in ETAPAS}
    for o in oss:
        v = veiculos.get(str(o.get("veiculo_id")), {})
        patio[o["status"]].append({
            "numero": o.get("numero"), "placa": v.get("placa"), "modelo": v.get("modelo"),
            "cliente_primeiro_nome": primeiro_nome(clientes.get(str(o.get("cliente_id")), {}).get("nome")),
            "mecanico_nome": primeiro_nome(mecs.get(str(o.get("mecanico_responsavel_id")), {}).get("nome")),
            "desde": o.get("data_abertura"),
        })

    eventos = (supabase.table("agenda_eventos").select("tipo, inicio, fim, status, origem, cliente_nome, carro, problema, placa, created_at")
               .eq("empresa_id", empresa_id).lt("inicio", fim.isoformat()).gt("fim", ini.isoformat()).order("inicio").execute().data or [])
    ativos = [e for e in eventos if e["status"] in _ATIVOS]
    ocupadas = sum(1 for e in ativos if e["tipo"] in ("CHEGADA", "RESERVA") and _dt(e["inicio"]) <= agora < _dt(e["fim"]))
    chegadas = [e for e in ativos if e["tipo"] == "CHEGADA"]
    dia_de = lambda e: _dt(e["inicio"]).astimezone(FUSO_BR).date()
    semana = [{"dia": (hoje + timedelta(days=i)).isoformat(),
               "chegadas": [_chegada(e) for e in chegadas if dia_de(e) == hoje + timedelta(days=i)]} for i in range(1, 7)]
    corte = agora - timedelta(hours=6)
    novos = [_chegada(e) for e in chegadas if e.get("origem") == "LINK_PUBLICO" and e.get("created_at") and _dt(e["created_at"]) >= corte]

    return {
        "oficina": {"nome": emp[0]["nome_fantasia"]},
        "agora": agora.isoformat(),
        "vagas": {"ocupadas": ocupadas, "total": cfg["vagas"]},
        "patio": patio,
        "hoje": [_chegada(e) for e in chegadas if dia_de(e) == hoje],
        "semana": semana,
        "novos": novos,
    }

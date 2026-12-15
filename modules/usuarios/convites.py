"""Convite de equipe por link aleatório: uso único, 72 h. O token só existe no link; no banco fica o hash."""
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from core.database import supabase
from core.security import limpar_telefone
from .schemas import ConviteAceitar, ConviteCreate, UsuarioCreate
from .service import _garantir_telefone_unico, criar_usuario

VALIDADE_HORAS = 72
_INVALIDO = "Convite inválido, vencido ou já utilizado. Peça um novo link à gestão da oficina."


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def gerar_convite(empresa_id: str, dados: ConviteCreate, criado_por: str) -> dict:
    tel = limpar_telefone(dados.telefone) or None
    _garantir_telefone_unico(tel, empresa_id)
    token = secrets.token_urlsafe(32)
    expira = _agora() + timedelta(hours=VALIDADE_HORAS)
    supabase.table("convites_equipe").insert({
        "empresa_id": empresa_id, "token_hash": _hash(token), "cargo": dados.cargo,
        "nome": dados.nome.strip(), "email": dados.email, "telefone": tel,
        "criado_por": criado_por, "expira_em": expira.isoformat(),
    }).execute()
    base = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    caminho = f"/?modo=convite&token={token}"
    return {"url": f"{base}{caminho}", "expira_em": expira.isoformat()}


def _buscar_valido(token: str) -> dict:
    # 404 igual para inexistente, vencido ou usado: não revela qual é o caso
    rows = (supabase.table("convites_equipe").select("*").eq("token_hash", _hash(token))
            .is_("usado_em", "null").gt("expira_em", _agora().isoformat()).execute().data or [])
    if not rows:
        raise HTTPException(status_code=404, detail=_INVALIDO)
    return rows[0]


def obter_convite(token: str) -> dict:
    c = _buscar_valido(token)
    emp = supabase.table("empresas").select("nome_fantasia").eq("id", c["empresa_id"]).execute().data or [{}]
    return {"oficina": emp[0].get("nome_fantasia") or "", "cargo": c["cargo"], "nome": c["nome"],
            "email": c.get("email") or "", "telefone": c.get("telefone") or "", "expira_em": c["expira_em"]}


def aceitar_convite(token: str, dados: ConviteAceitar) -> dict:
    c = _buscar_valido(token)
    # Reserva atômica: só uma requisição consegue marcar o convite como usado
    reservado = (supabase.table("convites_equipe").update({"usado_em": _agora().isoformat()})
                 .eq("id", c["id"]).is_("usado_em", "null").execute().data or [])
    if not reservado:
        raise HTTPException(status_code=404, detail=_INVALIDO)
    try:
        # Cargo, oficina e telefone vêm do convite, nunca do navegador
        criar_usuario(UsuarioCreate(nome=dados.nome.strip(), email=dados.email, telefone=c.get("telefone"),
                                    cargo=c["cargo"], senha=dados.senha), c["empresa_id"])
    except Exception:
        supabase.table("convites_equipe").update({"usado_em": None}).eq("id", c["id"]).execute()
        raise
    return {"email": dados.email}

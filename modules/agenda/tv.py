"""Modo TV por pareamento: a TV pede um código de 4 dígitos, alguém logado o digita e a sessão passa a ser da oficina.
O token da TV nunca é guardado (só o hash). O payload é montado em lista branca, sem financeiro nem contato."""
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import HTTPException

from core.database import supabase
from core.tempo import FUSO_BR, agora_br

PERIODO_DIAS = 7
ETAPAS = ["ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO"]
_ATIVOS = {"CONFIRMADO", "CHEGOU"}
_VALIDADE_CODIGO = timedelta(minutes=10)
_DESCONECTADA = "Esta TV foi desconectada. Abra /tv para gerar um novo código."
_CODIGO_INVALIDO = "Código não encontrado ou expirado. Confira o código na tela da TV."
_T = "agenda_tv_sessoes"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def primeiro_nome(nome: Optional[str]) -> Optional[str]:
    partes = (nome or "").split()
    return partes[0] if partes else None


def _dt(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))


# ---------- pareamento ----------

def novo_pareamento() -> dict:
    agora = agora_br()
    # pedidos de código abandonados não acumulam: some o que expirou há mais de 1 h e nunca foi pareado
    pendentes = supabase.table(_T).select("id, codigo_expira, empresa_id").lt("codigo_expira", agora.isoformat()).execute().data or []
    velhos = [p["id"] for p in pendentes if not p.get("empresa_id") and _dt(p["codigo_expira"]) < agora - timedelta(hours=1)]
    if velhos:
        supabase.table(_T).delete().in_("id", velhos).execute()
    ativos = {p["codigo"] for p in (supabase.table(_T).select("codigo, empresa_id").gt("codigo_expira", agora.isoformat()).execute().data or [])
              if not p.get("empresa_id")}
    codigo = next(c for c in (f"{secrets.randbelow(10_000):04d}" for _ in range(50)) if c not in ativos)
    token = secrets.token_urlsafe(32)
    expira = agora + _VALIDADE_CODIGO
    supabase.table(_T).insert({"token_hash": _hash(token), "codigo": codigo, "codigo_expira": expira.isoformat()}).execute()
    return {"codigo": codigo, "token": token, "expira_em": expira.isoformat()}


def parear(empresa_id: str, usuario: dict, codigo: str) -> dict:
    agora = agora_br()
    achadas = [s for s in (supabase.table(_T).select("id, empresa_id, codigo_expira, revogado_em").eq("codigo", codigo).execute().data or [])
               if not s.get("empresa_id") and not s.get("revogado_em") and s.get("codigo_expira") and _dt(s["codigo_expira"]) > agora]
    if not achadas:
        raise HTTPException(status_code=404, detail=_CODIGO_INVALIDO)
    sid = achadas[0]["id"]
    supabase.table(_T).update({"empresa_id": empresa_id, "pareado_por": usuario.get("id"), "pareado_em": agora.isoformat(),
                               "codigo": None, "codigo_expira": None}).eq("id", sid).execute()
    return {"id": sid}


def listar_sessoes(empresa_id: str) -> list[dict]:
    rows = supabase.table(_T).select("id, pareado_em, ultimo_acesso, revogado_em").eq("empresa_id", empresa_id).order("pareado_em").execute().data or []
    return [{"id": r["id"], "pareado_em": r.get("pareado_em"), "ultimo_acesso": r.get("ultimo_acesso")} for r in rows if not r.get("revogado_em")]


def revogar(empresa_id: str, sessao_id: Optional[str]) -> dict:
    q = supabase.table(_T).update({"revogado_em": agora_br().isoformat()}).eq("empresa_id", empresa_id)
    if sessao_id:
        q = q.eq("id", sessao_id)
    q.execute()
    return {"sessoes": listar_sessoes(empresa_id)}


def sessao(token: str) -> dict:
    """O que a TV vê: aguardando o código ou o painel. 404 = desconectada; 410 = código venceu sem parear."""
    rows = supabase.table(_T).select("id, empresa_id, codigo, codigo_expira, revogado_em").eq("token_hash", _hash(token or "")).execute().data or []
    if not rows or rows[0].get("revogado_em"):
        raise HTTPException(status_code=404, detail=_DESCONECTADA)
    s = rows[0]
    agora = agora_br()
    if not s.get("empresa_id"):
        if not s.get("codigo_expira") or _dt(s["codigo_expira"]) <= agora:
            raise HTTPException(status_code=410, detail="O código venceu. Gerando outro…")
        return {"estado": "PENDENTE", "codigo": s["codigo"], "expira_em": s["codigo_expira"]}
    emp = supabase.table("empresas").select("ativo").eq("id", str(s["empresa_id"])).execute().data or []
    if not emp or not emp[0].get("ativo"):
        raise HTTPException(status_code=404, detail=_DESCONECTADA)
    supabase.table(_T).update({"ultimo_acesso": agora.isoformat()}).eq("id", s["id"]).execute()
    return {"estado": "CONECTADA", "dados": payload(str(s["empresa_id"]))}


# ---------- painel ----------

def _por_id(tabela: str, cols: str, ids: set, empresa_id: str) -> dict:
    ids = {str(i) for i in ids if i}
    if not ids:
        return {}
    rows = supabase.table(tabela).select(cols).eq("empresa_id", empresa_id).in_("id", sorted(ids)).execute().data or []
    return {str(r["id"]): r for r in rows}


def _chegada(e: dict) -> dict:
    return {"inicio": e["inicio"], "cliente_primeiro_nome": primeiro_nome(e.get("cliente_nome")), "carro": e.get("carro"),
            "problema": e.get("problema"), "placa": e.get("placa"), "status": e["status"], "origem": e.get("origem") or "OFICINA"}


def payload(empresa_id: str) -> dict:
    cfg = (supabase.table("agenda_configuracoes").select("vagas").eq("empresa_id", empresa_id).execute().data or [{"vagas": 1}])[0]
    emp = supabase.table("empresas").select("nome_fantasia").eq("id", empresa_id).execute().data or [{}]

    agora = agora_br()
    hoje = agora.astimezone(FUSO_BR).date()
    ini = datetime.combine(hoje, datetime.min.time(), FUSO_BR)
    fim = ini + timedelta(days=7)

    oss = (supabase.table("ordens_servico").select("id, numero, status, cliente_id, veiculo_id, mecanico_responsavel_id, data_abertura, etapa_alterada_em")
           .eq("empresa_id", empresa_id).in_("status", ETAPAS)
           # mesma regra do Radar no padrão: OS abertas nos últimos 7 dias (hoje e os 6 anteriores)
           .gte("data_abertura", (ini - timedelta(days=PERIODO_DIAS - 1)).isoformat())
           .order("data_abertura").execute().data or [])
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
            "desde": o.get("etapa_alterada_em") or o.get("data_abertura"),  # parada há X na etapa atual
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
        "oficina": {"nome": emp[0].get("nome_fantasia")},
        "agora": agora.isoformat(),
        "vagas": {"ocupadas": ocupadas, "total": cfg["vagas"]},
        "patio": patio,
        "hoje": [_chegada(e) for e in chegadas if dia_de(e) == hoje],
        "semana": semana,
        "novos": novos,
    }

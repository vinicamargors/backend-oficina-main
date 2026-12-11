"""Regras centrais de planos, catálogo parametrizado e limites da assinatura."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from fastapi import Depends, HTTPException
from core.database import supabase
from core.security import validar_passaporte

PLANO_PADRAO = "basico"

_PLANOS_FALLBACK: dict[str, dict[str, Any]] = {
    "basico": {
        "slug": "basico",
        "nome": "Básico",
        "valor_mensal": 49.99,
        "valor_anual": 499.90,
        "dias_gratis": 30,
        "dias_carencia": 5,
        "max_funcionarios": 5,
        "max_notas_mes": 0,
        "max_os_mes": None,
        "recursos": {"emissao_nfe": False, "bot_whatsapp": False, "ia_audio": False, "bi_financeiro": True, "ponto_gps": True},
    },
    "pro": {
        "slug": "pro",
        "nome": "PRO",
        "valor_mensal": 129.99,
        "valor_anual": 1299.90,
        "dias_gratis": 30,
        "dias_carencia": 5,
        "max_funcionarios": 15,
        "max_notas_mes": 50,
        "max_os_mes": None,
        "recursos": {"emissao_nfe": True, "bot_whatsapp": True, "ia_audio": False, "bi_financeiro": True, "ponto_gps": True},
    },
    "ultra": {
        "slug": "ultra",
        "nome": "ULTRA",
        "valor_mensal": 219.99,
        "valor_anual": 2199.90,
        "dias_gratis": 30,
        "dias_carencia": 5,
        "max_funcionarios": None,
        "max_notas_mes": 200,
        "max_os_mes": None,
        "recursos": {"emissao_nfe": True, "bot_whatsapp": True, "ia_audio": True, "bi_financeiro": True, "ponto_gps": True},
    },
    "fundador": {
        "slug": "fundador",
        "nome": "Fundador / Parceiro",
        "valor_mensal": 0.0,
        "valor_anual": 0.0,
        "dias_gratis": 0,
        "dias_carencia": 30,
        "max_funcionarios": None,
        "max_notas_mes": None,
        "max_os_mes": None,
        "recursos": {"emissao_nfe": True, "bot_whatsapp": True, "ia_audio": True, "bi_financeiro": True, "ponto_gps": True},
    },
}


def planos_das_empresas(empresa_ids: list) -> dict:
    """{empresa_id: plano}. Oficina sem assinatura conta como plano padrão."""
    if not empresa_ids:
        return {}
    linhas = supabase.table("assinaturas").select("empresa_id, plano").in_("empresa_id", empresa_ids).execute().data or []
    return {l["empresa_id"]: l["plano"] for l in linhas}


def com_plano(empresas: list) -> list:
    """Devolve as mesmas empresas com o campo `plano` preenchido a partir de `assinaturas`."""
    planos = planos_das_empresas([e["id"] for e in empresas])
    return [{**e, "plano": planos.get(e["id"], PLANO_PADRAO)} for e in empresas]


def gravar_plano(empresa_id: str, plano: str = PLANO_PADRAO) -> None:
    """Cria a assinatura da oficina ou troca o plano. Não mexe no resto (status, valores)."""
    payload: dict[str, Any] = {"plano": plano}
    try:
        plano_row = obter_plano_por_slug(plano)
    except Exception:
        plano_row = None
    if plano_row and plano_row.get("id"):
        payload["plano_id"] = plano_row["id"]
    existente = supabase.table("assinaturas").select("id").eq("empresa_id", empresa_id).execute().data
    if existente:
        supabase.table("assinaturas").update(payload).eq("empresa_id", empresa_id).execute()
    else:
        supabase.table("assinaturas").insert({"empresa_id": empresa_id, **payload}).execute()


def listar_planos_catalogo(apenas_publicos: bool = True) -> list[dict[str, Any]]:
    query = supabase.table("planos").select("*").eq("ativo", True).order("ordem_exibicao")
    if apenas_publicos:
        query = query.eq("visivel_publico", True)
    return query.execute().data or []


def obter_plano_por_slug(slug: str) -> Optional[dict[str, Any]]:
    rows = supabase.table("planos").select("*").eq("slug", slug).limit(1).execute().data or []
    return rows[0] if rows else None


def resolver_limites(plano: Optional[dict[str, Any]], override: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Mescla limites do plano com eventuais exceções da oficina (`limites_override`)."""
    base = plano or _PLANOS_FALLBACK.get("basico", {})
    ov = override if isinstance(override, dict) else {}

    recursos_base = dict(base.get("recursos") or {})
    if isinstance(ov.get("recursos"), dict):
        recursos_base.update(ov["recursos"])

    def _campo(nome: str):
        return ov[nome] if nome in ov else base.get(nome)

    return {
        "max_funcionarios": _campo("max_funcionarios"),
        "max_notas_mes": _campo("max_notas_mes"),
        "max_os_mes": _campo("max_os_mes"),
        "recursos": recursos_base,
    }


def _parse_date(valor: Any) -> Optional[date]:
    if not valor:
        return None
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    if isinstance(valor, datetime):
        return valor.date()
    return date.fromisoformat(str(valor)[:10])


def calcular_situacao_assinatura(assinatura: dict[str, Any], hoje: Optional[date] = None) -> dict[str, Any]:
    """Calcula status efetivo sem bloquear na Fase 1/2 (aviso apenas quando teste expira ou atrasa)."""
    ref = hoje or date.today()
    status_bruto = str(assinatura.get("status") or "TESTE").upper()
    fim = _parse_date(assinatura.get("fim"))
    dias_restantes = (fim - ref).days if fim else None

    teste_expirado = status_bruto == "TESTE" and fim is not None and dias_restantes < 0
    if teste_expirado:
        status_efetivo = "ATRASADA"
    else:
        status_efetivo = status_bruto

    aviso_inadimplencia = status_efetivo in ("ATRASADA", "CANCELADA")
    return {
        "status_efetivo": status_efetivo,
        "dias_restantes": max(0, dias_restantes) if dias_restantes is not None else None,
        "teste_expirado": teste_expirado,
        "aviso_inadimplencia": aviso_inadimplencia,
    }


def contar_usuarios_ativos(empresa_id: str) -> int:
    rows = (
        supabase.table("usuarios")
        .select("id")
        .eq("empresa_id", empresa_id)
        .eq("ativo", True)
        .execute()
        .data
        or []
    )
    return len(rows)


def obter_contexto_limites(empresa_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Retorna `(assinatura_com_plano, limites_efetivos)` da oficina."""
    rows = supabase.table("assinaturas").select("*").eq("empresa_id", empresa_id).limit(1).execute().data or []
    if not rows:
        fallback = _PLANOS_FALLBACK[PLANO_PADRAO]
        return {"plano": PLANO_PADRAO, "status": "TESTE"}, resolver_limites(fallback)

    ass = rows[0]
    plano_row = None
    if ass.get("plano_id"):
        p_rows = supabase.table("planos").select("*").eq("id", ass["plano_id"]).limit(1).execute().data or []
        plano_row = p_rows[0] if p_rows else None
    if not plano_row and ass.get("plano"):
        plano_row = obter_plano_por_slug(ass["plano"]) or _PLANOS_FALLBACK.get(ass["plano"])

    limites = resolver_limites(plano_row, ass.get("limites_override"))
    ass["_plano"] = plano_row or _PLANOS_FALLBACK.get(ass.get("plano", PLANO_PADRAO), _PLANOS_FALLBACK[PLANO_PADRAO])
    return ass, limites


def _exigir_assinatura_ativa(ass: dict[str, Any]) -> None:
    sit = calcular_situacao_assinatura(ass)
    if sit["status_efetivo"] in ("ATRASADA", "CANCELADA"):
        raise HTTPException(
            status_code=403,
            detail="Assinatura inativa, expirada ou pendente de pagamento. Regularize em Dados da Oficina > Plano e assinatura.",
        )


def exigir_limite_funcionarios(empresa_id: str) -> None:
    """Bloqueia criação/reativação de usuário ativo acima do limite do plano."""
    try:
        ass, limites = obter_contexto_limites(empresa_id)
    except Exception:
        return  # ambiente sem tabela `planos` ou erro transitório não trava fluxo legado

    _exigir_assinatura_ativa(ass)
    max_func = limites.get("max_funcionarios")
    if max_func is None:
        return

    try:
        rpc_res = supabase.rpc("verificar_vaga_usuario_lock", {"p_empresa": empresa_id, "p_max": int(max_func)}).execute()
        tem_vaga = rpc_res.data if isinstance(rpc_res.data, bool) else None
    except Exception:
        tem_vaga = None

    if tem_vaga is False or (tem_vaga is None and contar_usuarios_ativos(empresa_id) >= int(max_func)):
        nome_plano = (ass.get("_plano") or {}).get("nome") or ass.get("plano") or "atual"
        raise HTTPException(
            status_code=403,
            detail=(
                f"Limite de {max_func} usuários ativos atingido no plano {nome_plano}. "
                "Desative um colaborador ou faça upgrade em Dados da Oficina > Plano e assinatura."
            ),
        )


def exigir_recurso(chave_recurso: str):
    """Dependência reutilizável no FastAPI para validar módulos liberados no plano."""
    def _dep(usuario: dict = Depends(validar_passaporte)):
        if usuario.get("cargo") == "master":
            return usuario
        empresa_id = str(usuario["empresa_id"])
        ass, limites = obter_contexto_limites(empresa_id)
        _exigir_assinatura_ativa(ass)
        recursos = limites.get("recursos") or {}
        if not recursos.get(chave_recurso, False):
            nome_plano = (ass.get("_plano") or {}).get("nome") or ass.get("plano") or "atual"
            raise HTTPException(
                status_code=403,
                detail=f"O recurso '{chave_recurso}' não está disponível no plano {nome_plano}.",
            )
        return usuario
    return _dep

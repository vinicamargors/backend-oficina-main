"""Feriados da oficina: nacionais + os do estado + os da cidade (tabela `feriados_brasil`, migration 114)."""
from datetime import date

from core.database import supabase


def _local(empresa_id: str) -> tuple[str, str]:
    """(uf, cidade_ibge) do endereço da oficina; vazios se ainda não preencheu."""
    r = supabase.table("configuracoes_empresa").select("uf, cidade_ibge").eq("empresa_id", empresa_id).execute().data
    return ((r[0].get("uf") or "").strip().upper(), (r[0].get("cidade_ibge") or "").strip()) if r else ("", "")


def sem_cidade(empresa_id: str) -> bool:
    return not _local(empresa_id)[1]


def feriados_da_empresa(empresa_id: str, inicio: date, fim: date) -> dict[date, str]:
    """Dia -> nome (vários no mesmo dia viram "A · B"). Sem cidade cadastrada, só nacionais e estaduais."""
    uf, ibge = _local(empresa_id)
    escopos = [("NACIONAL", "", "")]
    if uf:
        escopos.append(("ESTADUAL", uf, ""))
    if ibge:
        escopos.append(("MUNICIPAL", "", ibge))
    nomes: dict[date, list[str]] = {}
    for tipo, uf_, ibge_ in escopos:
        q = supabase.table("feriados_brasil").select("data, nome").eq("tipo", tipo).gte("data", inicio.isoformat()).lte("data", fim.isoformat())
        if uf_:
            q = q.eq("uf", uf_)
        if ibge_:
            q = q.eq("codigo_ibge", ibge_)
        for r in q.order("data").execute().data or []:
            lista = nomes.setdefault(date.fromisoformat(r["data"]), [])
            if r["nome"] not in lista:
                lista.append(r["nome"])
    return {d: " · ".join(n) for d, n in sorted(nomes.items())}

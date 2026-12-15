from collections import Counter
from datetime import datetime, timedelta, timezone
from core.database import supabase
from core.tempo import FUSO_BR, agora_br
from modules.agenda.service import _dt, eventos_ativos

STATUS_VALIDOS = ('ORCAMENTO', 'AGUARDANDO_PECA', 'EXECUCAO', 'FINALIZADO', 'PAGO')

def _critico(item: dict) -> bool:
    """Mesma regra da tela de Estoque: mínimo 0 = item de catálogo, nunca crítico."""
    minimo = 5 if item.get("minimo_alerta") is None else int(item["minimo_alerta"])
    return minimo > 0 and item["quantidade"] <= minimo


ETAPAS_CARGA = ("ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO")
NO_PATIO = ("AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO")
AUSENCIAS = ("FERIAS", "FOLGA", "ATESTADO")  # PLANTAO é trabalho, não folga


def _abertas(empresa_id: str) -> list[dict]:
    """OS em andamento, de qualquer data: o que está no pátio é o que importa, não quando abriu."""
    return (supabase.table("ordens_servico").select("status, mecanico_responsavel_id")
            .eq("empresa_id", empresa_id).in_("status", list(ETAPAS_CARGA)).execute().data or [])


def _carga_por_mecanico(empresa_id: str, abertas: list[dict], hoje: str) -> list[dict]:
    folgas = (supabase.table("escalas_folgas").select("usuario_id").eq("empresa_id", empresa_id)
              .in_("tipo", list(AUSENCIAS)).lte("data_inicio", hoje).gte("data_fim", hoje).execute().data or [])
    de_folga = {str(f["usuario_id"]) for f in folgas}
    por: dict = {}
    for o in abertas:
        mec = o.get("mecanico_responsavel_id")
        por.setdefault(str(mec) if mec else None, Counter())[o["status"]] += 1
    ids = {k for k in por if k} | de_folga
    pessoas = {}
    if ids:
        rows = (supabase.table("usuarios").select("id, nome, cargo").eq("empresa_id", empresa_id)
                .in_("id", sorted(ids)).execute().data or [])
        pessoas = {str(r["id"]): r for r in rows}
    saida = []
    for uid in ids:
        p = pessoas.get(uid)
        if not p:
            continue  # id de outra oficina ou usuário apagado: não vira coluna
        if uid not in por and p.get("cargo") != "MECANICO":
            continue  # folga de atendente/financeiro não interessa ao pátio
        c = por.get(uid, Counter())
        saida.append({"usuario_id": uid, "nome": p.get("nome") or "Sem nome", "total": sum(c.values()),
                      "por_status": {s: c[s] for s in ETAPAS_CARGA}, "de_folga_hoje": uid in de_folga})
    saida.sort(key=lambda x: x["nome"].lower())
    if None in por:  # "Sem mecânico" por último
        c = por[None]
        saida.append({"usuario_id": None, "nome": "Sem mecânico", "total": sum(c.values()),
                      "por_status": {s: c[s] for s in ETAPAS_CARGA}, "de_folga_hoje": False})
    return saida


def _lotacao(empresa_id: str, abertas: list[dict]) -> dict:
    agora = agora_br()
    ini = datetime.combine(agora.astimezone(FUSO_BR).date(), datetime.min.time(), FUSO_BR)
    fim = ini + timedelta(days=1)
    cfg = (supabase.table("agenda_configuracoes").select("vagas").eq("empresa_id", empresa_id).execute().data or [{}])[0]
    eventos = (supabase.table("agenda_eventos").select("tipo, status, inicio, fim").eq("empresa_id", empresa_id)
               .lt("inicio", fim.isoformat()).gt("fim", ini.isoformat()).execute().data or [])
    ativos = eventos_ativos(eventos)
    chegadas = [e for e in ativos if e["tipo"] == "CHEGADA" and ini <= _dt(e["inicio"]) < fim]
    ocupadas = [e for e in ativos if e["tipo"] in ("CHEGADA", "RESERVA") and _dt(e["inicio"]) <= agora < _dt(e["fim"])]
    return {
        "no_patio": sum(1 for o in abertas if o["status"] in NO_PATIO),
        "agendados_hoje": len(chegadas),
        "chegaram_hoje": sum(1 for e in chegadas if e["status"] == "CHEGOU"),
        "vagas_ocupadas_agora": len(ocupadas),
        "vagas_total": cfg.get("vagas") or 1,
    }


def obter_dashboard_operacional(empresa_id: str):
    limite_30_dias = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

    os_data = (
        supabase.table("ordens_servico")
        .select("status, data_abertura")
        .eq("empresa_id", empresa_id)
        .gte("data_abertura", limite_30_dias)
        .execute()
        .data
    )
    counts = Counter(os.get("status", "ORCAMENTO") for os in os_data)
    status_counts = {st: counts[st] for st in STATUS_VALIDOS}

    # Veículos no pátio: Aguardando Peça + Em Execução + Finalizado (últimos 30 dias)
    total_abertas = (
        status_counts['AGUARDANDO_PECA']
        + status_counts['EXECUCAO']
        + status_counts['FINALIZADO']
    )

    estoque_data = (
        supabase.table("estoque")
        .select("id, nome, quantidade, minimo_alerta, categoria")
        .eq("empresa_id", empresa_id)
        .neq("categoria", "MAO_OBRA")
        .execute()
        .data
    )
    itens_criticos = [i for i in estoque_data if _critico(i)]

    ultimas_os = (
        supabase.table("ordens_servico")
        .select("id, status, data_abertura, total_geral, descricao_problema, clientes(nome, telefone), veiculos(placa, modelo)")
        .eq("empresa_id", empresa_id)
        .gte("data_abertura", limite_30_dias)
        .order("data_abertura", desc=True)
        .limit(6)
        .execute()
        .data
    )

    abertas = _abertas(empresa_id)
    hoje = agora_br().astimezone(FUSO_BR).date().isoformat()

    return {
        "carga_por_mecanico": _carga_por_mecanico(empresa_id, abertas, hoje),
        "lotacao": _lotacao(empresa_id, abertas),
        "total_abertas": total_abertas,
        "estoque_critico_count": len(itens_criticos),
        "status_counts": status_counts,
        "ultimas_os": ultimas_os,
        "itens_criticos": itens_criticos[:6]
    }
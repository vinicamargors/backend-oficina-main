"""Link público de agendamento: o cliente escolhe dia e hora sem login. Só mostra o que o cliente precisa."""
import calendar
import logging
from datetime import date, datetime, timedelta

from fastapi import HTTPException, Request
from postgrest.exceptions import APIError

from core.database import supabase
from core.limite import limitar
from core.security import limpar_telefone
from core.tempo import FUSO_BR, agora_br
from . import disponibilidade as disp
from . import service
from .feriados import feriados_da_empresa
from .schemas import AgendarPublicoRequest

_log = logging.getLogger("mecanify.agenda.publico")
_NAO_ENCONTRADO = "Link de agendamento não encontrado."
_LOTADO = "Esse horário acabou de ser preenchido. Escolha outro."
_MENSAGEM_PADRAO = "Agendamento confirmado! Te esperamos."


def _ip(request: Request) -> str:
    """O Caddy acrescenta o IP real no fim de X-Forwarded-For; o que o cliente mandou vem antes e não vale."""
    xff = request.headers.get("x-forwarded-for", "")
    return xff.split(",")[-1].strip() if xff else (request.client.host if request.client else "?")


def _limitar_leitura(request: Request) -> None:
    limitar(f"pub-get:{_ip(request)}", 30, 60)


def _contexto(slug: str) -> tuple[dict, dict]:
    """(config, empresa) do link ligado; desligado, inexistente ou oficina inativa dá 404."""
    cfg = (supabase.table("agenda_configuracoes").select(service._COLS_CONFIG)
           .eq("slug_publico", slug).eq("link_publico_ativo", True).execute().data)
    if not cfg:
        raise HTTPException(status_code=404, detail=_NAO_ENCONTRADO)
    emp = (supabase.table("empresas").select("id, nome_fantasia, telefone, endereco, ativo")
           .eq("id", cfg[0]["empresa_id"]).execute().data)
    if not emp or emp[0].get("ativo") is False:
        raise HTTPException(status_code=404, detail=_NAO_ENCONTRADO)
    return cfg[0], emp[0]


def _tipos(empresa_id: str) -> list[dict]:
    return (supabase.table("agenda_tipos_atendimento").select("id, nome, duracao_min")
            .eq("empresa_id", empresa_id).eq("ativo", True).order("ordem").execute().data or [])


def _tipo(empresa_id: str, tipo_id) -> dict:
    achado = [t for t in _tipos(empresa_id) if str(t["id"]) == str(tipo_id)] if tipo_id else _tipos(empresa_id)[:1]
    if not achado:
        raise HTTPException(status_code=422, detail="Tipo de atendimento inválido.")
    return achado[0]


def _eventos(empresa_id: str, ini: datetime, fim: datetime) -> list[dict]:
    return service._calculo(service.eventos_ativos(service._eventos_no_periodo(empresa_id, ini, fim)))


def _meia_noite(d: date) -> datetime:
    return datetime.combine(d, datetime.min.time(), tzinfo=FUSO_BR)


def _livres(cfg: dict, tipo: dict, data: date, agora: datetime) -> list[str]:
    eventos = _eventos(cfg["empresa_id"], _meia_noite(data), _meia_noite(data + timedelta(days=1)))
    feriado = data in feriados_da_empresa(cfg["empresa_id"], data, data)
    return disp.horarios_livres(data, tipo["duracao_min"], cfg, eventos, agora, feriado=feriado)


def oficina(slug: str, request: Request) -> dict:
    _limitar_leitura(request)
    cfg, emp = _contexto(slug)
    return {"nome": emp["nome_fantasia"], "endereco": emp.get("endereco"), "whatsapp": limpar_telefone(emp.get("telefone") or ""),
            "tipos": _tipos(cfg["empresa_id"]), "janela_max_dias": cfg["janela_max_dias"]}


def dias(slug: str, mes: str, tipo_id, request: Request) -> dict:
    _limitar_leitura(request)
    cfg, _ = _contexto(slug)
    try:
        ano, m = map(int, mes.split("-"))
        n = calendar.monthrange(ano, m)[1]
    except (ValueError, calendar.IllegalMonthError):
        raise HTTPException(status_code=422, detail="Mês inválido, use AAAA-MM.")
    tipo = _tipo(cfg["empresa_id"], tipo_id)
    agora = agora_br()
    primeiro, ultimo = date(ano, m, 1), date(ano, m, n)
    eventos = _eventos(cfg["empresa_id"], _meia_noite(primeiro), _meia_noite(ultimo + timedelta(days=1)))
    feriados = feriados_da_empresa(cfg["empresa_id"], primeiro, ultimo)
    return {
        d.isoformat(): ("FECHADO" if d < agora.date()
                        else disp.status_dia(d, tipo["duracao_min"], cfg, eventos, agora, feriado=d in feriados))
        for d in (primeiro + timedelta(days=i) for i in range(n))
    }


def horarios(slug: str, data: date, tipo_id, request: Request) -> list[str]:
    _limitar_leitura(request)
    cfg, _ = _contexto(slug)
    return _livres(cfg, _tipo(cfg["empresa_id"], tipo_id), data, agora_br())


def agendar(slug: str, dados: AgendarPublicoRequest, request: Request) -> dict:
    limitar(f"pub-post:{_ip(request)}", 5, 3600)
    limitar(f"pub-tel:{dados.telefone}", 3, 86_400)
    cfg, emp = _contexto(slug)
    empresa_id = cfg["empresa_id"]
    tipo = _tipo(empresa_id, dados.tipo_id)
    agora = agora_br()
    if dados.data < agora.date() or dados.data > agora.date() + timedelta(days=cfg["janela_max_dias"]):
        raise HTTPException(status_code=422, detail="Essa data está fora do período de agendamento.")
    if dados.hora not in _livres(cfg, tipo, dados.data, agora):
        raise HTTPException(status_code=409, detail=_LOTADO)

    h, mi = map(int, dados.hora.split(":"))
    inicio = datetime.combine(dados.data, datetime.min.time().replace(hour=h, minute=mi), tzinfo=FUSO_BR)
    fim = inicio + timedelta(minutes=tipo["duracao_min"])
    evento = {
        "tipo": "CHEGADA", "inicio": inicio.isoformat(), "fim": fim.isoformat(), "status": "CONFIRMADO", "origem": "LINK_PUBLICO",
        "cliente_nome": dados.cliente_nome, "carro": dados.carro, "problema": dados.problema, "telefone": dados.telefone,
        "tipo_atendimento_id": str(tipo["id"]),
    }
    if dados.placa:
        evento["placa"] = dados.placa
    try:
        res = supabase.rpc("agenda_inserir_evento", {
            "p_empresa": empresa_id, "p_evento": evento, "p_vagas": cfg["vagas"], "p_recusar_lotado": True,
        }).execute().data
    except APIError as e:
        _log.warning("Falha ao gravar agendamento público: %s", e)
        raise HTTPException(status_code=400, detail="Não foi possível gravar o agendamento. Confira os dados.")
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=_LOTADO)
    service.notificar_novo_agendamento({**evento, "id": res["id"], "empresa_id": empresa_id})
    return {"id": res["id"], "inicio": inicio.isoformat(), "fim": fim.isoformat(),
            "oficina_whatsapp": limpar_telefone(emp.get("telefone") or ""),
            "mensagem_confirmacao": cfg.get("mensagem_confirmacao") or _MENSAGEM_PADRAO}

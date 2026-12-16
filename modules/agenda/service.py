import logging
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from postgrest.exceptions import APIError

from core.database import supabase
from core.security import garantir_da_empresa, limpar_telefone
from core.tempo import FUSO_BR, agora_br
from . import disponibilidade as disp
from .feriados import feriados_da_empresa, sem_cidade
from modules.clientes.schemas import ClienteCreate
from modules.clientes.service import criar_novo_cliente
from modules.os.historico import registrar_historico
from modules.os.schemas import OSCreate
from modules.os.service import criar_os
from modules.veiculos.schemas import VeiculoCreate
from modules.veiculos.service import criar_veiculo, normalizar_placa
from .schemas import ChegouRequest, ConfigUpdate, EventoCreate, EventoUpdate, TipoCreate, TipoUpdate

_log = logging.getLogger("mecanify.agenda")

# Sem tv_token_hash: o hash do token da TV não sai da API.
_COLS_CONFIG = (
    "id, empresa_id, vagas, grade_semanal, exibir_sabado, exibir_domingo, antecedencia_min_horas, janela_max_dias, "
    "trabalhar_feriados, link_publico_ativo, slug_publico, mensagem_confirmacao, tv_ativo, updated_at"
)
_ATIVOS = ["CONFIRMADO", "CHEGOU"]
_AVISOS_RESERVA = {"LOTADO", "BLOQUEADO"}  # avisos_encaixe foi feita para um slot de CHEGADA
_CONFIG_NULAVEL = {"slug_publico", "mensagem_confirmacao"}  # nas demais colunas, null explícito é ignorado
_EVENTO_NULAVEL = {"telefone", "placa", "mecanico_id", "tipo_atendimento_id", "motivo"}  # status e dados da CHEGADA não
_UNIQUE_VIOLATION = "23505"
_MOTIVO_FERIADO = "Feriado: "  # marca a ABERTURA criada por "Trabalhar neste feriado"


def _sem_nulos(campos: dict, nulaveis: set = frozenset()) -> dict:
    """PUT parcial: null explícito não pode apagar coluna NOT NULL (viraria 500 ou dado em branco)."""
    return {k: v for k, v in campos.items() if v is not None or k in nulaveis}


def eventos_ativos(eventos: list[dict]) -> list[dict]:
    """Só o que vale para a conta de vagas: CHEGADA/RESERVA confirmadas ou chegadas; BLOQUEIO/ABERTURA não cancelados."""
    return [e for e in eventos
            if (e["status"] in _ATIVOS if e["tipo"] in ("CHEGADA", "RESERVA") else e["status"] != "CANCELADO")]


def _dt(valor) -> datetime:
    """ISO do banco (ou do corpo) como datetime aware de Brasília; sem fuso, assume Brasília."""
    if isinstance(valor, str):
        valor = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    return (valor.replace(tzinfo=FUSO_BR) if valor.tzinfo is None else valor).astimezone(FUSO_BR)


def _calculo(rows: list[dict]) -> list[dict]:
    return [{**r, "inicio": _dt(r["inicio"]), "fim": _dt(r["fim"])} for r in rows]


def _unico(tabela: str, empresa_id: str, registro_id: str, nome: str) -> dict:
    res = supabase.table(tabela).select("*").eq("id", str(registro_id)).eq("empresa_id", empresa_id).execute().data
    if not res:
        raise HTTPException(status_code=404, detail=f"{nome} não encontrado nesta empresa.")
    return res[0]


# ==========================================
# CONFIGURAÇÃO E TIPOS
# ==========================================
def _ler_config(empresa_id: str) -> Optional[dict]:
    res = supabase.table("agenda_configuracoes").select(_COLS_CONFIG).eq("empresa_id", empresa_id).execute().data
    return res[0] if res else None


def obter_config(empresa_id: str) -> dict:
    """Empresas criadas depois da migration 111 ainda não têm linha: cria com os padrões da tabela."""
    config = _ler_config(empresa_id)
    if not config:
        supabase.table("agenda_configuracoes").upsert({"empresa_id": empresa_id}, on_conflict="empresa_id", ignore_duplicates=True).execute()
        supabase.table("agenda_tipos_atendimento").upsert(
            {"empresa_id": empresa_id, "nome": "Atendimento", "duracao_min": 60, "ordem": 0},
            on_conflict="empresa_id,nome", ignore_duplicates=True,
        ).execute()
        config = _ler_config(empresa_id)
    return config


def obter_config_e_tipos(empresa_id: str) -> dict:
    config = obter_config(empresa_id)
    tipos = supabase.table("agenda_tipos_atendimento").select("*").eq("empresa_id", empresa_id).order("ordem").execute().data
    return {"config": config, "tipos": tipos or []}


def atualizar_config(empresa_id: str, dados: ConfigUpdate) -> dict:
    obter_config(empresa_id)
    campos = _sem_nulos(dados.model_dump(exclude_unset=True, mode="json"), _CONFIG_NULAVEL)
    if campos:
        campos["updated_at"] = agora_br().isoformat()
        try:
            supabase.table("agenda_configuracoes").update(campos).eq("empresa_id", empresa_id).execute()
        except APIError as e:
            if e.code == _UNIQUE_VIOLATION:
                raise HTTPException(status_code=409, detail="Esse endereço do link já está em uso. Escolha outro.")
            raise
    return _ler_config(empresa_id)


def criar_tipo(empresa_id: str, dados: TipoCreate) -> dict:
    try:
        res = supabase.table("agenda_tipos_atendimento").insert({**dados.model_dump(), "empresa_id": empresa_id}).execute()
    except APIError as e:
        if e.code != _UNIQUE_VIOLATION:
            raise
        raise HTTPException(status_code=409, detail="Já existe um tipo de atendimento com esse nome.")
    return res.data[0]


def atualizar_tipo(empresa_id: str, tipo_id: str, dados: TipoUpdate) -> dict:
    _unico("agenda_tipos_atendimento", empresa_id, tipo_id, "Tipo de atendimento")
    campos = _sem_nulos(dados.model_dump(exclude_unset=True))
    if campos:
        try:
            supabase.table("agenda_tipos_atendimento").update(campos).eq("id", tipo_id).eq("empresa_id", empresa_id).execute()
        except APIError as e:
            if e.code != _UNIQUE_VIOLATION:
                raise
            raise HTTPException(status_code=409, detail="Já existe um tipo de atendimento com esse nome.")
    return _unico("agenda_tipos_atendimento", empresa_id, tipo_id, "Tipo de atendimento")


def desativar_tipo(empresa_id: str, tipo_id: str) -> dict:
    return atualizar_tipo(empresa_id, tipo_id, TipoUpdate(ativo=False))


# ==========================================
# CALENDÁRIO
# ==========================================
def _eventos_no_periodo(empresa_id: str, ini: datetime, fim: datetime) -> list[dict]:
    return (supabase.table("agenda_eventos").select("*").eq("empresa_id", empresa_id)
            .lt("inicio", fim.isoformat()).gt("fim", ini.isoformat()).order("inicio").execute().data or [])


def calendario(empresa_id: str, inicio: date, fim: date) -> dict:
    ini_dt = datetime.combine(inicio, datetime.min.time(), tzinfo=FUSO_BR)
    fim_dt = datetime.combine(fim + timedelta(days=1), datetime.min.time(), tzinfo=FUSO_BR)
    eventos = _eventos_no_periodo(empresa_id, ini_dt, fim_dt)
    # só `numero` da OS; os_id de outra empresa não casa no filtro e fica null
    os_ids = sorted({str(e["os_id"]) for e in eventos if e.get("os_id")})
    numeros: dict[str, int] = {}
    for i in range(0, len(os_ids), 100):
        achadas = (supabase.table("ordens_servico").select("id, numero").eq("empresa_id", empresa_id)
                   .in_("id", os_ids[i:i + 100]).execute().data or [])
        numeros |= {str(o["id"]): o["numero"] for o in achadas}
    eventos = [{**e, "os_numero": numeros.get(str(e["os_id"])) if e.get("os_id") else None} for e in eventos]

    folgas = (supabase.table("escalas_folgas").select("id, usuario_id, tipo, data_inicio, data_fim, usuarios(nome)")
              .eq("empresa_id", empresa_id).lte("data_inicio", fim.isoformat()).gte("data_fim", inicio.isoformat())
              .order("data_inicio").execute().data or [])
    folgas = [
        {"id": f["id"], "usuario_id": f["usuario_id"], "usuario_nome": (f.get("usuarios") or {}).get("nome"),
         "tipo": "AUSENTE" if f["tipo"] == "ATESTADO" else f["tipo"],  # atestado é dado de saúde: não aparece para todos
         "data_inicio": f["data_inicio"], "data_fim": f["data_fim"]}
        for f in folgas
    ]

    # Sem campos financeiros de propósito: a agenda só precisa identificar o carro.
    ordens = (supabase.table("ordens_servico")
              .select("id, numero, status, data_abertura, clientes(nome), veiculos(placa, modelo)")
              .eq("empresa_id", empresa_id).gte("data_abertura", ini_dt.isoformat()).lt("data_abertura", fim_dt.isoformat())
              .order("data_abertura").execute().data or [])
    ja_agendadas: set[str] = set()
    ids = [o["id"] for o in ordens]
    for i in range(0, len(ids), 100):  # lotes: um in_ enorme estoura o limite da URL do PostgREST
        refs = (supabase.table("agenda_eventos").select("os_id").eq("empresa_id", empresa_id).eq("tipo", "CHEGADA")
                .in_("status", _ATIVOS).in_("os_id", ids[i:i + 100]).execute().data or [])
        ja_agendadas |= {str(r["os_id"]) for r in refs}
    sem_agendamento = [
        {"id": o["id"], "numero": o["numero"], "placa": (o.get("veiculos") or {}).get("placa"),
         "modelo": (o.get("veiculos") or {}).get("modelo"), "cliente_nome": (o.get("clientes") or {}).get("nome"),
         "status": o["status"], "data_abertura": o["data_abertura"]}
        for o in ordens if str(o["id"]) not in ja_agendadas
    ]
    abertos = {_dt(e["inicio"]).date() for e in eventos if _abertura_de_feriado(e)}
    feriados = [{"data": d.isoformat(), "nome": nome, "aberto": d in abertos}
                for d, nome in feriados_da_empresa(empresa_id, inicio, fim).items()]
    return {"eventos": eventos, "sem_agendamento": sem_agendamento, "folgas": folgas,
            "feriados": feriados, "sem_cidade": sem_cidade(empresa_id)}


# ==========================================
# EVENTOS
# ==========================================
def _conflito(empresa_id: str, tipo: str, inicio: datetime, fim: datetime, cfg: dict, excluir_id: Optional[str]) -> None:
    """409 com os avisos (lotado, fechado, bloqueado, feriado) para o front pedir confirmação."""
    dia = datetime.combine(inicio.date(), datetime.min.time(), tzinfo=FUSO_BR)
    eventos = _calculo(eventos_ativos([e for e in _eventos_no_periodo(empresa_id, dia, max(fim, dia + timedelta(days=1)))
                                       if str(e["id"]) != str(excluir_id)]))
    dia_inicio = inicio.date()
    avisos = disp.avisos_encaixe(inicio, fim, cfg, eventos, feriado=dia_inicio in feriados_da_empresa(empresa_id, dia_inicio, dia_inicio))
    if tipo == "RESERVA":
        avisos = [a for a in avisos if a in _AVISOS_RESERVA]
    if not avisos:
        return
    if "LOTADO" in avisos:
        n = disp.pico_ocupacao(inicio, fim, eventos)
        mensagem = f"Este horário já tem {n} {'carro' if n == 1 else 'carros'}. Agendar mesmo assim?"
    elif avisos == ["FERIADO"]:
        mensagem = "Este dia é feriado. Agendar mesmo assim?"
    else:
        mensagem = "Este horário está fora do funcionamento/bloqueado. Agendar mesmo assim?"
    raise HTTPException(status_code=409, detail={"avisos": avisos, "mensagem": mensagem})


def _duracao_padrao(empresa_id: str, tipo_atendimento_id) -> timedelta:
    filtro = supabase.table("agenda_tipos_atendimento").select("duracao_min").eq("empresa_id", empresa_id)
    filtro = filtro.eq("id", str(tipo_atendimento_id)) if tipo_atendimento_id else filtro.eq("ativo", True).order("ordem").limit(1)
    achado = filtro.execute().data
    return timedelta(minutes=achado[0]["duracao_min"] if achado else 60)


def criar_evento(empresa_id: str, usuario: dict, dados: EventoCreate) -> dict:
    garantir_da_empresa("agenda_tipos_atendimento", dados.tipo_atendimento_id, empresa_id, "Tipo de atendimento")
    garantir_da_empresa("usuarios", dados.mecanico_id, empresa_id, "Mecânico")
    garantir_da_empresa("ordens_servico", dados.os_id, empresa_id, "Ordem de serviço")

    cfg = obter_config(empresa_id)
    inicio = _dt(dados.inicio)
    fim = _dt(dados.fim) if dados.fim else inicio + _duracao_padrao(empresa_id, dados.tipo_atendimento_id)
    if dados.tipo in ("CHEGADA", "RESERVA") and not dados.forcar:
        _conflito(empresa_id, dados.tipo, inicio, fim, cfg, None)

    evento = dados.model_dump(exclude={"forcar", "inicio", "fim"}, mode="json", exclude_none=True)
    evento.update(inicio=inicio.isoformat(), fim=fim.isoformat(), criado_por=str(usuario["id"]))
    try:
        if dados.tipo in ("CHEGADA", "RESERVA"):
            # interno nunca recusa: a trava por empresa só serializa a gravação
            res = supabase.rpc("agenda_inserir_evento", {
                "p_empresa": empresa_id, "p_evento": evento, "p_vagas": cfg["vagas"], "p_recusar_lotado": False,
            }).execute().data
            novo_id = res["id"]
        else:
            novo_id = supabase.table("agenda_eventos").insert({**evento, "empresa_id": empresa_id}).execute().data[0]["id"]
    except APIError as e:
        _log.warning("Falha ao gravar evento da agenda: %s", e)
        raise HTTPException(status_code=400, detail="Não foi possível gravar o agendamento. Confira os dados.")
    return _unico("agenda_eventos", empresa_id, novo_id, "Evento")


def atualizar_evento(empresa_id: str, evento_id: str, dados: EventoUpdate) -> dict:
    atual = _unico("agenda_eventos", empresa_id, evento_id, "Evento")
    campos = _sem_nulos(
        dados.model_dump(exclude_unset=True, exclude={"forcar", "liberar_agora", "inicio", "fim"}, mode="json"),
        _EVENTO_NULAVEL,
    )
    garantir_da_empresa("agenda_tipos_atendimento", dados.tipo_atendimento_id, empresa_id, "Tipo de atendimento")
    garantir_da_empresa("usuarios", dados.mecanico_id, empresa_id, "Mecânico")

    ini_antigo, fim_antigo = _dt(atual["inicio"]), _dt(atual["fim"])
    inicio = _dt(dados.inicio) if dados.inicio else ini_antigo
    fim = _dt(dados.fim) if dados.fim else fim_antigo + (inicio - ini_antigo)  # remarcar mantém a duração
    if dados.liberar_agora:
        agora = agora_br()
        if agora <= ini_antigo:  # ainda não começou: liberar é cancelar
            campos["status"] = "CANCELADO"
        elif agora >= fim_antigo:
            raise HTTPException(status_code=422, detail="Esta reserva já terminou.")
        else:
            fim = agora
    if fim <= inicio:
        raise HTTPException(status_code=422, detail="O fim deve ser depois do início.")

    status = campos.get("status", atual["status"])
    reativou = status in _ATIVOS and atual["status"] not in _ATIVOS
    cresceu = inicio < ini_antigo or fim > fim_antigo  # encurtar/liberar nunca cria conflito novo
    if (atual["tipo"] in ("CHEGADA", "RESERVA") and status in _ATIVOS and (cresceu or reativou)
            and not dados.forcar and not dados.liberar_agora):
        _conflito(empresa_id, atual["tipo"], inicio, fim, obter_config(empresa_id), evento_id)

    if (inicio, fim) != (ini_antigo, fim_antigo):
        campos.update(inicio=inicio.isoformat(), fim=fim.isoformat())
    if campos:
        campos["updated_at"] = agora_br().isoformat()
        supabase.table("agenda_eventos").update(campos).eq("id", evento_id).eq("empresa_id", empresa_id).execute()
    return _unico("agenda_eventos", empresa_id, evento_id, "Evento")


# ==========================================
# TRABALHAR NUM FERIADO
# ==========================================
def _abertura_de_feriado(e: dict) -> bool:
    return e["tipo"] == "ABERTURA" and e["status"] != "CANCELADO" and (e.get("motivo") or "").startswith(_MOTIVO_FERIADO)


def _aberturas_do_dia(empresa_id: str, dia: date) -> list[dict]:
    ini = datetime.combine(dia, datetime.min.time(), tzinfo=FUSO_BR)
    return [e for e in _eventos_no_periodo(empresa_id, ini, ini + timedelta(days=1)) if _abertura_de_feriado(e)]


def abrir_feriado(empresa_id: str, usuario: dict, dia: date) -> dict:
    """Cria a exceção (ABERTURA) com o horário da grade daquele dia da semana, almoço incluído. Repetir não duplica."""
    nome = feriados_da_empresa(empresa_id, dia, dia).get(dia)
    if not nome:
        raise HTTPException(status_code=422, detail="Este dia não é feriado na cidade da oficina.")
    janelas = disp.janelas_abertas(dia, obter_config(empresa_id)["grade_semanal"], [], feriado=False, trabalhar_feriados=True)
    if not janelas:
        raise HTTPException(status_code=422, detail="A oficina não funciona neste dia da semana. Ajuste o horário em Configurações › Agenda.")
    if not _aberturas_do_dia(empresa_id, dia):
        for ini, fim in janelas:
            supabase.table("agenda_eventos").insert({
                "empresa_id": empresa_id, "tipo": "ABERTURA", "status": "CONFIRMADO", "inicio": ini.isoformat(), "fim": fim.isoformat(),
                "motivo": _MOTIVO_FERIADO + nome, "criado_por": str(usuario["id"]),
            }).execute()
    return {"data": dia.isoformat(), "nome": nome, "aberto": True}


def fechar_feriado(empresa_id: str, dia: date) -> dict:
    """"Fechar de novo": cancela as aberturas do feriado (o histórico fica)."""
    for e in _aberturas_do_dia(empresa_id, dia):
        supabase.table("agenda_eventos").update({"status": "CANCELADO", "updated_at": agora_br().isoformat()}) \
            .eq("id", e["id"]).eq("empresa_id", empresa_id).execute()
    return {"data": dia.isoformat(), "aberto": False}


# ==========================================
# CHEGOU -> ABRIR OS
# ==========================================
_CHEGOU_SEM_OS = "O agendamento ficou como 'chegou' sem OS vinculada; reabra-o (status Confirmado) e tente de novo."
_CHEGOU_EM_ANDAMENTO = ("Este agendamento está sendo processado ou ficou como 'chegou' sem OS vinculada. Aguarde alguns segundos e atualize; "
                        "se continuar assim, reabra-o (status Confirmado) e tente de novo.")
_JA_ENCERRADO = {"CANCELADO": "foi cancelado", "REVOGADO": "foi revogado", "NAO_COMPARECEU": "foi marcado como não compareceu"}


def _fim_da_reserva(cfg: dict, agora: datetime, ocupar_vaga: str) -> datetime:
    """Até o fechamento da grade de hoje (se já fechou ou é dia fechado, agora + 1h); MAIS_1_DIA soma 24h."""
    dia = cfg["grade_semanal"].get(str(disp.dia_semana(agora.date())), {})
    fim = disp._em(agora.date(), dia["fim"]) if dia.get("ativo") and dia.get("fim") else None
    if not fim or fim <= agora:
        fim = agora + timedelta(hours=1)
    return fim + timedelta(days=1) if ocupar_vaga == "MAIS_1_DIA" else fim


def _id_unico(tabela: str, colunas: str, **filtros) -> Optional[dict]:
    q = supabase.table(tabela).select(colunas)
    for coluna, valor in filtros.items():
        q = q.eq(coluna, valor)
    achou = q.execute().data
    return achou[0] if achou else None


def _local(telefone: str) -> str:
    """Dígitos sem o 55 do país (o front guarda como foi digitado: '(11) 98888-7777', '+55 11 ...')."""
    d = limpar_telefone(telefone)
    return d[2:] if d.startswith("55") and len(d) >= 12 else d


def _cliente_por_telefone(empresa_id: str, telefone: str) -> Optional[dict]:
    def consulta():
        return supabase.table("clientes").select("id, nome, telefone, criado_em").eq("empresa_id", empresa_id)

    achados = consulta().eq("telefone", telefone).execute().data
    if not achados:  # o ilike só afunila (um % entre os dígitos); a conferência exata é em Python
        local = _local(telefone)
        achados = [c for c in consulta().ilike("telefone", "%" + "%".join(local) + "%").execute().data
                   if _local(c["telefone"]) == local]
    return min(achados, key=lambda c: (c.get("criado_em") or "", c["id"]), default=None)  # o mais antigo ganha


def chegou(empresa_id: str, evento_id: str, usuario: dict, dados: ChegouRequest) -> dict:
    ev = _unico("agenda_eventos", empresa_id, evento_id, "Evento")
    if ev["tipo"] != "CHEGADA":
        raise HTTPException(status_code=422, detail="Só uma chegada agendada pode virar OS.")
    if ev["status"] == "CHEGOU" or ev.get("os_id"):
        os_ = ev.get("os_id") and _id_unico("ordens_servico", "numero", id=ev["os_id"], empresa_id=empresa_id)
        detalhe = (f"Este cliente já chegou (OS #{os_['numero']})." if os_
                   else _CHEGOU_EM_ANDAMENTO if ev["status"] == "CHEGOU" else "Este cliente já chegou.")
        raise HTTPException(status_code=409, detail=detalhe)
    if ev["status"] != "CONFIRMADO":
        raise HTTPException(status_code=409, detail=f"Este agendamento {_JA_ENCERRADO.get(ev['status'], 'não está mais confirmado')}.")
    placa = normalizar_placa(dados.placa)
    garantir_da_empresa("usuarios", ev.get("mecanico_id"), empresa_id, "Mecânico")

    def evento_(campos: dict, *filtros):
        q = supabase.table("agenda_eventos").update({**campos, "updated_at": agora_br().isoformat()}).eq("id", evento_id).eq("empresa_id", empresa_id)
        for coluna, valor in filtros:
            q = q.eq(coluna, valor)
        return q.execute().data

    # Reivindica o evento antes de criar qualquer coisa: duplo clique/duas abas só passam uma vez.
    if not evento_({"status": "CHEGOU"}, ("status", "CONFIRMADO")):
        raise HTTPException(status_code=409, detail="Este cliente já chegou.")
    os_ = None
    try:
        veiculo = _id_unico("veiculos", "id, cliente_id", placa=placa, empresa_id=empresa_id)
        # Placa já cadastrada manda: o carro e o dono ficam como estão (nada de mover o veículo para outro cliente).
        dono = veiculo and veiculo["cliente_id"] and _id_unico("clientes", "id, nome, telefone", id=veiculo["cliente_id"], empresa_id=empresa_id)
        aviso = None
        if dono:
            cliente_id = dono["id"]
            if _local(dono["telefone"]) != _local(dados.telefone):
                aviso = f"Veículo cadastrado em nome de {dono['nome']}"
        else:
            cliente_id = (_cliente_por_telefone(empresa_id, dados.telefone) or criar_novo_cliente(
                ClienteCreate(nome=ev["cliente_nome"], telefone=dados.telefone, empresa_id=empresa_id)))["id"]
        if veiculo:
            veiculo_id = veiculo["id"]
        else:
            try:
                veiculo_id = criar_veiculo(VeiculoCreate(placa=placa, modelo=ev["carro"][:100], cliente_id=cliente_id, empresa_id=empresa_id))["id"]
            except APIError as e:  # outra requisição cadastrou a mesma placa agora
                if e.code != _UNIQUE_VIOLATION:
                    raise
                veiculo = _id_unico("veiculos", "id, cliente_id", placa=placa, empresa_id=empresa_id)
                veiculo_id, cliente_id = veiculo["id"], veiculo["cliente_id"] or cliente_id

        # criar_os reaproveita o orçamento aberto do mesmo veículo (< 90 dias): repetir após falha não duplica a OS.
        os_ = criar_os(OSCreate(cliente_id=cliente_id, veiculo_id=veiculo_id, mecanico_responsavel_id=ev.get("mecanico_id"),
                                descricao_problema=ev.get("problema") or "", empresa_id=empresa_id), usuario)
        reaproveitada = bool(os_.get("reaproveitada"))
        if reaproveitada:  # os_historico só aceita tipos fixos (CHECK); OS_ABERTA é o que serve aqui
            registrar_historico(empresa_id=empresa_id, os_id=os_["id"], tipo="OS_ABERTA", usuario=usuario,
                                descricao=f"Cliente chegou pela agenda. Problema relatado: {ev.get('problema') or '-'}")
        if not evento_({"os_id": os_["id"], "cliente_id": cliente_id, "veiculo_id": veiculo_id}, ("status", "CHEGOU")):
            raise HTTPException(status_code=409, detail=f"O agendamento foi alterado enquanto a OS #{os_['numero']} era aberta.")

        if dados.ocupar_vaga != "NAO":
            agora = agora_br()
            if not (supabase.table("agenda_eventos").select("id").eq("empresa_id", empresa_id).eq("tipo", "RESERVA")
                    .eq("os_id", os_["id"]).in_("status", _ATIVOS).execute().data):
                criar_evento(empresa_id, usuario, EventoCreate(
                    tipo="RESERVA", inicio=agora, fim=_fim_da_reserva(obter_config(empresa_id), agora, dados.ocupar_vaga),
                    os_id=os_["id"], cliente_nome=ev["cliente_nome"], carro=ev["carro"], placa=placa, forcar=True))
            # a RESERVA passa a segurar a vaga: a chegada encerra agora, senão o mesmo carro contaria duas vezes
            fim = min(_dt(ev["fim"]), agora)
            inicio = min(_dt(ev["inicio"]), fim - timedelta(minutes=1))
            campos = {"fim": fim.isoformat(), "inicio": inicio.isoformat()}
            if inicio != _dt(ev["inicio"]) and not ev.get("motivo"):  # chegou antes: guarda o horário marcado
                campos["motivo"] = f"Agendado para {_dt(ev['inicio']):%H:%M}"
            evento_(campos, ("status", "CHEGOU"))
    except Exception as e:
        try:  # volta para CONFIRMADO para a recepção tentar de novo (a OS já criada é reaproveitada)
            evento_({"status": "CONFIRMADO", "os_id": None, "cliente_id": None, "veiculo_id": None}, ("status", "CHEGOU"))
        except Exception:
            _log.exception("Chegou: evento %s ficou como CHEGOU sem vínculo", evento_id)
            raise HTTPException(status_code=500, detail=_CHEGOU_SEM_OS + (f" A OS #{os_['numero']} já foi aberta." if os_ else ""))
        if os_ and not isinstance(e, HTTPException):
            _log.exception("Chegou: OS %s aberta, mas o fluxo falhou", os_["id"])
            raise HTTPException(status_code=500, detail=f"A OS #{os_['numero']} foi aberta, mas o agendamento não foi concluído. Tente novamente: a OS será reaproveitada.")
        raise
    return {"os_id": os_["id"], "numero": os_["numero"], "reaproveitada": reaproveitada, "aviso": aviso}


# ==========================================
# NOVOS AGENDAMENTOS DO LINK PÚBLICO
# ==========================================
def notificar_novo_agendamento(evento: dict) -> None:
    """Ponto de extensão: hoje não faz nada; é aqui que entra o e-mail/WhatsApp de aviso à oficina."""


def _novos_nao_vistos(empresa_id: str, usuario_id: str) -> list[dict]:
    achados = (supabase.table("agenda_eventos").select("*").eq("empresa_id", empresa_id).eq("tipo", "CHEGADA")
               .eq("origem", "LINK_PUBLICO").eq("status", "CONFIRMADO").order("created_at").execute().data or [])
    return [e for e in achados if str(usuario_id) not in [str(v) for v in (e.get("visto_por") or [])]]


def novos(empresa_id: str, usuario: dict) -> dict:
    eventos = _novos_nao_vistos(empresa_id, usuario["id"])
    return {"total": len(eventos), "eventos": eventos}


def marcar_novos_vistos(empresa_id: str, usuario: dict) -> dict:
    uid = str(usuario["id"])
    for e in _novos_nao_vistos(empresa_id, uid):
        supabase.table("agenda_eventos").update({"visto_por": [*(e.get("visto_por") or []), uid]}) \
            .eq("id", e["id"]).eq("empresa_id", empresa_id).execute()
    return {"total": 0, "eventos": []}

import calendar
import logging
import math
import os
from datetime import datetime, date, timedelta, timezone
from typing import Optional
from fastapi import HTTPException
from postgrest.exceptions import APIError
from core.avaliacao_token import gerar_token, ler_token
from core.database import supabase
from core.security import garantir_da_empresa
from core.tempo import agora_br, para_br
from services.notificacoes import enviar_email_avaliacao
from services.whatsapp import enviar_mensagem_whatsapp
from .schemas import (
    EscalaFolgaCreate,
    PontoEletronicoCreate,
    AvaliacaoPublicaCreate,
    FolhaColaboradorPrevia,
    FolhaPreviaResponse,
    LancarFolhaInput,
    LancarFolhaResponse,
)

def calcular_distancia_metros(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcula distância geográfica exata em metros via fórmula de Haversine."""
    R = 6371000.0  # Raio médio da Terra em metros
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return R * c


# ==========================================
# 1. ESCALAS E FOLGAS
# ==========================================
def listar_escalas(empresa_id: str):
    res = supabase.table("escalas_folgas").select(
        "*, usuarios(nome)"
    ).eq("empresa_id", empresa_id).order("data_inicio", desc=True).execute()

    itens = []
    for row in res.data or []:
        usuario_info = row.pop("usuarios", None) or {}
        row["usuario_nome"] = usuario_info.get("nome")
        itens.append(row)
    return itens

def criar_escala(empresa_id: str, dados: EscalaFolgaCreate):
    garantir_da_empresa("usuarios", dados.usuario_id, empresa_id, "Colaborador")
    payload = dados.model_dump(mode="json")
    payload["empresa_id"] = empresa_id

    res = supabase.table("escalas_folgas").insert(payload).execute()
    if not res.data:
        raise HTTPException(status_code=400, detail="Erro ao registrar escala ou folga.")

    registro = res.data[0]
    usr = supabase.table("usuarios").select("nome").eq("id", str(dados.usuario_id)).execute().data
    registro["usuario_nome"] = usr[0]["nome"] if usr else None
    return registro

def deletar_escala(empresa_id: str, escala_id: str):
    supabase.table("escalas_folgas").delete().eq("id", escala_id).eq("empresa_id", empresa_id).execute()
    return {"status": "sucesso", "detail": "Escala ou folga removida."}


# ==========================================
# 2. PONTO ELETRÔNICO MOBILE COM GPS
# ==========================================
def listar_pontos(empresa_id: str, data_filtro: Optional[str] = None):
    query = supabase.table("pontos_eletronicos").select(
        "*, usuarios(nome)"
    ).eq("empresa_id", empresa_id).order("created_at", desc=True)

    if data_filtro:
        query = query.eq("data", data_filtro)

    res = query.execute()
    itens = []
    for row in res.data or []:
        usuario_info = row.pop("usuarios", None) or {}
        row["usuario_nome"] = usuario_info.get("nome")
        itens.append(row)
    return itens

def listar_meus_pontos_hoje(empresa_id: str, usuario: dict):
    hoje = str(agora_br().date())
    return (
        supabase.table("pontos_eletronicos")
        .select("*, usuarios(nome)")
        .eq("empresa_id", empresa_id)
        .eq("usuario_id", str(usuario["id"]))
        .eq("data", hoje)
        .order("created_at", desc=False)
        .execute()
        .data
        or []
    )


def registrar_ponto(empresa_id: str, usuario: dict, dados: PontoEletronicoCreate):
    bate_ponto = usuario.get("bate_ponto")
    if bate_ponto is None:
        bate_ponto = usuario.get("cargo") not in ("DONO", "master")
    if not bate_ponto:
        raise HTTPException(
            status_code=403,
            detail="Seu usuário está configurado para não registrar ponto eletrônico.",
        )

    # Usuário = quem está logado; data e hora = relógio do servidor em Brasília. Nada disso é aceito do cliente.
    agora = agora_br()
    data_registro = agora.date()
    hora_registro = agora.strftime("%H:%M:%S")
    usuario_id = str(usuario["id"])

    # Verifica configuração de GPS da oficina
    cfg_res = supabase.table("configuracoes_empresa").select(
        "latitude_gps, longitude_gps, raio_gps_metros"
    ).eq("empresa_id", empresa_id).execute().data

    dentro_raio = True
    distancia_metros = 0.0

    if cfg_res and cfg_res[0].get("latitude_gps") and cfg_res[0].get("longitude_gps"):
        lat_oficina = float(cfg_res[0]["latitude_gps"])
        lon_oficina = float(cfg_res[0]["longitude_gps"])
        raio_maximo = float(cfg_res[0].get("raio_gps_metros") or 100)

        if dados.latitude is not None and dados.longitude is not None:
            dist = calcular_distancia_metros(dados.latitude, dados.longitude, lat_oficina, lon_oficina)
            distancia_metros = round(dist, 1)
            dentro_raio = dist <= raio_maximo
        else:
            # Sem coordenadas do mobile quando a empresa exige
            dentro_raio = False
            distancia_metros = None

    payload = {
        "empresa_id": empresa_id,
        "usuario_id": usuario_id,
        "tipo": dados.tipo,
        "data": str(data_registro),
        "hora": hora_registro,
        "latitude": dados.latitude,
        "longitude": dados.longitude,
        "dentro_raio": dentro_raio,
        "distancia_metros": distancia_metros,
    }

    res = supabase.table("pontos_eletronicos").insert(payload).execute()
    if not res.data:
        raise HTTPException(status_code=400, detail="Erro ao registrar ponto eletrônico.")

    registro = res.data[0]
    registro["usuario_nome"] = usuario.get("nome")
    return registro


# ==========================================
# 3. AVALIAÇÃO DA OS (NPS & 5 ESTRELAS)
# ==========================================
def listar_avaliacoes(empresa_id: str):
    res = supabase.table("avaliacoes_os").select(
        "*, usuarios(nome)"
    ).eq("empresa_id", empresa_id).order("created_at", desc=True).execute()

    itens = []
    for row in res.data or []:
        usuario_info = row.pop("usuarios", None) or {}
        row["mecanico_nome"] = usuario_info.get("nome")
        itens.append(row)
    return itens

_log = logging.getLogger("mecanify.equipe")
STATUS_AVALIAVEL = ("FINALIZADO", "PAGO")
DIAS_VALIDADE_AVALIACAO = 7


def _marcar_envio_avaliacao(os_id: str, canal: str, agora: datetime | None = None) -> datetime:
    ref = agora or datetime.now(timezone.utc)
    expira = ref + timedelta(days=DIAS_VALIDADE_AVALIACAO)
    supabase.table("ordens_servico").update(
        {
            "avaliacao_enviada_em": ref.isoformat(),
            "avaliacao_expira_em": expira.isoformat(),
            "avaliacao_canal": canal,
        }
    ).eq("id", os_id).execute()
    return expira


def _link_publico_avaliacao(os_id: str) -> tuple[str, str, str]:
    token = gerar_token(os_id)
    caminho = f"/?modo=avaliar&token={token}"
    base = os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/")
    return token, caminho, f"{base}{caminho}"


def gerar_link_avaliacao(empresa_id: str, os_id: str):
    """Link que o atendente/mecânico manda ao cliente. Só para OS da empresa já finalizada ou paga."""
    garantir_da_empresa("ordens_servico", os_id, empresa_id, "OS")
    os_row = (
        supabase.table("ordens_servico")
        .select("status, avaliacao_expira_em")
        .eq("id", os_id)
        .execute()
        .data[0]
    )
    if os_row["status"] not in STATUS_AVALIAVEL:
        raise HTTPException(status_code=400, detail="A avaliação só fica disponível depois que a OS é finalizada.")
    token, caminho, _ = _link_publico_avaliacao(os_id)
    return {"token": token, "caminho": caminho, "expira_em": os_row.get("avaliacao_expira_em")}


def enviar_convite_avaliacao(empresa_id: str, os_id: str, canal: str, email_destino: Optional[str] = None):
    """Registra envio manual (WhatsApp ou E-mail Brevo) e cancela o disparo automático futuro."""
    garantir_da_empresa("ordens_servico", os_id, empresa_id, "OS")
    rows = (
        supabase.table("ordens_servico")
        .select("id, status, clientes(id, nome, telefone, email), veiculos(modelo, placa), empresas(nome_fantasia)")
        .eq("id", os_id)
        .eq("empresa_id", empresa_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    os_row = rows[0]
    if os_row["status"] not in STATUS_AVALIAVEL:
        raise HTTPException(status_code=400, detail="A avaliação só fica disponível depois que a OS é finalizada.")

    cliente = os_row.get("clientes") or {}
    veiculo = os_row.get("veiculos") or {}
    empresa = os_row.get("empresas") or {}
    nome_cliente = cliente.get("nome") or "Cliente"
    nome_oficina = empresa.get("nome_fantasia") or "Mecanify"
    veiculo_str = " · ".join(p for p in [veiculo.get("modelo"), veiculo.get("placa")] if p)

    token, caminho, url_completa = _link_publico_avaliacao(os_id)

    if canal == "EMAIL":
        destino = (email_destino or cliente.get("email") or "").strip()
        if not destino:
            raise HTTPException(status_code=400, detail="Cliente sem e-mail cadastrado. Informe um e-mail para enviar.")
        ok, modo = enviar_email_avaliacao(
            destino=destino,
            nome_cliente=nome_cliente,
            nome_oficina=nome_oficina,
            veiculo=veiculo_str,
            link=url_completa,
        )
        if not ok:
            raise HTTPException(status_code=502, detail="Não foi possível enviar o e-mail de avaliação agora.")
        if email_destino and cliente.get("id") and not cliente.get("email"):
            supabase.table("clientes").update({"email": destino}).eq("id", cliente["id"]).execute()
        expira_em = _marcar_envio_avaliacao(os_id, "EMAIL")
        return {
            "sucesso": True,
            "canal": f"EMAIL ({modo})",
            "caminho": caminho,
            "expira_em": expira_em,
            "mensagem": f"Convite de avaliação enviado por e-mail para {destino}.",
        }

    telefone = (cliente.get("telefone") or "").strip()
    if not telefone:
        raise HTTPException(status_code=400, detail="Cliente sem telefone/WhatsApp cadastrado.")
    expira_em = _marcar_envio_avaliacao(os_id, "WHATSAPP_MANUAL")
    return {
        "sucesso": True,
        "canal": "WHATSAPP",
        "caminho": caminho,
        "expira_em": expira_em,
        "mensagem": "Link de avaliação gerado para envio via WhatsApp (envio automático desativado para esta OS).",
    }


def _os_do_token(token: str) -> dict:
    """Resolve o token na OS (com cliente, veículo e mecânico). Token ruim e OS inexistente dão o mesmo 404."""
    nao_achou = HTTPException(status_code=404, detail="Link de avaliação inválido ou expirado.")
    os_id = ler_token(token)
    if not os_id:
        raise nao_achou
    achou = (
        supabase.table("ordens_servico")
        .select(
            "id, empresa_id, mecanico_responsavel_id, avaliacao_enviada_em, avaliacao_expira_em, "
            "clientes(nome), veiculos(modelo, placa), usuarios(nome)"
        )
        .eq("id", os_id)
        .execute()
        .data
    )
    if not achou:
        raise nao_achou
    return achou[0]


def _ja_avaliada(os_id: str) -> bool:
    return bool(supabase.table("avaliacoes_os").select("id").eq("os_id", os_id).execute().data)


def _avaliacao_expirada(os_row: dict) -> bool:
    exp = os_row.get("avaliacao_expira_em")
    if not exp:
        return False
    try:
        dt = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > dt
    except ValueError:
        return False


def obter_info_avaliacao(token: str):
    os_row = _os_do_token(token)
    cliente = os_row.get("clientes") or {}
    veiculo = os_row.get("veiculos") or {}
    mecanico = os_row.get("usuarios") or {}
    return {
        "cliente_nome": cliente.get("nome") or "",
        "veiculo_modelo": veiculo.get("modelo") or "",
        "veiculo_placa": veiculo.get("placa") or "",
        "mecanico_nome": mecanico.get("nome"),
        "ja_avaliada": _ja_avaliada(os_row["id"]),
        "expirada": _avaliacao_expirada(os_row),
        "expira_em": os_row.get("avaliacao_expira_em"),
    }


def registrar_avaliacao(dados: AvaliacaoPublicaCreate):
    os_row = _os_do_token(dados.token)
    if _avaliacao_expirada(os_row):
        raise HTTPException(status_code=410, detail="O prazo de 7 dias para responder esta avaliação expirou.")
    ja_avaliada = HTTPException(status_code=409, detail="Esta OS já foi avaliada. Obrigado!")
    if _ja_avaliada(os_row["id"]):
        raise ja_avaliada

    if dados.nota_servico is not None and dados.nota_atendimento is not None and dados.nota_prazo is not None:
        media_os = round((dados.nota_servico + dados.nota_atendimento + dados.nota_prazo) / 3.0, 2)
    else:
        media_os = round(float(dados.nota or 5.0), 2)

    cliente = os_row.get("clientes") or {}
    veiculo = os_row.get("veiculos") or {}
    payload = {
        "empresa_id": os_row["empresa_id"],
        "os_id": os_row["id"],
        "mecanico_id": os_row.get("mecanico_responsavel_id"),
        "cliente_nome": cliente.get("nome") or "Cliente",
        "veiculo_modelo": veiculo.get("modelo") or "",
        "veiculo_placa": veiculo.get("placa") or "",
        "nota": media_os,
        "nota_servico": dados.nota_servico,
        "nota_atendimento": dados.nota_atendimento,
        "nota_prazo": dados.nota_prazo,
        "comentario": (dados.comentario or "").strip() or None,
    }
    try:
        res = supabase.table("avaliacoes_os").insert(payload).execute()
    except APIError as e:
        if e.code == "23505":  # duas avaliações ao mesmo tempo: o índice único deixa passar só uma
            raise ja_avaliada
        raise
    if not res.data:
        raise HTTPException(status_code=400, detail="Erro ao salvar avaliação do cliente.")

    registro = res.data[0]
    if registro.get("mecanico_id"):  # estrelas_media/total_avaliacoes do mecânico: trigger do banco
        usr = supabase.table("usuarios").select("nome").eq("id", registro["mecanico_id"]).execute().data
        registro["mecanico_nome"] = usr[0]["nome"] if usr else None
    return registro


def processar_avaliacoes_automaticas(agora: Optional[datetime] = None) -> dict:
    """
    Envia avaliação automática via WhatsApp (Evolution/Baileys ou mock) para OS pagas há >= 24h
    que ainda não tiveram envio manual/automático e ainda não foram avaliadas.
    """
    ref = agora or datetime.now(timezone.utc)
    corte_24h = (ref - timedelta(hours=24)).isoformat()
    janela_max = (ref - timedelta(days=14)).isoformat()

    pendentes = (
        supabase.table("ordens_servico")
        .select("id, empresa_id, clientes(nome, telefone), veiculos(modelo, placa), empresas(nome_fantasia)")
        .eq("status", "PAGO")
        .is_("avaliacao_enviada_em", "null")
        .lte("pago_em", corte_24h)
        .gte("pago_em", janela_max)
        .order("pago_em")
        .limit(50)
        .execute()
        .data
        or []
    )

    enviados = 0
    ignorados = 0
    for os_row in pendentes:
        os_id = str(os_row["id"])
        if _ja_avaliada(os_id):
            _marcar_envio_avaliacao(os_id, "JA_AVALIADA", ref)
            ignorados += 1
            continue

        cliente = os_row.get("clientes") or {}
        telefone = (cliente.get("telefone") or "").strip()
        if not telefone:
            _marcar_envio_avaliacao(os_id, "SEM_TELEFONE", ref)
            ignorados += 1
            continue

        nome_cliente = cliente.get("nome") or "Cliente"
        nome_oficina = (os_row.get("empresas") or {}).get("nome_fantasia") or "nossa oficina"
        veiculo = os_row.get("veiculos") or {}
        veiculo_txt = " ".join(p for p in [veiculo.get("modelo"), veiculo.get("placa")] if p) or "seu veículo"
        _, _, url_completa = _link_publico_avaliacao(os_id)

        texto = (
            f"Olá, {nome_cliente}! Aqui é da {nome_oficina}.\n"
            f"Como ficou o serviço no {veiculo_txt}? Leva menos de 1 minuto para avaliar (link válido por 7 dias):\n"
            f"{url_completa}"
        )
        res_wpp = enviar_mensagem_whatsapp(telefone, texto)
        if res_wpp.get("ok"):
            _marcar_envio_avaliacao(os_id, "WHATSAPP_AUTO", ref)
            enviados += 1
        else:
            _marcar_envio_avaliacao(os_id, "FALHA_ENVIO", ref)
            ignorados += 1

    return {"verificadas": len(pendentes), "enviadas": enviados, "ignoradas": ignorados}


# ==========================================
# 4. PRÉVIA E LANÇAMENTO DA FOLHA NO CONTAS A PAGAR
# ==========================================
_JORNADA_DIARIA_HORAS = 8.0


def _parse_mes_referencia(mes_referencia: str) -> tuple[int, int]:
    partes = (mes_referencia or "").strip().split("/")
    if len(partes) != 2 or not partes[0].isdigit() or not partes[1].isdigit():
        raise HTTPException(status_code=422, detail="Mês de referência: use o formato MM/AAAA, por exemplo 10/2026.")
    mes, ano = int(partes[0]), int(partes[1])
    if not (1 <= mes <= 12 and 2000 <= ano <= 2199):
        raise HTTPException(status_code=422, detail="Mês de referência: use o formato MM/AAAA, por exemplo 10/2026.")
    return mes, ano


def _segundos_hora(hora_str: str) -> Optional[int]:
    partes = (hora_str or "").strip().split(":")
    if len(partes) < 2:
        return None
    try:
        h = int(partes[0])
        m = int(partes[1])
        s = int(partes[2]) if len(partes) > 2 else 0
    except ValueError:
        return None
    return h * 3600 + m * 60 + s


def _calcular_horas_extras(pontos: list[dict], jornada_horas: float = _JORNADA_DIARIA_HORAS) -> float:
    por_dia: dict[str, dict[str, list[int]]] = {}
    for p in pontos:
        dia = str(p.get("data") or "")[:10]
        tipo = p.get("tipo")
        seg = _segundos_hora(str(p.get("hora") or ""))
        if not dia or not tipo or seg is None:
            continue
        por_dia.setdefault(dia, {}).setdefault(tipo, []).append(seg)

    total_extras = 0.0
    for regs in por_dia.values():
        entradas = regs.get("ENTRADA")
        saidas = regs.get("SAIDA")
        if not entradas or not saidas:
            continue
        trabalhado = max(saidas) - min(entradas)
        if trabalhado <= 0:
            continue
        almoco_sai = sorted(regs.get("ALMOCO_SAIDA") or [])
        almoco_ret = sorted(regs.get("ALMOCO_RETORNO") or [])
        if almoco_sai and almoco_ret:
            intervalo = sum(max(0, r - s) for s, r in zip(almoco_sai, almoco_ret))
            if intervalo > 0:
                trabalhado -= intervalo
        horas_dia = max(0.0, trabalhado / 3600.0)
        if horas_dia > jornada_horas:
            total_extras += horas_dia - jornada_horas
    return round(total_extras, 2)


def _vendas_pagas_no_mes(empresa_id: str, mes: int, ano: int) -> dict[str, tuple[float, float]]:
    linhas = supabase.table("ordens_servico").select(
        "mecanico_responsavel_id, total_mao_obra, total_pecas, data_fechamento, data_abertura"
    ).eq("empresa_id", empresa_id).eq("status", "PAGO").execute().data or []

    totais: dict[str, tuple[float, float]] = {}
    for row in linhas:
        mec_id = row.get("mecanico_responsavel_id")
        ref = row.get("data_fechamento") or row.get("data_abertura")
        if not mec_id or not ref:
            continue
        try:
            dt = para_br(str(ref))
        except (ValueError, TypeError):
            continue
        if dt.month != mes or dt.year != ano:
            continue
        mo, peca = totais.get(str(mec_id), (0.0, 0.0))
        totais[str(mec_id)] = (
            mo + float(row.get("total_mao_obra") or 0.0),
            peca + float(row.get("total_pecas") or 0.0),
        )
    return totais


def calcular_previa_folha(empresa_id: str, mes_referencia: str) -> FolhaPreviaResponse:
    mes, ano = _parse_mes_referencia(mes_referencia)
    usuarios = supabase.table("usuarios").select(
        "id, nome, cargo, salario_base, vale_transporte, vale_refeicao, "
        "comissao_servico_pct, comissao_peca_pct, paga_hora_extra, valor_hora_extra"
    ).eq("empresa_id", empresa_id).eq("ativo", True).execute().data or []

    if not usuarios:
        raise HTTPException(status_code=400, detail="Nenhum colaborador ativo cadastrado para gerar folha.")

    vendas_por_mec = _vendas_pagas_no_mes(empresa_id, mes, ano)

    pontos_por_usuario: dict[str, list[dict]] = {}
    if any(u.get("paga_hora_extra") and float(u.get("valor_hora_extra") or 0.0) > 0 for u in usuarios):
        ultimo_dia = calendar.monthrange(ano, mes)[1]
        inicio_mes = f"{ano:04d}-{mes:02d}-01"
        fim_mes = f"{ano:04d}-{mes:02d}-{ultimo_dia:02d}"
        pontos = supabase.table("pontos_eletronicos").select(
            "usuario_id, data, hora, tipo"
        ).eq("empresa_id", empresa_id).eq("dentro_raio", True).gte("data", inicio_mes).lte("data", fim_mes).execute().data or []
        for p in pontos:
            uid = p.get("usuario_id")
            if uid:
                pontos_por_usuario.setdefault(str(uid), []).append(p)

    colaboradores: list[FolhaColaboradorPrevia] = []
    total_folha = 0.0
    for u in usuarios:
        uid = str(u.get("id") or "00000000-0000-0000-0000-000000000000")
        salario = float(u.get("salario_base") or 0.0)
        vt = float(u.get("vale_transporte") or 0.0)
        vr = float(u.get("vale_refeicao") or 0.0)
        pct_serv = float(u.get("comissao_servico_pct") or 0.0)
        pct_peca = float(u.get("comissao_peca_pct") or 0.0)
        mo_mec, pecas_mec = vendas_por_mec.get(uid, (0.0, 0.0))
        com_serv = round(mo_mec * (pct_serv / 100.0), 2)
        com_peca = round(pecas_mec * (pct_peca / 100.0), 2)
        total_com = round(com_serv + com_peca, 2)

        horas_extras = 0.0
        valor_he = 0.0
        valor_hora_extra = float(u.get("valor_hora_extra") or 0.0)
        if u.get("paga_hora_extra") and valor_hora_extra > 0:
            horas_extras = _calcular_horas_extras(pontos_por_usuario.get(uid, []))
            valor_he = round(horas_extras * valor_hora_extra, 2)

        liquido = round(salario + vt + vr + total_com + valor_he, 2)
        total_folha += liquido
        colaboradores.append(
            FolhaColaboradorPrevia(
                usuario_id=uid,
                nome=u.get("nome") or "",
                cargo=u.get("cargo"),
                salario_base=round(salario, 2),
                vale_transporte=round(vt, 2),
                vale_refeicao=round(vr, 2),
                comissao_servico_pct=pct_serv,
                comissao_peca_pct=pct_peca,
                comissao_servico=com_serv,
                comissao_peca=com_peca,
                total_comissoes=total_com,
                horas_extras=horas_extras,
                valor_horas_extras=valor_he,
                total_liquido=liquido,
            )
        )

    return FolhaPreviaResponse(
        mes_referencia=f"{mes:02d}/{ano:04d}",
        total_funcionarios=len(colaboradores),
        valor_total_folha=round(total_folha, 2),
        colaboradores=colaboradores,
    )


def lancar_folha_contas_a_pagar(empresa_id: str, dados: LancarFolhaInput) -> LancarFolhaResponse:
    previa = calcular_previa_folha(empresa_id, dados.mes_referencia)

    total_folha = 0.0
    for colab in previa.colaboradores:
        vales = (colab.vale_transporte + colab.vale_refeicao) if dados.incluir_vales else 0.0
        total_folha += colab.salario_base + vales + colab.total_comissoes + colab.valor_horas_extras
    total_folha = round(total_folha, 2)

    if total_folha <= 0:
        raise HTTPException(status_code=400, detail="O valor total da folha calculada é R$ 0,00.")

    # Data de vencimento
    vencimento = dados.data_vencimento
    if not vencimento:
        cfg = supabase.table("configuracoes_empresa").select("dia_pagamento_folha").eq("empresa_id", empresa_id).execute().data
        dia_folha = int(cfg[0].get("dia_pagamento_folha") or 5) if cfg else 5

        hoje = agora_br().date()
        # Se hoje já passou do dia_folha, lança pro próximo mês, senão pro mês atual
        ano = hoje.year
        mes = hoje.month
        if hoje.day > dia_folha:
            mes += 1
            if mes > 12:
                mes = 1
                ano += 1
        # dia 31 em fevereiro vira o último dia do mês
        vencimento = date(ano, mes, min(dia_folha, calendar.monthrange(ano, mes)[1]))

    descricao = dados.descricao_custom or f"Folha de Pagamento Equipe - Ref: {dados.mes_referencia}"

    transacao_data = {
        "empresa_id": empresa_id,
        "tipo": "DESPESA",
        "categoria": "FOLHA_PAGAMENTO",
        "descricao": descricao,
        "valor": total_folha,
        "data_vencimento": str(vencimento),
        "status": "PENDENTE",
        "observacoes": (
            f"Lançamento automático de folha ({previa.total_funcionarios} funcionários). "
            f"Inclui vales: {'Sim' if dados.incluir_vales else 'Não'}."
        ),
    }

    res_trans = supabase.table("transacoes_financeiras").insert(transacao_data).execute()
    if not res_trans.data:
        raise HTTPException(status_code=400, detail="Erro ao gerar conta a pagar da folha no módulo financeiro.")

    transacao = res_trans.data[0]

    return LancarFolhaResponse(
        sucesso=True,
        total_funcionarios=previa.total_funcionarios,
        valor_total_folha=total_folha,
        transacao_id=transacao["id"],
        mensagem=f"Folha de R$ {total_folha:,.2f} lançada com sucesso no Contas a Pagar com vencimento em {vencimento.strftime('%d/%m/%Y')}."
    )


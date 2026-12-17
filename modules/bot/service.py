"""Entrada única do bot de WhatsApp: Camada 0 (sem IA) → estado pendente → Gemini → fluxos de OS."""
import base64
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from core import tempo
from core.database import supabase

from . import camada0, fluxos, gemini, identidade, sessao
from .schemas import AlertaRequest, EventoRequest

IGNORAR = {"acao": "ignorar", "texto": None}
INTERVALO_AJUDA = timedelta(minutes=30)
_COOLDOWN_ALERTA_S = 3600
# shortcut: o cooldown vive na memória de cada worker (até 2 e-mails/h por tipo); mover para o banco se incomodar.
_ultimo_alerta: dict[str, float] = {}


def _responder(texto: Optional[str]) -> dict:
    return {"acao": "responder", "texto": texto} if texto else IGNORAR


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _registrar_mensagem(wamid: str, chave: str) -> bool:
    """False se o wamid já foi visto (o Baileys pode reentregar): INSERT ... ON CONFLICT DO NOTHING."""
    novo = supabase.table("bot_mensagens_processadas").upsert(
        {"wamid": wamid, "telefone": chave}, on_conflict="wamid", ignore_duplicates=True
    ).execute().data
    return bool(novo)


def _estourou_teto_por_minuto(chave: str) -> bool:
    limite = int(os.getenv("BOT_LIMITE_MSG_MIN", "30"))
    desde = (_agora() - timedelta(minutes=1)).isoformat()
    res = supabase.table("bot_mensagens_processadas").select("wamid", count="exact").eq("telefone", chave).gte("recebida_em", desde).execute()
    return (res.count or 0) > limite  # a mensagem atual já está contada


RESP_NAO_ENTENDI = "Não entendi 🤔 Fala de outro jeito, por exemplo: 'abre OS pra placa ABC1D23' ou 'lança óleo 5W30 na 1239'. Mande *ajuda* para ver tudo o que eu faço."
RESP_IA_LIMITE = "Limite diário do assistente atingido, volta amanhã ou fala com o suporte."
# shortcut: o aviso de "limite do dia" por e-mail vive na memória do worker (pode repetir após restart); mover para o banco se incomodar.
_avisou_limite: set[tuple] = set()


def _ajuda(quem: dict, s: Optional[dict]) -> Optional[str]:
    """Ajuda genérica, no máximo 1x a cada 30 min por telefone; fora disso, silêncio."""
    ultima = sessao.parse((s or {}).get("ultima_ajuda_em"))
    if ultima and sessao.agora() - ultima < INTERVALO_AJUDA:
        return None
    supabase.table("bot_sessoes").upsert(
        {"telefone": quem["chave"], "empresa_id": quem["empresa_id"], "usuario_id": quem["usuario_id"], "ultima_ajuda_em": sessao.agora().isoformat()},
        on_conflict="telefone",
    ).execute()
    suporte = "".join(c for c in os.getenv("BOT_WHATSAPP_SUPORTE", "") if c.isdigit())
    return camada0.RESP_AJUDA + (f" Dúvidas do sistema: fale com o suporte {suporte}." if suporte else "")


def _estado(ctx: fluxos.Ctx, req: EventoRequest) -> Optional[str]:
    """Confirmação pendente e ainda válida: o estado vem antes de qualquer conversa. Expirada: descarta em silêncio."""
    s = ctx.sessao
    if not s or s["estado"] == "OCIOSO":
        return None
    if not sessao.pendente_valido(s):
        sessao.limpar(ctx.chave)
        # quem confirma depois dos 30 min precisa saber que nada foi feito
        return fluxos.RESP_EXPIROU if req.tipo == "texto" and camada0.tokens(req.texto or "") in (["1"], ["sim"]) else None
    if req.tipo != "texto":
        return None  # áudio é pedido novo; o rascunho segue valendo até expirar
    texto = req.texto or ""
    resposta = camada0.resposta_estado_pendente(texto)
    if resposta == camada0.RESP_CANCELADO:
        sessao.limpar(ctx.chave)
        return resposta
    if resposta is None:
        # fora do formato: o rascunho fica e a IA decide se é correção/complemento ou pedido novo (_entender)
        resposta = fluxos.responder_estado(ctx, texto)
    return resposta


def _limite_ia(quem: dict) -> Optional[str]:
    if gemini.chamadas_hoje(str(quem["empresa_id"])) < int(os.getenv("BOT_LIMITE_IA_DIA", "300")):
        return None
    marca = (str(quem["empresa_id"]), tempo.agora_br().date())
    if marca not in _avisou_limite:
        _avisou_limite.add(marca)
        from services.notificacoes import enviar_alerta_bot
        enviar_alerta_bot(tipo="limite_ia_dia", detalhe=f"empresa {quem['empresa_id']}")
    return RESP_IA_LIMITE


def _entender(ctx: fluxos.Ctx, req: EventoRequest) -> Optional[str]:
    """Gemini + execução. None = não é trabalho de OS (o chamador manda a ajuda)."""
    quem = ctx.quem
    if req.tipo != "texto" and not (quem.get("recursos") or {}).get("ia_audio"):
        return f"Áudio e foto de nota estão no plano {quem.get('plano_nome', 'superior')}. Por aqui, manda em texto: 'lança 4 óleo 5W30 na 1239'."
    audio = None
    if req.tipo != "texto":
        try:
            audio = base64.b64decode(req.midia_base64 or "", validate=True)  # (nome histórico: vale para áudio e imagem)
        except Exception:
            audio = None
        if not audio:
            return None
    elif not (req.texto or "").strip():
        return None
    if (limite := _limite_ia(quem)):
        return limite
    usuario = {"empresa_id": quem["empresa_id"], "usuario_id": quem["usuario_id"]}
    try:
        if req.tipo == "imagem":
            nota = gemini.extrair_nota(usuario, req.texto, audio, req.midia_mimetype, fluxos.resumo_foco(ctx))
            return fluxos.executar_nota(ctx, nota)
        pendente = fluxos.resumo_pendente(ctx)
        extr = gemini.extrair_comando(usuario, req.tipo, req.texto, audio, req.midia_mimetype, fluxos.resumo_foco(ctx), pendente)
    except gemini.GeminiIndisponivel:
        return fluxos.RESP_ERRO  # o rascunho continua valendo
    if pendente:
        if extr.intencao == "complementar_rascunho":
            return fluxos.ajustar_rascunho(ctx, extr)
        if not extr.eh_demanda_os or extr.intencao == "outro":
            return fluxos.lembrar(ctx)  # nunca fica mudo com uma pergunta em aberto
        sessao.limpar(ctx.chave)  # pedido novo: o rascunho antigo cai
    return fluxos.executar(ctx, extr)


def processar_evento(req: EventoRequest) -> dict:
    """{acao: 'ignorar' | 'responder', texto}. Ordem: identifica → dedup → teto/min → estado pendente → saudação → Gemini → ajuda."""
    quem = identidade.identificar(req.telefone)
    if not quem:  # lead, número desconhecido, plano sem bot: silêncio e nada gravado
        return IGNORAR
    chave = quem["chave"]
    if not _registrar_mensagem(req.wamid, chave) or _estourou_teto_por_minuto(chave):
        return IGNORAR

    ctx = fluxos.Ctx(quem=quem, chave=chave, sessao=sessao.ler(chave))
    resposta = _estado(ctx, req)
    if resposta is None and req.tipo == "texto" and camada0.eh_sair(req.texto or ""):
        resposta = fluxos.sair_do_foco(ctx)
    if resposta is None and req.tipo == "texto":
        resposta = camada0.resposta_social(req.texto or "", quem["nome"], tempo.agora_br())
    if resposta is None:
        ctx.sessao = sessao.ler(chave)  # o estado pode ter sido limpo acima
        resposta = _entender(ctx, req)
    if resposta is None:
        resposta = _ajuda(quem, ctx.sessao) or (RESP_NAO_ENTENDI if req.tipo == "texto" or req.midia_base64 else None)

    acao = "responder" if resposta else "ignorar"
    supabase.table("bot_mensagens_processadas").update({"acao_tomada": acao}).eq("wamid", req.wamid).execute()
    return _responder(resposta)


def alertar(req: AlertaRequest) -> bool:
    """E-mail ao fundador quando o bot cai; no máximo 1 por tipo/hora."""
    agora = time.monotonic()
    if agora - _ultimo_alerta.get(req.tipo, -_COOLDOWN_ALERTA_S) < _COOLDOWN_ALERTA_S:
        return False
    _ultimo_alerta[req.tipo] = agora
    from services.notificacoes import enviar_alerta_bot
    return enviar_alerta_bot(tipo=req.tipo, detalhe=req.detalhe)

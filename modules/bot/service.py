"""Entrada única do bot de WhatsApp (Fase 1: Camada 0). Quem decide o que é OS é a Fase 2 (Gemini)."""
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from core import tempo
from core.database import supabase

from . import camada0, identidade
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


def _parse(ts: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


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


def _sessao(chave: str) -> Optional[dict]:
    rows = supabase.table("bot_sessoes").select("estado, rascunho_expira_em, ultima_ajuda_em").eq("telefone", chave).execute().data
    return rows[0] if rows else None


def _limpar_estado(chave: str) -> None:
    supabase.table("bot_sessoes").update({"estado": "OCIOSO", "rascunho_payload": {}, "rascunho_expira_em": None, "updated_at": _agora().isoformat()}).eq("telefone", chave).execute()


def _resolver_estado(chave: str, sessao: Optional[dict], texto: str) -> Optional[str]:
    """Confirmação pendente e ainda válida: o estado vem antes de qualquer conversa. Expirada: descarta em silêncio."""
    if not sessao or sessao["estado"] == "OCIOSO":
        return None
    expira = _parse(sessao.get("rascunho_expira_em"))
    if not expira or expira <= _agora():
        _limpar_estado(chave)
        return None
    resposta = camada0.resposta_estado_pendente(texto)
    if resposta == camada0.RESP_CANCELADO:
        _limpar_estado(chave)
    return resposta


def _ajuda(quem: dict, sessao: Optional[dict]) -> Optional[str]:
    """Ajuda genérica, no máximo 1x a cada 30 min por telefone; fora disso, silêncio."""
    ultima = _parse((sessao or {}).get("ultima_ajuda_em"))
    if ultima and _agora() - ultima < INTERVALO_AJUDA:
        return None
    supabase.table("bot_sessoes").upsert(
        {"telefone": quem["chave"], "empresa_id": quem["empresa_id"], "usuario_id": quem["usuario_id"], "ultima_ajuda_em": _agora().isoformat()},
        on_conflict="telefone",
    ).execute()
    suporte = "".join(c for c in os.getenv("BOT_WHATSAPP_SUPORTE", "") if c.isdigit())
    return camada0.RESP_AJUDA + (f" Dúvidas do sistema: fale com o suporte {suporte}." if suporte else "")


def processar_evento(req: EventoRequest) -> dict:
    """{acao: 'ignorar' | 'responder', texto}. Ordem: identifica → dedup → teto/min → estado pendente → saudação → ajuda."""
    quem = identidade.identificar(req.telefone)
    if not quem:  # lead, número desconhecido, plano sem bot: silêncio e nada gravado
        return IGNORAR
    chave = quem["chave"]
    if not _registrar_mensagem(req.wamid, chave) or _estourou_teto_por_minuto(chave):
        return IGNORAR

    texto = req.texto or ""
    sessao = _sessao(chave)
    resposta = _resolver_estado(chave, sessao, texto)
    if resposta is None and req.tipo == "texto":
        resposta = camada0.resposta_social(texto, quem["nome"], tempo.agora_br())
    if resposta is None:
        resposta = _ajuda(quem, sessao)  # Fase 2: aqui entra o Gemini; a ajuda passa a ser só para eh_demanda_os=false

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

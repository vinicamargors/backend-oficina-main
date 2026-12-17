"""Camada 0 do bot: o que se resolve sem IA e sem banco (saudação, agradecimento, respostas do estado pendente)."""
import re
import unicodedata
from datetime import datetime

SAUDACOES = {"oi", "ola", "bom dia", "boa tarde", "boa noite", "eai", "e ai", "opa", "fala"}
AGRADECIMENTOS = {"obrigado", "obrigada", "obg", "valeu", "vlw", "tmj", "blz", "beleza", "ok", "👍", "🙏"}
_REFORCO = {"muito", "mto", "demais"}
CANCELAR = {"0", "cancelar", "nao", "sair", "voltar", "menu"}
SAIR = {"sair", "voltar", "menu", "inicio"}

RESP_AGRADECIMENTO = "Não há de que, precisando é só chamar."
RESP_CANCELADO = "Cancelado."
RESP_PENDENTE = "Responda *1* para confirmar ou *0* para cancelar."
RESP_AJUDA = ("🔧 *O que eu faço* (por texto ou áudio):\n"
              "• *Abrir OS*: 'abre OS pro Civic ABC1D23 do Marcos, barulho na suspensão'\n"
              "• *Lançar peças e mão de obra*: 'lança 4 óleo 5W30 a 45 e mão de obra 120 na 1239'\n"
              "• *Foto da nota* de peças: mando os itens pra você confirmar\n"
              "• *Mudar etapa*: 'a 1239 tá pronta', 'começou a 1240'\n"
              "• *Marcar paga*: 'a 1239 pagou no crédito em 3x'\n"
              "• *Ver OS*: 'OS abertas', 'como tá a do Marcos?'\n"
              "• *Orçamento pro cliente*: 'manda o orçamento da 1239' (te devolvo o link do WhatsApp do cliente)\n"
              "• *Sair* da OS: 'sair'")
MAX_PALAVRAS_SOCIAL = 4


def tokens(texto: str) -> list[str]:
    """Minúsculas, sem acento nem pontuação; 👍 e 🙏 contam como palavra. 'bom diaaa' → ['bom', 'dia']."""
    t = unicodedata.normalize("NFKD", (texto or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"([a-z])\1+", r"\1", t)  # alongamento: oii, diaaa, obrigadooo (nenhuma palavra da lista tem letra dobrada)
    return re.findall(r"[a-z0-9]+|👍|🙏", t)


def eh_agradecimento(palavras: list[str]) -> bool:
    return 0 < len(palavras) <= MAX_PALAVRAS_SOCIAL and all(p in AGRADECIMENTOS or p in _REFORCO for p in palavras) \
        and any(p in AGRADECIMENTOS for p in palavras)


def eh_saudacao(palavras: list[str]) -> bool:
    return 0 < len(palavras) <= MAX_PALAVRAS_SOCIAL and " ".join(palavras) in SAUDACOES


def cumprimento(agora_br: datetime) -> str:
    """O cumprimento segue o relógio de São Paulo, não o que o mecânico escreveu."""
    h = agora_br.hour
    return "Bom dia" if 5 <= h < 12 else "Boa tarde" if 12 <= h < 18 else "Boa noite"


def resposta_social(texto: str, nome: str, agora_br: datetime) -> str | None:
    """Resposta pronta se a mensagem INTEIRA for saudação ou agradecimento; senão None (vai adiante)."""
    p = tokens(texto)
    if eh_saudacao(p):
        primeiro = nome.split()[0] if nome.strip() else ""
        return f"{cumprimento(agora_br)}{', ' + primeiro if primeiro else ''}! Como posso te ajudar?"
    if eh_agradecimento(p):
        return RESP_AGRADECIMENTO
    if p in (["ajuda"], ["help"], ["o", "que", "voce", "faz"]):
        return RESP_AJUDA
    return None


def resposta_estado_pendente(texto: str) -> str | None:
    """Com confirmação pendente o estado vem antes da conversa: 'ok'/'blz' NUNCA confirmam (ruído de oficina) nem viram agradecimento."""
    p = tokens(texto)
    if len(p) == 1 and p[0] in CANCELAR:
        return RESP_CANCELADO
    if eh_agradecimento(p):
        return RESP_PENDENTE
    return None


def eh_sair(texto: str) -> bool:
    """'sair', 'voltar', 'menu' sozinhos (ou 'sair da os'): larga a OS em foco, sem IA."""
    p = [x for x in tokens(texto) if x not in {"da", "do", "de", "a", "o", "os", "essa", "esta"}]
    return bool(p) and p[0] in SAIR and len(p) <= 2

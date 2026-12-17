"""Bot de WhatsApp, Fase 1 (Camada 0): telefone, saudação, dedup, tetos, estado pendente e alerta. Sem rede, sem banco."""
import os

os.environ.setdefault("SUPABASE_URL", "http://localhost")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "test")

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from core import tempo
from modules.bot import camada0, fluxos, gemini, service, sessao
from modules.bot.identidade import chave_telefone
from modules.bot.schemas import AlertaRequest, EventoRequest

QUEM = {"usuario_id": "u1", "empresa_id": "e1", "nome": "Zé da Silva", "cargo": "MECANICO", "chave": "1199998888",
        "recursos": {"bot_whatsapp": True, "ia_audio": True}, "plano_nome": "PRO"}


def _hora(h):
    return datetime(2026, 12, 15, h, 0, tzinfo=tempo.FUSO_BR)


class _Q:
    """Supabase de mentira, em memória: só o que o bot usa."""
    def __init__(self, db, nome):
        self.linhas, self.filtros, self.modo, self.payload, self.contar = db[nome], [], "select", None, False

    def select(self, *_, count=None):
        self.contar = bool(count)
        return self

    def eq(self, col, val):
        self.filtros.append(lambda r: r.get(col) == val)
        return self

    def gt(self, col, val):
        self.filtros.append(lambda r: (r.get(col) or "") > val)
        return self

    def gte(self, col, val):
        self.filtros.append(lambda r: r.get(col, "") >= val)
        return self

    def upsert(self, row, on_conflict, ignore_duplicates=False):
        self.modo, self.payload, self.chave, self.ignorar = "upsert", row, on_conflict, ignore_duplicates
        return self

    def update(self, valores):
        self.modo, self.payload = "update", valores
        return self

    def execute(self):
        if self.modo == "upsert":
            igual = next((r for r in self.linhas if r[self.chave] == self.payload[self.chave]), None)
            if igual and self.ignorar:
                return SimpleNamespace(data=[], count=None)
            if igual:
                igual.update(self.payload)
                return SimpleNamespace(data=[igual], count=None)
            nova = {"recebida_em": datetime.now(timezone.utc).isoformat(), "estado": "OCIOSO", **self.payload}
            self.linhas.append(nova)
            return SimpleNamespace(data=[nova], count=None)
        alvo = [r for r in self.linhas if all(f(r) for f in self.filtros)]
        if self.modo == "update":
            for r in alvo:
                r.update(self.payload)
        return SimpleNamespace(data=alvo, count=len(alvo) if self.contar else None)


@pytest.fixture
def bot(monkeypatch):
    db = {"bot_mensagens_processadas": [], "bot_sessoes": []}
    falso = SimpleNamespace(table=lambda nome: _Q(db, nome))
    monkeypatch.setattr(service, "supabase", falso)
    monkeypatch.setattr(sessao, "supabase", falso)
    # Fase 1 não testa a IA: o Gemini responde "não é demanda de OS" e o resto cai na ajuda
    nao_os = gemini.ExtracaoComando.model_validate(gemini._completar({"eh_demanda_os": False, "intencao": "outro"}))
    monkeypatch.setattr(gemini, "extrair_comando", lambda *a, **k: nao_os)
    monkeypatch.setattr(gemini, "chamadas_hoje", lambda _e: 0)
    monkeypatch.setattr(fluxos, "resumo_foco", lambda _c: None)
    monkeypatch.setattr(service.identidade, "identificar", lambda _tel: QUEM)
    monkeypatch.setattr(service, "tempo", SimpleNamespace(agora_br=lambda: _hora(15)))
    monkeypatch.delenv("BOT_WHATSAPP_SUPORTE", raising=False)
    monkeypatch.delenv("BOT_LIMITE_MSG_MIN", raising=False)
    return db


def _msg(texto, wamid="w1", tipo="texto"):
    return service.processar_evento(EventoRequest(wamid=wamid, telefone="5511999998888", tipo=tipo, texto=texto))


# ------------------------------------------------------------------ telefone
@pytest.mark.cenario("BOT1-1", "Chave do telefone: com/sem 55 e com/sem o 9 viram a mesma chave DDD+8; lixo e número de fora viram None")
@pytest.mark.parametrize("entrada, esperado", [
    ("5511999998888", "1199998888"), ("551199998888", "1199998888"), ("11999998888", "1199998888"), ("1199998888", "1199998888"),
    ("(11) 99999-8888", "1199998888"), ("+55 11 99999-8888", "1199998888"),
    ("55999998888", "5599998888"),      # DDD 55 (RS) sem código do país: o 55 é DDD, não país
    ("555599998888", "5599998888"),     # DDD 55 com código do país
    ("11999", None), ("abc---", None), ("", None), (None, None), ("0199998888", None), ("5511399998888", None),
    ("1234567890123456", None), ("123456789@lid", None),
])
def test_chave_telefone(entrada, esperado):
    assert chave_telefone(entrada) == esperado


# ------------------------------------------------------------------ saudação e agradecimento (puro)
@pytest.mark.cenario("BOT1-2", "O cumprimento segue o horário de São Paulo, não o que o mecânico escreveu")
@pytest.mark.parametrize("hora, esperado", [(4, "Boa noite"), (5, "Bom dia"), (11, "Bom dia"), (12, "Boa tarde"), (17, "Boa tarde"), (18, "Boa noite"), (23, "Boa noite")])
def test_cumprimento_pelo_relogio(hora, esperado):
    assert camada0.resposta_social("bom dia", "Zé da Silva", _hora(hora)) == f"{esperado}, Zé! Como posso te ajudar?"


@pytest.mark.cenario("BOT1-3", "Só mensagem inteira conta: 'bom dia, abre OS pra ABC1D23' NÃO é saudação; alongamento, emoji e acento contam")
def test_social_so_mensagem_inteira():
    assert camada0.resposta_social("Bom dia, abre OS pra placa ABC1D23", "Zé", _hora(9)) is None
    assert camada0.resposta_social("bom dia obrigado", "Zé", _hora(9)) is None
    assert camada0.resposta_social("sim", "Zé", _hora(9)) is None
    assert camada0.resposta_social("Olá!!", "Zé", _hora(9)).startswith("Bom dia, Zé")
    assert camada0.resposta_social("BOM DIAAA", "Zé", _hora(9)).startswith("Bom dia, Zé")
    assert camada0.resposta_social("oii", "", _hora(9)) == "Bom dia! Como posso te ajudar?"
    for ag in ("valeu", "Valeu!", "vlw 👍", "muito obrigado", "obrigadooo", "🙏", "👍🏽", "tmj", "ok"):
        assert camada0.resposta_social(ag, "Zé", _hora(9)) == camada0.RESP_AGRADECIMENTO, ag


@pytest.mark.cenario("BOT1-4", "Confirmação pendente: 'ok'/'blz' nunca confirmam nem viram agradecimento; só 0/cancelar/não cancelam")
def test_estado_pendente_no_texto():
    for ok in ("ok", "blz", "👍", "valeu"):
        assert camada0.resposta_estado_pendente(ok) == camada0.RESP_PENDENTE, ok
    for cancela in ("0", "cancelar", "Cancelar!", "não"):
        assert camada0.resposta_estado_pendente(cancela) == camada0.RESP_CANCELADO, cancela
    for outro in ("1", "sim", "4 óleo 5w30", "cancelar tudo"):
        assert camada0.resposta_estado_pendente(outro) is None, outro


# ------------------------------------------------------------------ fluxo da API
@pytest.mark.cenario("BOT1-5", "Número fora da lista (ou sem plano): silêncio e NADA gravado")
def test_desconhecido_fica_em_silencio(bot, monkeypatch):
    monkeypatch.setattr(service.identidade, "identificar", lambda _tel: None)
    assert _msg("oi") == service.IGNORAR
    assert bot == {"bot_mensagens_processadas": [], "bot_sessoes": []}


@pytest.mark.cenario("BOT1-6", "Mecânico da lista manda 'bom dia' às 15h → 'Boa tarde, Zé!'; agradece → resposta pronta; sem cabeçalho")
def test_saudacao_e_agradecimento(bot):
    assert _msg("Bom dia!", "w1") == {"acao": "responder", "texto": "Boa tarde, Zé! Como posso te ajudar?"}
    assert _msg("valeu", "w2") == {"acao": "responder", "texto": "Não há de que, precisando é só chamar."}
    assert [r["acao_tomada"] for r in bot["bot_mensagens_processadas"]] == ["responder", "responder"]


@pytest.mark.cenario("BOT1-7", "Mesmo wamid duas vezes (reentrega do Baileys) → a segunda é ignorada")
def test_dedup_por_wamid(bot):
    assert _msg("oi", "w1")["acao"] == "responder"
    assert _msg("oi", "w1") == service.IGNORAR
    assert len(bot["bot_mensagens_processadas"]) == 1


@pytest.mark.cenario("BOT1-8", "Teto de mensagens por minuto por telefone: acima de BOT_LIMITE_MSG_MIN → silêncio")
def test_teto_por_minuto(bot, monkeypatch):
    monkeypatch.setenv("BOT_LIMITE_MSG_MIN", "2")
    assert [_msg("oi", f"w{i}")["acao"] for i in range(4)] == ["responder", "responder", "ignorar", "ignorar"]


@pytest.mark.cenario("BOT1-9", "Texto que não é social recebe a ajuda no máximo 1x a cada 30 min (depois, um 'não entendi' curto); áudio também; com suporte configurado, cita o número")
def test_ajuda_uma_vez_a_cada_30_min(bot, monkeypatch):
    monkeypatch.setenv("BOT_WHATSAPP_SUPORTE", "+55 (11) 91234-5678")
    primeira = _msg("preciso de ajuda com o sistema", "w1")
    assert primeira["acao"] == "responder" and primeira["texto"].startswith("🔧 *O que eu faço*")
    assert "suporte 5511912345678" in primeira["texto"]
    assert _msg("alguém aí?", "w2") == {"acao": "responder", "texto": service.RESP_NAO_ENTENDI}  # nunca mudo com texto
    assert _msg(None, "w3", tipo="audio") == service.IGNORAR
    bot["bot_sessoes"][0]["ultima_ajuda_em"] = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
    assert _msg(None, "w4", tipo="audio")["acao"] == "responder"


@pytest.mark.cenario("BOT1-10", "Pedido junto com cumprimento NÃO vira saudação (ainda não há Gemini na Fase 1: cai na ajuda)")
def test_pedido_com_cumprimento_nao_e_saudacao(bot):
    r = _msg("Bom dia, abre OS pra placa ABC1D23", "w1")
    assert r["acao"] == "responder" and "Boa tarde" not in r["texto"] and "Bom dia" not in r["texto"]


def _pendente(bot, minutos):
    bot["bot_sessoes"].append({"telefone": "1199998888", "estado": "AGUARDANDO_CONFIRMACAO_ITENS", "rascunho_payload": {"x": 1},
                               "rascunho_expira_em": (datetime.now(timezone.utc) + timedelta(minutes=minutos)).isoformat()})
    return bot["bot_sessoes"][0]


@pytest.mark.cenario("BOT1-11", "Com confirmação pendente: 'ok' não confirma e não vira agradecimento; '0' cancela e limpa o rascunho")
def test_pendente_ok_nao_confirma_e_zero_cancela(bot):
    sessao = _pendente(bot, 10)
    assert _msg("ok", "w1") == {"acao": "responder", "texto": camada0.RESP_PENDENTE}
    assert sessao["estado"] == "AGUARDANDO_CONFIRMACAO_ITENS"
    assert _msg("0", "w2") == {"acao": "responder", "texto": camada0.RESP_CANCELADO}
    assert sessao["estado"] == "OCIOSO" and sessao["rascunho_payload"] == {} and sessao["rascunho_expira_em"] is None


@pytest.mark.cenario("BOT1-12", "Rascunho expirado é descartado em silêncio e a conversa segue normal")
def test_pendente_expirado(bot):
    sessao = _pendente(bot, -5)
    assert _msg("valeu", "w1") == {"acao": "responder", "texto": camada0.RESP_AGRADECIMENTO}
    assert sessao["estado"] == "OCIOSO"


# ------------------------------------------------------------------ alerta e contrato
@pytest.mark.cenario("BOT1-13", "Alerta de queda: no máximo 1 e-mail por tipo por hora")
def test_alerta_com_cooldown(monkeypatch):
    enviados = []
    monkeypatch.setattr("services.notificacoes.enviar_alerta_bot", lambda **kw: enviados.append(kw) or True)
    service._ultimo_alerta.clear()
    assert service.alertar(AlertaRequest(tipo="logged_out", detalhe="x")) is True
    assert service.alertar(AlertaRequest(tipo="logged_out")) is False
    assert service.alertar(AlertaRequest(tipo="reconectando_ha_10min")) is True
    assert [e["tipo"] for e in enviados] == ["logged_out", "reconectando_ha_10min"]


@pytest.mark.cenario("BOT1-14", "Contrato: evento exige X-Bot-Key; rotas do Typebot não existem mais; mídia acima de 5 MB é recusada")
def test_contrato_http(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app
    monkeypatch.setenv("BOT_API_KEY", "segredo")
    monkeypatch.setattr(service, "processar_evento", lambda req: {"acao": "ignorar", "texto": None})
    cli = TestClient(app)
    corpo = {"wamid": "w1", "telefone": "5511999998888", "tipo": "texto", "texto": "oi"}
    assert cli.post("/api/v1/bot/evento", json=corpo).status_code == 422                                   # sem o header
    assert cli.post("/api/v1/bot/evento", json=corpo, headers={"X-Bot-Key": "errada"}).status_code == 403
    ok = cli.post("/api/v1/bot/evento", json=corpo, headers={"X-Bot-Key": "segredo"})
    assert ok.status_code == 200 and ok.json() == {"acao": "ignorar", "texto": None}
    for rota in ("identificar", "buscar-veiculo", "abrir-os", "cadastro-rapido", "ia/processar-audio"):
        assert cli.post(f"/api/v1/bot/{rota}", json={}, headers={"X-Bot-Key": "segredo"}).status_code in (404, 405), rota
    with pytest.raises(ValidationError):
        EventoRequest(**corpo, midia_base64="x" * 7_000_001)

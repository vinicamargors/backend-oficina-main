"""Bot de WhatsApp, Fase 2: regras puras (preço, quantidade, estoque), RBAC de status, confirmação atômica e portões do plano. Sem rede."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from modules.bot import camada0, fluxos, gemini, precos, service, sessao
from modules.bot.schemas import EventoRequest


def _extr(**kw):
    return gemini.ExtracaoComando.model_validate(gemini._completar({"eh_demanda_os": True, **kw}))


# ------------------------------------------------------------------ preço
@pytest.mark.cenario("BOT2-1", "Tabela de preço: só venda = venda; custo+venda = os dois; só custo = margem; sem margem = a definir; mão de obra nunca tem custo")
@pytest.mark.parametrize("tipo,custo,venda,margem,esperado", [
    ("PECA", None, 500, 40, (None, 500, False)),
    ("PECA", 50, 90, 40, (50, 90, False)),
    ("PECA", 50, None, 40, (50, 70.0, False)),
    ("PECA", 50, None, None, (50, 0.0, True)),
    ("MAO_OBRA", 50, 180, 40, (None, 180, False)),
    ("TERCEIRIZADO", 30, None, 40, (None, 0.0, True)),
])
def test_tabela_de_preco(tipo, custo, venda, margem, esperado):
    r = precos.calcular_preco(tipo, custo, venda, margem, None)
    assert (r["custo"], r["venda"], r["a_definir"]) == esperado


@pytest.mark.cenario("BOT2-2", "Quantidade fracionada arredonda para cima e avisa; inteira passa direto")
def test_quantidade():
    assert precos.qtd_inteira(1.5) == (2, True)
    assert precos.qtd_inteira(4) == (4, False)
    assert precos.qtd_inteira(0) == (1, False)
    it = precos.montar_item({"descricao": "Mão de obra", "tipo": "MAO_OBRA", "quantidade": 1.5, "valor_custo": None, "valor_venda": 100}, [], None)
    assert it["quantidade"] == 2 and "você disse 1,5" in it["avisos"][0]


# ------------------------------------------------------------------ peça x estoque
ESTOQUE = [
    {"id": "e1", "nome": "Óleo 5W30 Sintético 1L", "custo": 30, "venda": 55, "quantidade": 10},
    {"id": "e2", "nome": "Óleo 5W40 Sintético 1L", "custo": 32, "venda": 58, "quantidade": 10},
    {"id": "e3", "nome": "Filtro de óleo Fram", "custo": 20, "venda": 40, "quantidade": 1},
    {"id": "e4", "nome": "Filtro de óleo Tecfil", "custo": 18, "venda": 38, "quantidade": 5},
]


@pytest.mark.cenario("BOT2-3", "Peça no estoque: exatamente 1 candidata com saldo vincula; 0 ou 2+ vira avulso")
def test_vinculo_estoque():
    um = precos.montar_item({"descricao": "óleo 5w30", "tipo": "PECA", "quantidade": 4, "valor_custo": None, "valor_venda": None}, ESTOQUE, 40)
    assert um["estoque_id"] == "e1" and um["venda_unitario"] == 55 and um["custo_unitario"] == 30 and not um["a_definir"]
    varias = precos.montar_item({"descricao": "filtro de óleo", "tipo": "PECA", "quantidade": 1, "valor_custo": None, "valor_venda": 45}, ESTOQUE, 40)
    assert varias["estoque_id"] is None and varias["venda_unitario"] == 45 and varias["avisos"]
    nenhuma = precos.montar_item({"descricao": "bieleta", "tipo": "PECA", "quantidade": 1, "valor_custo": None, "valor_venda": None}, ESTOQUE, 40)
    assert nenhuma["estoque_id"] is None and nenhuma["a_definir"]


@pytest.mark.cenario("BOT2-4", "Saldo insuficiente: fica avulso, sem baixa de estoque, com aviso, e o preço do cadastro não vale")
def test_saldo_insuficiente_vira_avulso():
    it = precos.montar_item({"descricao": "filtro fram", "tipo": "PECA", "quantidade": 3, "valor_custo": None, "valor_venda": None}, ESTOQUE, None)
    assert it["estoque_id"] is None and it["a_definir"] and "saldo 1" in it["avisos"][0]


@pytest.mark.cenario("BOT2-5", "Mecânico só vê o custo que ele mesmo ditou; dono vê o do cadastro")
def test_custo_visivel():
    do_estoque = precos.montar_item({"descricao": "óleo 5w30", "tipo": "PECA", "quantidade": 1, "valor_custo": None, "valor_venda": None}, ESTOQUE, 40)
    assert "custo" not in precos.linha_item(do_estoque, ver_custo=False)
    assert "custo R$ 30,00" in precos.linha_item(do_estoque, ver_custo=True)
    ditado = precos.montar_item({"descricao": "bieleta", "tipo": "PECA", "quantidade": 1, "valor_custo": 50, "valor_venda": None}, [], 40)
    assert "custo R$ 50,00" in precos.linha_item(ditado, ver_custo=False)


# ------------------------------------------------------------------ RBAC de status
@pytest.fixture
def ctx(monkeypatch):
    estados = []
    monkeypatch.setattr(sessao, "definir_estado", lambda quem, estado, payload: estados.append((estado, payload)))
    quem = {"usuario_id": "u1", "empresa_id": "e1", "nome": "Zé", "cargo": "MECANICO", "chave": "1199998888"}
    c = fluxos.Ctx(quem=quem, chave="1199998888", sessao=None)
    c.estados = estados
    return c


OS = {"id": "o1", "numero": 1239, "status": "EXECUCAO", "veiculos": {"placa": "ABC1D23", "modelo": "Civic", "cor": "Prata"}, "clientes": {"nome": "Marcos"}}


@pytest.mark.cenario("BOT2-6", "Pagamento pelo bot (qualquer cargo): pede a forma; crédito pede parcelas; só depois de finalizada (ou em execução, que finaliza junto)")
def test_pagamento_pelo_bot(ctx, monkeypatch):
    monkeypatch.setattr(fluxos, "supabase", SimpleNamespace(table=lambda _n: SimpleNamespace(
        select=lambda *a: SimpleNamespace(eq=lambda *a: SimpleNamespace(limit=lambda *a: SimpleNamespace(execute=lambda: SimpleNamespace(data=[{"taxa_debito_pct": 1.5, "taxas_credito_pct": {"3": 4.5}}])))))))
    os_fin = {**OS, "status": "FINALIZADO", "total_geral": 1000}
    assert "forma de pagamento" in fluxos._pedir_status(ctx, os_fin, "PAGO") and ctx.estados[-1][1]["faltando"] == "forma"
    monkeypatch.setattr(fluxos, "_os_por_id", lambda c, i: os_fin)
    _com_estado(ctx, "AGUARDANDO_DADOS_PAGAMENTO", ctx.estados[-1][1])
    assert "quantas vezes" in fluxos.responder_estado(ctx, "2")
    _com_estado(ctx, "AGUARDANDO_DADOS_PAGAMENTO", ctx.estados[-1][1])
    assert "1 a 12" in fluxos.responder_estado(ctx, "15")
    r = fluxos.responder_estado(ctx, "3x")
    assert "Cartão de Crédito em 3x" in r and ctx.estados[-1] == ("AGUARDANDO_CONFIRMACAO_STATUS", {"os_id": "o1", "novo_status": "PAGO", "forma": "Cartão de Crédito", "parcelas": 3})
    assert "custo" not in r and "taxa" not in r.lower()  # mecânico não vê a taxa
    ctx.quem["cargo"] = "DONO"
    r = fluxos._pedir_pagamento(ctx, os_fin, "Cartão de Crédito", 3)
    assert "4,5% = R$ 45,00" in r and "líquido R$ 955,00" in r
    assert "finalizar e marcar paga" in fluxos._pedir_pagamento(ctx, {**os_fin, "status": "EXECUCAO"}, "PIX", None)
    assert "só dá pra receber depois" in fluxos._pedir_pagamento(ctx, {**os_fin, "status": "ORCAMENTO"}, "PIX", None)
    assert "já está paga" in fluxos._pedir_pagamento(ctx, {**os_fin, "status": "PAGO"}, "PIX", None)


@pytest.mark.cenario("BOT2-6b", "Forma de pagamento pela resposta: número da lista ou palavra ('crédito em 3x', 'pix', 'dinheiro')")
def test_forma_da_resposta():
    assert fluxos._forma_da_resposta("1") == "PIX" and fluxos._forma_da_resposta("no crédito") == "Cartão de Crédito"
    assert fluxos._forma_da_resposta("débito") == "Cartão de Débito" and fluxos._forma_da_resposta("em espécie") == "Dinheiro"
    assert fluxos._forma_da_resposta("sei lá") is None


@pytest.mark.cenario("PAG-1", "Taxa da maquininha: crédito pela tabela por parcelas, débito % único, outras formas sem taxa, sem config = 0")
def test_calcular_taxa_cartao():
    from core.pagamento import calcular_taxa_cartao
    cfg = {"taxa_debito_pct": 1.5, "taxas_credito_pct": {"1": 3.0, "3": 4.5}}
    assert calcular_taxa_cartao("Cartão de Crédito", 3, 1000, cfg) == {"parcelas": 3, "taxa_cartao_pct": 4.5, "valor_taxa_cartao": 45.0, "taxa_paga_pelo_cliente": False}
    assert calcular_taxa_cartao("Cartão de Crédito", None, 200, cfg)["valor_taxa_cartao"] == 6.0
    assert calcular_taxa_cartao("Cartão de Débito", 5, 200, cfg) == {"parcelas": 1, "taxa_cartao_pct": 1.5, "valor_taxa_cartao": 3.0, "taxa_paga_pelo_cliente": False}
    assert calcular_taxa_cartao("PIX", 3, 200, cfg) == {"parcelas": None, "taxa_cartao_pct": 0, "valor_taxa_cartao": 0, "taxa_paga_pelo_cliente": False}
    assert calcular_taxa_cartao("Cartão de Crédito", 12, 200, None)["valor_taxa_cartao"] == 0


@pytest.mark.cenario("PAG-2", "Configuração das taxas do crédito aceita só parcelas 1..12 com % entre 0 e 100")
def test_config_taxas_valida():
    from pydantic import ValidationError
    from modules.empresas.schemas import ConfigUpdate
    assert ConfigUpdate(taxas_credito_pct={"1": 3, "12": 12.9}).taxas_credito_pct == {"1": 3.0, "12": 12.9}
    for ruim in ({"13": 1}, {"1": -1}, {"2": 101}):
        with pytest.raises(ValidationError):
            ConfigUpdate(taxas_credito_pct=ruim)


@pytest.mark.cenario("BOT2-7", "Recusar/reabrir orçamento e transição inválida não passam pelo bot")
def test_status_bloqueados(ctx):
    assert "só pelo sistema" in fluxos._pedir_status(ctx, {**OS, "status": "ORCAMENTO"}, "ORCAMENTO_RECUSADO")
    assert "não pode ir para" in fluxos._pedir_status(ctx, {**OS, "status": "AGUARDANDO_PECA"}, "FINALIZADO")
    assert ctx.estados == []


@pytest.mark.cenario("BOT2-8", "Lançar item em OS finalizada, paga ou recusada é barrado antes de pedir confirmação")
def test_lancar_em_os_fechada(ctx):
    for st in ("FINALIZADO", "PAGO", "ORCAMENTO_RECUSADO"):
        assert "ajuste pelo sistema" in fluxos._pedir_confirmacao_itens(ctx, {**OS, "status": st}, [])
    assert ctx.estados == []


# ------------------------------------------------------------------ respostas e confirmação
def _com_estado(ctx, estado, payload=None):
    ctx.sessao = {"estado": estado, "rascunho_payload": payload or {}}
    return ctx


@pytest.mark.cenario("BOT2-9", "Confirmação atômica: só a primeira resposta '1' executa; a repetida recebe 'nada pendente'")
def test_confirmacao_atomica(ctx, monkeypatch):
    fila = [{"os_id": "o1", "novo_status": "FINALIZADO"}, None]
    monkeypatch.setattr(sessao, "reivindicar", lambda chave, estado: fila.pop(0))
    feitos = []
    monkeypatch.setattr(fluxos, "_confirmar_status", lambda c, p: feitos.append(p) or "feito")
    _com_estado(ctx, "AGUARDANDO_CONFIRMACAO_STATUS")
    assert fluxos.responder_estado(ctx, "1") == "feito"
    assert fluxos.responder_estado(ctx, "1") == fluxos.RESP_NADA
    assert len(feitos) == 1


@pytest.mark.cenario("BOT2-10", "Interpretação das respostas: 'sim' confirma, outro número só repete a dica, texto livre é pedido novo")
def test_parser_de_resposta(ctx, monkeypatch):
    monkeypatch.setattr(sessao, "reivindicar", lambda chave, estado: {"x": 1})
    monkeypatch.setattr(fluxos, "_criar_os", lambda c, p: "criada")
    _com_estado(ctx, "AGUARDANDO_CONFIRMACAO_OS")
    assert fluxos.responder_estado(ctx, "Sim") == "criada"
    assert "Responda *1*" in fluxos.responder_estado(ctx, "7")
    assert fluxos.responder_estado(ctx, "lança 4 óleo na 1239") is None


@pytest.mark.cenario("BOT2-11", "Escolha de cliente: número da lista, 'N' = cliente novo, placa digitada; texto longo é pedido novo")
def test_escolha_de_cliente(ctx, monkeypatch):
    vistos = []
    monkeypatch.setattr(fluxos, "_abrir_veiculo_por_id", lambda c, vid, relato, falado: vistos.append(vid) or "ok")
    _com_estado(ctx, "AGUARDANDO_ESCOLHA_CLIENTE", {"opcoes": [{"veiculo_id": "v1"}, {"veiculo_id": "v2"}], "cliente_nome": "Joaozin"})
    assert fluxos.responder_estado(ctx, "2") == "ok" and vistos == ["v2"]
    assert fluxos.responder_estado(ctx, "9") is None  # fora da lista
    assert "Qual a placa" in fluxos.responder_estado(ctx, "N")
    assert ctx.estados[-1][0] == "AGUARDANDO_DADOS_ABERTURA"


@pytest.mark.cenario("BOT2-12", "reivindicar: o UPDATE condicional entrega o rascunho uma única vez e respeita a expiração")
def test_reivindicar_condicional(monkeypatch):
    agora = datetime.now(timezone.utc)
    linhas = [{"telefone": "t", "estado": "AGUARDANDO_CONFIRMACAO_ITENS", "rascunho_payload": {"a": 1}, "rascunho_expira_em": (agora + timedelta(minutes=5)).isoformat()}]

    class Q:
        def __init__(self):
            self.f = []
        def update(self, v):
            self.v = v
            return self
        def eq(self, c, val):
            self.f.append(lambda r: r[c] == val)
            return self
        def gt(self, c, val):
            self.f.append(lambda r: r[c] > val)
            return self
        def execute(self):
            alvo = [r for r in linhas if all(f(r) for f in self.f)]
            for r in alvo:
                r.update(self.v)
            return SimpleNamespace(data=alvo)

    monkeypatch.setattr(sessao, "supabase", SimpleNamespace(table=lambda _n: Q()))
    assert sessao.reivindicar("t", "AGUARDANDO_CONFIRMACAO_ITENS") == {"a": 1}
    assert sessao.reivindicar("t", "AGUARDANDO_CONFIRMACAO_ITENS") is None
    linhas[0].update(estado="AGUARDANDO_CONFIRMACAO_ITENS", rascunho_expira_em=(agora - timedelta(minutes=1)).isoformat())
    assert sessao.reivindicar("t", "AGUARDANDO_CONFIRMACAO_ITENS") is None


# ------------------------------------------------------------------ Gemini, portões e limites
def _evento(tipo="texto", texto="lança 4 óleo na 1239"):
    return EventoRequest(wamid="w1", telefone="5511999998888", tipo=tipo, texto=texto, midia_base64="AAAA" if tipo != "texto" else None, midia_mimetype="audio/ogg")


@pytest.fixture
def servico(monkeypatch):
    quem = {"usuario_id": "u1", "empresa_id": "e1", "nome": "Zé", "cargo": "MECANICO", "chave": "1199998888",
            "recursos": {"bot_whatsapp": True}, "plano_nome": "Básico"}
    monkeypatch.setattr(gemini, "chamadas_hoje", lambda _e: 0)
    monkeypatch.setattr(fluxos, "resumo_foco", lambda _c: None)
    chamadas = []
    monkeypatch.setattr(gemini, "extrair_comando", lambda *a, **k: chamadas.append(a) or _extr(intencao="outro", eh_demanda_os=False))
    service._avisou_limite.clear()
    return SimpleNamespace(ctx=fluxos.Ctx(quem=quem, chave=quem["chave"], sessao=None), chamadas=chamadas, quem=quem)


@pytest.mark.cenario("BOT2-13", "Áudio sem ia_audio recebe o aviso do plano e não chama o Gemini; foto também")
def test_portao_ia_audio(servico):
    r = service._entender(servico.ctx, _evento("audio"))
    assert "plano Básico" in r and "lança 4 óleo 5W30" in r and servico.chamadas == []
    assert "plano Básico" in service._entender(servico.ctx, _evento("imagem")) and servico.chamadas == []


@pytest.mark.cenario("BOT2-14", "Teto diário de IA: responde o limite, não chama o Gemini e avisa por e-mail só na primeira vez do dia")
def test_teto_diario(servico, monkeypatch):
    monkeypatch.setenv("BOT_LIMITE_IA_DIA", "300")
    monkeypatch.setattr(gemini, "chamadas_hoje", lambda _e: 300)
    emails = []
    monkeypatch.setattr("services.notificacoes.enviar_alerta_bot", lambda **kw: emails.append(kw) or True)
    assert service._entender(servico.ctx, _evento()) == service.RESP_IA_LIMITE
    assert service._entender(servico.ctx, _evento()) == service.RESP_IA_LIMITE
    assert servico.chamadas == [] and len(emails) == 1 and emails[0]["tipo"] == "limite_ia_dia"


@pytest.mark.cenario("BOT2-15", "Gemini fora do ar vira pedido para mandar de novo; 'não é OS' devolve None (cai na ajuda)")
def test_gemini_indisponivel_e_fora_do_escopo(servico, monkeypatch):
    assert service._entender(servico.ctx, _evento()) is None

    def cai(*a, **k):
        raise gemini.GeminiIndisponivel("timeout")
    monkeypatch.setattr(gemini, "extrair_comando", cai)
    assert service._entender(servico.ctx, _evento()) == fluxos.RESP_ERRO


@pytest.mark.cenario("BOT2-16", "Resposta incompleta do Gemini é completada (sem derrubar a mensagem) e o schema enviado não tem 'default'")
def test_extracao_tolerante():
    e = _extr(intencao="lancar_itens", itens=[{"descricao": "óleo", "tipo": "PECA"}])
    assert e.itens[0].quantidade == 1 and e.os_referencia.numero is None and e.novo_status is None
    assert "default" not in str(gemini.ExtracaoComando.model_json_schema().get("properties", {}).get("itens"))
    assert fluxos.executar.__doc__ and fluxos.executar(None, _extr(eh_demanda_os=False, intencao="outro")) is None


@pytest.mark.cenario("BOT2-17", "Confirmar um rascunho expirado responde 'expirou' e não executa nada")
def test_rascunho_expirado_avisa(servico, monkeypatch):
    vencido = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    servico.ctx.sessao = {"estado": "AGUARDANDO_CONFIRMACAO_ITENS", "rascunho_payload": {}, "rascunho_expira_em": vencido}
    monkeypatch.setattr(sessao, "limpar", lambda chave: None)
    assert service._estado(servico.ctx, _evento(texto="1")) == fluxos.RESP_EXPIROU
    assert service._estado(servico.ctx, _evento(texto="lança óleo")) is None


# ------------------------------------------------------------------ Fase 3: foto da nota
def _nota(**kw):
    base = {"eh_nota_ou_lista_pecas": True, "tipo_documento": "cupom_fiscal", "itens": [{"descricao": "Pastilha de freio", "quantidade": 2, "valor_unitario": 100}]}
    return gemini.ExtracaoNota.model_validate(gemini._completar_nota({**base, **kw}))


@pytest.mark.cenario("BOT3-1", "Item da foto é sempre avulso: custo = nota, venda = custo + margem (ou a definir), custo da nota nunca aparece ao mecânico")
def test_item_da_nota():
    it = precos.montar_item_nota({"descricao": "Pastilha", "quantidade": 2, "valor_unitario": 100}, 40)
    assert (it["estoque_id"], it["custo_unitario"], it["venda_unitario"], it["a_definir"]) == (None, 100, 140.0, False)
    assert "custo" not in precos.linha_item(it, ver_custo=False) and "custo R$ 100,00" in precos.linha_item(it, ver_custo=True)
    sem_margem = precos.montar_item_nota({"descricao": "Pastilha", "quantidade": 1, "valor_unitario": 100}, None)
    assert sem_margem["venda_unitario"] == 0.0 and sem_margem["a_definir"] and sem_margem["custo_unitario"] == 100
    ilegivel = precos.montar_item_nota({"descricao": "Disco", "quantidade": 1.5, "valor_unitario": None}, 40)
    assert ilegivel["custo_unitario"] is None and ilegivel["quantidade"] == 2 and len(ilegivel["avisos"]) == 2


@pytest.mark.cenario("BOT3-2", "Foto que não é nota devolve None (cai na ajuda); nota sem itens legíveis pede outra foto; legenda escolhe a OS")
def test_executar_nota(ctx, monkeypatch):
    assert fluxos.executar_nota(ctx, _nota(eh_nota_ou_lista_pecas=False, itens=[])) is None
    assert "Não consegui ler itens" in fluxos.executar_nota(ctx, _nota(itens=[]))
    monkeypatch.setattr(fluxos, "_margem", lambda _c: 40)
    vistos = []
    monkeypatch.setattr(fluxos, "_propor_itens", lambda c, itens, ref: vistos.append((itens, ref)) or "proposta")
    r = fluxos.executar_nota(ctx, _nota(observacao_leitura="canto cortado", os_referencia={"numero": 1239}))
    assert r.startswith("proposta") and "canto cortado" in r
    assert vistos[0][1].numero == 1239 and vistos[0][0][0]["venda_unitario"] == 140.0


@pytest.mark.cenario("BOT3-3", "Com ia_audio, a foto vai para extrair_nota (legenda inclusa) e o texto da resposta sai do fluxo")
def test_imagem_usa_extrair_nota(servico, monkeypatch):
    servico.quem["recursos"]["ia_audio"] = True
    vistos = []
    monkeypatch.setattr(gemini, "extrair_nota", lambda u, legenda, img, mime, foco: vistos.append((legenda, img)) or _nota())
    monkeypatch.setattr(fluxos, "executar_nota", lambda c, n: "itens da nota")
    req = EventoRequest(wamid="w9", telefone="5511999998888", tipo="imagem", texto="nota da 1239", midia_base64="AAAA", midia_mimetype="image/jpeg")
    assert service._entender(servico.ctx, req) == "itens da nota"
    assert vistos == [("nota da 1239", b"\x00\x00\x00")] and servico.chamadas == []


# ------------------------------------------------------------------ Fase 4: observabilidade
@pytest.mark.cenario("BOT4-1", "Consumo agrupa por oficina, dia e tipo: chamadas, falhas, latência média e tokens; mais recente primeiro")
def test_resumo_de_consumo():
    from modules.bot import consumo
    base = {"empresa_id": "e1", "tipo_entrada": "audio", "sucesso": True, "tokens_entrada": 100, "tokens_saida": 20}
    linhas = [
        {**base, "created_at": "2026-12-15T10:00:00-03:00", "latencia_ms": 1000},
        {**base, "created_at": "2026-12-15T11:00:00-03:00", "latencia_ms": 3000, "sucesso": False},
        {**base, "created_at": "2026-12-16T09:00:00-03:00", "latencia_ms": 500, "tipo_entrada": "texto"},
    ]
    r = consumo.resumir(linhas)
    assert [(x["dia"], x["tipo_entrada"]) for x in r] == [("2026-12-16", "texto"), ("2026-12-15", "audio")]
    assert r[1] == {"empresa_id": "e1", "dia": "2026-12-15", "tipo_entrada": "audio", "chamadas": 2, "falhas": 1, "latencia_media_ms": 2000, "tokens": 240}


@pytest.mark.cenario("BOT4-2", "Status do bot: container alcançável devolve conectado; inalcançável devolve None (não afirma que caiu)")
def test_status_conexao(monkeypatch):
    from modules.bot import consumo
    monkeypatch.setattr(consumo.httpx, "get", lambda *a, **k: SimpleNamespace(json=lambda: {"conectado": True, "estado": "conectado", "desde": "x"}))
    assert consumo.status_conexao()["conectado"] is True

    def cai(*a, **k):
        raise OSError("sem rota")
    monkeypatch.setattr(consumo.httpx, "get", cai)
    assert consumo.status_conexao()["conectado"] is None


@pytest.mark.cenario("BOT4-3", "A rota admin do bot só aceita o cargo master")
def test_rota_admin_exige_master():
    from fastapi.testclient import TestClient
    from main import app
    assert TestClient(app).get("/api/v1/admin/bot").status_code in (401, 403)


@pytest.mark.cenario("BOT2-18", "O cliente do Gemini é reaproveitado (um Client solto é coletado e fecha a conexão no meio da chamada)")
def test_cliente_gemini_reaproveitado(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "chave-teste")
    gemini._clientes.clear()
    assert gemini._cliente() is gemini._cliente()


@pytest.mark.cenario("BOT2-19", "Placa nova: pede nome, depois telefone com DDD; telefone inválido repete a pergunta; só então confirma")
def test_cliente_novo_pede_nome_e_telefone(ctx, monkeypatch):
    monkeypatch.setattr(fluxos, "_veiculo_por_placa", lambda c, p: None)
    monkeypatch.setattr(fluxos, "_consultar_placa", lambda p: {"marca": "Honda", "modelo": "Civic", "cor": "", "ano": "2015"})
    r = fluxos._abrir(ctx, fluxos._Dados(placa="ABC1D23"))
    assert "nome do cliente" in r and ctx.estados[-1][1]["faltando"] == "nome"
    _com_estado(ctx, "AGUARDANDO_DADOS_ABERTURA", ctx.estados[-1][1])
    assert "telefone" in fluxos.responder_estado(ctx, "Marcos") and ctx.estados[-1][1]["faltando"] == "telefone"
    _com_estado(ctx, "AGUARDANDO_DADOS_ABERTURA", ctx.estados[-1][1])
    assert "Não entendi o telefone" in fluxos.responder_estado(ctx, "1234")
    r = fluxos.responder_estado(ctx, "(11) 98765-4321")
    assert "Placa nova" in r and ctx.estados[-1] == ("AGUARDANDO_CONFIRMACAO_OS", ctx.estados[-1][1])
    assert ctx.estados[-1][1]["telefone"] == "11987654321" and ctx.estados[-1][1]["cliente_nome"] == "Marcos"


# ------------------------------------------------------------------ consulta, foco, sair/voltar
@pytest.mark.cenario("BOT2-20", "Consulta sem citar OS lista as abertas para escolher, mesmo com foco; 'essa OS' com foco mostra a do foco")
def test_consulta_lista_ou_foco(ctx, monkeypatch):
    monkeypatch.setattr(fluxos, "_os_abertas", lambda c, **k: [OS, {**OS, "id": "o2", "numero": 1240}])
    monkeypatch.setattr(fluxos, "_os_por_id", lambda c, i: OS)
    monkeypatch.setattr(fluxos, "_detalhe_os", lambda c, o: "detalhe")
    monkeypatch.setattr(sessao, "focar", lambda q, i: None)
    ctx.sessao = {"os_em_foco_id": "o1", "os_em_foco_expira_em": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
    r = fluxos._consultar(ctx, _extr(intencao="consultar_os", quer_lista=True))
    assert "*1*" in r and "*2*" in r and ctx.estados[-1][0] == "AGUARDANDO_ESCOLHA_OS"
    assert "*2*" in fluxos._consultar(ctx, _extr(intencao="consultar_os"))
    assert fluxos._consultar(ctx, _extr(intencao="consultar_os", refere_os_em_foco=True)) == "detalhe"


@pytest.mark.cenario("BOT2-21", "'sair'/'voltar'/'menu' sem IA largam a OS em foco; com pergunta pendente cancelam; 'trocar de OS' sem citar lista")
def test_sair_voltar_e_trocar(ctx, monkeypatch):
    assert camada0.eh_sair("Sair") and camada0.eh_sair("voltar") and camada0.eh_sair("sair da OS") and not camada0.eh_sair("sair amanhã cedo pra buscar peça")
    assert camada0.resposta_estado_pendente("voltar") == camada0.RESP_CANCELADO
    saidas = []
    monkeypatch.setattr(sessao, "desfocar", lambda chave: saidas.append(chave))
    monkeypatch.setattr(fluxos, "_os_por_id", lambda c, i: OS)
    ctx.sessao = {"os_em_foco_id": "o1", "os_em_foco_expira_em": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
    assert "Saí da OS #01239" in fluxos.sair_do_foco(ctx) and saidas == ["1199998888"]
    monkeypatch.setattr(fluxos, "_os_abertas", lambda c, **k: [OS])
    assert "Pra qual OS" in fluxos.executar(ctx, _extr(intencao="trocar_os_foco")) and ctx.estados[-1][1]["pend"] == {"acao": "foco"}


@pytest.mark.cenario("PAG-3", "Ao marcar PAGO no crédito, a OS grava parcelas/taxa e o lucro cai o valor da taxa")
def test_aplicar_taxa_na_os(monkeypatch):
    import modules.os.service as os_svc
    cfg = [{"taxa_debito_pct": 1.5, "taxas_credito_pct": {"3": 4.5}}]
    q = SimpleNamespace()
    q.select = lambda *a: q
    q.eq = lambda *a: q
    q.limit = lambda *a: q
    q.execute = lambda: SimpleNamespace(data=cfg)
    monkeypatch.setattr(os_svc, "supabase", SimpleNamespace(table=lambda _n: q))
    campos = {"status": "PAGO", "forma_pagamento": "Cartão de Crédito", "parcelas": 3}
    os_svc._aplicar_taxa_cartao(campos, {"total_geral": 1000, "lucro_estimado": 300, "valor_taxa_cartao": 0}, "e1")
    assert (campos["parcelas"], campos["taxa_cartao_pct"], campos["valor_taxa_cartao"], campos["lucro_estimado"]) == (3, 4.5, 45.0, 255.0)



@pytest.mark.cenario("PAG-4", "Acima do limite sem juros o cliente paga a taxa (oficina recebe o total, lucro intacto); até o limite a oficina paga")
def test_sem_juros_x_com_juros(monkeypatch):
    from core.pagamento import calcular_taxa_cartao, valor_pago_pelo_cliente
    cfg = {"parcelas_sem_juros": 6, "taxas_credito_pct": {"6": 8.0, "12": 16.6666667}}
    com = calcular_taxa_cartao("Cartão de Crédito", 12, 4000, cfg)
    assert com["taxa_paga_pelo_cliente"] and valor_pago_pelo_cliente(4000, com) == 4800.0
    sem = calcular_taxa_cartao("Cartão de Crédito", 6, 4000, cfg)
    assert not sem["taxa_paga_pelo_cliente"] and sem["valor_taxa_cartao"] == 320.0 and valor_pago_pelo_cliente(4000, sem) == 4000.0
    import modules.os.service as os_svc
    q = SimpleNamespace()
    q.select = q.eq = q.limit = lambda *a: q
    q.execute = lambda: SimpleNamespace(data=[cfg])
    monkeypatch.setattr(os_svc, "supabase", SimpleNamespace(table=lambda _n: q))
    campos = {"status": "PAGO", "forma_pagamento": "Cartão de Crédito", "parcelas": 12}
    os_svc._aplicar_taxa_cartao(campos, {"total_geral": 4000, "lucro_estimado": 1000}, "e1")
    assert campos["taxa_paga_pelo_cliente"] and campos["lucro_estimado"] == 1000



@pytest.mark.cenario("BOT2-22", "'Manda o orçamento pro cliente' devolve link wa.me pro celular do cliente com itens e total (não muda etapa)")
def test_link_orcamento(ctx, monkeypatch):
    dados = {"ordens_servico": [{"descricao_problema": "barulho", "clientes": {"nome": "Marcos", "telefone": "(11) 98888-7777"}}],
             "os_itens": [{"nome_item": "Óleo 5W30", "quantidade": 4, "venda_unitario": 45}],
             "empresas": [{"nome_fantasia": "Oficina X"}], "configuracoes_empresa": [{"chave_pix": ""}]}
    def tabela(n):
        q = SimpleNamespace()
        q.select = q.eq = lambda *a, **k: q
        q.execute = lambda: SimpleNamespace(data=dados[n])
        return q
    monkeypatch.setattr(fluxos, "supabase", SimpleNamespace(table=tabela))
    r = fluxos._link_orcamento(ctx, {**OS, "total_geral": 180})
    from urllib.parse import unquote
    assert "https://wa.me/5511988887777?text=" in r
    assert "4x Óleo 5W30: *R$ 180,00*" in unquote(r) and "Olá, *Marcos*" in unquote(r) and "Chave PIX" not in unquote(r)



@pytest.mark.cenario("BOT2-23", "Fallback: 3.5 lite com cota estourada (429) passa pro 3.1 na mesma mensagem e fica marcado até o reset")
def test_fallback_modelos(monkeypatch):
    chamados = []
    def gerar(model, contents, config):
        chamados.append(model)
        if model == "gemini-3.5-flash-lite":
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota")
        return SimpleNamespace(text='{"eh_demanda_os": false, "intencao": "outro"}', usage_metadata=None)
    monkeypatch.setattr(gemini, "MODELOS", ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
    monkeypatch.setattr(gemini, "_esgotado_ate", {})
    monkeypatch.setattr(gemini, "_cliente", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=gerar)))
    monkeypatch.setattr(gemini, "_registrar", lambda *a: None)
    quem = {"empresa_id": "e", "usuario_id": "u"}
    assert gemini.extrair_comando(quem, "texto", "oi", None, None, None).intencao == "outro"
    assert chamados == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    gemini.extrair_comando(quem, "texto", "oi", None, None, None)
    assert chamados[2:] == ["gemini-3.1-flash-lite"]  # 3.5 esgotado: nem tenta
    chamados.clear()
    def tudo_falha(model, contents, config):
        chamados.append(model); raise RuntimeError("500")
    monkeypatch.setattr(gemini, "_esgotado_ate", {})
    monkeypatch.setattr(gemini, "_cliente", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=tudo_falha)))
    with pytest.raises(gemini.GeminiIndisponivel):
        gemini.extrair_comando(quem, "texto", "oi", None, None, None)
    assert chamados == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"] and not gemini._esgotado_ate  # erro comum não marca cota


def _pendente_valido(ctx, estado, payload):
    ctx.sessao = {"estado": estado, "rascunho_payload": payload,
                  "rascunho_expira_em": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()}
    return ctx


@pytest.mark.cenario("BOT2-24", "Fora do script: 'o veículo é uma Fiat Strada 2002 prata' na confirmação corrige o rascunho e pergunta de novo")
def test_complemento_do_rascunho(ctx):
    p = {"novo": True, "placa": "ADB2D52", "cliente_nome": "Adonilson", "telefone": "1194223838", "relato": None,
         "consultou": False, "modelo": "Veículo não identificado", "cor": None, "ano": None}
    _pendente_valido(ctx, "AGUARDANDO_CONFIRMACAO_OS", p)
    assert "Pergunta" not in (fluxos.resumo_pendente(ctx) or "x") and "ADB2D52" in fluxos.resumo_pendente(ctx)
    assert fluxos.responder_estado(ctx, "O veiculo é uma FIAT STRADA 2002 PRATA 1.4") is None  # a IA decide
    extr = _extr(intencao="complementar_rascunho", dados_abertura={"veiculo_modelo": "Fiat Strada 1.4", "veiculo_ano": 2002, "veiculo_cor": "Prata"})
    r = fluxos.ajustar_rascunho(ctx, extr)
    assert "Fiat Strada 1.4 2002 Prata" in r and "não consegui" not in r and "*1* — Criar" in r
    novo = ctx.estados[-1]
    assert novo[0] == "AGUARDANDO_CONFIRMACAO_OS" and novo[1]["modelo"] == "Fiat Strada 1.4" and novo[1]["ano"] == 2002 and novo[1]["telefone"] == "1194223838"


@pytest.mark.cenario("BOT2-25", "Telefone pedido e a pessoa manda uma frase: vai pra IA, que preenche o telefone e o modelo dito")
def test_frase_no_lugar_do_telefone(ctx, monkeypatch):
    monkeypatch.setattr(fluxos, "_veiculo_por_placa", lambda c, p: None)
    monkeypatch.setattr(fluxos, "_consultar_placa", lambda p: None)
    _pendente_valido(ctx, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "telefone", "placa": "ABC1D23", "cliente_nome": "Marcos", "relato": None})
    assert fluxos.responder_estado(ctx, "é um gol, o número é 11 98765-4321") is None
    extr = _extr(intencao="complementar_rascunho", dados_abertura={"cliente_telefone": "11 98765-4321", "veiculo_modelo": "VW Gol"})
    r = fluxos.ajustar_rascunho(ctx, extr)
    assert "VW Gol" in r and ctx.estados[-1][1]["telefone"] == "11987654321" and ctx.estados[-1][1]["cliente_nome"] == "Marcos"


@pytest.mark.cenario("BOT2-26", "Com pergunta em aberto: IA diz 'outro' → repete a pergunta e o rascunho fica; pedido novo → rascunho cai")
def test_pendente_nunca_mudo(ctx, monkeypatch):
    p = {"novo": True, "placa": "ABC1D23", "cliente_nome": "Marcos", "telefone": "11987654321", "relato": None,
         "consultou": True, "modelo": "Honda Civic", "cor": None, "ano": None}
    limpou = []
    monkeypatch.setattr(sessao, "limpar", lambda chave: limpou.append(chave))
    monkeypatch.setattr(gemini, "chamadas_hoje", lambda e: 0)
    monkeypatch.setattr(fluxos, "resumo_foco", lambda c: None)
    req = EventoRequest(wamid="w", telefone="5511999998888", tipo="texto", texto="hmm deixa eu ver aqui")
    _pendente_valido(ctx, "AGUARDANDO_CONFIRMACAO_OS", p)
    visto = {}
    def outro(*a):
        visto["pendente"] = a[-1]
        return _extr(eh_demanda_os=False, intencao="outro")
    monkeypatch.setattr(gemini, "extrair_comando", outro)
    r = service._entender(ctx, req)
    assert "Honda Civic" in r and "*1* — Criar" in r and not limpou and "ABC1D23" in visto["pendente"]
    monkeypatch.setattr(gemini, "extrair_comando", lambda *a: _extr(intencao="consultar_os", quer_lista=True))
    monkeypatch.setattr(fluxos, "executar", lambda c, e: "lista")
    assert service._entender(ctx, req) == "lista" and limpou == [ctx.chave]


@pytest.mark.cenario("BOT2-27", "Pagamento pendente: 'na verdade foi no débito' troca a forma e pede a confirmação de novo")
def test_complemento_pagamento(ctx, monkeypatch):
    monkeypatch.setattr(fluxos, "_os_por_id", lambda c, i: OS)
    chamado = {}
    monkeypatch.setattr(fluxos, "_pedir_pagamento", lambda c, o, f, n: chamado.update(forma=f, parcelas=n) or "confirma?")
    _pendente_valido(ctx, "AGUARDANDO_CONFIRMACAO_STATUS", {"os_id": "o1", "novo_status": "PAGO", "forma": "Cartão de Crédito", "parcelas": 3})
    r = fluxos.ajustar_rascunho(ctx, _extr(intencao="complementar_rascunho", forma_pagamento="Cartão de Débito"))
    assert r == "confirma?" and chamado == {"forma": "Cartão de Débito", "parcelas": None}

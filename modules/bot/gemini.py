"""Gemini para o bot: texto livre e áudio viram um comando estruturado. Cada chamada fica em bot_consumo_ia."""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from core import tempo
from core.database import supabase

_log = logging.getLogger("mecanify.bot")
# Ordem de tentativa (cota grátis de cada um é separada). 3.5 flash-lite primeiro (mais novo); o 3.1 lite segura quando ele
# zera ou dá 503. O gemini-3.5-flash ficou de fora: no plano grátis levou 25–33 s por mensagem, e o Node desiste em 30 s.
MODELOS = [m.strip() for m in os.getenv("BOT_GEMINI_MODELOS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
TIMEOUT_TENTATIVA_MS = 12_000  # nenhum modelo come o orçamento todo: sobra tempo para o próximo
MODELO = MODELOS[0]
TIMEOUT_MS = 25_000  # o Node desiste em 30 s: é o orçamento total da mensagem, somando as tentativas
# modelo → instante (UTC) em que a cota diária volta. shortcut: em memória por worker (cada worker gasta 1 chamada recusada
# para descobrir); mover para o banco se houver muitos workers.
_esgotado_ate: dict[str, datetime] = {}


def _proximo_reset() -> datetime:
    """A cota diária grátis do Gemini zera à meia-noite do Pacífico (~05h/04h UTC-3). Usa 08h UTC, o horário de verão mais cedo."""
    agora = datetime.now(timezone.utc)
    reset = agora.replace(hour=8, minute=0, second=0, microsecond=0)
    return reset if reset > agora else reset + timedelta(days=1)


def _cota_estourada(exc: Exception) -> bool:
    t = repr(exc)
    return "429" in t or "RESOURCE_EXHAUSTED" in t


def _disponiveis() -> list[str]:
    agora = datetime.now(timezone.utc)
    livres = [m for m in MODELOS if _esgotado_ate.get(m, agora) <= agora]
    return livres or MODELOS[-1:]  # todos esgotados: tenta o último mesmo (a cota pode ter voltado antes do previsto)


class GeminiIndisponivel(Exception):
    """Sem chave, timeout, resposta que não é JSON do schema: o bot pede para mandar de novo."""


# Sem valores padrão nos modelos: o schema enviado ao Gemini fica sem `default` (a API pode recusar). Campo "não dito" = null.
# O que o modelo omitir é completado em _completar(), então uma chave faltando não derruba a mensagem.
class OsRef(BaseModel):
    numero: Optional[int] = Field(..., description="Número da OS citado (ex.: 1239 para '#01239').")
    placa: Optional[str] = Field(..., description="Placa citada, 7 caracteres maiúsculos.")
    termo_cliente: Optional[str] = Field(..., description="Nome do cliente ou apelido do carro, se citou a OS assim.")


class DadosAbertura(BaseModel):
    placa: Optional[str] = Field(...)
    cliente_nome: Optional[str] = Field(..., description="Só o nome da pessoa.")
    contexto_cliente: Optional[str] = Field(..., description="Complemento que ajuda a achar o cliente (ex.: 'do mercadinho').")
    cliente_telefone: Optional[str] = Field(...)
    relato_problema: Optional[str] = Field(...)
    veiculo_modelo: Optional[str] = Field(..., description="Marca e modelo do carro, se ditos ('Fiat Strada 1.4').")
    veiculo_ano: Optional[int] = Field(...)
    veiculo_cor: Optional[str] = Field(...)


class ItemExtraido(BaseModel):
    descricao: str
    tipo: Literal["PECA", "MAO_OBRA", "TERCEIRIZADO"]
    quantidade: float = Field(..., description="1 se não foi dita.")
    valor_custo: Optional[float] = Field(..., description="Só se o mecânico disse 'custo' ou 'paguei'.")
    valor_venda: Optional[float] = Field(..., description="Preço dito sem 'custo' = venda ao cliente.")


class ExtracaoComando(BaseModel):
    eh_demanda_os: bool
    intencao: Literal["abrir_os", "lancar_itens", "alterar_status", "consultar_os", "trocar_os_foco", "sair_foco", "enviar_orcamento", "complementar_rascunho", "outro"]
    os_referencia: OsRef
    dados_abertura: DadosAbertura
    itens: list[ItemExtraido]
    novo_status: Optional[Literal["ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO", "FINALIZADO", "PAGO", "ORCAMENTO_RECUSADO"]] = Field(...)
    forma_pagamento: Optional[Literal["PIX", "Cartão de Crédito", "Cartão de Débito", "Dinheiro", "Boleto / Faturado", "TED / Transferência"]] = Field(
        ..., description="Só com novo_status=PAGO e se a forma foi dita.")
    parcelas: Optional[int] = Field(..., description="Só cartão de crédito: em quantas vezes ('3x', 'em 3 vezes'). 'à vista' no crédito = 1.")
    quer_lista: bool = Field(..., description="True se pediu a lista de carros/OS ('quais carros estão comigo', 'OS abertas', 'outra OS').")
    refere_os_em_foco: bool = Field(..., description="True só se a mensagem fala da OS em foco sem citá-la ('essa OS', 'como tá ela', 'o que já lancei').")


def _completar(d: dict) -> dict:
    d.setdefault("eh_demanda_os", False)
    d.setdefault("intencao", "outro")
    for chave, campos in (("os_referencia", OsRef), ("dados_abertura", DadosAbertura)):
        bloco = d.get(chave) if isinstance(d.get(chave), dict) else {}
        d[chave] = {c: bloco.get(c) for c in campos.model_fields}
    d["itens"] = [{"quantidade": 1, "valor_custo": None, "valor_venda": None, **i} for i in (d.get("itens") or []) if isinstance(i, dict)]
    d.setdefault("novo_status", None)
    d.setdefault("forma_pagamento", None)
    d.setdefault("parcelas", None)
    d.setdefault("quer_lista", False)
    d.setdefault("refere_os_em_foco", False)
    return d


PROMPT = """Você lê mensagens de mecânicos e atendentes de uma oficina mecânica brasileira e devolve um comando estruturado.
Regras:
- Se for dúvida sobre o sistema, reclamação de bug, boleto/plano, conversa pessoal ou qualquer coisa que não seja trabalho de OS: eh_demanda_os=false e intencao="outro".
- NUNCA invente placa, preço, quantidade ou nome que não foram ditos. Campo não dito = null.
- Placa: 7 caracteres alfanuméricos maiúsculos, sem hífen (Mercosul ou antiga).
- Número de OS: '#01239', 'a 1239', 'zero um dois três nove' = 1239.
- abrir_os: pediu para abrir/criar OS (placa e/ou cliente, relato do problema).
- lancar_itens: peças, mão de obra ou serviço terceirizado. Mão de obra: descricao ligada ao serviço ('Mão de obra - troca de filtro'). Guarde números técnicos ('óleo 5W30').
- Preço: valor dito sem a palavra custo = valor_venda. 'custo 50' / 'paguei 50' = valor_custo. Os dois ditos = os dois. Mão de obra só tem valor_venda.
- alterar_status: novo_status entre ORCAMENTO, AGUARDANDO_PECA, EXECUCAO, FINALIZADO, PAGO. ('começou' = EXECUCAO, 'terminou/pronto' = FINALIZADO, 'paga/pagou/recebi' = PAGO). Com PAGO preencha forma_pagamento e parcelas se foram ditas ('pagou no crédito em 3x' = Cartão de Crédito, 3).
- consultar_os: quer ver uma OS (preencha os_referencia, ou refere_os_em_foco=true se for 'essa/ela') ou a lista de OS/carros/clientes ('OS abertas', 'outra ordem', 'consultar clientes': quer_lista=true).
- trocar_os_foco: 'agora tô mexendo na 01242', 'muda pro Civic do Marcos'. Sem citar qual ('trocar de OS'): os_referencia vazio.
- sair_foco: 'sai dessa OS', 'não estou mais nessa', 'terminei com esse carro'.
- enviar_orcamento: 'manda o orçamento pro cliente', 'envia o orçamento da 1239' (NÃO é alterar_status).
- Só preencha os_referencia se a pessoa citou a OS/placa/cliente; senão deixe vazio (o sistema usa a OS em foco).
- Se vier "Pergunta pendente do bot" e a mensagem responde, corrige ou completa essa pergunta (modelo/ano/cor do carro, nome, telefone, placa, relato), mesmo fora do formato pedido: eh_demanda_os=true, intencao="complementar_rascunho" e preencha em dados_abertura só o que foi dito. Pedido novo usa a intenção normal."""


_clientes: dict[str, "genai.Client"] = {}


def _cliente() -> "genai.Client":
    """Um cliente por chave, reaproveitado: um Client sem referência é coletado e fecha a conexão no meio da chamada."""
    chave = os.getenv("GEMINI_API_KEY")
    if not chave:
        raise GeminiIndisponivel("GEMINI_API_KEY não configurada")
    if chave not in _clientes:
        _clientes[chave] = genai.Client(api_key=chave, http_options=types.HttpOptions(timeout=TIMEOUT_MS))
    return _clientes[chave]


def chamadas_hoje(empresa_id: str) -> int:
    desde = tempo.agora_br().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    res = supabase.table("bot_consumo_ia").select("id", count="exact").eq("empresa_id", empresa_id).gte("created_at", desde).execute()
    return res.count or 0


def _registrar(quem: dict, tipo: str, intencao: Optional[str], uso, ms: int, sucesso: bool) -> None:
    try:
        supabase.table("bot_consumo_ia").insert({
            "empresa_id": str(quem["empresa_id"]), "usuario_id": str(quem["usuario_id"]), "tipo_entrada": tipo,
            "intencao_detectada": intencao, "tokens_entrada": getattr(uso, "prompt_token_count", 0) or 0,
            "tokens_saida": getattr(uso, "candidates_token_count", 0) or 0, "latencia_ms": ms, "sucesso": sucesso,
        }).execute()
    except Exception as exc:  # contar consumo nunca derruba a resposta
        _log.warning("bot: falha ao registrar consumo de IA: %r", exc)


def _chamar(quem: dict, tipo: str, partes: list, prompt: str, schema, completar, intencao) -> BaseModel:
    """Uma chamada ao Gemini com schema estrito; sempre grava o consumo (sucesso ou falha)."""
    """Tenta os modelos em ordem dentro do mesmo orçamento de tempo; cota estourada marca o modelo até o reset e passa ao próximo
    na hora, sem a pessoa ver erro. Só levanta GeminiIndisponivel se nenhum responder."""
    inicio = time.monotonic()
    uso, resultado, ultimo_erro = None, None, None
    cliente = _cliente()
    try:
        for modelo in _disponiveis():
            restante = TIMEOUT_MS - int((time.monotonic() - inicio) * 1000)
            if restante < 3_000:
                break
            limite = min(restante, TIMEOUT_TENTATIVA_MS)
            try:
                resp = cliente.models.generate_content(
                    model=modelo, contents=partes,
                    config=types.GenerateContentConfig(system_instruction=prompt, response_mime_type="application/json",
                                                       response_schema=schema, temperature=0,
                                                       # sem retry interno do SDK: falhou, vai pro próximo modelo na hora
                                                       http_options=types.HttpOptions(timeout=limite, retry_options=types.HttpRetryOptions(attempts=1))),
                )
                uso = getattr(resp, "usage_metadata", None)
                resultado = schema.model_validate(completar(json.loads(resp.text)))
                return resultado
            except Exception as exc:
                ultimo_erro = exc
                if _cota_estourada(exc):
                    _esgotado_ate[modelo] = _proximo_reset()
                    _log.warning("bot: cota do %s esgotada até %s; tentando o próximo", modelo, _esgotado_ate[modelo].isoformat())
                else:
                    _log.warning("bot: %s falhou: %r; tentando o próximo", modelo, exc)
        raise GeminiIndisponivel(str(ultimo_erro or "sem tempo para tentar"))
    finally:
        _registrar(quem, tipo, intencao(resultado) if resultado else None, uso, int((time.monotonic() - inicio) * 1000), resultado is not None)


def extrair_comando(quem: dict, tipo: str, texto: Optional[str], audio: Optional[bytes], mimetype: Optional[str],
                    os_foco_resumo: Optional[str], pendente: Optional[str] = None) -> ExtracaoComando:
    """Uma chamada por mensagem. Entrada: a mensagem + a OS em foco + a pergunta que o bot espera (nada de histórico)."""
    partes = [f"OS em foco: {os_foco_resumo or 'nenhuma'}"]
    if pendente:
        partes.append(f"Pergunta pendente do bot: {pendente}")
    if texto:
        partes.append(f"Mensagem: {texto}")
    if audio:
        partes.append(types.Part.from_bytes(data=audio, mime_type=(mimetype or "audio/ogg").split(";")[0].strip()))
    return _chamar(quem, tipo, partes, PROMPT, ExtracaoComando, _completar, lambda r: r.intencao)


# ---------------------------------------------------------------- foto da nota
class ItemNota(BaseModel):
    descricao: str
    quantidade: float = Field(..., description="1 se a nota não traz quantidade.")
    valor_unitario: Optional[float] = Field(..., description="Preço UNITÁRIO pago, em reais. Só o que está escrito na nota; ilegível = null.")


class ExtracaoNota(BaseModel):
    eh_nota_ou_lista_pecas: bool
    tipo_documento: Literal["cupom_fiscal", "danfe", "orcamento_autopecas", "manuscrito", "outro"]
    fornecedor: Optional[str]
    itens: list[ItemNota]
    observacao_leitura: Optional[str] = Field(..., description="Avisa se parte da nota está cortada, borrada ou ilegível.")
    os_referencia: OsRef


def _completar_nota(d: dict) -> dict:
    d.setdefault("eh_nota_ou_lista_pecas", False)
    d.setdefault("tipo_documento", "outro")
    d.setdefault("fornecedor", None)
    d.setdefault("observacao_leitura", None)
    bloco = d.get("os_referencia") if isinstance(d.get("os_referencia"), dict) else {}
    d["os_referencia"] = {c: bloco.get(c) for c in OsRef.model_fields}
    d["itens"] = [{"quantidade": 1, "valor_unitario": None, **i} for i in (d.get("itens") or []) if isinstance(i, dict)]
    return d


PROMPT_NOTA = """Você lê a FOTO de uma nota de compra de peças (cupom fiscal, DANFE, orçamento de autopeças ou lista manuscrita) de uma oficina mecânica brasileira.
- Se a imagem não for uma nota ou lista de peças: eh_nota_ou_lista_pecas=false e itens vazio.
- Liste cada linha de peça/produto com a quantidade e o preço UNITÁRIO. Se a nota só traz o total da linha, divida pela quantidade.
- NUNCA invente item, quantidade ou preço. Ilegível = valor_unitario null e avise em observacao_leitura.
- Ignore frete, taxas, totais gerais e dados do cliente.
- A legenda da foto pode citar a OS ('nota da 1239', 'pro Civic do Marcos'): preencha os_referencia só se ela citar; senão deixe vazio."""


def extrair_nota(quem: dict, legenda: Optional[str], imagem: bytes, mimetype: Optional[str], os_foco_resumo: Optional[str]) -> ExtracaoNota:
    partes = [f"OS em foco: {os_foco_resumo or 'nenhuma'}"]
    if legenda:
        partes.append(f"Legenda: {legenda}")
    partes.append(types.Part.from_bytes(data=imagem, mime_type=(mimetype or "image/jpeg").split(";")[0].strip()))
    return _chamar(quem, "imagem", partes, PROMPT_NOTA, ExtracaoNota, _completar_nota, lambda r: "foto_nota")

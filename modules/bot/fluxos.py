"""O que o bot faz com um comando já entendido (Gemini) ou com a resposta a uma pergunta dele (estado pendente).

Regras de domínio (cliente, OS, itens, estoque, histórico) ficam em modules/os, modules/veiculos e core: aqui só se conversa.
Toda gravação passa por confirmação (1 = sim) e por sessao.reivindicar (atômica). Ninguém marca PAGO pelo bot.
"""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from fastapi import HTTPException

from urllib.parse import quote

from core.consulta import todas
from core.pagamento import CREDITO, DEBITO, FORMAS_PAGAMENTO, calcular_taxa_cartao, valor_pago_pelo_cliente
from core.database import supabase
from core.security import limpar_telefone
from modules.os.schemas import OSCreate, OSItemCreate, OSUpdate
from modules.os.service import adicionar_itens_lote, atualizar_os, criar_os
from modules.os.transicoes import ROTULOS, validar_transicao
from modules.veiculos.schemas import VeiculoCreate
from modules.veiculos.service import criar_veiculo, normalizar_placa

from . import camada0, precos, sessao
from .gemini import ExtracaoComando, OsRef

_log = logging.getLogger("mecanify.bot")

CAB = "🔧 *Mecanify OS*\n"
ABERTAS = ("ORCAMENTO", "AGUARDANDO_PECA", "EXECUCAO")
SEL_OS = "id, numero, status, total_geral, veiculo_id, mecanico_responsavel_id, data_abertura, veiculos(placa, modelo, cor), clientes(nome)"
CORTE_DIRETO = 0.6  # um único candidato acima disto vai direto para a confirmação
RESP_EXPIROU = "Esse lançamento expirou, manda de novo."
RESP_NADA = "Nada pendente pra confirmar."
RESP_ERRO = "⚠️ Não consegui entender agora, manda de novo em 1 minuto."


@dataclass
class Ctx:
    quem: dict
    chave: str
    sessao: Optional[dict]

    @property
    def empresa(self) -> str:
        return str(self.quem["empresa_id"])

    @property
    def usuario(self) -> dict:
        return {"id": self.quem["usuario_id"], "nome": self.quem["nome"], "cargo": self.quem["cargo"]}

    @property
    def ver_custo(self) -> bool:
        return self.quem["cargo"] != "MECANICO"


# ---------------------------------------------------------------- formatação
def _veic(v: dict) -> str:
    return " ".join(x for x in [v.get("modelo"), v.get("cor")] if x)


def _num(o: dict) -> str:
    return f"#{int(o.get('numero') or 0):05d}"


def _resumo(o: dict) -> str:
    v = o.get("veiculos") or {}
    return f"{_num(o)} • {_veic(v)} (`{v.get('placa', '')}`)"


def _linha_os(i: int, o: dict) -> str:
    return f"*{i}* — {_resumo(o)} — {(o.get('clientes') or {}).get('nome', '')}"


def _numeros_da_lista(texto: str, n: int) -> Optional[int]:
    p = camada0.tokens(texto)
    return int(p[0]) if len(p) == 1 and p[0].isdigit() and 1 <= int(p[0]) <= n else None


# ---------------------------------------------------------------- consultas
def _os_por_id(ctx: Ctx, os_id: str) -> Optional[dict]:
    rows = supabase.table("ordens_servico").select(SEL_OS).eq("empresa_id", ctx.empresa).eq("id", str(os_id)).limit(1).execute().data
    return rows[0] if rows else None


def _os_por_numero(ctx: Ctx, numero: int) -> Optional[dict]:
    rows = supabase.table("ordens_servico").select(SEL_OS).eq("empresa_id", ctx.empresa).eq("numero", numero).limit(1).execute().data
    return rows[0] if rows else None


def _os_abertas(ctx: Ctx, *, veiculo_ids: Optional[list] = None, so_do_mecanico: bool = False, limite: int = 5) -> list[dict]:
    q = supabase.table("ordens_servico").select(SEL_OS).eq("empresa_id", ctx.empresa).in_("status", list(ABERTAS))
    if veiculo_ids is not None:
        q = q.in_("veiculo_id", veiculo_ids)
    if so_do_mecanico:
        q = q.eq("mecanico_responsavel_id", str(ctx.quem["usuario_id"]))
    return q.order("data_abertura", desc=True).limit(limite).execute().data or []


def _veiculo_por_placa(ctx: Ctx, placa: str) -> Optional[dict]:
    rows = supabase.table("veiculos").select("id, placa, modelo, cor, cliente_id, clientes(nome)").eq("empresa_id", ctx.empresa).eq("placa", placa).limit(1).execute().data
    return rows[0] if rows else None


def _buscar_clientes(ctx: Ctx, termo: str) -> list[dict]:
    return supabase.rpc("bot_buscar_clientes", {"p_empresa": ctx.empresa, "p_termo": termo, "p_limite": 5}).execute().data or []


def _placa(texto: Optional[str]) -> Optional[str]:
    """Placa válida (7 alfanuméricos com ao menos 1 dígito) ou None."""
    try:
        p = normalizar_placa(texto or "")
    except HTTPException:
        return None
    return p if any(c.isdigit() for c in p) and any(c.isalpha() for c in p) else None


def _consultar_placa(placa: str) -> Optional[dict]:
    """wdapi2, síncrono (o endpoint roda em thread; o cliente async do módulo de veículos não serve aqui). Falhou: segue sem os dados."""
    token = os.getenv("WDAPIPLACAS_TOKEN")
    if not token:
        return None
    try:
        r = httpx.get(f"https://wdapi2.com.br/consulta/{placa}/{token}", timeout=5.0)
        if r.status_code != 200:
            return None
        d = r.json()
        return {"marca": d.get("MARCA") or d.get("marca", ""), "modelo": d.get("MODELO") or d.get("modelo", ""),
                "cor": d.get("cor", ""), "ano": d.get("ano", "")}
    except Exception:
        return None


def _margem(ctx: Ctx) -> Optional[float]:
    rows = supabase.table("configuracoes_empresa").select("margem_padrao_pct").eq("empresa_id", ctx.empresa).limit(1).execute().data
    return rows[0].get("margem_padrao_pct") if rows else None


def resumo_foco(ctx: Ctx) -> Optional[str]:
    """Texto da OS em foco para o Gemini (ou None se não há foco válido)."""
    os_id = sessao.foco_valido(ctx.sessao)
    o = _os_por_id(ctx, os_id) if os_id else None
    return f"{_resumo(o).replace('`', '')} • {o['status']}" if o else None


# ---------------------------------------------------------------- resolver a OS de que se fala
def _resolver_os(ctx: Ctx, ref: OsRef, *, usar_foco: bool = True):
    """('ok', os) | ('lista', [os]) | ('nada', mensagem)."""
    if ref.numero:
        o = _os_por_numero(ctx, ref.numero)
        return ("ok", o) if o else ("nada", f"Não achei a OS #{ref.numero:05d}.")
    if ref.placa:
        placa = _placa(ref.placa)
        v = _veiculo_por_placa(ctx, placa) if placa else None
        if not v:
            return "nada", f"Não achei o veículo da placa {ref.placa}."
        achadas = _os_abertas(ctx, veiculo_ids=[v["id"]])
        return _um_ou_lista(achadas, f"Não tem OS aberta para a placa `{v['placa']}`.")
    if ref.termo_cliente:
        veiculos = {r["veiculo_id"] for r in _buscar_clientes(ctx, ref.termo_cliente)}
        achadas = _os_abertas(ctx, veiculo_ids=list(veiculos)) if veiculos else []
        return _um_ou_lista(achadas, f"Não achei OS aberta de cliente parecido com *{ref.termo_cliente}*.")
    foco = sessao.foco_valido(ctx.sessao) if usar_foco else None
    o = _os_por_id(ctx, foco) if foco else None
    if o:
        return "ok", o
    return _um_ou_lista_geral(_os_abertas(ctx))


def _um_ou_lista(achadas: list, vazio: str):
    if not achadas:
        return "nada", vazio
    return ("ok", achadas[0]) if len(achadas) == 1 else ("lista", achadas)


def _um_ou_lista_geral(achadas: list):
    if not achadas:
        return "nada", "Não há OS aberta. Diga, por exemplo: 'abre OS pra placa ABC1D23, cliente Marcos'."
    return "lista", achadas


def _pedir_escolha_os(ctx: Ctx, os_rows: list, pend: dict, titulo: str) -> str:
    opcoes = [{"os_id": o["id"]} for o in os_rows]
    sessao.definir_estado(ctx.quem, "AGUARDANDO_ESCOLHA_OS", {"opcoes": opcoes, "pend": pend})
    linhas = "\n".join(_linha_os(i, o) for i, o in enumerate(os_rows, 1))
    return f"{CAB}{titulo}\n{linhas}\n\n_Responda o número, mande a placa ou o nº da OS, ou *0* para cancelar._"


def _seguir_com_os(ctx: Ctx, o: dict, pend: dict) -> str:
    acao = pend["acao"]
    if acao == "foco":
        sessao.focar(ctx.quem, o["id"])
        return f"{CAB}Agora estou na OS *{_resumo(o)}*."
    if acao == "consulta":
        sessao.focar(ctx.quem, o["id"])
        return _detalhe_os(ctx, o)
    if acao == "status":
        return _pedir_status(ctx, o, pend["novo_status"], pend)
    if acao == "orcamento":
        sessao.focar(ctx.quem, o["id"])
        return _link_orcamento(ctx, o)
    return _pedir_confirmacao_itens(ctx, o, pend["itens"])


# ---------------------------------------------------------------- lançar itens
def _montar_itens(ctx: Ctx, extraidos: list) -> list[dict]:
    precisa_estoque = any(i.tipo == "PECA" for i in extraidos)
    estoque = todas(supabase.table("estoque").select("id, nome, custo, venda, quantidade").eq("empresa_id", ctx.empresa).order("id")) if precisa_estoque else []
    margem = _margem(ctx)
    return [precos.montar_item(i.model_dump(), estoque, margem) for i in extraidos]


def _lancar(ctx: Ctx, extr: ExtracaoComando) -> str:
    if not extr.itens:
        return f"{CAB}Não entendi quais itens lançar. Ex.: 'lança 4 óleo 5W30 e 180 de mão de obra na 1239'."
    return _propor_itens(ctx, _montar_itens(ctx, extr.itens), extr.os_referencia)


def _propor_itens(ctx: Ctx, itens: list[dict], ref: OsRef) -> str:
    """Itens já montados (voz, texto ou foto) → descobre a OS e pede a confirmação."""
    pend = {"acao": "itens", "itens": itens}
    tipo, achado = _resolver_os(ctx, ref)
    if tipo == "nada":
        return CAB + achado
    if tipo == "lista":
        return _pedir_escolha_os(ctx, achado, pend, "Em qual OS deseja lançar?")
    return _seguir_com_os(ctx, achado, pend)


def _pedir_confirmacao_itens(ctx: Ctx, o: dict, itens: list[dict]) -> str:
    if o["status"] in ("FINALIZADO", "PAGO", "ORCAMENTO_RECUSADO"):
        return f"{CAB}A OS {_num(o)} está {ROTULOS[o['status']]}: ajuste pelo sistema."
    sessao.definir_estado(ctx.quem, "AGUARDANDO_CONFIRMACAO_ITENS", {"os_id": o["id"], "itens": itens})
    linhas = "\n".join(precos.linha_item(i, ctx.ver_custo) for i in itens)
    return (f"{CAB}Lançar na *OS {_resumo(o)}*?\n{linhas}\n\n"
            "*1* — Confirmar lançamento\n*2* — Trocar de OS\n*0* — Cancelar")


def _confirmar_itens(ctx: Ctx, p: dict) -> str:
    o = _os_por_id(ctx, p["os_id"])
    if not o:
        return f"{CAB}Não achei mais essa OS."
    itens = [OSItemCreate(estoque_id=i["estoque_id"], tipo=i["tipo"], nome_item=i["nome_item"], quantidade=i["quantidade"],
                          custo_unitario=i["custo_unitario"], venda_unitario=i["venda_unitario"]) for i in p["itens"]]
    try:
        adicionar_itens_lote(p["os_id"], ctx.empresa, itens, ctx.usuario)
    except HTTPException as exc:
        return f"{CAB}⚠ Não consegui lançar na OS {_num(o)}: {exc.detail} Manda de novo."
    sessao.focar(ctx.quem, o["id"])
    return f"{CAB}✅ Lancei {len(itens)} {'item' if len(itens) == 1 else 'itens'} na *OS {_resumo(o)}*."


def executar_nota(ctx: Ctx, nota) -> Optional[str]:
    """Foto da nota → itens avulsos para confirmar. None = a foto não é nota (o chamador manda a ajuda)."""
    if not nota.eh_nota_ou_lista_pecas:
        return None
    if not nota.itens:
        return f"{CAB}Não consegui ler itens nessa foto. Tente de perto e com boa luz, ou mande em texto."
    margem = _margem(ctx)
    itens = [precos.montar_item_nota(i.model_dump(), margem) for i in nota.itens[:30]]
    try:
        resp = _propor_itens(ctx, itens, nota.os_referencia)
    except HTTPException as exc:
        return f"{CAB}⚠ {exc.detail}"
    aviso = f"\n⚠ {nota.observacao_leitura}" if nota.observacao_leitura else ""
    return resp + aviso


# ---------------------------------------------------------------- status
def _pedir_status(ctx: Ctx, o: dict, novo: Optional[str], pag: Optional[dict] = None) -> str:
    atual = o["status"]
    if not novo:
        return f"{CAB}Pra qual etapa mover a OS {_num(o)}? (Orçamento, Aguardando peça, Em execução, Finalizada ou Paga)"
    if novo == "PAGO":
        return _pedir_pagamento(ctx, o, (pag or {}).get("forma"), (pag or {}).get("parcelas"))
    if "ORCAMENTO_RECUSADO" in (novo, atual):
        return f"{CAB}Recusar ou reabrir orçamento só pelo sistema."
    if atual == novo:
        return f"{CAB}A OS {_num(o)} já está em {ROTULOS[novo]}."
    try:
        validar_transicao(atual, novo)
    except HTTPException as exc:
        return f"{CAB}{exc.detail}"
    sessao.definir_estado(ctx.quem, "AGUARDANDO_CONFIRMACAO_STATUS", {"os_id": o["id"], "novo_status": novo})
    return f"{CAB}Mover a OS *{_resumo(o)}* de {ROTULOS[atual]} para *{ROTULOS[novo]}*?\n*1* — Sim · *0* — Não"


def _confirmar_status(ctx: Ctx, p: dict) -> str:
    o = _os_por_id(ctx, p["os_id"])
    if not o:
        return f"{CAB}Não achei mais essa OS."
    try:
        if p["novo_status"] == "PAGO":
            if o["status"] == "EXECUCAO":  # finaliza e recebe numa resposta só
                atualizar_os(p["os_id"], ctx.empresa, OSUpdate(status="FINALIZADO"), ctx.usuario)
            atualizar_os(p["os_id"], ctx.empresa, OSUpdate(status="PAGO", forma_pagamento=p["forma"], parcelas=p.get("parcelas")), ctx.usuario)
        else:
            atualizar_os(p["os_id"], ctx.empresa, OSUpdate(status=p["novo_status"]), ctx.usuario)
    except HTTPException as exc:
        return f"{CAB}⚠ {exc.detail}"
    sessao.focar(ctx.quem, o["id"])
    if p["novo_status"] == "PAGO":
        return f"{CAB}✅ OS {_num(o)} marcada como *paga* ({_forma_txt(p['forma'], p.get('parcelas'))})."
    return f"{CAB}✅ OS {_num(o)} agora está em *{ROTULOS[p['novo_status']]}*."


# ---------------------------------------------------------------- pagamento
def _forma_txt(forma: str, parcelas: Optional[int]) -> str:
    return f"{forma} em {parcelas}x" if forma == CREDITO and parcelas else forma


def _forma_da_resposta(texto: str) -> Optional[str]:
    """'2' (posição na lista), 'credito', 'pix', 'débito'... → nome oficial da forma."""
    p = camada0.tokens(texto)
    if len(p) == 1 and p[0].isdigit() and 1 <= int(p[0]) <= len(FORMAS_PAGAMENTO):
        return FORMAS_PAGAMENTO[int(p[0]) - 1]
    palavras = set(p)
    for chave, forma in (("pix", "PIX"), ("credito", CREDITO), ("debito", DEBITO), ("dinheiro", "Dinheiro"),
                         ("especie", "Dinheiro"), ("boleto", "Boleto / Faturado"), ("faturado", "Boleto / Faturado"),
                         ("ted", "TED / Transferência"), ("transferencia", "TED / Transferência")):
        if chave in palavras:
            return forma
    return None


def _pedir_pagamento(ctx: Ctx, o: dict, forma: Optional[str], parcelas: Optional[int]) -> str:
    """Coleta forma (e parcelas no crédito) e pede confirmação. Todos os cargos podem marcar pago pelo bot."""
    atual = o["status"]
    if atual == "PAGO":
        return f"{CAB}A OS {_num(o)} já está paga."
    if atual not in ("FINALIZADO", "EXECUCAO"):
        return f"{CAB}A OS {_num(o)} está em {ROTULOS.get(atual, atual)}: só dá pra receber depois de finalizada."
    if not forma:
        sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_PAGAMENTO", {"os_id": o["id"], "faltando": "forma"})
        opcoes = "\n".join(f"*{i}* — {f}" for i, f in enumerate(FORMAS_PAGAMENTO, 1))
        return f"{CAB}Qual foi a forma de pagamento da OS {_num(o)}?\n{opcoes}"
    if forma == CREDITO and not parcelas:
        sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_PAGAMENTO", {"os_id": o["id"], "faltando": "parcelas", "forma": forma})
        return f"{CAB}Crédito em quantas vezes? (1 a 12)"
    if forma != CREDITO:
        parcelas = None
    total = float(o.get("total_geral") or 0)
    linha = f"Total {precos.brl(total)} · {_forma_txt(forma, parcelas)}"
    if forma in (CREDITO, DEBITO):
        cfg = supabase.table("configuracoes_empresa").select("taxa_debito_pct, taxas_credito_pct, parcelas_sem_juros").eq("empresa_id", ctx.empresa).limit(1).execute().data
        taxa = calcular_taxa_cartao(forma, parcelas, total, cfg[0] if cfg else None)
        if taxa["taxa_paga_pelo_cliente"]:  # todo mundo precisa saber quanto cobrar do cliente
            cliente = valor_pago_pelo_cliente(total, taxa)
            linha += f"\n💳 *Com juros*: cliente paga {precos.brl(cliente)} ({parcelas}x de {precos.brl(cliente / parcelas)}); a oficina recebe {precos.brl(total)}"
        elif ctx.ver_custo and taxa["taxa_cartao_pct"]:
            linha += (f"\n💳 Sem juros: taxa {str(taxa['taxa_cartao_pct']).replace('.', ',')}% = {precos.brl(taxa['valor_taxa_cartao'])} paga pela oficina · "
                      f"líquido {precos.brl(total - taxa['valor_taxa_cartao'])}")
        elif ctx.ver_custo and not taxa["taxa_cartao_pct"]:
            linha += "\n_(sem taxa de cartão configurada na oficina)_"
    antes = " (vou finalizar e marcar paga)" if atual == "EXECUCAO" else ""
    sessao.definir_estado(ctx.quem, "AGUARDANDO_CONFIRMACAO_STATUS", {"os_id": o["id"], "novo_status": "PAGO", "forma": forma, "parcelas": parcelas})
    return f"{CAB}Marcar a OS *{_resumo(o)}* como *paga*{antes}?\n{linha}\n*1* — Sim · *0* — Não"


# ---------------------------------------------------------------- consultar
def _detalhe_os(ctx: Ctx, o: dict) -> str:
    itens = supabase.table("os_itens").select("nome_item, quantidade, venda_unitario").eq("empresa_id", ctx.empresa).eq("os_id", o["id"]).limit(9).execute().data or []
    linhas = "\n".join(f"• {i['quantidade']}x {i['nome_item']} ({precos.brl(float(i['venda_unitario'] or 0))})" for i in itens[:8])
    mais = "\n• …" if len(itens) > 8 else ""
    return (f"{CAB}*OS {_resumo(o)}*\n👤 {(o.get('clientes') or {}).get('nome', '')}\n📌 {ROTULOS.get(o['status'], o['status'])}\n"
            f"{linhas + mais if itens else '_Sem itens lançados._'}\n💰 Total: {precos.brl(float(o.get('total_geral') or 0))}")


def _consultar(ctx: Ctx, extr: ExtracaoComando) -> str:
    """OS citada → detalhe. 'essa/ela' com foco → detalhe da OS em foco. Resto → lista numerada para escolher."""
    r = extr.os_referencia
    foco = sessao.foco_valido(ctx.sessao)
    usar_foco = extr.refere_os_em_foco and not extr.quer_lista and foco
    if (r.numero or r.placa or r.termo_cliente) or usar_foco:
        tipo, achado = _resolver_os(ctx, r)
        if tipo == "nada":
            return CAB + achado
        if tipo == "lista":
            return _pedir_escolha_os(ctx, achado, {"acao": "consulta"}, "Qual OS?")
        sessao.focar(ctx.quem, achado["id"])
        return _detalhe_os(ctx, achado)
    meus = ctx.quem["cargo"] == "MECANICO"
    abertas = _os_abertas(ctx, so_do_mecanico=meus, limite=10)
    if not abertas:
        return f"{CAB}Nenhuma OS aberta{' com você' if meus else ''}."
    return _pedir_escolha_os(ctx, abertas, {"acao": "consulta"}, "Seus carros:" if meus else "OS abertas:")


# ---------------------------------------------------------------- abrir OS
def _confirmar_abertura(ctx: Ctx, p: dict) -> str:
    """Pergunta 'abrir OS para X?' (placa conhecida ou nova). Nada é gravado antes do 1."""
    sessao.definir_estado(ctx.quem, "AGUARDANDO_CONFIRMACAO_OS", p)
    nome = p["dono"] if not p["novo"] else p["cliente_nome"]
    extra = f"\n_(a placa é do {p['dono']}; você disse {p['cliente_falado']})_" if p.get("cliente_falado") and not p["novo"] else ""
    if p["novo"]:
        extra_v = " ".join(str(x) for x in (p.get("ano"), p.get("cor")) if x)
        modelo = f"{p['modelo']} {extra_v}".strip() if p.get("consultou") else f"{p['modelo']} — não consegui consultar a placa. Se quiser, me diga o modelo"
        return f"{CAB}Placa nova: {modelo} (`{p['placa']}`), cliente *{nome}*{f" ({p['telefone']})" if p.get('telefone') else ''}.\n*1* — Criar · *0* — Cancelar"
    return f"{CAB}Abrir OS para *{p['modelo']}* (`{p['placa']}`) — {nome}?{extra}\n*1* — Sim · *0* — Cancelar"


def _tem_orcamento_recente(ctx: Ctx, veiculo_id: str) -> Optional[dict]:
    corte = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    rows = supabase.table("ordens_servico").select(SEL_OS).eq("empresa_id", ctx.empresa).eq("veiculo_id", veiculo_id).eq("status", "ORCAMENTO").gte("data_abertura", corte).limit(1).execute().data
    return rows[0] if rows else None


def _abrir_veiculo_existente(ctx: Ctx, v: dict, relato: Optional[str], falado: Optional[str]) -> str:
    recente = _tem_orcamento_recente(ctx, v["id"])
    if recente:
        sessao.focar(ctx.quem, recente["id"])
        return f"{CAB}Já existe a OS *{_resumo(recente)}* em orçamento, vou usar ela."
    dono = (v.get("clientes") or {}).get("nome", "")
    divergente = falado and not set(camada0.tokens(falado)) <= set(camada0.tokens(dono))
    return _confirmar_abertura(ctx, {"novo": False, "veiculo_id": v["id"], "cliente_id": v["cliente_id"], "placa": v["placa"], "modelo": _veic(v),
                                     "dono": dono, "relato": relato, "cliente_falado": falado if divergente else None})


def _telefone_valido(tel: str) -> bool:
    """DDD + número (10 ou 11 dígitos), aceitando o 55 na frente."""
    return len(tel) in (10, 11) or (len(tel) in (12, 13) and tel.startswith("55"))


def _abrir(ctx: Ctx, d, *, cliente_nome: Optional[str] = None, relato: Optional[str] = None) -> str:
    nome = d.cliente_nome or cliente_nome
    relato = d.relato_problema or relato
    placa = _placa(d.placa) if d.placa else None
    if d.placa and not placa:
        return f"{CAB}Placa inválida: {d.placa}. Manda de novo com os 7 caracteres."
    if placa:
        v = _veiculo_por_placa(ctx, placa)
        if v:
            return _abrir_veiculo_existente(ctx, v, relato, nome)
        telefone = limpar_telefone(d.cliente_telefone or "")
        veic = {k: getattr(d, k, None) for k in VEIC}  # o que a pessoa disse do carro vale se a consulta da placa falhar
        if not nome:
            sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "nome", "placa": placa, "relato": relato, "telefone": telefone, "veic": veic})
            return f"{CAB}Placa nova (`{placa}`). Qual o nome do cliente?"
        if not _telefone_valido(telefone):
            sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "telefone", "placa": placa, "cliente_nome": nome, "relato": relato, "veic": veic})
            return f"{CAB}Cliente novo: *{nome}*. Qual o telefone dele com DDD?"
        dados = _consultar_placa(placa)
        marca_modelo = f"{(dados or {}).get('marca', '')} {(dados or {}).get('modelo', '')}".strip() or (veic["veiculo_modelo"] or "")
        return _confirmar_abertura(ctx, {"novo": True, "placa": placa, "cliente_nome": nome, "relato": relato, "consultou": bool(marca_modelo),
                                         "modelo": marca_modelo or "Veículo não identificado", "cor": (dados or {}).get("cor") or veic["veiculo_cor"],
                                         "ano": int(dados["ano"]) if dados and str(dados.get("ano", "")).isdigit() else veic["veiculo_ano"],
                                         "telefone": telefone})
    if not nome:
        sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "placa_ou_nome", "relato": relato})
        return f"{CAB}Qual a placa ou o nome do cliente?"
    achados = _buscar_clientes(ctx, nome)
    if not achados:
        sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "placa", "cliente_nome": nome, "relato": relato})
        return f"{CAB}Não achei cliente parecido com *{nome}*. Manda a placa que eu cadastro."
    if len(achados) == 1 and achados[0]["score"] >= CORTE_DIRETO:
        return _abrir_veiculo_por_id(ctx, achados[0]["veiculo_id"], relato, nome)
    sessao.definir_estado(ctx.quem, "AGUARDANDO_ESCOLHA_CLIENTE", {"opcoes": [{"veiculo_id": a["veiculo_id"]} for a in achados], "relato": relato, "cliente_nome": nome})
    contexto = f" ({d.contexto_cliente})" if getattr(d, "contexto_cliente", None) else ""
    linhas = "\n".join(f"*{i}* — {a['cliente_nome']} • {a['modelo']} (`{a['placa']}`)" for i, a in enumerate(achados, 1))
    return (f"{CAB}Procurei *{nome}*{contexto}. De quem é a OS?\n{linhas}\n\n"
            "_Responda o número, mande a placa, *N* para cliente novo ou *0* para cancelar._")


def _abrir_veiculo_por_id(ctx: Ctx, veiculo_id: str, relato: Optional[str], falado: Optional[str]) -> str:
    rows = supabase.table("veiculos").select("id, placa, modelo, cor, cliente_id, clientes(nome)").eq("empresa_id", ctx.empresa).eq("id", veiculo_id).limit(1).execute().data
    if not rows:
        return f"{CAB}Não achei esse veículo. Manda a placa."
    return _abrir_veiculo_existente(ctx, rows[0], relato, None)


def _criar_os(ctx: Ctx, p: dict) -> str:
    cliente_novo = veiculo_novo = None
    try:
        if p["novo"]:
            cliente_novo = supabase.table("clientes").insert({"empresa_id": ctx.empresa, "nome": p["cliente_nome"][:150], "telefone": p.get("telefone") or ""}).execute().data[0]
            v = criar_veiculo(VeiculoCreate(placa=p["placa"], modelo=p["modelo"][:100], cor=(p.get("cor") or None), ano=p.get("ano"),
                                            cliente_id=cliente_novo["id"], empresa_id=ctx.empresa))
            veiculo_novo = v
            cliente_id, veiculo_id, dono = cliente_novo["id"], v["id"], p["cliente_nome"]
        else:
            cliente_id, veiculo_id, dono = p["cliente_id"], p["veiculo_id"], p["dono"]
        os_ = criar_os(OSCreate(cliente_id=cliente_id, veiculo_id=veiculo_id, mecanico_responsavel_id=ctx.quem["usuario_id"],
                                descricao_problema=p.get("relato") or "", empresa_id=ctx.empresa), ctx.usuario)
    except Exception as exc:
        if veiculo_novo:  # não deixa cliente/veículo soltos se a OS falhou
            supabase.table("veiculos").delete().eq("id", veiculo_novo["id"]).eq("empresa_id", ctx.empresa).execute()
        if cliente_novo:
            supabase.table("clientes").delete().eq("id", cliente_novo["id"]).eq("empresa_id", ctx.empresa).execute()
        detalhe = exc.detail if isinstance(exc, HTTPException) else "erro inesperado"
        _log.warning("bot: falha ao abrir OS: %r", exc)
        return f"{CAB}⚠ Não consegui abrir a OS: {detalhe} Manda de novo."
    o = _os_por_id(ctx, os_["id"]) or {**os_, "veiculos": {"placa": p["placa"] if p["novo"] else p["placa"], "modelo": p["modelo"], "cor": None}}
    sessao.focar(ctx.quem, os_["id"])
    veic = _veic(o.get("veiculos") or {})
    relato = f"\n📝 {p['relato']}" if p.get("relato") else ""
    if os_.get("reaproveitada"):
        return f"{CAB}Já existia a OS *{_resumo(o)}* em orçamento, vou usar ela."
    return (f"{CAB}✅ *OS {_num(o)} aberta!*\n🚗 {veic} — `{(o.get('veiculos') or {}).get('placa', '')}`\n👤 {dono}{relato}\n\n"
            "_Pode mandar áudio ou texto com as peças quando quiser — já deixei essa OS selecionada pra você._")


# ---------------------------------------------------------------- entrada: comando novo
def executar(ctx: Ctx, extr: ExtracaoComando) -> Optional[str]:
    """Comando entendido pelo Gemini → resposta. None = não era trabalho de OS (o chamador manda a ajuda)."""
    if not extr.eh_demanda_os or extr.intencao == "outro":
        return None
    try:
        if extr.intencao == "abrir_os":
            return _abrir(ctx, extr.dados_abertura)
        if extr.intencao == "lancar_itens":
            return _lancar(ctx, extr)
        if extr.intencao == "consultar_os":
            return _consultar(ctx, extr)
        if extr.intencao == "sair_foco":
            return sair_do_foco(ctx)
        r = extr.os_referencia
        if extr.intencao == "trocar_os_foco" and not (r.numero or r.placa or r.termo_cliente):
            abertas = _os_abertas(ctx, limite=10)
            if not abertas:
                return f"{CAB}Não há OS aberta."
            return _pedir_escolha_os(ctx, abertas, {"acao": "foco"}, "Pra qual OS você quer ir?")
        tipo, achado = _resolver_os(ctx, extr.os_referencia, usar_foco=extr.intencao in ("alterar_status", "enviar_orcamento"))
        if tipo == "nada":
            return CAB + achado
        if extr.intencao == "trocar_os_foco":
            pend = {"acao": "foco"}
        elif extr.intencao == "enviar_orcamento":
            pend = {"acao": "orcamento"}
        else:
            pend = {"acao": "status", "novo_status": extr.novo_status, "forma": extr.forma_pagamento, "parcelas": extr.parcelas}
        if tipo == "lista":
            return _pedir_escolha_os(ctx, achado, pend, "Qual OS?")
        return _seguir_com_os(ctx, achado, pend)
    except HTTPException as exc:
        return f"{CAB}⚠ {exc.detail}"


def _link_orcamento(ctx: Ctx, o: dict) -> str:
    """Link wa.me com o orçamento para o celular do cliente (mesmo texto da tela da OS). Quem envia é a pessoa, do WhatsApp dela."""
    os_row = supabase.table("ordens_servico").select("descricao_problema, clientes(nome, telefone)").eq("id", o["id"]).execute().data
    cli = ((os_row[0] if os_row else {}).get("clientes") or {})
    itens = supabase.table("os_itens").select("nome_item, quantidade, venda_unitario").eq("os_id", o["id"]).execute().data or []
    emp = supabase.table("empresas").select("nome_fantasia").eq("id", ctx.empresa).execute().data
    cfg = supabase.table("configuracoes_empresa").select("chave_pix").eq("empresa_id", ctx.empresa).execute().data
    v = o.get("veiculos") or {}
    pix = ((cfg[0] if cfg else {}).get("chave_pix") or "").strip()
    linhas = [f"• {i['quantidade']:g}x {i['nome_item']}: *{precos.brl(float(i['quantidade']) * float(i['venda_unitario'] or 0))}*" for i in itens]
    problema = (os_row[0] if os_row else {}).get("descricao_problema")
    texto = "\n".join(x for x in [
        f"*{((emp[0] if emp else {}).get('nome_fantasia') or 'Mecanify').upper()} — ORÇAMENTO / OS {_num(o)}*",
        f"Olá, *{cli.get('nome') or 'Cliente'}*! Segue o detalhamento do veículo *{v.get('modelo') or 'Veículo'} ({v.get('placa') or ''})*:",
        f"\n*Relato/Diagnóstico:* {problema}" if problema else "",
        "\n*Peças e Serviços:*\n" + "\n".join(linhas) if linhas else "\n_Itens em levantamento técnico._",
        f"\n*VALOR TOTAL: {precos.brl(float(o.get('total_geral') or 0))}*",
        f"*Chave PIX:* {pix}" if pix else "",
        "\nPodemos prosseguir com o serviço?",
    ] if x)
    fone = "".join(c for c in (cli.get("telefone") or "") if c.isdigit())
    if fone and not (fone.startswith("55") and len(fone) >= 12):
        fone = "55" + fone
    aviso = "" if fone else "\n_(cliente sem telefone: escolha o contato ao abrir)_"
    return f"{CAB}Orçamento da OS *{_resumo(o)}* pronto. Toque pra enviar ao cliente:\nhttps://wa.me/{fone}?text={quote(texto)}{aviso}"


def sair_do_foco(ctx: Ctx) -> str:
    os_id = sessao.foco_valido(ctx.sessao)
    o = _os_por_id(ctx, os_id) if os_id else None
    sessao.desfocar(ctx.chave)
    if not o:
        return f"{CAB}Você não está em nenhuma OS. Diga o que precisa: abrir OS, lançar itens ou ver as OS abertas."
    return f"{CAB}Saí da OS {_num(o)}. Diga o que precisa: abrir OS, lançar itens ou ver as OS abertas."


# ---------------------------------------------------------------- entrada: resposta a uma pergunta do bot
def responder_estado(ctx: Ctx, texto: str) -> Optional[str]:
    """Resposta ao estado pendente. None = a mensagem não responde à pergunta (é um pedido novo: o rascunho antigo cai)."""
    s = ctx.sessao
    estado, p = s["estado"], s.get("rascunho_payload") or {}
    palavras = camada0.tokens(texto)
    sim = palavras in (["1"], ["sim"])
    dica = f"{CAB}Responda *1* para confirmar ou *0* para cancelar."

    if estado in ("AGUARDANDO_CONFIRMACAO_OS", "AGUARDANDO_CONFIRMACAO_ITENS", "AGUARDANDO_CONFIRMACAO_STATUS"):
        if estado == "AGUARDANDO_CONFIRMACAO_ITENS" and palavras == ["2"]:
            return _trocar_os(ctx, p)
        if sim:
            claim = sessao.reivindicar(ctx.chave, estado)
            if claim is None:
                return RESP_NADA
            return {"AGUARDANDO_CONFIRMACAO_OS": _criar_os, "AGUARDANDO_CONFIRMACAO_ITENS": _confirmar_itens,
                    "AGUARDANDO_CONFIRMACAO_STATUS": _confirmar_status}[estado](ctx, claim)
        return dica if len(palavras) == 1 and palavras[0].isdigit() else None

    if estado == "AGUARDANDO_ESCOLHA_OS":
        k = _numeros_da_lista(texto, len(p["opcoes"]))
        if k:
            o = _os_por_id(ctx, p["opcoes"][k - 1]["os_id"])
            return _seguir_com_os(ctx, o, p["pend"]) if o else RESP_NADA
        ref = OsRef(numero=int(palavras[0]) if len(palavras) == 1 and palavras[0].isdigit() else None,
                    placa=_placa(texto), termo_cliente=None)
        if ref.numero or ref.placa:
            tipo, achado = _resolver_os(ctx, ref, usar_foco=False)
            if tipo == "ok":
                return _seguir_com_os(ctx, achado, p["pend"])
            return CAB + (achado if tipo == "nada" else "Achei mais de uma OS, escolha pelo número da lista.")
        return None

    if estado == "AGUARDANDO_ESCOLHA_CLIENTE":
        k = _numeros_da_lista(texto, len(p["opcoes"]))
        if k:
            return _abrir_veiculo_por_id(ctx, p["opcoes"][k - 1]["veiculo_id"], p.get("relato"), p.get("cliente_nome"))
        if palavras == ["n"]:
            sessao.definir_estado(ctx.quem, "AGUARDANDO_DADOS_ABERTURA", {"faltando": "placa", "cliente_nome": p.get("cliente_nome"), "relato": p.get("relato")})
            return f"{CAB}Cliente novo. Qual a placa do carro?"
        placa = _placa(texto)
        if placa:
            return _abrir(ctx, _Dados(placa=placa), cliente_nome=p.get("cliente_nome"), relato=p.get("relato"))
        return None

    if estado == "AGUARDANDO_DADOS_PAGAMENTO":
        o = _os_por_id(ctx, p["os_id"])
        if not o:
            return RESP_NADA
        if p.get("faltando") == "parcelas":
            n = int(palavras[0].rstrip("x")) if palavras and palavras[0].rstrip("x").isdigit() else None
            if len(palavras) > 3:
                return None  # frase: a IA lê com a pergunta pendente (ex.: 'na verdade foi no débito')
            if not n or not 1 <= n <= 12:
                return f"{CAB}Manda só o número de parcelas, de 1 a 12, ou *0* para cancelar."
            return _pedir_pagamento(ctx, o, p["forma"], n)
        forma = _forma_da_resposta(texto)
        if not forma:
            return None if len(palavras) > 4 else f"{CAB}Responda o número da forma (1 a {len(FORMAS_PAGAMENTO)}) ou *0* para cancelar."
        n = next((int(x.rstrip("x")) for x in palavras if x.rstrip("x").isdigit() and x.endswith("x")), None)
        return _pedir_pagamento(ctx, o, forma, n if n and 1 <= n <= 12 else None)

    if estado == "AGUARDANDO_DADOS_ABERTURA":
        if len(palavras) > 6:
            return None  # frase longa: é outro pedido, não o nome nem a placa
        if p.get("faltando") == "telefone":
            tel = limpar_telefone(texto)
            if not _telefone_valido(tel):
                if any(c.isalpha() for c in texto):
                    return None  # frase ('o número dele é…', 'na verdade o carro é…'): a IA lê com a pergunta pendente
                return f"{CAB}Não entendi o telefone. Manda com DDD (ex.: 11 98765-4321) ou *0* para cancelar."
            return _abrir(ctx, _Dados(placa=p["placa"], cliente_nome=p["cliente_nome"], cliente_telefone=tel, **(p.get("veic") or {})), relato=p.get("relato"))
        placa = _placa(texto)
        if placa:
            return _abrir(ctx, _Dados(placa=placa), cliente_nome=p.get("cliente_nome"), relato=p.get("relato"))
        if p.get("faltando") == "placa":
            return f"{CAB}Isso não parece uma placa. Manda os 7 caracteres (ex.: ABC1D23) ou *0* para cancelar."
        if p.get("faltando") == "nome":
            return _abrir(ctx, _Dados(placa=p["placa"], cliente_nome=texto.strip()[:150], cliente_telefone=p.get("telefone"), **(p.get("veic") or {})), relato=p.get("relato"))
        return _abrir(ctx, _Dados(cliente_nome=texto.strip()[:150]), relato=p.get("relato"))
    return None


def _trocar_os(ctx: Ctx, p: dict) -> str:
    abertas = _os_abertas(ctx)
    if not abertas:
        return f"{CAB}Não há outra OS aberta."
    return _pedir_escolha_os(ctx, abertas, {"acao": "itens", "itens": p["itens"]}, "Em qual OS deseja lançar?")


@dataclass
class _Dados:
    """Mesma forma de gemini.DadosAbertura, para as respostas digitadas (placa ou nome) entrarem no mesmo caminho."""
    placa: Optional[str] = None
    cliente_nome: Optional[str] = None
    contexto_cliente: Optional[str] = None
    cliente_telefone: Optional[str] = None
    relato_problema: Optional[str] = None
    veiculo_modelo: Optional[str] = None
    veiculo_ano: Optional[int] = None
    veiculo_cor: Optional[str] = None


VEIC = ("veiculo_modelo", "veiculo_ano", "veiculo_cor")
_FALTA = {"nome": "nome do cliente", "telefone": "telefone do cliente com DDD", "placa": "placa do carro", "placa_ou_nome": "placa ou nome do cliente"}


def resumo_pendente(ctx: Ctx) -> Optional[str]:
    """A pergunta que o bot está esperando, em uma linha, para a IA ler a resposta fora do formato. None = nada pendente."""
    s = ctx.sessao
    if not sessao.pendente_valido(s):
        return None
    e, p = s["estado"], s.get("rascunho_payload") or {}
    if e == "AGUARDANDO_CONFIRMACAO_OS":
        return (f"confirmar abertura de OS (1 = criar): placa {p.get('placa')}, veículo {p.get('modelo')}, "
                f"cliente {p.get('cliente_nome') or p.get('dono')}, telefone {p.get('telefone') or '-'}, relato {p.get('relato') or '-'}")
    if e == "AGUARDANDO_DADOS_ABERTURA":
        return f"pediu o {_FALTA.get(p.get('faltando'), 'dado')} para abrir OS (placa {p.get('placa') or '-'}, cliente {p.get('cliente_nome') or '-'})"
    return {"AGUARDANDO_CONFIRMACAO_ITENS": "confirmar o lançamento dos itens propostos (1 = lançar)",
            "AGUARDANDO_CONFIRMACAO_STATUS": f"confirmar mudança da OS para {p.get('novo_status')} (1 = sim)",
            "AGUARDANDO_ESCOLHA_OS": "escolher o número de uma OS da lista",
            "AGUARDANDO_ESCOLHA_CLIENTE": "escolher o cliente da lista para abrir OS",
            "AGUARDANDO_DADOS_PAGAMENTO": "forma de pagamento ou número de parcelas"}.get(e)


def lembrar(ctx: Ctx) -> str:
    """Mensagem fora do script que não muda o rascunho: ele continua valendo e o bot repete o que espera (nunca fica mudo)."""
    s = ctx.sessao or {}
    if s.get("estado") == "AGUARDANDO_CONFIRMACAO_OS":
        return _confirmar_abertura(ctx, s.get("rascunho_payload") or {})
    return f"{CAB}Não entendi. Ainda estou esperando: {resumo_pendente(ctx) or 'sua resposta'}.\nResponda isso, peça outra coisa ou mande *0* para cancelar."


def ajustar_rascunho(ctx: Ctx, extr: ExtracaoComando) -> str:
    """A IA leu a mensagem como correção/complemento da pergunta pendente: aplica no rascunho e pergunta de novo."""
    s = ctx.sessao or {}
    e, p, d = s.get("estado"), dict(s.get("rascunho_payload") or {}), extr.dados_abertura
    pagando = e == "AGUARDANDO_DADOS_PAGAMENTO" or (e == "AGUARDANDO_CONFIRMACAO_STATUS" and p.get("novo_status") == "PAGO")
    if pagando and (extr.forma_pagamento or extr.parcelas):
        o = _os_por_id(ctx, p["os_id"])
        forma = extr.forma_pagamento or p.get("forma")
        return _pedir_pagamento(ctx, o, forma, extr.parcelas if forma == CREDITO else None) if o else RESP_NADA
    falado = {k: getattr(d, k, None) for k in ("placa", "cliente_nome", "cliente_telefone", "relato_problema", *VEIC)}
    if e == "AGUARDANDO_DADOS_ABERTURA" or (e == "AGUARDANDO_CONFIRMACAO_OS" and p.get("novo") and falado["placa"]):
        veic = {k: falado[k] or (p.get("veic") or {}).get(k) for k in VEIC}
        if e == "AGUARDANDO_CONFIRMACAO_OS" and p.get("consultou"):
            veic["veiculo_modelo"] = veic["veiculo_modelo"] or p.get("modelo")
        return _abrir(ctx, _Dados(placa=falado["placa"] or p.get("placa"), cliente_nome=falado["cliente_nome"] or p.get("cliente_nome"),
                                  cliente_telefone=falado["cliente_telefone"] or p.get("telefone"), **veic),
                      relato=falado["relato_problema"] or p.get("relato"))
    if e != "AGUARDANDO_CONFIRMACAO_OS":
        return lembrar(ctx)
    if falado["relato_problema"]:
        p["relato"] = falado["relato_problema"]
    if p.get("novo"):  # placa já existente não troca de dono pelo bot
        if falado["cliente_nome"]:
            p["cliente_nome"] = falado["cliente_nome"][:150]
        tel = limpar_telefone(falado["cliente_telefone"] or "")
        if _telefone_valido(tel):
            p["telefone"] = tel
        if falado["veiculo_modelo"]:
            p["modelo"], p["consultou"] = falado["veiculo_modelo"][:100], True
        if falado["veiculo_ano"] and 1950 <= falado["veiculo_ano"] <= 2100:
            p["ano"] = falado["veiculo_ano"]
        if falado["veiculo_cor"]:
            p["cor"] = falado["veiculo_cor"][:30]
    return _confirmar_abertura(ctx, p)

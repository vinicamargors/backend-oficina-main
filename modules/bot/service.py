import os
import json
import re
import unicodedata
from urllib.parse import urlparse
import httpx
from fastapi import HTTPException
from google import genai
from google.genai import types
from core.database import supabase
from core.estoque_rpc import baixar_estoque
from core.security import garantir_da_empresa, limpar_telefone

from . import schemas
from modules.os.schemas import OSUpdate
from modules.os.service import recalcular_totais_os, atualizar_os
from modules.veiculos.service import consultar_placa_externa

# ==========================================
# 1. MOTORES DE INTELIGÊNCIA & HTTP
# ==========================================
# Sem GEMINI_API_KEY a API sobe normalmente; só a rota de áudio do bot responde 503 (antes a API inteira não subia).
CHAVE_API = os.getenv("GEMINI_API_KEY")
gemini_client = genai.Client(api_key=CHAVE_API) if CHAVE_API else None
http_client = httpx.AsyncClient(timeout=15.0)

def _dominios_audio() -> list[str]:
    """BOT_AUDIO_DOMAINS="a.com,b.com": de onde o bot aceita baixar áudio (o domínio e seus subdomínios)."""
    return [d.strip().lower() for d in os.getenv("BOT_AUDIO_DOMAINS", "").split(",") if d.strip()]


def validar_url_audio(url: str) -> None:
    """Domínio fora da lista (ou lista vazia) → erro claro, antes de qualquer download (evita SSRF)."""
    permitidos = _dominios_audio()
    if not permitidos:
        raise HTTPException(status_code=503, detail="Bot sem domínios de áudio configurados (BOT_AUDIO_DOMAINS).")
    p = urlparse(url or "")
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not any(host == d or host.endswith("." + d) for d in permitidos):
        raise HTTPException(status_code=400, detail="url_audio fora dos domínios permitidos (use https de um domínio autorizado).")


def normalizar_nome(nome: str) -> str:
    """Minúsculas, sem acento, sem pontuação, espaços únicos: 'Filtro  de Óleo!' == 'filtro de oleo'."""
    sem_acento = unicodedata.normalize("NFKD", nome or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", sem_acento.lower()).strip()


# ==========================================
# 2. IDENTIFICAÇÃO (A Catraca do Sistema)
# ==========================================
def _exigir_empresa_ativa(empresa_id: str) -> None:
    empresa = supabase.table("empresas").select("ativo").eq("id", str(empresa_id)).execute().data
    if not empresa or not empresa[0].get("ativo"):
        raise HTTPException(status_code=403, detail="Empresa inativa ou suspensa.")


def _exigir_recurso_bot(empresa_id: str, chave: str) -> None:
    from core.assinaturas import _exigir_assinatura_ativa, obter_contexto_limites
    ass, limites = obter_contexto_limites(str(empresa_id))
    _exigir_assinatura_ativa(ass)
    if not (limites.get("recursos") or {}).get(chave, False):
        raise HTTPException(status_code=403, detail=f"Recurso '{chave}' não disponível no plano atual.")


def identificar_mecanico(telefone: str):
    """Verifica se o número do WhatsApp é funcionário ativo e devolve as credenciais pro Typebot"""
    tel_limpo = limpar_telefone(telefone)
    if not tel_limpo:
        raise HTTPException(status_code=403, detail="Telefone não autorizado ou inativo.")
    usuario = supabase.table("usuarios").select("id, empresa_id, nome").eq("telefone", tel_limpo).eq("ativo", True).execute().data
    if not usuario:
        raise HTTPException(status_code=403, detail="Telefone não autorizado ou inativo.")
    # Mesmo número ativo em mais de uma oficina: recusa, em vez de agir na oficina errada.
    if len({str(u["empresa_id"]) for u in usuario}) > 1:
        raise HTTPException(status_code=403, detail="Este telefone está ativo em mais de uma oficina. Fale com a gestão para ajustar o cadastro.")

    _exigir_empresa_ativa(usuario[0]["empresa_id"])
    _exigir_recurso_bot(usuario[0]["empresa_id"], "bot_whatsapp")
    return {
        "mecanico_id": usuario[0]["id"],
        "empresa_id": usuario[0]["empresa_id"],
        "nome": usuario[0]["nome"]
    }

# ==========================================
# 3. MOTORES DE BUSCA IMPLACÁVEL
# ==========================================
def buscar_cliente_veiculo_cruzado(empresa_id: str, termo_busca: str):
    _exigir_empresa_ativa(empresa_id)
    clientes_data = supabase.table("clientes").select("id, nome, veiculos(id, placa, modelo, marca)").eq("empresa_id", empresa_id).execute().data
    palavras = [p.lower() for p in termo_busca.split() if len(p) > 2]

    ranking = []
    for c in clientes_data:
        nome_cliente = (c.get("nome") or "").lower()
        veiculos = c.get("veiculos") or []
        if not isinstance(veiculos, list):
            veiculos = [veiculos]

        for v in veiculos:
            score = 0
            modelo = (v.get("modelo") or "").lower()
            marca = (v.get("marca") or "").lower()
            placa = (v.get("placa") or "").lower()

            for p in palavras:
                if p in nome_cliente: score += 3
                if p in modelo or p in marca: score += 4
                if p in placa: score += 5

            if score > 0:
                ranking.append({
                    "cliente_id": c["id"],
                    "cliente_nome": c["nome"],
                    "veiculo_id": v["id"],
                    "veiculo_modelo": v["modelo"],
                    "veiculo_placa": v["placa"],
                    "score": score
                })

    return sorted(ranking, key=lambda x: x["score"], reverse=True)[:3]

def buscar_historico_os_por_veiculo(empresa_id: str, veiculo_id: str):
    _exigir_empresa_ativa(empresa_id)
    return supabase.table("ordens_servico").select(
        "id, numero, status, total_geral, data_abertura, veiculos(placa, modelo), clientes(nome)"
    ).eq("empresa_id", empresa_id).eq("veiculo_id", veiculo_id).order("data_abertura", desc=True).execute().data

def buscar_os_ativa_por_placa_cliente(empresa_id: str, termo_busca: str):
    _exigir_empresa_ativa(empresa_id)
    os_ativas = supabase.table("ordens_servico").select(
        "id, numero, status, total_geral, veiculos(placa, modelo), clientes(nome)"
    ).eq("empresa_id", empresa_id).in_("status", ["ORCAMENTO", "EXECUCAO", "AGUARDANDO_PECA"]).execute().data

    palavras = [p.lower() for p in termo_busca.split() if len(p) > 2]
    termo_limpo = termo_busca.lower().replace("-", "").replace(" ", "")

    ranking = []
    for o in os_ativas:
        score = 0
        placa_limpa = (o.get("veiculos", {}).get("placa") or "").replace("-", "").replace(" ", "").lower()
        cliente = (o.get("clientes", {}).get("nome") or "").lower()

        if termo_limpo and termo_limpo in placa_limpa: score += 10
        for p in palavras:
            if p in cliente: score += 3

        if score > 0:
            o["score"] = score
            ranking.append(o)

    return sorted(ranking, key=lambda x: x["score"], reverse=True)[:3]

# ==========================================
# 4. ABERTURA DE ORDEM DE SERVIÇO
# ==========================================
def abrir_os(req: schemas.CriarOSRequest):
    _exigir_empresa_ativa(req.empresa_id)
    garantir_da_empresa("clientes", req.cliente_id, req.empresa_id, "Cliente")
    garantir_da_empresa("veiculos", req.veiculo_id, req.empresa_id, "Veículo")
    garantir_da_empresa("usuarios", req.mecanico_id, req.empresa_id, "Mecânico")
    os_aberta = supabase.table("ordens_servico").select("id, numero").eq("veiculo_id", req.veiculo_id).eq("status", "ORCAMENTO").eq("empresa_id", req.empresa_id).execute().data
    if os_aberta:
        return {"os_id": os_aberta[0]["id"], "numero": os_aberta[0]["numero"]}

    nova_os = supabase.table("ordens_servico").insert({
        "empresa_id": req.empresa_id,
        "cliente_id": req.cliente_id,
        "veiculo_id": req.veiculo_id,
        "mecanico_responsavel_id": req.mecanico_id,
        "status": "ORCAMENTO"
    }).execute().data[0]
    return {"os_id": nova_os["id"], "numero": nova_os["numero"]}

async def executar_cadastro_rapido(req: schemas.CadastroRapidoRequest):
    _exigir_empresa_ativa(req.empresa_id)
    garantir_da_empresa("usuarios", req.mecanico_id, req.empresa_id, "Mecânico")
    from modules.veiculos.service import normalizar_placa
    placa_limpa = normalizar_placa(req.placa)

    # Idempotência: se o veículo já existir na empresa, reaproveita o cadastro
    veiculo_existente = supabase.table("veiculos").select("id, cliente_id, modelo").eq("placa", placa_limpa).eq("empresa_id", req.empresa_id).execute().data
    if veiculo_existente:
        veiculo_id = veiculo_existente[0]["id"]
        cliente_id = veiculo_existente[0]["cliente_id"]
        modelo_completo = veiculo_existente[0]["modelo"]

        os_aberta = supabase.table("ordens_servico").select("id, numero").eq("veiculo_id", veiculo_id).eq("status", "ORCAMENTO").eq("empresa_id", req.empresa_id).execute().data
        if os_aberta:
            return {"os_id": os_aberta[0]["id"], "numero": os_aberta[0]["numero"], "modelo_veiculo": modelo_completo}
    else:
        cliente_db = supabase.table("clientes").insert({
            "empresa_id": req.empresa_id,
            "nome": req.nome_cliente,
            "telefone": limpar_telefone(req.telefone_cliente)
        }).execute().data[0]
        cliente_id = cliente_db["id"]

        try:
            dados_placa = await consultar_placa_externa(placa_limpa)
            modelo_completo = f"{dados_placa.get('marca', '')} {dados_placa.get('modelo', '')}".strip() or "Modelo Não Identificado na Base"
        except Exception:
            modelo_completo = f"Veículo ({placa_limpa} - Consulta Falhou)"

        veiculo_db = supabase.table("veiculos").insert({
            "empresa_id": req.empresa_id,
            "cliente_id": cliente_id,
            "modelo": modelo_completo,
            "placa": placa_limpa
        }).execute().data[0]
        veiculo_id = veiculo_db["id"]

    nova_os = supabase.table("ordens_servico").insert({
        "empresa_id": req.empresa_id,
        "cliente_id": cliente_id,
        "veiculo_id": veiculo_id,
        "mecanico_responsavel_id": req.mecanico_id,
        "status": "ORCAMENTO"
    }).execute().data[0]

    return {"os_id": nova_os["id"], "numero": nova_os["numero"], "modelo_veiculo": modelo_completo}

def atualizar_dados_os(req: schemas.AtualizarOSRequest):
    os_res = supabase.table("ordens_servico").select("empresa_id").eq("id", req.os_id).execute().data
    if not os_res:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    _exigir_empresa_ativa(os_res[0]["empresa_id"])

    atualizar_os(
        os_id=req.os_id,
        empresa_id=os_res[0]["empresa_id"],
        dados=OSUpdate(km_atual=req.km_atual, descricao_problema=req.problema_relatado)
    )
    return {"status": "sucesso"}

# ==========================================
# 5. O DESTRUIDOR DE FRICÇÃO (Áudio In-Memory direto pro Gemini)
# ==========================================
async def processar_e_injetar_audio(req: schemas.ProcessarAudioRequest):
    _exigir_empresa_ativa(req.empresa_id)
    _exigir_recurso_bot(req.empresa_id, "ia_audio")
    garantir_da_empresa("ordens_servico", req.os_id, req.empresa_id, "Ordem de Serviço")
    validar_url_audio(req.url_audio)
    max_audio_bytes = 16 * 1024 * 1024
    try:
        async with http_client.stream("GET", req.url_audio) as resp:  # sem seguir redirecionamento: não escapa da lista
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype and not (ctype.startswith("audio/") or ctype in ("application/ogg", "video/ogg", "application/octet-stream")):
                raise HTTPException(status_code=400, detail="Tipo de arquivo de áudio inválido.")
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > max_audio_bytes:
                raise HTTPException(status_code=413, detail="Áudio excede o limite máximo de 16 MB.")
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > max_audio_bytes:
                    raise HTTPException(status_code=413, detail="Áudio excede o limite máximo de 16 MB.")
            audio_bytes = bytes(buf)
    except HTTPException:
        raise
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Não foi possível baixar o áudio.")

    audio_part = types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg")
    prompt = """
    Você é um gerente de oficina mecânica. Escute o áudio relatado pelo mecânico e organize os itens para a Ordem de Serviço.
    1. VINCULAÇÃO DE MÃO DE OBRA: Nunca deixe o nome apenas como "Mão de obra". Amarre ao serviço. (Ex: "Mão de obra - Troca de filtro")
    2. ESPECIFICAÇÕES: Capture todos os números técnicos (Ex: "Comando 268", "Óleo 5w30").
    3. PADRONIZAÇÃO: Use formato numérico float para os preços.
    """

    if gemini_client is None:
        raise HTTPException(status_code=503, detail="IA do bot não configurada neste servidor (GEMINI_API_KEY).")
    response = await gemini_client.aio.models.generate_content(
        model='gemini-3.1-flash-lite',
        contents=[audio_part, prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schemas.ExtracaoOS,
            temperature=0.1,
        ),
    )
    dados_extraidos = json.loads(response.text)

    estoque_empresa = supabase.table("estoque").select("id, nome, custo, quantidade").eq("empresa_id", req.empresa_id).execute().data

    itens_inseridos = []
    for item in dados_extraidos.get("itens", []):
        estoque_id = None
        custo_unitario = None

        if item["tipo"] == "PECA" and estoque_empresa:
            alvo = normalizar_nome(item["nome_item"])
            match = next((e for e in estoque_empresa if alvo and normalizar_nome(e["nome"]) == alvo), None)  # exato: "filtro" não casa com "filtro de ar"
            if match:
                try:
                    baixar_estoque(match["id"], req.empresa_id, item["quantidade"])
                    estoque_id = match["id"]
                    custo_unitario = float(match["custo"]) if match.get("custo") is not None else None
                except HTTPException:
                    pass  # sem saldo: a peça entra na OS sem vínculo, o estoque não é zerado em silêncio

        db_item = {
            "os_id": req.os_id,
            "empresa_id": req.empresa_id,
            "estoque_id": estoque_id,
            "tipo": item["tipo"],
            "nome_item": item["nome_item"][:200],  # coluna os_itens.nome_item é varchar(200)
            "quantidade": item["quantidade"],
            "venda_unitario": item["venda_unitario"],
            "custo_unitario": custo_unitario
        }
        supabase.table("os_itens").insert(db_item).execute()
        itens_inseridos.append(f"🔸 {item['quantidade']}x {item['nome_item']} (R$ {item['venda_unitario']})")

    recalcular_totais_os(req.os_id)

    return {
        "status": "sucesso",
        "resumo_itens": "\n".join(itens_inseridos)
    }

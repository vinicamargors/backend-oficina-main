from fastapi import HTTPException
from postgrest.exceptions import APIError
from core.database import supabase
from core.security import garantir_da_empresa
from core.paginacao import or_ilike, pagina
from core.estoque_rpc import baixar_estoque, devolver_estoque
from datetime import datetime, timezone, timedelta
from core.tempo import agora_br
from typing import List
from .schemas import OSCreate, OSUpdate, OSItemCreate, OSItemUpdate


def listar_os(
    empresa_id: str,
    status: str = None,
    search: str = None,
    data_inicio: str = None,
    data_fim: str = None,
    valor_min: float = None,
    valor_max: float = None,
    ordenacao: str = "data_desc",
    skip: int = 0,
    limit: int = 50,
    cliente_id: str = None,
    veiculo_id: str = None,
):
    """O Radar do Pátio: filtra e pagina no banco. Com `search`, consulta a view os_busca (migration 006)."""
    busca = bool(search and search.strip())
    if busca:
        query = supabase.table("os_busca").select(
            "id, cliente_id, veiculo_id, km_atual, status, data_abertura, total_geral, descricao_problema, cliente_nome, cliente_telefone, veiculo_placa, veiculo_modelo",
            count="exact")
        termo = search.strip()
        alfanum = "".join(c for c in termo if c.isalnum())
        pares = [("busca", termo)]
        if len(alfanum) >= 2 and alfanum != termo:
            pares.append(("placa_limpa", alfanum))  # "abc-1234" acha a placa gravada como ABC1234
        query = query.or_(or_ilike(*pares))
    else:
        query = supabase.table("ordens_servico").select(
            "id, cliente_id, veiculo_id, km_atual, status, data_abertura, total_geral, descricao_problema, clientes(nome, telefone), veiculos(placa, modelo)",
            count="exact")
    query = query.eq("empresa_id", empresa_id)

    if status:
        query = query.eq("status", status.upper())
    if cliente_id:
        query = query.eq("cliente_id", cliente_id)
    if veiculo_id:
        query = query.eq("veiculo_id", veiculo_id)
    if data_inicio:
        query = query.gte("data_abertura", f"{data_inicio}T00:00:00")
    if data_fim:
        query = query.lte("data_abertura", f"{data_fim}T23:59:59")
    if valor_min is not None:
        query = query.gte("total_geral", valor_min)
    if valor_max is not None:
        query = query.lte("total_geral", valor_max)

    if ordenacao == "data_asc":
        query = query.order("data_abertura", desc=False)
    elif ordenacao == "valor_desc":
        query = query.order("total_geral", desc=True)
    elif ordenacao == "valor_asc":
        query = query.order("total_geral", desc=False)
    else:
        query = query.order("data_abertura", desc=True)
    query = query.order("id")  # desempate: sem ele a página pode repetir/pular OS com a mesma data

    resp = pagina(query, skip, limit)
    if busca:  # mesmo formato da listagem padrão (clientes{}, veiculos{})
        for o in resp["items"]:
            o["clientes"] = {"nome": o.pop("cliente_nome"), "telefone": o.pop("cliente_telefone")}
            o["veiculos"] = {"placa": o.pop("veiculo_placa"), "modelo": o.pop("veiculo_modelo")}
    return resp

def recalcular_totais_os(os_id: str):
    """Mão invisível que ajusta o faturamento da OS automaticamente"""
    itens = supabase.table("os_itens").select("*").eq("os_id", os_id).execute().data

    total_pecas = sum(i["quantidade"] * i["venda_unitario"] for i in itens if i["tipo"] in ["PECA", "TERCEIRIZADO"])
    total_mao_obra = sum(i["quantidade"] * i["venda_unitario"] for i in itens if i["tipo"] == "MAO_OBRA")

    # Item de peça/terceirizado sem custo informado (None) não entra no cálculo de lucro para evitar lucro fictício.
    lucro = 0.0
    for i in itens:
        qtd = i["quantidade"]
        venda = float(i["venda_unitario"] or 0.0)
        custo = i.get("custo_unitario")
        if i["tipo"] == "MAO_OBRA":
            lucro += qtd * (venda - float(custo or 0.0))
        elif custo is not None:
            lucro += qtd * (venda - float(custo))

    venda_total = total_pecas + total_mao_obra

    supabase.table("ordens_servico").update({
        "total_pecas": total_pecas,
        "total_mao_obra": total_mao_obra,
        "total_geral": venda_total,
        "lucro_estimado": round(lucro, 2),
    }).eq("id", os_id).execute()

def _sincronizar_km_veiculo(veiculo_id: str, empresa_id: str, km_novo: int):
    if not km_novo:
        return
    veiculo_res = supabase.table("veiculos").select("km_atual").eq("id", str(veiculo_id)).eq("empresa_id", str(empresa_id)).execute().data
    if veiculo_res and (not veiculo_res[0].get("km_atual") or km_novo > veiculo_res[0]["km_atual"]):
        supabase.table("veiculos").update({"km_atual": km_novo}).eq("id", str(veiculo_id)).eq("empresa_id", str(empresa_id)).execute()

def criar_os(dados: OSCreate):
    empresa_id = str(dados.empresa_id)
    garantir_da_empresa("clientes", dados.cliente_id, empresa_id, "Cliente")
    garantir_da_empresa("veiculos", dados.veiculo_id, empresa_id, "Veículo")
    garantir_da_empresa("usuarios", dados.mecanico_responsavel_id, empresa_id, "Mecânico")
    os_aberta = supabase.table("ordens_servico").select("id, data_abertura, status").eq("veiculo_id", str(dados.veiculo_id)).eq("status", "ORCAMENTO").eq("empresa_id", str(dados.empresa_id)).order("data_abertura", desc=True).execute()
    if os_aberta.data:
        orc_recente = os_aberta.data[0]
        abertura_str = orc_recente.get("data_abertura")
        if abertura_str:
            try:
                abertura_dt = datetime.fromisoformat(str(abertura_str).replace("Z", "+00:00"))
                agora = datetime.now(abertura_dt.tzinfo or timezone.utc)
                if (agora - abertura_dt) < timedelta(days=90):
                    return {**orc_recente, "reaproveitada": True}
            except ValueError:
                pass

    _sincronizar_km_veiculo(str(dados.veiculo_id), str(dados.empresa_id), dados.km_atual)

    response = supabase.table("ordens_servico").insert(dados.model_dump(mode='json')).execute()
    return response.data[0]

def atualizar_os(os_id: str, empresa_id: str, dados: OSUpdate):
    os_res = supabase.table("ordens_servico").select("*").eq("id", os_id).eq("empresa_id", empresa_id).execute().data
    if not os_res:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    os_atual = os_res[0]

    campos = dados.model_dump(exclude_unset=True, mode='json')
    if not campos:
        return os_atual
    garantir_da_empresa("usuarios", campos.get("mecanico_responsavel_id"), empresa_id, "Mecânico")

    if campos.get("km_atual"):
        _sincronizar_km_veiculo(str(os_atual["veiculo_id"]), empresa_id, campos["km_atual"])

    if campos.get("status") in ["FINALIZADO", "PAGO"] and not os_atual.get("data_fechamento"):
        campos["data_fechamento"] = agora_br().isoformat()
    if campos.get("status") == "PAGO" and not os_atual.get("pago_em"):
        campos["pago_em"] = agora_br().isoformat()

    response = supabase.table("ordens_servico").update(campos).eq("id", os_id).eq("empresa_id", empresa_id).execute()
    return response.data[0]

def _garantir_os_da_empresa(os_id: str, empresa_id: str):
    garantir_da_empresa("ordens_servico", os_id, empresa_id, "Ordem de Serviço")

def adicionar_item(os_id: str, empresa_id: str, item: OSItemCreate):
    _garantir_os_da_empresa(os_id, empresa_id)
    if item.estoque_id:
        baixar_estoque(str(item.estoque_id), empresa_id, item.quantidade)

    dados_item = item.model_dump(mode='json')
    dados_item.update({"os_id": os_id, "empresa_id": empresa_id})

    try:
        response = supabase.table("os_itens").insert(dados_item).execute()
    except Exception:
        if item.estoque_id:
            devolver_estoque(str(item.estoque_id), empresa_id, item.quantidade)
        raise
    recalcular_totais_os(os_id)
    return response.data[0]

def adicionar_itens_lote(os_id: str, empresa_id: str, itens: List[OSItemCreate]):
    if not itens:
        return []
    _garantir_os_da_empresa(os_id, empresa_id)
    baixados, inseridos = [], []
    try:
        for item in itens:
            if item.estoque_id:
                baixar_estoque(str(item.estoque_id), empresa_id, item.quantidade, f" para '{item.nome_item}'")
                baixados.append(item)
            dados_item = item.model_dump(mode='json')
            dados_item.update({"os_id": os_id, "empresa_id": empresa_id})
            inseridos.append(dados_item)
        response = supabase.table("os_itens").insert(inseridos).execute()
    except Exception:
        # tudo ou nada: o que já saiu do estoque volta
        for item in baixados:
            devolver_estoque(str(item.estoque_id), empresa_id, item.quantidade)
        raise
    recalcular_totais_os(os_id)
    return response.data

def atualizar_item(os_id: str, item_id: str, empresa_id: str, dados: OSItemUpdate):
    # O dono do item é a OS: itens antigos do legado não têm empresa_id preenchido.
    _garantir_os_da_empresa(os_id, empresa_id)
    item_res = supabase.table("os_itens").select("*").eq("id", item_id).eq("os_id", os_id).execute().data
    if not item_res:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    item_atual = item_res[0]

    campos = dados.model_dump(exclude_unset=True, mode='json')
    if not campos:
        return item_atual

    if "quantidade" in campos and item_atual.get("estoque_id"):
        diff_qtd = campos["quantidade"] - item_atual["quantidade"]
        if diff_qtd > 0:
            baixar_estoque(item_atual["estoque_id"], empresa_id, diff_qtd)
        elif diff_qtd < 0:
            devolver_estoque(item_atual["estoque_id"], empresa_id, -diff_qtd)

    response = supabase.table("os_itens").update(campos).eq("id", item_id).eq("os_id", os_id).execute()
    recalcular_totais_os(os_id)
    return response.data[0]

def remover_item(os_id: str, item_id: str, empresa_id: str):
    _garantir_os_da_empresa(os_id, empresa_id)
    item_res = supabase.table("os_itens").select("*").eq("id", item_id).eq("os_id", os_id).execute().data
    if not item_res:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    item = item_res[0]

    if item.get("estoque_id"):
        devolver_estoque(item["estoque_id"], empresa_id, item["quantidade"])

    supabase.table("os_itens").delete().eq("id", item_id).eq("os_id", os_id).execute()
    recalcular_totais_os(os_id)
    return {"status": "sucesso", "detail": "Item removido e estornado (se aplicável)."}

def deletar_os(os_id: str, empresa_id: str, motivo_exclusao: str):
    # Estorno, delete dos itens, delete da OS e audit_logs numa transação só (migrations/003_rpc_estoque.sql)
    try:
        supabase.rpc("deletar_os_com_estorno", {"p_os": os_id, "p_empresa": empresa_id, "p_motivo": motivo_exclusao}).execute()
    except APIError as e:
        if "OS_NAO_ENCONTRADA" in (e.message or ""):
            raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
        raise
    return {"status": "sucesso", "detail": "OS cancelada, estoque restaurado e log gerado."}

def obter_dossie_impressao(os_id: str, empresa_id: str):
    response_os = supabase.table("ordens_servico").select(
        "*, clientes(nome, telefone, cpf_cnpj, endereco), veiculos(placa, modelo, marca, cor, ano, chassi, km_atual), usuarios(nome)"
    ).eq("id", os_id).eq("empresa_id", empresa_id).execute()

    if not response_os.data:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")

    itens = supabase.table("os_itens").select("*").eq("os_id", os_id).execute().data
    empresa = supabase.table("empresas").select(
        "nome_fantasia, razao_social, cnpj, telefone, email, endereco, observacoes_os"
    ).eq("id", empresa_id).execute().data

    return {
        "ordem": response_os.data[0],
        "itens": itens,
        "empresa": empresa[0] if empresa else {}
    }
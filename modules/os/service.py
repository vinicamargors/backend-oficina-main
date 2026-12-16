import logging
from fastapi import HTTPException
from postgrest.exceptions import APIError
from core.database import supabase
from core.security import garantir_da_empresa
from core.paginacao import or_ilike, pagina
from core.estoque_rpc import baixar_estoque, devolver_estoque
from datetime import datetime, timezone, timedelta
from core.tempo import agora_br
from typing import List, Optional
from .schemas import OSCreate, OSUpdate, OSItemCreate, OSItemUpdate
from .historico import ROTULO_STATUS, listar_historico, registrar_historico
from .transicoes import validar_transicao


def numero_da_busca(termo: str) -> Optional[int]:
    """Número da OS digitado na busca: só dígitos (aceita # e espaços); 0 não é número."""
    t = termo.replace("#", "").replace(" ", "")
    # ASCII e até o teto do integer do Postgres: "²" faria int() estourar e 99999999999 daria erro no banco
    return int(t) if t.isascii() and t.isdigit() and 0 < int(t) <= 2147483647 else None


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
            "id, numero, cliente_id, veiculo_id, km_atual, status, data_abertura, etapa_alterada_em, mecanico_responsavel_id, total_geral, descricao_problema, cliente_nome, cliente_telefone, veiculo_placa, veiculo_modelo",
            count="exact")
        termo = search.strip()
        alfanum = "".join(c for c in termo if c.isalnum())
        pares = [("busca", termo)]
        if len(alfanum) >= 2 and alfanum != termo:
            pares.append(("placa_limpa", alfanum))  # "abc-1234" acha a placa gravada como ABC1234
        filtro = or_ilike(*pares)
        numero = numero_da_busca(termo)
        if numero:  # "#021", "21" e "0021" caem em numero = 21, além da busca textual
            filtro += f",numero.eq.{numero}"
        query = query.or_(filtro)
    else:
        query = supabase.table("ordens_servico").select(
            "id, numero, cliente_id, veiculo_id, km_atual, status, data_abertura, etapa_alterada_em, mecanico_responsavel_id, total_geral, descricao_problema, clientes(nome, telefone), veiculos(placa, modelo)",
            count="exact")
    query = query.eq("empresa_id", empresa_id)

    if status:
        etapas = [s.strip().upper() for s in status.split(",") if s.strip()]
        # Vários status separados por vírgula: usado pelo Radar ("ordens abertas fora do período").
        query = query.in_("status", etapas) if len(etapas) > 1 else query.eq("status", etapas[0])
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
    os_row = supabase.table("ordens_servico").select("valor_taxa_cartao, taxa_paga_pelo_cliente").eq("id", os_id).execute().data
    # taxa da maquininha sai do lucro, menos quando foi repassada ao cliente (parcelado com juros)
    taxa_cartao = 0.0 if not os_row or os_row[0].get("taxa_paga_pelo_cliente") else float(os_row[0].get("valor_taxa_cartao") or 0)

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
        "lucro_estimado": round(lucro - taxa_cartao, 2),
    }).eq("id", os_id).execute()

def _sincronizar_km_veiculo(veiculo_id: str, empresa_id: str, km_novo: int):
    if not km_novo:
        return
    veiculo_res = supabase.table("veiculos").select("km_atual").eq("id", str(veiculo_id)).eq("empresa_id", str(empresa_id)).execute().data
    if veiculo_res and (not veiculo_res[0].get("km_atual") or km_novo > veiculo_res[0]["km_atual"]):
        supabase.table("veiculos").update({"km_atual": km_novo}).eq("id", str(veiculo_id)).eq("empresa_id", str(empresa_id)).execute()

def _registrar_kardex_os(
    empresa_id: str,
    estoque_id: str,
    tipo: str,
    quantidade: int,
    os_id: str,
    os_item_id: Optional[str] = None,
    custo_unitario: Optional[float] = None,
    usuario: Optional[dict] = None,
    observacao: Optional[str] = None,
) -> None:
    try:
        supabase.table("estoque_movimentacoes").insert(
            {
                "empresa_id": str(empresa_id),
                "estoque_id": str(estoque_id),
                "tipo": tipo,
                "quantidade": quantidade,
                "custo_unitario": custo_unitario,
                "os_id": str(os_id),
                "os_item_id": str(os_item_id) if os_item_id else None,
                "usuario_id": str(usuario["id"]) if usuario and usuario.get("id") else None,
                "observacao": observacao,
            }
        ).execute()
    except Exception:
        pass


def _garantir_mecanico(mec_id, empresa_id: str, usuario: Optional[dict]) -> None:
    # Master atua em qualquer empresa: pode se atribuir como responsável sem pertencer a ela.
    if usuario and usuario.get("cargo") == "master" and mec_id and str(mec_id) == str(usuario.get("id")):
        return
    garantir_da_empresa("usuarios", mec_id, empresa_id, "Mecânico")


def criar_os(dados: OSCreate, usuario: Optional[dict] = None):
    empresa_id = str(dados.empresa_id)
    garantir_da_empresa("clientes", dados.cliente_id, empresa_id, "Cliente")
    garantir_da_empresa("veiculos", dados.veiculo_id, empresa_id, "Veículo")
    _garantir_mecanico(dados.mecanico_responsavel_id, empresa_id, usuario)
    os_aberta = supabase.table("ordens_servico").select("id, numero, data_abertura, status").eq("veiculo_id", str(dados.veiculo_id)).eq("status", "ORCAMENTO").eq("empresa_id", str(dados.empresa_id)).order("data_abertura", desc=True).execute()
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
    criada = response.data[0]
    registrar_historico(
        empresa_id=empresa_id,
        os_id=criada["id"],
        tipo="OS_ABERTA",
        descricao="Ordem de Serviço aberta.",
        usuario=usuario,
    )
    return criada

def atualizar_os(os_id: str, empresa_id: str, dados: OSUpdate, usuario: Optional[dict] = None):
    os_res = supabase.table("ordens_servico").select("*").eq("id", os_id).eq("empresa_id", empresa_id).execute().data
    if not os_res:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    os_atual = os_res[0]

    campos = dados.model_dump(exclude_unset=True, mode='json')
    if not campos:
        return os_atual

    status_atual = os_atual.get("status")
    novo_status = campos.get("status")
    if status_atual == "PAGO":
        raise HTTPException(status_code=409, detail="Ordem de Serviço paga não pode ser alterada.")
    if novo_status:
        validar_transicao(status_atual, novo_status)
    if status_atual == "ORCAMENTO_RECUSADO" and novo_status != "ORCAMENTO":
        raise HTTPException(status_code=409, detail="Orçamento recusado não pode ser alterado. Reabra o orçamento.")

    if novo_status and novo_status != status_atual and "ORCAMENTO_RECUSADO" in (novo_status, status_atual):
        return _recusar_ou_reabrir(os_id, empresa_id, novo_status, usuario, os_atual)

    _garantir_mecanico(campos.get("mecanico_responsavel_id"), empresa_id, usuario)

    if campos.get("km_atual"):
        _sincronizar_km_veiculo(str(os_atual["veiculo_id"]), empresa_id, campos["km_atual"])

    if campos.get("status") in ["FINALIZADO", "PAGO"] and not os_atual.get("data_fechamento"):
        campos["data_fechamento"] = agora_br().isoformat()
    if campos.get("status") == "PAGO" and not os_atual.get("pago_em"):
        campos["pago_em"] = agora_br().isoformat()
    if campos.get("status") == "PAGO" and os_atual.get("status") != "PAGO":
        _aplicar_taxa_cartao(campos, os_atual, empresa_id)
    else:
        campos.pop("parcelas", None)  # parcelas só valem no momento do pagamento

    response = supabase.table("ordens_servico").update(campos).eq("id", os_id).eq("empresa_id", empresa_id).execute()
    atualizada = response.data[0]

    novo_status = campos.get("status")
    if novo_status and novo_status != os_atual.get("status"):
        ant = ROTULO_STATUS.get(os_atual.get("status") or "", os_atual.get("status") or "—")
        nov = ROTULO_STATUS.get(novo_status, novo_status)
        if novo_status == "PAGO":
            registrar_historico(
                empresa_id=empresa_id,
                os_id=os_id,
                tipo="PAGAMENTO_CONFIRMADO",
                descricao=f"OS marcada como paga (de {ant} para {nov}).",
                usuario=usuario,
            )
        else:
            registrar_historico(
                empresa_id=empresa_id,
                os_id=os_id,
                tipo="STATUS_ALTERADO",
                descricao=f"Etapa alterada de {ant} para {nov}.",
                usuario=usuario,
            )

    if "mecanico_responsavel_id" in campos and campos.get("mecanico_responsavel_id") != os_atual.get("mecanico_responsavel_id"):
        mec_id = campos.get("mecanico_responsavel_id")
        mec_nome = "Sem mecânico"
        if mec_id:
            u_rows = supabase.table("usuarios").select("nome").eq("id", str(mec_id)).limit(1).execute().data or []
            mec_nome = u_rows[0]["nome"] if u_rows else "Mecânico"
        registrar_historico(
            empresa_id=empresa_id,
            os_id=os_id,
            tipo="MECANICO_ATRIBUIDO",
            descricao=f"Mecânico responsável definido como {mec_nome}.",
            usuario=usuario,
        )

    return atualizada

def _aplicar_taxa_cartao(campos: dict, os_atual: dict, empresa_id: str) -> None:
    """Grava parcelas e taxa da maquininha (pela tabela da oficina) e tira a taxa do lucro."""
    from core.pagamento import calcular_taxa_cartao
    cfg = supabase.table("configuracoes_empresa").select("taxa_debito_pct, taxas_credito_pct, parcelas_sem_juros").eq("empresa_id", empresa_id).limit(1).execute().data
    forma = campos.get("forma_pagamento") or os_atual.get("forma_pagamento")
    taxa = calcular_taxa_cartao(forma, campos.get("parcelas"), float(os_atual.get("total_geral") or 0), cfg[0] if cfg else None)
    campos.update(taxa)
    taxa_anterior = 0 if os_atual.get("taxa_paga_pelo_cliente") else float(os_atual.get("valor_taxa_cartao") or 0)
    lucro_sem_taxa = float(os_atual.get("lucro_estimado") or 0) + taxa_anterior
    campos["lucro_estimado"] = round(lucro_sem_taxa - (0 if taxa["taxa_paga_pelo_cliente"] else taxa["valor_taxa_cartao"]), 2)


def _recusar_ou_reabrir(os_id: str, empresa_id: str, novo_status: str, usuario: Optional[dict], os_atual: dict) -> dict:
    """ORCAMENTO <-> ORCAMENTO_RECUSADO: status, estoque e histórico mudam juntos numa função SQL (migration 107)."""
    autor = {"p_usuario": str(usuario["id"]) if usuario and usuario.get("id") else None,
             "p_autor": (usuario.get("nome") if usuario else None) or "Sistema"}
    base = {"p_os": os_id, "p_empresa": empresa_id, **autor}
    try:
        if novo_status == "ORCAMENTO_RECUSADO":
            supabase.rpc("recusar_orcamento", {**base, "p_motivo": ""}).execute()
        else:
            supabase.rpc("reabrir_orcamento", base).execute()
    except APIError as e:
        if "ESTOQUE_INSUFICIENTE" in (e.message or ""):
            raise HTTPException(status_code=409, detail="Estoque insuficiente para reabrir este orçamento. Ajuste o estoque e tente de novo.")
        if "OS_NAO_E_ORCAMENTO" in (e.message or "") or "OS_NAO_ESTA_RECUSADA" in (e.message or ""):
            raise HTTPException(status_code=409, detail="O status da Ordem de Serviço mudou. Atualize a tela e tente de novo.")
        raise
    return {**os_atual, "status": novo_status}


def recusar_vencidos() -> int:
    """Varredura dos orçamentos com mais de 90 dias (função SQL recusar_orcamentos_vencidos). Devolve quantos recusou."""
    resp = supabase.rpc("recusar_orcamentos_vencidos").execute()
    return int(resp.data or 0)


def _garantir_os_da_empresa(os_id: str, empresa_id: str):
    garantir_da_empresa("ordens_servico", os_id, empresa_id, "Ordem de Serviço")


def _garantir_os_editavel(os_id: str, empresa_id: str, permitir_recusada: bool = False) -> None:
    os_res = supabase.table("ordens_servico").select("id, status").eq("id", os_id).eq("empresa_id", empresa_id).execute().data
    if not os_res:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    if os_res[0].get("status") == "ORCAMENTO_RECUSADO" and not permitir_recusada:
        raise HTTPException(status_code=409, detail="Orçamento recusado não pode ser alterado. Reabra o orçamento.")
    if os_res[0].get("status") in ("FINALIZADO", "PAGO"):
        raise HTTPException(status_code=409, detail="Ordem de Serviço finalizada ou paga não pode ser alterada ou excluída.")


def adicionar_item(os_id: str, empresa_id: str, item: OSItemCreate, usuario: Optional[dict] = None):
    _garantir_os_editavel(os_id, empresa_id)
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
    criado = response.data[0]
    if item.estoque_id:
        _registrar_kardex_os(
            empresa_id, str(item.estoque_id), "SAIDA_OS", -int(item.quantidade), os_id, criado["id"], item.custo_unitario, usuario
        )
    registrar_historico(
        empresa_id=empresa_id,
        os_id=os_id,
        tipo="ITEM_ADICIONADO",
        descricao=f"Adicionou {item.quantidade}x {item.nome_item}.",
        usuario=usuario,
    )
    recalcular_totais_os(os_id)
    return criado

def adicionar_itens_lote(os_id: str, empresa_id: str, itens: List[OSItemCreate], usuario: Optional[dict] = None):
    if not itens:
        return []
    _garantir_os_editavel(os_id, empresa_id)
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
    for criado in response.data or []:
        if criado.get("estoque_id"):
            _registrar_kardex_os(
                empresa_id,
                str(criado["estoque_id"]),
                "SAIDA_OS",
                -int(criado["quantidade"]),
                os_id,
                criado["id"],
                criado.get("custo_unitario"),
                usuario,
            )
    nomes = ", ".join(f"{i.quantidade}x {i.nome_item}" for i in itens[:4])
    if len(itens) > 4:
        nomes += f" e mais {len(itens) - 4}"
    registrar_historico(
        empresa_id=empresa_id,
        os_id=os_id,
        tipo="ITEM_ADICIONADO",
        descricao=f"Adicionou em lote: {nomes}.",
        usuario=usuario,
    )
    recalcular_totais_os(os_id)
    return response.data

def _tratar_erro_rpc_item(exc: Exception) -> bool:
    """Converte erros de negócio da RPC atômica em HTTPException. Retorna True se a RPC não existir."""
    msg = str(exc)
    if "PGRST202" in msg or "42883" in msg or "does not exist" in msg:
        return True
    if "OS_NAO_ENCONTRADA" in msg:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    if "ITEM_NAO_ENCONTRADO" in msg:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    if "OS_BLOQUEADA" in msg:
        raise HTTPException(status_code=409, detail="Ordem de Serviço finalizada ou paga não pode ser alterada.")
    if "ESTOQUE_INSUFICIENTE" in msg:
        raise HTTPException(status_code=400, detail="Estoque insuficiente para aumentar a quantidade deste item.")
    raise exc


def atualizar_item(os_id: str, item_id: str, empresa_id: str, dados: OSItemUpdate, usuario: Optional[dict] = None):
    # O dono do item é a OS: itens antigos do legado não têm empresa_id preenchido.
    _garantir_os_editavel(os_id, empresa_id)
    campos = dados.model_dump(exclude_unset=True, mode='json')
    if hasattr(supabase, "rpc") and campos:
        try:
            rpc_res = supabase.rpc(
                "atualizar_item_os_atomico",
                {"p_os_id": os_id, "p_item_id": item_id, "p_empresa_id": empresa_id, "p_campos": campos},
            ).execute()
            if isinstance(rpc_res.data, dict) and rpc_res.data.get("item"):
                info = rpc_res.data
                item_novo = info["item"]
                diff_qtd = int(info.get("diff_qtd") or 0)
                if info.get("estoque_id") and diff_qtd != 0:
                    tipo_mov = "SAIDA_OS" if diff_qtd > 0 else "ESTORNO_OS"
                    _registrar_kardex_os(
                        empresa_id,
                        info["estoque_id"],
                        tipo_mov,
                        -diff_qtd,
                        os_id,
                        item_id,
                        info.get("custo_unitario"),
                        usuario,
                    )
                recalcular_totais_os(os_id)
                registrar_historico(
                    empresa_id=empresa_id,
                    os_id=os_id,
                    tipo="ITEM_EDITADO",
                    descricao=f"Editou {item_novo.get('quantidade')}x {item_novo.get('nome_item') or 'item'}.",
                    usuario=usuario,
                )
                return item_novo
        except HTTPException:
            raise
        except Exception as exc:
            if not _tratar_erro_rpc_item(exc):
                raise

    item_res = supabase.table("os_itens").select("*").eq("id", item_id).eq("os_id", os_id).execute().data
    if not item_res:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    item_atual = item_res[0]

    if not campos:
        return item_atual

    if "quantidade" in campos and item_atual.get("estoque_id"):
        diff_qtd = campos["quantidade"] - item_atual["quantidade"]
        if diff_qtd > 0:
            baixar_estoque(item_atual["estoque_id"], empresa_id, diff_qtd)
            _registrar_kardex_os(
                empresa_id, item_atual["estoque_id"], "SAIDA_OS", -int(diff_qtd), os_id, item_id, item_atual.get("custo_unitario"), usuario
            )
        elif diff_qtd < 0:
            devolver_estoque(item_atual["estoque_id"], empresa_id, -diff_qtd)
            _registrar_kardex_os(
                empresa_id, item_atual["estoque_id"], "ESTORNO_OS", int(-diff_qtd), os_id, item_id, item_atual.get("custo_unitario"), usuario
            )

    response = supabase.table("os_itens").update(campos).eq("id", item_id).eq("os_id", os_id).execute()
    recalcular_totais_os(os_id)
    nome_final = campos.get("nome_item") or item_atual.get("nome_item") or "item"
    qtd_final = campos.get("quantidade") or item_atual.get("quantidade")
    registrar_historico(
        empresa_id=empresa_id,
        os_id=os_id,
        tipo="ITEM_EDITADO",
        descricao=f"Editou {qtd_final}x {nome_final}.",
        usuario=usuario,
    )
    return response.data[0]

def remover_item(os_id: str, item_id: str, empresa_id: str, usuario: Optional[dict] = None):
    _garantir_os_editavel(os_id, empresa_id)
    if hasattr(supabase, "rpc"):
        try:
            rpc_res = supabase.rpc(
                "remover_item_os_atomico",
                {"p_os_id": os_id, "p_item_id": item_id, "p_empresa_id": empresa_id},
            ).execute()
            if isinstance(rpc_res.data, dict) and rpc_res.data.get("id"):
                item = rpc_res.data
                if item.get("estoque_id") and int(item.get("quantidade") or 0) > 0:
                    _registrar_kardex_os(
                        empresa_id,
                        item["estoque_id"],
                        "ESTORNO_OS",
                        int(item["quantidade"]),
                        os_id,
                        item_id,
                        item.get("custo_unitario"),
                        usuario,
                    )
                recalcular_totais_os(os_id)
                registrar_historico(
                    empresa_id=empresa_id,
                    os_id=os_id,
                    tipo="ITEM_REMOVIDO",
                    descricao=f"Removeu {item.get('quantidade', 1)}x {item.get('nome_item', 'item')}.",
                    usuario=usuario,
                )
                return {"status": "sucesso", "detail": "Item removido e estornado (se aplicável)."}
        except HTTPException:
            raise
        except Exception as exc:
            if not _tratar_erro_rpc_item(exc):
                raise

    item_res = supabase.table("os_itens").select("*").eq("id", item_id).eq("os_id", os_id).execute().data
    if not item_res:
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    item = item_res[0]

    if item.get("estoque_id"):
        devolver_estoque(item["estoque_id"], empresa_id, item["quantidade"])
        _registrar_kardex_os(
            empresa_id, item["estoque_id"], "ESTORNO_OS", int(item["quantidade"]), os_id, item_id, item.get("custo_unitario"), usuario
        )

    supabase.table("os_itens").delete().eq("id", item_id).eq("os_id", os_id).execute()
    recalcular_totais_os(os_id)
    registrar_historico(
        empresa_id=empresa_id,
        os_id=os_id,
        tipo="ITEM_REMOVIDO",
        descricao=f"Removeu {item.get('quantidade', 1)}x {item.get('nome_item', 'item')}.",
        usuario=usuario,
    )
    return {"status": "sucesso", "detail": "Item removido e estornado (se aplicável)."}

def deletar_os(os_id: str, empresa_id: str, motivo_exclusao: str):
    _garantir_os_editavel(os_id, empresa_id, permitir_recusada=True)
    # A agenda guarda o vínculo por os_id, que o banco zera ao apagar a OS: pega os ids antes.
    da_agenda = [e["id"] for e in (supabase.table("agenda_eventos").select("id").eq("empresa_id", empresa_id).eq("os_id", os_id)
                                   .in_("tipo", ["CHEGADA", "RESERVA"]).in_("status", ["CONFIRMADO", "CHEGOU"]).execute().data or [])]
    # Estorno, delete dos itens, delete da OS e audit_logs numa transação só (migrations/003_rpc_estoque.sql)
    try:
        supabase.rpc("deletar_os_com_estorno", {"p_os": os_id, "p_empresa": empresa_id, "p_motivo": motivo_exclusao}).execute()
    except APIError as e:
        if "OS_NAO_ENCONTRADA" in (e.message or ""):
            raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
        raise
    if da_agenda:  # a chegada e a reserva da OS apagada não podem seguir ocupando vaga na agenda
        try:
            supabase.table("agenda_eventos").update({"status": "CANCELADO", "updated_at": agora_br().isoformat()}) \
                .eq("empresa_id", empresa_id).in_("id", da_agenda).execute()
        except APIError:
            logging.getLogger("mecanify.os").exception("OS %s apagada, mas a agenda não foi atualizada", os_id)
    return {"status": "sucesso", "detail": "OS cancelada, estoque restaurado e log gerado."}

def obter_dossie_impressao(os_id: str, empresa_id: str):
    response_os = supabase.table("ordens_servico").select(
        "*, clientes(nome, telefone, email, cpf_cnpj, endereco, cep, logradouro, numero_endereco, complemento, bairro, cidade_ibge, uf, indicador_ie), veiculos(placa, modelo, marca, cor, ano, chassi, km_atual), usuarios(nome)"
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
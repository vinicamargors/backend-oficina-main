"""Importação de XML NF-e de entrada e movimentações Kardex (`estoque_movimentacoes`)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException
from postgrest.exceptions import APIError

from core.database import supabase
from core.estoque_rpc import devolver_estoque
from core.security import garantir_da_empresa
from modules.estoque.schemas import normalizar_categoria
from modules.fiscal.schemas import XmlImportarRequest
from modules.os.historico import registrar_historico
from services.fiscal.xml_parser import parse_xml_nfe


def _normalizar_nome(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def preview_xml_estoque(empresa_id: str, xml_bytes: bytes) -> dict[str, Any]:
    parsed = parse_xml_nfe(xml_bytes)

    dup = (
        supabase.table("notas_entrada")
        .select("id, created_at")
        .eq("empresa_id", empresa_id)
        .eq("chave_acesso", parsed["chave_acesso"])
        .limit(1)
        .execute()
        .data
        or []
    )
    cfg = (
        supabase.table("configuracoes_empresa")
        .select("margem_padrao_pct")
        .eq("empresa_id", empresa_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    margem = float((cfg[0].get("margem_padrao_pct") if cfg else None) or 40.0)

    atuais = (
        supabase.table("estoque")
        .select("id, nome, codigo, ean, venda, custo, quantidade, ncm, categoria")
        .eq("empresa_id", empresa_id)
        .execute()
        .data
        or []
    )
    por_ean = {str(i["ean"]).strip(): i for i in atuais if i.get("ean")}
    por_cod = {str(i["codigo"]).strip().lower(): i for i in atuais if i.get("codigo")}
    por_nome = {_normalizar_nome(i["nome"]): i for i in atuais if i.get("nome")}

    itens_preview = []
    for it in parsed["itens"]:
        match = None
        if it.get("ean") and it["ean"] in por_ean:
            match = por_ean[it["ean"]]
        elif it.get("codigo") and it["codigo"].lower() in por_cod:
            match = por_cod[it["codigo"].lower()]
        elif _normalizar_nome(it["nome"]) in por_nome:
            match = por_nome[_normalizar_nome(it["nome"])]

        if match:
            venda_sugerida = round(float(match.get("venda") or 0.0), 2)
        else:
            venda_sugerida = round(float(it["custo_unitario"]) * (1.0 + margem / 100.0), 2)

        itens_preview.append(
            {
                **it,
                "selecionado": True,
                "estoque_id_vinculado": match["id"] if match else None,
                "estoque_nome_atual": match["nome"] if match else None,
                "estoque_qtd_atual": match.get("quantidade", 0) if match else 0,
                "categoria": (match.get("categoria") if match else None) or "PECAS",
                "venda_unitario": venda_sugerida,
            }
        )

    return {
        "chave_acesso": parsed["chave_acesso"],
        "numero": parsed["numero"],
        "serie": parsed["serie"],
        "fornecedor_cnpj": parsed["fornecedor_cnpj"],
        "fornecedor_nome": parsed["fornecedor_nome"],
        "data_emissao": parsed["data_emissao"],
        "valor_total": parsed["valor_total"],
        "ja_importada": bool(dup),
        "margem_padrao_pct": margem,
        "xml_conteudo": parsed["xml_conteudo"],
        "itens": itens_preview,
    }


def _registrar_movimentacao(
    *,
    empresa_id: str,
    estoque_id: str,
    tipo: str,
    quantidade: int,
    custo_unitario: Optional[float] = None,
    nota_entrada_id: Optional[str] = None,
    os_id: Optional[str] = None,
    os_item_id: Optional[str] = None,
    usuario: Optional[dict] = None,
    observacao: Optional[str] = None,
) -> None:
    supabase.table("estoque_movimentacoes").insert(
        {
            "empresa_id": str(empresa_id),
            "estoque_id": str(estoque_id),
            "tipo": tipo,
            "quantidade": quantidade,
            "custo_unitario": custo_unitario,
            "nota_entrada_id": str(nota_entrada_id) if nota_entrada_id else None,
            "os_id": str(os_id) if os_id else None,
            "os_item_id": str(os_item_id) if os_item_id else None,
            "usuario_id": str(usuario["id"]) if usuario and usuario.get("id") else None,
            "observacao": observacao,
        }
    ).execute()


def importar_xml(
    empresa_id: str,
    req: XmlImportarRequest,
    usuario: Optional[dict] = None,
    os_id: Optional[str] = None,
) -> dict[str, Any]:
    if os_id:
        from modules.os.service import _garantir_os_editavel
        _garantir_os_editavel(os_id, empresa_id)

    selecionados = [it for it in req.itens if it.selecionado]
    if not selecionados:
        raise HTTPException(status_code=400, detail="Selecione ao menos uma peça para importar.")

    try:
        dt_emissao = datetime.fromisoformat(req.data_emissao.replace("Z", "+00:00")).isoformat()
    except ValueError:
        dt_emissao = datetime.now(timezone.utc).isoformat()

    try:
        ne_res = (
            supabase.table("notas_entrada")
            .insert(
                {
                    "empresa_id": empresa_id,
                    "chave_acesso": req.chave_acesso,
                    "numero": req.numero,
                    "serie": req.serie,
                    "fornecedor_cnpj": req.fornecedor_cnpj[:14],
                    "fornecedor_nome": req.fornecedor_nome[:200],
                    "data_emissao": dt_emissao,
                    "valor_total": round(float(req.valor_total), 2),
                    "xml_conteudo": req.xml_conteudo,
                    "importado_por": str(usuario["id"]) if usuario and usuario.get("id") else None,
                    "os_origem_id": os_id,
                }
            )
            .execute()
        )
    except APIError as e:
        if e.code == "23505":
            raise HTTPException(status_code=409, detail="Esta nota fiscal já foi importada anteriormente (mesma chave de acesso).")
        raise

    nota_entrada = ne_res.data[0]
    nota_id = nota_entrada["id"]

    itens_os_criados: list[dict[str, Any]] = []
    estoque_atualizado = 0

    try:
        for it in selecionados:
            estoque_atualizado += _importar_item(empresa_id, req, it, nota_id, os_id, usuario, itens_os_criados)
    except Exception:
        if estoque_atualizado == 0:
            # Nada entrou: libera a chave para o usuário corrigir e reenviar (senão daria 409 "já importada").
            supabase.table("notas_entrada").delete().eq("id", nota_id).eq("empresa_id", empresa_id).execute()
        raise

    return _concluir_importacao(empresa_id, req, nota_id, os_id, usuario, itens_os_criados, estoque_atualizado)


def _peca_existente(empresa_id: str, it) -> Optional[str]:
    """Nota digitada (sem XML): reaproveita a peça já cadastrada pelo código, senão pelo nome exato."""
    q = supabase.table("estoque").select("id").eq("empresa_id", empresa_id)
    if it.codigo and it.codigo.strip():
        rows = q.eq("codigo", it.codigo.strip()).limit(2).execute().data or []
    else:
        rows = q.ilike("nome", it.nome.strip().replace("%", r"\%").replace("_", r"\_")).limit(2).execute().data or []
    return str(rows[0]["id"]) if len(rows) == 1 else None


def _importar_item(empresa_id, req, it, nota_id, os_id, usuario, itens_os_criados) -> int:
    cat = normalizar_categoria(it.categoria or "PECAS")
    est_id = str(it.estoque_id_vinculado) if it.estoque_id_vinculado else None
    if not est_id and not req.xml_conteudo:
        est_id = _peca_existente(empresa_id, it)

    if est_id:
        est_rows = (
            supabase.table("estoque")
            .select("id")
            .eq("id", est_id)
            .eq("empresa_id", empresa_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not est_rows:
            raise HTTPException(status_code=404, detail=f"Peça vinculada '{it.nome}' não encontrada no estoque.")
        supabase.table("estoque").update(
            {
                "custo": round(float(it.custo_unitario), 2),
                "venda": round(float(it.venda_unitario), 2),
                "ncm": it.ncm,
                "cest": it.cest,
                "cfop_padrao": it.cfop or "5405",
                "csosn_cst": it.csosn_cst or "500",
                "origem": it.origem,
                "unidade": (it.unidade or "UN")[:6].upper(),
                **({"ean": it.ean} if it.ean else {}),
                "ultima_nota_entrada_id": nota_id,
            }
        ).eq("id", est_id).eq("empresa_id", empresa_id).execute()
        if not os_id and int(it.quantidade) > 0:
            devolver_estoque(est_id, empresa_id, int(it.quantidade))
    else:
        min_alerta = 0 if os_id else (it.minimo_alerta if it.minimo_alerta is not None else 5)
        qtd_inicial = 0 if os_id else int(it.quantidade)
        criado = (
            supabase.table("estoque")
            .insert(
                {
                    "empresa_id": empresa_id,
                    "nome": it.nome.strip()[:200],
                    "categoria": cat,
                    "quantidade": qtd_inicial,
                    "custo": round(float(it.custo_unitario), 2),
                    "venda": round(float(it.venda_unitario), 2),
                    "minimo_alerta": min_alerta,
                    "codigo": it.codigo,
                    "ncm": it.ncm,
                    "cest": it.cest,
                    "cfop_padrao": it.cfop or "5405",
                    "csosn_cst": it.csosn_cst or "500",
                    "origem": it.origem,
                    "unidade": (it.unidade or "UN")[:6].upper(),
                    "ean": it.ean,
                    "ultima_nota_entrada_id": nota_id,
                }
            )
            .execute()
            .data[0]
        )
        est_id = criado["id"]

    _registrar_movimentacao(
        empresa_id=empresa_id,
        estoque_id=est_id,
        tipo="ENTRADA_NFE",
        quantidade=int(it.quantidade),
        custo_unitario=round(float(it.custo_unitario), 2),
        nota_entrada_id=nota_id,
        os_id=os_id,
        usuario=usuario,
        observacao=f"NF-e entrada #{req.numero} ({req.fornecedor_nome[:60]})",
    )

    if os_id:
        os_item = (
            supabase.table("os_itens")
            .insert(
                {
                    "empresa_id": empresa_id,
                    "os_id": os_id,
                    "estoque_id": est_id,
                    "tipo": "PECA",
                    "nome_item": it.nome.strip()[:200],
                    "quantidade": int(it.quantidade),
                    "custo_unitario": round(float(it.custo_unitario), 2),
                    "venda_unitario": round(float(it.venda_unitario), 2),
                }
            )
            .execute()
            .data[0]
        )
        itens_os_criados.append(os_item)
        _registrar_movimentacao(
            empresa_id=empresa_id,
            estoque_id=est_id,
            tipo="SAIDA_OS",
            quantidade=-int(it.quantidade),
            custo_unitario=round(float(it.custo_unitario), 2),
            nota_entrada_id=nota_id,
            os_id=os_id,
            os_item_id=os_item["id"],
            usuario=usuario,
            observacao=f"Cross-docking NF-e #{req.numero}",
        )
    return 1


def _concluir_importacao(empresa_id, req, nota_id, os_id, usuario, itens_os_criados, estoque_atualizado) -> dict[str, Any]:
    if os_id:
        from modules.os.service import recalcular_totais_os

        recalcular_totais_os(os_id)
        registrar_historico(
            empresa_id=empresa_id,
            os_id=os_id,
            tipo="XML_IMPORTADO",
            descricao=f"Importou NF-e #{req.numero} ({req.fornecedor_nome}) com {len(itens_os_criados)} peça(s).",
            usuario=usuario,
        )

    return {
        "sucesso": True,
        "nota_entrada_id": nota_id,
        "itens_processados": estoque_atualizado,
        "itens_os": itens_os_criados,
    }


def listar_kardex_item(empresa_id: str, estoque_id: str) -> list[dict[str, Any]]:
    garantir_da_empresa("estoque", estoque_id, empresa_id, "Item de estoque")
    rows = (
        supabase.table("estoque_movimentacoes")
        .select("*, notas_entrada(numero, fornecedor_nome), usuarios(nome)")
        .eq("empresa_id", empresa_id)
        .eq("estoque_id", estoque_id)
        .order("created_at", desc=True)
        .limit(50)
        .execute()
        .data
        or []
    )
    for r in rows:
        ne = r.pop("notas_entrada", None) or {}
        u = r.pop("usuarios", None) or {}
        r["nota_numero"] = ne.get("numero")
        r["fornecedor_nome"] = ne.get("fornecedor_nome")
        r["usuario_nome"] = u.get("nome")
    return rows

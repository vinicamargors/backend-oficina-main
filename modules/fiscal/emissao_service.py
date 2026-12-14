"""Emissão split automática (NF-e Peças / NFS-e Serviços), Storage PDF/XML, webhook Corvo e exportação ZIP."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException

from core.assinaturas import obter_contexto_limites
from core.database import supabase
from core.paginacao import pagina
from core.security import garantir_da_empresa
from modules.os.historico import registrar_historico
from services.fiscal import obter_provedor_fiscal
from services.fiscal.corvo import CorvoFiscalProvider
from .config_service import (
    _carregar_empresa_e_config,
    certificado_valido_no_ambiente,
    _extrair_cep_e_numero,
    _resolver_municipio,
    _sincronizar_emitente_no_provedor,
)
from .schemas import EmitirOSRequest

_log = logging.getLogger("mecanify.fiscal")
BUCKET_FISCAL = "notas-fiscais"


def _digitos(v: Optional[str]) -> str:
    return re.sub(r"\D", "", v or "")


def _verificar_plano_e_cota(empresa_id: str, usuario: Optional[dict], qtd_novas: int = 1) -> None:
    if usuario and usuario.get("cargo") == "master":
        return
    try:
        ass, limites = obter_contexto_limites(empresa_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="Serviço de assinaturas indisponível no momento.")

    recursos = limites.get("recursos") or {}
    nome_plano = (ass.get("_plano") or {}).get("nome") or ass.get("plano") or "atual"
    if not recursos.get("emissao_nfe", False):
        raise HTTPException(
            status_code=403,
            detail=f"A emissão de NF-e e NFS-e não está disponível no plano {nome_plano}. Faça upgrade para PRO ou ULTRA.",
        )

    max_notas = limites.get("max_notas_mes")
    if max_notas is None or int(max_notas) <= 0:
        return

    inicio_mes = date.today().replace(day=1).isoformat() + "T00:00:00+00:00"
    emitidas_mes = (
        supabase.table("notas_fiscais")
        .select("id")
        .eq("empresa_id", empresa_id)
        .in_("status", ["PROCESSANDO", "AUTORIZADA"])
        .gte("created_at", inicio_mes)
        .execute()
        .data
        or []
    )
    if len(emitidas_mes) + qtd_novas > int(max_notas):
        raise HTTPException(
            status_code=403,
            detail=f"Limite mensal de {max_notas} notas fiscais atingido no plano {nome_plano}.",
        )


def _salvar_pdf_storage(empresa_id: str, nota_id: str, tipo: str, numero: Optional[int], pdf_bytes: bytes) -> Optional[str]:
    if not pdf_bytes:
        return None
    ano = datetime.now(timezone.utc).year
    caminho = f"{empresa_id}/{ano}/{tipo}_{numero or nota_id}.pdf"
    try:
        supabase.storage.from_(BUCKET_FISCAL).upload(
            caminho,
            pdf_bytes,
            {"content-type": "application/pdf", "upsert": "true"},
        )
        return caminho
    except Exception as exc:
        _log.warning("Falha ao salvar PDF no Storage (%s): %r", caminho, exc)
        return None


def _carregar_os_completa(empresa_id: str, os_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = (
        supabase.table("ordens_servico")
        .select(
            "*, clientes(id, nome, telefone, email, cpf_cnpj, endereco, cep, logradouro, numero_endereco, complemento, bairro, cidade_ibge, uf, indicador_ie, inscricao_estadual), "
            "veiculos(placa, modelo)"
        )
        .eq("id", os_id)
        .eq("empresa_id", empresa_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Ordem de Serviço não encontrada.")
    itens = supabase.table("os_itens").select("*").eq("os_id", os_id).execute().data or []
    return rows[0], itens


def _analisar_lastro_pecas(empresa_id: str, pecas: list[dict[str, Any]]) -> dict[str, Any]:
    estoque_ids = [str(i["estoque_id"]) for i in pecas if i.get("estoque_id")]
    mapa_estoque: dict[str, dict[str, Any]] = {}
    com_entrada_nfe: set[str] = set()

    if estoque_ids:
        est_rows = (
            supabase.table("estoque")
            .select("id, nome, ncm, cest, cfop_padrao, csosn_cst, origem, unidade, codigo")
            .eq("empresa_id", empresa_id)
            .in_("id", estoque_ids)
            .execute()
            .data
            or []
        )
        mapa_estoque = {str(e["id"]): e for e in est_rows}

        movs = (
            supabase.table("estoque_movimentacoes")
            .select("estoque_id")
            .eq("empresa_id", empresa_id)
            .eq("tipo", "ENTRADA_NFE")
            .in_("estoque_id", estoque_ids)
            .execute()
            .data
            or []
        )
        com_entrada_nfe = {str(m["estoque_id"]) for m in movs}

    sem_ncm: list[str] = []
    sem_lastro_xml: list[str] = []
    for p in pecas:
        est_id = str(p["estoque_id"]) if p.get("estoque_id") else None
        est = mapa_estoque.get(est_id) if est_id else None
        ncm = (est or {}).get("ncm")
        if not ncm or len(_digitos(ncm)) != 8:
            sem_ncm.append(p["nome_item"])
        elif not est_id or est_id not in com_entrada_nfe:
            sem_lastro_xml.append(p["nome_item"])

    return {
        "mapa_estoque": mapa_estoque,
        "sem_ncm": sem_ncm,
        "sem_lastro_xml": sem_lastro_xml,
        "pode_confirmar_sem_lastro": len(sem_ncm) == 0 and len(sem_lastro_xml) > 0,
    }


def _pendencias_cliente(cli: dict[str, Any]) -> list[str]:
    faltando: list[str] = []
    doc = _digitos(cli.get("cpf_cnpj"))
    if len(doc) not in (11, 14):
        faltando.append("CPF ou CNPJ")
    elif len(doc) == 14 and int(cli.get("indicador_ie") or 9) == 1 and not _digitos(cli.get("inscricao_estadual")):
        faltando.append("Inscrição Estadual (IE) do cliente")
    if len(_digitos(cli.get("cep"))) != 8:
        faltando.append("CEP")
    if not (cli.get("logradouro") or "").strip():
        faltando.append("Logradouro")
    if not (cli.get("numero_endereco") or "").strip():
        faltando.append("Número")
    if not (cli.get("bairro") or "").strip():
        faltando.append("Bairro")
    if len(_digitos(cli.get("cidade_ibge"))) != 7:
        faltando.append("Código IBGE do município (preenchido pelo CEP)")
    if len((cli.get("uf") or "").strip()) != 2:
        faltando.append("UF")
    return faltando


def _enriquecer_cliente_cadastro(cli: Optional[dict[str, Any]]) -> dict[str, Any]:
    dados = dict(cli or {})
    cep_end, num_end = _extrair_cep_e_numero(dados.get("endereco"))
    if not _digitos(dados.get("cep")) and cep_end:
        dados["cep"] = cep_end
    if not (dados.get("numero_endereco") or "").strip() and num_end:
        dados["numero_endereco"] = num_end
    return dados


def precheck_emissao_os(empresa_id: str, os_id: str, usuario: Optional[dict] = None) -> dict[str, Any]:
    emp, cfg = _carregar_empresa_e_config(empresa_id)
    os_row, itens = _carregar_os_completa(empresa_id, os_id)
    cli = _enriquecer_cliente_cadastro(os_row.get("clientes"))

    pecas = [i for i in itens if i.get("tipo") == "PECA"]
    servicos = [i for i in itens if i.get("tipo") in ("MAO_OBRA", "TERCEIRIZADO")]
    total_pecas = round(sum(float(i["quantidade"]) * float(i["venda_unitario"]) for i in pecas), 2)
    total_servicos = round(sum(float(i["quantidade"]) * float(i["venda_unitario"]) for i in servicos), 2)

    lastro = _analisar_lastro_pecas(empresa_id, pecas) if pecas else {"sem_ncm": [], "sem_lastro_xml": [], "pode_confirmar_sem_lastro": False}
    pend_cliente = _pendencias_cliente(cli)

    pend_oficina: list[str] = []
    cep_oficina_end, _ = _extrair_cep_e_numero(emp.get("endereco"))
    if len(_digitos(emp.get("cnpj"))) != 14:
        pend_oficina.append("CNPJ da oficina")
    if len(_digitos(cfg.get("cep") or cep_oficina_end)) != 8:
        pend_oficina.append("CEP da oficina")
    if len(_digitos(cfg.get("cidade_ibge"))) != 7:
        pend_oficina.append("Código IBGE do município da oficina (aba Fiscal e certificado: informe o CEP e salve)")
    if not certificado_valido_no_ambiente(cfg):
        pend_oficina.append("Certificado digital A1 (.pfx)")

    notas_existentes = (
        supabase.table("notas_fiscais")
        .select("*")
        .eq("empresa_id", empresa_id)
        .eq("os_id", os_id)
        .order("created_at", desc=True)
        .execute()
        .data
        or []
    )

    plano_bloqueado_motivo = None
    try:
        _verificar_plano_e_cota(empresa_id, usuario, qtd_novas=1)
    except HTTPException as exc:
        plano_bloqueado_motivo = exc.detail

    return {
        "os_id": os_id,
        "status_os": os_row.get("status"),
        "ambiente": obter_provedor_fiscal().ambiente,
        "cliente": cli,
        "cliente_pendencias": pend_cliente,
        "oficina_pendencias": pend_oficina,
        "plano_bloqueado_motivo": plano_bloqueado_motivo,
        "tem_pecas": bool(pecas),
        "tem_servicos": bool(servicos),
        "total_pecas": total_pecas,
        "total_servicos": total_servicos,
        "itens_sem_ncm": lastro["sem_ncm"],
        "itens_sem_lastro_xml": lastro["sem_lastro_xml"],
        "pode_confirmar_sem_lastro": lastro["pode_confirmar_sem_lastro"],
        "notas_existentes": [_formatar_nota(n) for n in notas_existentes],
    }


def _formatar_nota(n: dict[str, Any]) -> dict[str, Any]:
    cli = n.get("clientes") if isinstance(n.get("clientes"), dict) else {}
    os_d = n.get("ordens_servico") if isinstance(n.get("ordens_servico"), dict) else {}
    veic = os_d.get("veiculos") if isinstance(os_d.get("veiculos"), dict) else {}
    return {
        "id": n["id"],
        "empresa_id": n["empresa_id"],
        "os_id": n.get("os_id"),
        "cliente_id": n.get("cliente_id"),
        "tipo": n["tipo"],
        "ambiente": n.get("ambiente") or "HOMOLOGACAO",
        "status": n["status"],
        "numero": n.get("numero"),
        "serie": n.get("serie"),
        "chave_acesso": n.get("chave_acesso"),
        "codigo_verificacao": n.get("codigo_verificacao"),
        "protocolo": n.get("protocolo"),
        "valor_total": float(n.get("valor_total") or 0.0),
        "motivo_rejeicao": n.get("motivo_rejeicao"),
        "motivo_cancelamento": n.get("motivo_cancelamento"),
        "tem_pdf": bool(n.get("pdf_storage_path")),
        "tem_xml": bool(n.get("xml_conteudo")),
        "autorizada_em": n.get("autorizada_em"),
        "cancelada_em": n.get("cancelada_em"),
        "created_at": n["created_at"],
        "cliente_nome": cli.get("nome") or n.get("cliente_nome"),
        "veiculo_placa": veic.get("placa") or n.get("veiculo_placa"),
    }


def _montar_customer(cli: dict[str, Any]) -> dict[str, Any]:
    doc = _digitos(cli.get("cpf_cnpj"))
    ind_ie = 9 if len(doc) != 14 else int(cli.get("indicador_ie") or 9)
    ie = _digitos(cli.get("inscricao_estadual")) if ind_ie == 1 else ""
    cep_limpo = _digitos(cli.get("cep"))
    ibge_limpo = _digitos(cli.get("cidade_ibge"))
    cidade_nome, cidade_uf = _resolver_municipio(ibge_limpo, cep_limpo)
    return {
        "document": doc,
        "name": (cli.get("nome") or "Consumidor")[:120],
        "email": cli.get("email"),
        "indIeDest": ind_ie,
        "state_registration": ie or None,
        "address": {
            "zip_code": cep_limpo,
            "street": cli.get("logradouro") or "",
            "number": cli.get("numero_endereco") or "S/N",
            "complement": cli.get("complemento") or "",
            "neighborhood": cli.get("bairro") or "",
            "city_code": ibge_limpo,
            "city": cidade_nome,
            "state": (cli.get("uf") or cidade_uf or "").upper()[:2],
        },
    }


def _mapear_tpag(forma_pagamento: Optional[str]) -> str:
    f = (forma_pagamento or "").lower()
    if "pix" in f:
        return "17"
    if "crédito" in f or "credito" in f:
        return "03"
    if "débito" in f or "debito" in f:
        return "04"
    if "dinheiro" in f:
        return "01"
    if "boleto" in f or "faturado" in f:
        return "15"
    return "99"


def _chave_idempotencia(empresa_id: str, os_id: str, tipo: str, notas_da_os: list[dict[str, Any]], payload: Optional[dict] = None) -> str:
    """Estável para a mesma tentativa e o mesmo conteúdo: duplo clique/retry reaproveita a nota na Corvo.
    Muda após nota rejeitada/cancelada (n) ou se o conteúdo foi corrigido (hash), sem reaproveitar uma resposta de erro antiga."""
    tentativa = sum(1 for n in notas_da_os if n["tipo"] == tipo)
    h = hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:8] if payload else "0"
    return f"mecanify:{empresa_id}:{os_id}:{tipo}:{tentativa}:{h}"


def emitir_notas_os(empresa_id: str, os_id: str, req: EmitirOSRequest, usuario: Optional[dict] = None) -> dict[str, Any]:
    if not req.emitir_nfe and not req.emitir_nfse:
        raise HTTPException(status_code=400, detail="Selecione ao menos um tipo de nota para emitir (NF-e ou NFS-e).")

    emp, cfg = _carregar_empresa_e_config(empresa_id)
    os_row, itens = _carregar_os_completa(empresa_id, os_id)
    if os_row.get("status") not in ("FINALIZADO", "PAGO"):
        raise HTTPException(status_code=400, detail="A nota fiscal só pode ser emitida após finalizar ou pagar a OS.")

    pecas = [i for i in itens if i.get("tipo") == "PECA"] if req.emitir_nfe else []
    servicos = [i for i in itens if i.get("tipo") in ("MAO_OBRA", "TERCEIRIZADO")] if req.emitir_nfse else []
    if not pecas and not servicos:
        raise HTTPException(status_code=400, detail="Não há itens elegíveis nos tipos de nota selecionados para esta OS.")

    qtd_solicitada = (1 if pecas else 0) + (1 if servicos else 0)
    _verificar_plano_e_cota(empresa_id, usuario, qtd_novas=qtd_solicitada)

    if len(_digitos(emp.get("cnpj"))) != 14 or len(_digitos(cfg.get("cidade_ibge"))) != 7:
        raise HTTPException(status_code=400, detail="Complete o CNPJ e o endereço fiscal da oficina antes de emitir.")
    if not certificado_valido_no_ambiente(cfg):
        raise HTTPException(status_code=400, detail="Envie o certificado digital e-CNPJ A1 nas configurações fiscais.")

    cli = _enriquecer_cliente_cadastro(os_row.get("clientes"))
    pend_cli = _pendencias_cliente(cli)
    if pend_cli:
        raise HTTPException(
            status_code=400,
            detail=f"Dados do cliente incompletos para emissão: {', '.join(pend_cli)}.",
        )

    mapa_est: dict[str, dict[str, Any]] = {}
    if pecas:
        lastro = _analisar_lastro_pecas(empresa_id, pecas)
        mapa_est = lastro["mapa_estoque"]
        if lastro["sem_ncm"]:
            raise HTTPException(
                status_code=400,
                detail=f"Peça(s) sem NCM cadastrado: {', '.join(lastro['sem_ncm'][:3])}. Importe o XML de compra ou preencha o NCM.",
            )
        if lastro["sem_lastro_xml"] and not req.confirmar_sem_lastro:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Peça(s) sem XML de entrada no Kardex: {', '.join(lastro['sem_lastro_xml'][:3])}. "
                    "Importe o XML de entrada ou confirme a emissão ciente da ausência de lastro."
                ),
            )

    provider = obter_provedor_fiscal()
    notas_da_os = (
        supabase.table("notas_fiscais").select("tipo,status,ambiente,provider").eq("empresa_id", empresa_id).eq("os_id", os_id).execute().data or []
    )

    def _ja_ativa(tipo_nota: str) -> bool:
        # Só conta nota do mesmo ambiente/provedor: o que foi emitido em teste ou no mock não bloqueia a nota real.
        return any(
            n["tipo"] == tipo_nota and n["status"] in ("PROCESSANDO", "AUTORIZADA")
            and n.get("ambiente") == provider.ambiente and n.get("provider") == provider.nome
            for n in notas_da_os
        )

    # Reemissão após falha parcial: pula o tipo que já está emitido e emite só o restante.
    if pecas and _ja_ativa("NFE"):
        pecas = []
    if servicos and _ja_ativa("NFSE"):
        servicos = []
    if not pecas and not servicos:
        raise HTTPException(status_code=409, detail="Esta OS já tem as notas selecionadas emitidas ou em processamento.")
    provider_id = _sincronizar_emitente_no_provedor(emp, cfg) or f"local_{empresa_id}"
    ambiente_enum = provider.ambiente
    env_corvo = "production" if ambiente_enum == "PRODUCAO" else "homologation"
    customer_payload = _montar_customer(cli)
    veic = os_row.get("veiculos") or {}
    veic_label = " ".join(p for p in [veic.get("modelo"), veic.get("placa")] if p)
    emitidas: list[dict[str, Any]] = []

    if pecas:
        valor_nfe = round(sum(float(i["quantidade"]) * float(i["venda_unitario"]) for i in pecas), 2)
        nfe_items = []
        for idx, p in enumerate(pecas, start=1):
            est = mapa_est.get(str(p.get("estoque_id") or "")) or {}
            nfe_items.append(
                {
                    "code": est.get("codigo") or f"ITEM-{idx}",
                    "description": p["nome_item"][:120],
                    "ncm": _digitos(est.get("ncm")),
                    "cfop": _digitos(est.get("cfop_padrao")) or "5405",
                    "csosn": _digitos(est.get("csosn_cst")) or "500",
                    "origin": int(est.get("origem") or 0),
                    "unit": (est.get("unidade") or "UN")[:6],
                    "quantity": float(p["quantidade"]),
                    "unit_price": float(p["venda_unitario"]),
                }
            )
        payload_nfe = {
            "environment": env_corvo,
            "tPag": _mapear_tpag(os_row.get("forma_pagamento")),
            "customer": customer_payload,
            "items": nfe_items,
        }
        idem = _chave_idempotencia(empresa_id, os_id, "NFE", notas_da_os, payload_nfe)
        res = provider.emitir_nfe(provider_id, payload_nfe, idem)
        emitidas.append(_persistir_emissao(empresa_id, os_id, cli.get("id"), "NFE", ambiente_enum, valor_nfe, provider.nome, idem, res, usuario))

    if servicos:
        valor_nfse = round(sum(float(i["quantidade"]) * float(i["venda_unitario"]) for i in servicos), 2)
        payload_nfse = {
            "environment": env_corvo,
            "competence_date": date.today().isoformat(),
            "customer": customer_payload,
            "service": {
                "code": cfg.get("item_lista_servico") or "14.01",
                "municipality_code": _digitos(cfg.get("cidade_ibge")),
                "description": f"Manutenção e reparação automotiva - {veic_label} (OS #0{os_row['numero']})",
                "amount": valor_nfse,
            },
        }
        idem = _chave_idempotencia(empresa_id, os_id, "NFSE", notas_da_os, payload_nfse)
        res = provider.emitir_nfse(provider_id, payload_nfse, idem)
        emitidas.append(_persistir_emissao(empresa_id, os_id, cli.get("id"), "NFSE", ambiente_enum, valor_nfse, provider.nome, idem, res, usuario))

    return {"sucesso": True, "notas": emitidas}


def _persistir_emissao(
    empresa_id: str,
    os_id: str,
    cliente_id: Optional[str],
    tipo: str,
    ambiente: str,
    valor_total: float,
    provider_nome: str,
    idempotency_key: str,
    res,
    usuario: Optional[dict],
) -> dict[str, Any]:
    agora_iso = datetime.now(timezone.utc).isoformat()
    try:
        inserida = _inserir_nota(empresa_id, os_id, cliente_id, tipo, ambiente, valor_total, provider_nome, idempotency_key, res, usuario, agora_iso)
    except Exception:
        # Duplo clique: a Corvo devolveu a mesma nota (mesma Idempotency-Key) e a linha já foi gravada pela outra requisição.
        existente = (
            supabase.table("notas_fiscais").select("*").eq("empresa_id", empresa_id).eq("idempotency_key", idempotency_key).limit(1).execute().data
        )
        if not existente:
            raise
        return _formatar_nota(existente[0])
    return _finalizar_persistencia(empresa_id, os_id, tipo, res, inserida, usuario)


def _inserir_nota(empresa_id, os_id, cliente_id, tipo, ambiente, valor_total, provider_nome, idempotency_key, res, usuario, agora_iso) -> dict[str, Any]:
    return (
        supabase.table("notas_fiscais")
        .insert(
            {
                "empresa_id": empresa_id,
                "os_id": os_id,
                "cliente_id": cliente_id,
                "tipo": tipo,
                "ambiente": ambiente,
                "status": res.status,
                "numero": res.numero,
                "serie": res.serie,
                "chave_acesso": res.chave_acesso,
                "codigo_verificacao": res.codigo_verificacao,
                "protocolo": res.protocolo,
                "valor_total": valor_total,
                "provider": provider_nome,
                "provider_doc_id": res.provider_doc_id,
                "idempotency_key": idempotency_key,
                "xml_conteudo": res.xml_conteudo,
                "motivo_rejeicao": res.motivo_rejeicao,
                "emitido_por": str(usuario["id"]) if usuario and usuario.get("id") else None,
                "autorizada_em": agora_iso if res.status == "AUTORIZADA" else None,
            }
        )
        .execute()
        .data[0]
    )


def _finalizar_persistencia(empresa_id: str, os_id: str, tipo: str, res, inserida: dict[str, Any], usuario: Optional[dict]) -> dict[str, Any]:
    if res.status == "AUTORIZADA" and res.pdf_bytes:
        path = _salvar_pdf_storage(empresa_id, inserida["id"], tipo, res.numero, res.pdf_bytes)
        if path:
            supabase.table("notas_fiscais").update({"pdf_storage_path": path}).eq("id", inserida["id"]).execute()
            inserida["pdf_storage_path"] = path

    tipo_hist = "NFE_EMITIDA" if tipo == "NFE" else "NFSE_EMITIDA"
    label = "NF-e" if tipo == "NFE" else "NFS-e"
    registrar_historico(
        empresa_id=empresa_id,
        os_id=os_id,
        tipo=tipo_hist,
        descricao=f"Emitiu {label} nº {res.numero or '—'} ({res.status}).",
        usuario=usuario,
    )
    return _formatar_nota(inserida)


def listar_notas_fiscais(
    empresa_id: str,
    tipo: Optional[str] = None,
    status: Optional[str] = None,
    mes: Optional[str] = None,
    busca: Optional[str] = None,
    skip: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    q = (
        supabase.table("notas_fiscais")
        .select("*, clientes(nome), ordens_servico(veiculos(placa))", count="exact")
        .eq("empresa_id", empresa_id)
    )
    if tipo:
        q = q.eq("tipo", tipo.upper())
    if status:
        q = q.eq("status", status.upper())
    if mes and len(mes) == 7:
        q = q.gte("created_at", f"{mes}-01T00:00:00+00:00")
        ano_i, mes_i = map(int, mes.split("-"))
        prox_ano, prox_mes = (ano_i + 1, 1) if mes_i == 12 else (ano_i, mes_i + 1)
        q = q.lt("created_at", f"{prox_ano:04d}-{prox_mes:02d}-01T00:00:00+00:00")

    res = pagina(q.order("created_at", desc=True), skip, limit)
    for idx, n in enumerate(res["items"][:5]):
        if n.get("status") == "PROCESSANDO" and n.get("provider") == "corvo" and n.get("provider_doc_id"):
            try:
                sincronizar_nota(empresa_id, n["id"], retornar_bruto=True, nota_row=n)
                atualizado_row = supabase.table("notas_fiscais").select("*, clientes(nome), ordens_servico(veiculos(placa))").eq("id", n["id"]).limit(1).execute().data
                if atualizado_row:
                    res["items"][idx] = atualizado_row[0]
            except Exception:
                pass

    itens = [_formatar_nota(n) for n in res["items"]]
    if busca and busca.strip():
        termo = busca.strip().lower()
        itens = [
            i
            for i in itens
            if termo in (i.get("cliente_nome") or "").lower()
            or termo in (i.get("veiculo_placa") or "").lower()
            or termo in str(i.get("numero") or "")
        ]
        res["total"] = len(itens)
    res["items"] = itens

    inicio_mes = (mes or date.today().strftime("%Y-%m")) + "-01T00:00:00+00:00"
    todas_mes = (
        supabase.table("notas_fiscais")
        .select("tipo, status, valor_total")
        .eq("empresa_id", empresa_id)
        .gte("created_at", inicio_mes)
        .execute()
        .data
        or []
    )
    res["resumo"] = {
        "total_pecas_nfe": round(sum(float(n["valor_total"] or 0) for n in todas_mes if n["tipo"] == "NFE" and n["status"] == "AUTORIZADA"), 2),
        "total_servicos_nfse": round(sum(float(n["valor_total"] or 0) for n in todas_mes if n["tipo"] == "NFSE" and n["status"] == "AUTORIZADA"), 2),
        "autorizadas": sum(1 for n in todas_mes if n["status"] == "AUTORIZADA"),
        "pendentes_ou_rejeitadas": sum(1 for n in todas_mes if n["status"] in ("PROCESSANDO", "REJEITADA")),
    }
    return res


def obter_pdf_nota(empresa_id: str, nota_id: str) -> tuple[bytes, str]:
    garantir_da_empresa("notas_fiscais", nota_id, empresa_id, "Nota fiscal")
    row = supabase.table("notas_fiscais").select("*").eq("id", nota_id).execute().data[0]
    path = row.get("pdf_storage_path")
    if path:
        try:
            pdf = supabase.storage.from_(BUCKET_FISCAL).download(path)
            if pdf:
                return pdf, f"{row['tipo']}_{row.get('numero') or nota_id}.pdf"
        except Exception:
            pass
    if row.get("provider_doc_id"):
        provider = obter_provedor_fiscal(row.get("provider"))
        pdf = provider.baixar_pdf(row["provider_doc_id"])
        novo_path = _salvar_pdf_storage(empresa_id, nota_id, row["tipo"], row.get("numero"), pdf)
        if novo_path:
            supabase.table("notas_fiscais").update({"pdf_storage_path": novo_path}).eq("id", nota_id).execute()
        return pdf, f"{row['tipo']}_{row.get('numero') or nota_id}.pdf"
    raise HTTPException(status_code=404, detail="PDF da nota fiscal ainda não disponível.")


def obter_xml_nota(empresa_id: str, nota_id: str) -> tuple[str, str]:
    garantir_da_empresa("notas_fiscais", nota_id, empresa_id, "Nota fiscal")
    row = supabase.table("notas_fiscais").select("*").eq("id", nota_id).execute().data[0]
    xml = row.get("xml_conteudo")
    if not xml and row.get("provider_doc_id"):
        xml = obter_provedor_fiscal(row.get("provider")).baixar_xml(row["provider_doc_id"])
        supabase.table("notas_fiscais").update({"xml_conteudo": xml}).eq("id", nota_id).execute()
    if not xml:
        raise HTTPException(status_code=404, detail="XML da nota fiscal ainda não disponível.")
    return xml, f"{row['tipo']}_{row.get('numero') or nota_id}.xml"


def exportar_zip_xmls(empresa_id: str, mes: str) -> tuple[bytes, str]:
    if not re.match(r"^\d{4}-\d{2}$", mes or ""):
        raise HTTPException(status_code=422, detail="Informe o mês no formato AAAA-MM.")
    ano_i, mes_i = map(int, mes.split("-"))
    prox_ano, prox_mes = (ano_i + 1, 1) if mes_i == 12 else (ano_i, mes_i + 1)
    notas = (
        supabase.table("notas_fiscais")
        .select("id, tipo, numero, chave_acesso, xml_conteudo")
        .eq("empresa_id", empresa_id)
        .eq("status", "AUTORIZADA")
        .gte("created_at", f"{mes}-01T00:00:00+00:00")
        .lt("created_at", f"{prox_ano:04d}-{prox_mes:02d}-01T00:00:00+00:00")
        .execute()
        .data
        or []
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for n in notas:
            if n.get("xml_conteudo"):
                nome = f"{n['tipo']}_{n.get('numero') or n['id']}.xml"
                zf.writestr(nome, n["xml_conteudo"])
    return buf.getvalue(), f"notas-fiscais-{mes}.zip"


def sincronizar_nota(
    empresa_id: str,
    nota_id: str,
    usuario: Optional[dict] = None,
    retornar_bruto: bool = False,
    nota_row: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    if not nota_row:
        garantir_da_empresa("notas_fiscais", nota_id, empresa_id, "Nota fiscal")
        nota_row = supabase.table("notas_fiscais").select("*").eq("id", nota_id).limit(1).execute().data[0]
    if not nota_row.get("provider_doc_id"):
        return nota_row if retornar_bruto else _formatar_nota(nota_row)

    provider = obter_provedor_fiscal(nota_row.get("provider"))
    res = provider.consultar_nota(nota_row["provider_doc_id"])
    upd: dict[str, Any] = {
        "status": res.status,
        "numero": res.numero or nota_row.get("numero"),
        "serie": res.serie or nota_row.get("serie"),
        "chave_acesso": res.chave_acesso or nota_row.get("chave_acesso"),
        "codigo_verificacao": res.codigo_verificacao or nota_row.get("codigo_verificacao"),
        "protocolo": res.protocolo or nota_row.get("protocolo"),
        "motivo_rejeicao": res.motivo_rejeicao,
    }
    if res.status == "AUTORIZADA":
        if not nota_row.get("autorizada_em"):
            upd["autorizada_em"] = datetime.now(timezone.utc).isoformat()
        if not nota_row.get("xml_conteudo"):
            try:
                upd["xml_conteudo"] = provider.baixar_xml(nota_row["provider_doc_id"])
            except Exception:
                pass
        if not nota_row.get("pdf_storage_path"):
            try:
                pdf = provider.baixar_pdf(nota_row["provider_doc_id"])
                path = _salvar_pdf_storage(empresa_id, nota_id, nota_row["tipo"], upd.get("numero"), pdf)
                if path:
                    upd["pdf_storage_path"] = path
            except Exception:
                pass

    atualizada = supabase.table("notas_fiscais").update(upd).eq("id", nota_id).execute().data[0]
    if res.status != nota_row.get("status") and nota_row.get("os_id") and res.status in ("AUTORIZADA", "REJEITADA"):
        label = "NF-e" if nota_row["tipo"] == "NFE" else "NFS-e"
        registrar_historico(
            empresa_id=empresa_id,
            os_id=nota_row["os_id"],
            tipo="NFE_EMITIDA" if nota_row["tipo"] == "NFE" else "NFSE_EMITIDA",
            descricao=f"{label} nº {upd.get('numero') or '—'} atualizada para {res.status}.",
            usuario=usuario,
        )
    return atualizada if retornar_bruto else _formatar_nota(atualizada)


def cancelar_nota(empresa_id: str, nota_id: str, motivo: str, usuario: Optional[dict] = None) -> dict[str, Any]:
    garantir_da_empresa("notas_fiscais", nota_id, empresa_id, "Nota fiscal")
    row = supabase.table("notas_fiscais").select("*").eq("id", nota_id).execute().data[0]
    if row.get("status") not in ("AUTORIZADA", "PROCESSANDO"):
        raise HTTPException(status_code=400, detail="Apenas notas autorizadas ou em processamento podem ser canceladas.")
    if row.get("provider_doc_id"):
        obter_provedor_fiscal(row.get("provider")).cancelar_nota(row["provider_doc_id"], motivo, tipo=row.get("tipo", "NFSE"))

    agora_iso = datetime.now(timezone.utc).isoformat()
    atualizada = (
        supabase.table("notas_fiscais")
        .update({"status": "CANCELADA", "motivo_cancelamento": motivo, "cancelada_em": agora_iso})
        .eq("id", nota_id)
        .execute()
        .data[0]
    )
    if row.get("os_id"):
        registrar_historico(
            empresa_id=empresa_id,
            os_id=row["os_id"],
            tipo="NOTA_CANCELADA",
            descricao=f"Cancelou {row['tipo']} nº {row.get('numero') or '—'}: {motivo}",
            usuario=usuario,
        )
    return _formatar_nota(atualizada)


def processar_webhook_corvo(headers: dict[str, str], raw_body: bytes, payload: dict[str, Any]) -> dict[str, Any]:
    provider = obter_provedor_fiscal()
    if isinstance(provider, CorvoFiscalProvider):
        provider.validar_webhook(headers, raw_body)

    dados = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    doc_id = str(dados.get("invoiceId") or dados.get("documentId") or dados.get("id") or payload.get("id") or "")
    if not doc_id:
        return {"ok": True, "ignorado": True}

    rows = supabase.table("notas_fiscais").select("*").eq("provider_doc_id", doc_id).limit(1).execute().data or []
    if not rows:
        return {"ok": True, "ignorado": True}
    nota = rows[0]

    res = provider._mapear_resultado(dados) if isinstance(provider, CorvoFiscalProvider) else None
    if not res:
        return {"ok": True}

    upd: dict[str, Any] = {
        "status": res.status,
        "numero": res.numero or nota.get("numero"),
        "serie": res.serie or nota.get("serie"),
        "chave_acesso": res.chave_acesso or nota.get("chave_acesso"),
        "codigo_verificacao": res.codigo_verificacao or nota.get("codigo_verificacao"),
        "protocolo": res.protocolo or nota.get("protocolo"),
        "motivo_rejeicao": res.motivo_rejeicao,
    }
    if res.xml_conteudo:
        upd["xml_conteudo"] = res.xml_conteudo
    if res.status == "AUTORIZADA":
        if not nota.get("autorizada_em"):
            upd["autorizada_em"] = datetime.now(timezone.utc).isoformat()
        if not upd.get("xml_conteudo") and not nota.get("xml_conteudo"):
            try:
                upd["xml_conteudo"] = provider.baixar_xml(doc_id)
            except Exception:
                pass
        if not nota.get("pdf_storage_path"):
            try:
                pdf = provider.baixar_pdf(doc_id)
                path = _salvar_pdf_storage(nota["empresa_id"], nota["id"], nota["tipo"], upd.get("numero"), pdf)
                if path:
                    upd["pdf_storage_path"] = path
            except Exception:
                pass

    supabase.table("notas_fiscais").update(upd).eq("id", nota["id"]).execute()
    return {"ok": True, "nota_id": nota["id"], "status": res.status}

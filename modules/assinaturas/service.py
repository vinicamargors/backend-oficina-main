"""Serviços de catálogo de planos, checkout recorrente Asaas, webhooks, cancelamento e painel master."""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException

from core.assinaturas import (
    calcular_situacao_assinatura,
    contar_usuarios_ativos,
    listar_planos_catalogo,
    obter_plano_por_slug,
    resolver_limites,
)
from core.database import supabase
from services.billing import obter_provedor_billing
from services.billing.provider import ClienteBilling
from services.notificacoes import enviar_alerta_cancelamento

from .schemas import (
    AdminAtualizarAssinaturaRequest,
    AdminLinkCobrancaRequest,
    CancelarAssinaturaRequest,
    CheckoutAssinaturaRequest,
    TrocarPlanoRequest,
)

_log = logging.getLogger("mecanify.assinaturas")

# Plano interno de R$ 2 (visivel_publico=false) só aparece com BILLING_PLANO_TESTE=1 (nunca ligar em produção aberta)
PLANO_TESTE_SLUG = "teste"


def _plano_teste_liberado() -> bool:
    return os.getenv("BILLING_PLANO_TESTE", "").strip() == "1"


def _valor_do_ciclo(plano: dict[str, Any], ciclo: str) -> float:
    if ciclo == "ANUAL" and plano.get("valor_anual") is not None:
        return float(plano["valor_anual"])
    return float(plano.get("valor_mensal") or 0.0)


def _equivalente_mensal(plano: dict[str, Any], ciclo: str) -> float:
    valor = _valor_do_ciclo(plano, ciclo)
    return valor / 12.0 if ciclo == "ANUAL" else valor


def _primeiro_dia_mes(ref: Optional[date] = None) -> str:
    d = ref or date.today()
    return d.replace(day=1).isoformat()


def _carregar_empresa(empresa_id: str) -> dict[str, Any]:
    rows = supabase.table("empresas").select("*").eq("id", empresa_id).limit(1).execute().data or []
    if not rows:
        raise HTTPException(status_code=404, detail="Oficina não encontrada.")
    return rows[0]


def _carregar_assinatura_crua(empresa_id: str) -> dict[str, Any]:
    rows = supabase.table("assinaturas").select("*").eq("empresa_id", empresa_id).limit(1).execute().data or []
    if rows:
        return rows[0]
    # Fallback se empresa antiga ainda não tinha linha em assinaturas
    padrao = (
        supabase.table("planos")
        .select("*")
        .eq("ativo", True)
        .eq("padrao_onboarding", True)
        .limit(1)
        .execute()
        .data
        or []
    )
    p = padrao[0] if padrao else None
    dias = int(p.get("dias_gratis", 30)) if p else 30
    hoje = date.today()
    novo = {
        "empresa_id": empresa_id,
        "plano": p["slug"] if p else "basico",
        "plano_id": p["id"] if p else None,
        "status": "TESTE",
        "ciclo": "MENSAL",
        "valor_mensal": float(p.get("valor_mensal") or 0) if p else 0,
        "inicio": hoje.isoformat(),
        "fim": (hoje + timedelta(days=dias)).isoformat(),
    }
    inserido = supabase.table("assinaturas").insert(novo).execute().data
    return inserido[0] if inserido else novo


def _montar_resumo_assinatura(ass: dict[str, Any], planos_mapa: dict[str, dict[str, Any]]) -> dict[str, Any]:
    plano = (
        planos_mapa.get(str(ass.get("plano_id") or ""))
        or planos_mapa.get(ass.get("plano") or "")
        or obter_plano_por_slug(ass.get("plano") or "basico")
    )
    plano_proximo = (
        planos_mapa.get(str(ass.get("plano_proximo_id") or ""))
        if ass.get("plano_proximo_id")
        else None
    )
    situacao = calcular_situacao_assinatura(ass)
    limites = resolver_limites(plano, ass.get("limites_override"))
    empresa_id = str(ass["empresa_id"])
    ativos = contar_usuarios_ativos(empresa_id)

    return {
        "id": ass.get("id"),
        "empresa_id": empresa_id,
        "plano_slug": ass.get("plano") or (plano or {}).get("slug") or "basico",
        "plano_nome": (plano or {}).get("nome") or ass.get("plano") or "Básico",
        "plano": plano,
        "plano_proximo": plano_proximo,
        "status": ass.get("status"),
        "status_efetivo": situacao["status_efetivo"],
        "ciclo": ass.get("ciclo") or "MENSAL",
        "valor_atual": float(ass.get("valor_mensal") or _valor_do_ciclo(plano or {}, ass.get("ciclo") or "MENSAL")),
        "inicio": ass.get("inicio"),
        "fim": ass.get("fim"),
        "dias_restantes": situacao["dias_restantes"],
        "teste_expirado": situacao["teste_expirado"],
        "aviso_inadimplencia": situacao["aviso_inadimplencia"],
        "cancelamento_agendado": bool(ass.get("cancelamento_agendado")),
        "motivo_cancelamento": ass.get("motivo_cancelamento"),
        "detalhes_cancelamento": ass.get("detalhes_cancelamento"),
        "cancelado_em": ass.get("cancelado_em"),
        "gateway_provedor": ass.get("gateway_provedor"),
        "gateway_subscription_id": ass.get("gateway_subscription_id"),
        "limites_override": ass.get("limites_override") or {},
        "limites_efetivos": limites,
        "consumo": {
            "funcionarios_ativos": ativos,
            "max_funcionarios": limites.get("max_funcionarios"),
            "max_notas_mes": limites.get("max_notas_mes"),
        },
    }


def _mapa_planos() -> dict[str, dict[str, Any]]:
    rows = supabase.table("planos").select("*").execute().data or []
    mapa: dict[str, dict[str, Any]] = {}
    for p in rows:
        mapa[str(p["id"])] = p
        mapa[p["slug"]] = p
    return mapa


def obter_assinatura_detalhada(empresa_id: str) -> dict[str, Any]:
    _carregar_empresa(empresa_id)
    ass = _carregar_assinatura_crua(empresa_id)
    mapa = _mapa_planos()
    resumo = _montar_resumo_assinatura(ass, mapa)

    pagamentos = []
    if ass.get("id"):
        brutos = (
            supabase.table("assinatura_pagamentos")
            .select("id, competencia, valor, status, forma_pagamento, ciclo, checkout_url, pago_em, created_at")
            .eq("assinatura_id", ass["id"])
            .order("created_at", desc=True)
            .limit(40)
            .execute()
            .data
            or []
        )
        # Tentativas abandonadas/revogadas (CANCELADO) não poluem o histórico do cliente
        pagamentos = [p for p in brutos if str(p.get("status") or "").upper() != "CANCELADO"][:24]

    planos_publicos = listar_planos_catalogo(apenas_publicos=True)
    if _plano_teste_liberado():
        teste = obter_plano_por_slug(PLANO_TESTE_SLUG)
        if teste and teste.get("ativo"):
            planos_publicos = [*planos_publicos, teste]
    return {
        "assinatura": resumo,
        "planos_disponiveis": planos_publicos,
        "pagamentos": pagamentos,
    }


def iniciar_checkout(empresa_id: str, dados: CheckoutAssinaturaRequest) -> dict[str, Any]:
    empresa = _carregar_empresa(empresa_id)
    doc = re.sub(r"\D", "", empresa.get("cnpj") or "")
    if len(doc) not in (11, 14):
        raise HTTPException(
            status_code=400,
            detail="Informe o CPF ou CNPJ da oficina em Dados da Oficina antes de assinar.",
        )

    plano = obter_plano_por_slug(dados.plano_slug)
    permitido = bool(plano) and (
        plano.get("visivel_publico") or (plano.get("slug") == PLANO_TESTE_SLUG and _plano_teste_liberado())
    )
    if not plano or not plano.get("ativo") or not permitido:
        raise HTTPException(status_code=404, detail="Plano selecionado não encontrado para contratação.")

    valor = _valor_do_ciclo(plano, dados.ciclo)
    if valor <= 0:
        raise HTTPException(status_code=400, detail="Este plano não permite checkout pago.")

    ass = _carregar_assinatura_crua(empresa_id)
    if (
        str(ass.get("status") or "").upper() == "ATIVA"
        and ass.get("plano") == plano["slug"]
        and (ass.get("ciclo") or "MENSAL") == dados.ciclo
        and not ass.get("cancelamento_agendado")
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Sua oficina já está com o plano {plano['nome']} ativo neste ciclo.",
        )

    provider = obter_provedor_billing()

    # Revoga sessões pendentes anteriores para evitar cobranças duplicadas e sujeira no histórico
    if ass.get("id"):
        pendentes = (
            supabase.table("assinatura_pagamentos")
            .select("id, gateway_payment_id, status")
            .eq("assinatura_id", ass["id"])
            .eq("status", "PENDENTE")
            .execute()
            .data
            or []
        )
        expirar = getattr(provider, "expirar_sessao_checkout", None)
        for pend in pendentes:
            if callable(expirar) and pend.get("gateway_payment_id"):
                expirar(str(pend["gateway_payment_id"]))
            supabase.table("assinatura_pagamentos").delete().eq("id", pend["id"]).execute()

    customer_id = ass.get("gateway_customer_id")
    if not customer_id or ass.get("gateway_provedor") != provider.nome:
        customer_id = provider.garantir_cliente(
            ClienteBilling(
                empresa_id=empresa_id,
                nome=empresa.get("razao_social") or empresa.get("nome_fantasia") or "Oficina Mecanify",
                cpf_cnpj=doc,
                email=empresa.get("email"),
                telefone=empresa.get("telefone"),
            )
        )

    vencimento = (date.today() + timedelta(days=1)).isoformat()
    if provider.nome == "stripe" and dados.forma_pagamento == "PIX":
        res = provider.criar_cobranca_avulsa(
            customer_id=customer_id,
            empresa_id=empresa_id,
            descricao=f"Mecanify — Plano {plano['nome']} ({'Anual' if dados.ciclo == 'ANUAL' else 'Mensal'})",
            valor=valor,
            forma_pagamento=dados.forma_pagamento,
            vencimento=vencimento,
            plano_slug=plano["slug"],
            ciclo=dados.ciclo,
        )
    elif provider.nome == "stripe":
        res = provider.criar_assinatura(
            customer_id=customer_id,
            empresa_id=empresa_id,
            plano_nome=plano["nome"],
            valor=valor,
            ciclo=dados.ciclo,
            forma_pagamento=dados.forma_pagamento,
            primeiro_vencimento=vencimento,
            plano_slug=plano["slug"],
        )
    else:
        res = provider.criar_assinatura(
            customer_id=customer_id,
            empresa_id=empresa_id,
            plano_nome=plano["nome"],
            valor=valor,
            ciclo=dados.ciclo,
            forma_pagamento=dados.forma_pagamento,
            primeiro_vencimento=vencimento,
        )

    subscription_id = getattr(res, "subscription_id", None) or None

    # Não altera plano, ciclo ou status antes da confirmação real do pagamento
    if ass.get("gateway_customer_id") != res.customer_id or ass.get("gateway_provedor") != provider.nome:
        supabase.table("assinaturas").update(
            {
                "gateway_provedor": provider.nome,
                "gateway_customer_id": res.customer_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        ).eq("id", ass["id"]).execute()

    if res.payment_id:
        # Remove eventuais pendentes concorrentes antes de registrar o novo
        supabase.table("assinatura_pagamentos").delete().eq("assinatura_id", ass["id"]).eq("status", "PENDENTE").execute()
        supabase.table("assinatura_pagamentos").insert(
            {
                "assinatura_id": ass["id"],
                "competencia": _primeiro_dia_mes(),
                "valor": valor,
                "status": "PENDENTE",
                "gateway_id": subscription_id or res.payment_id,
                "gateway_payment_id": res.payment_id,
                "forma_pagamento": dados.forma_pagamento,
                "checkout_url": res.checkout_url,
                "ciclo": dados.ciclo,
            }
        ).execute()

    return {
        "checkout_url": res.checkout_url,
        "client_secret": res.client_secret,
        "payment_id": res.payment_id,
        "subscription_id": subscription_id,
    }


def trocar_plano(empresa_id: str, dados: TrocarPlanoRequest) -> dict[str, Any]:
    ass = _carregar_assinatura_crua(empresa_id)
    if str(ass.get("status") or "").upper() != "ATIVA":
        raise HTTPException(
            status_code=400,
            detail="Faça a assinatura primeiro antes de trocar de plano.",
        )

    novo_plano = obter_plano_por_slug(dados.plano_slug)
    if not novo_plano or not novo_plano.get("ativo") or not novo_plano.get("visivel_publico"):
        raise HTTPException(status_code=404, detail="Plano selecionado não encontrado.")

    mapa = _mapa_planos()
    plano_atual = mapa.get(str(ass.get("plano_id") or "")) or mapa.get(ass.get("plano") or "") or {}
    if plano_atual.get("slug") == novo_plano["slug"] and ass.get("ciclo") == dados.ciclo:
        raise HTTPException(status_code=400, detail="Sua oficina já está nesse plano e ciclo.")

    novo_valor = _valor_do_ciclo(novo_plano, dados.ciclo)
    eq_atual = _equivalente_mensal(plano_atual, ass.get("ciclo") or "MENSAL")
    eq_novo = _equivalente_mensal(novo_plano, dados.ciclo)
    is_upgrade = eq_novo >= eq_atual

    if is_upgrade and (not ass.get("gateway_subscription_id") or ass.get("cancelamento_agendado")):
        raise HTTPException(
            status_code=400,
            detail="Para fazer upgrade de plano, conclua um novo checkout com pagamento.",
        )

    if ass.get("gateway_subscription_id"):
        provider = obter_provedor_billing(ass.get("gateway_provedor") or "asaas")
        provider.atualizar_assinatura(
            subscription_id=ass["gateway_subscription_id"],
            valor=novo_valor,
            ciclo=dados.ciclo,
            descricao=f"Assinatura Mecanify — Plano {novo_plano['nome']} ({dados.ciclo.lower()})",
        )

    agora = datetime.now(timezone.utc).isoformat()
    if is_upgrade:
        supabase.table("assinaturas").update(
            {
                "plano": novo_plano["slug"],
                "plano_id": novo_plano["id"],
                "plano_proximo_id": None,
                "ciclo": dados.ciclo,
                "valor_mensal": novo_valor,
                "updated_at": agora,
            }
        ).eq("id", ass["id"]).execute()
    else:
        supabase.table("assinaturas").update(
            {
                "plano_proximo_id": novo_plano["id"],
                "ciclo": dados.ciclo,
                "updated_at": agora,
            }
        ).eq("id", ass["id"]).execute()

    return {
        "tipo_troca": "UPGRADE" if is_upgrade else "DOWNGRADE",
        "mensagem": (
            f"Upgrade para o plano {novo_plano['nome']} liberado na hora! O novo valor passa a valer no próximo vencimento."
            if is_upgrade
            else f"Downgrade para o plano {novo_plano['nome']} agendado para o próximo vencimento."
        ),
        "detalhes": obter_assinatura_detalhada(empresa_id),
    }


def cancelar_assinatura_oficina(empresa_id: str, dados: CancelarAssinaturaRequest) -> dict[str, Any]:
    empresa = _carregar_empresa(empresa_id)
    ass = _carregar_assinatura_crua(empresa_id)

    if ass.get("gateway_subscription_id"):
        provider = obter_provedor_billing(ass.get("gateway_provedor") or "asaas")
        try:
            provider.cancelar_assinatura(ass["gateway_subscription_id"])
        except HTTPException as exc:
            _log.warning("Falha ao cancelar assinatura %s no Asaas: %s", ass["gateway_subscription_id"], exc.detail)

    agora = datetime.now(timezone.utc).isoformat()
    fim_date = ass.get("fim")
    ainda_no_periodo = bool(fim_date and str(fim_date)[:10] >= date.today().isoformat() and ass.get("status") == "ATIVA")
    novo_status = "ATIVA" if ainda_no_periodo else "CANCELADA"

    detalhes = {
        "motivo_principal": dados.motivo_principal,
        "submotivo": dados.submotivo,
        "o_que_faltou": dados.o_que_faltou,
        "comentario": dados.comentario,
        "aceita_contato": dados.aceita_contato,
    }

    supabase.table("assinaturas").update(
        {
            "status": novo_status,
            "cancelamento_agendado": True,
            "gateway_subscription_id": None,
            "motivo_cancelamento": dados.motivo_principal,
            "detalhes_cancelamento": detalhes,
            "cancelado_em": agora,
            "updated_at": agora,
        }
    ).eq("id", ass["id"]).execute()

    alerta_enviado = enviar_alerta_cancelamento(
        empresa_id=empresa_id,
        nome_fantasia=empresa.get("nome_fantasia") or "Oficina sem nome",
        plano=ass.get("plano") or "basico",
        email_oficina=empresa.get("email"),
        telefone_oficina=empresa.get("telefone"),
        motivo_principal=dados.motivo_principal,
        submotivo=dados.submotivo,
        o_que_faltou=dados.o_que_faltou,
        comentario=dados.comentario,
        aceita_contato=dados.aceita_contato,
        acesso_ate=str(fim_date)[:10] if fim_date else None,
    )

    return {
        "alerta_enviado": alerta_enviado,
        "detalhes": obter_assinatura_detalhada(empresa_id),
    }


def _ativar_assinatura_paga(
    ass: dict[str, Any],
    *,
    payment_id: Optional[str],
    session_id: Optional[str] = None,
    subscription_id: Optional[str] = None,
    valor: Optional[float] = None,
    forma_pagamento: Optional[str] = None,
    checkout_url: Optional[str] = None,
    pago_em: Optional[str] = None,
    provedor_nome: Optional[str] = None,
    plano_slug: Optional[str] = None,
    ciclo: Optional[str] = None,
    provider: Any = None,
) -> dict[str, Any]:
    agora = datetime.now(timezone.utc).isoformat()
    ciclo_efetivo = ciclo or ass.get("ciclo") or "MENSAL"
    chaves_pg = list({k for k in (payment_id, session_id) if k})

    if chaves_pg:
        existentes = (
            supabase.table("assinatura_pagamentos")
            .select("id, status, gateway_payment_id")
            .in_("gateway_payment_id", chaves_pg)
            .execute()
            .data
            or []
        )
        if any(str(r.get("status") or "").upper() == "PAGO" for r in existentes):
            return {"ok": True, "duplicado": True, "status": "ATIVA", "fim": ass.get("fim")}

        if existentes:
            alvo = existentes[0]
            supabase.table("assinatura_pagamentos").update(
                {
                    "status": "PAGO",
                    "pago_em": pago_em or agora,
                    "gateway_payment_id": payment_id or alvo.get("gateway_payment_id"),
                    "gateway_id": subscription_id or payment_id or session_id,
                    "forma_pagamento": forma_pagamento or "CARTAO",
                    "checkout_url": checkout_url,
                    "ciclo": ciclo_efetivo,
                }
            ).eq("id", alvo["id"]).execute()
        else:
            supabase.table("assinatura_pagamentos").insert(
                {
                    "assinatura_id": ass["id"],
                    "competencia": _primeiro_dia_mes(),
                    "valor": valor or ass.get("valor_mensal") or 0,
                    "status": "PAGO",
                    "pago_em": pago_em or agora,
                    "gateway_id": subscription_id or payment_id or session_id,
                    "gateway_payment_id": payment_id or session_id,
                    "forma_pagamento": forma_pagamento or "CARTAO",
                    "checkout_url": checkout_url,
                    "ciclo": ciclo_efetivo,
                }
            ).execute()

    # Revoga qualquer outra tentativa pendente dessa assinatura
    pendentes_restantes = (
        supabase.table("assinatura_pagamentos")
        .select("id, status")
        .eq("assinatura_id", ass["id"])
        .eq("status", "PENDENTE")
        .execute()
        .data
        or []
    )
    for pend in pendentes_restantes:
        supabase.table("assinatura_pagamentos").delete().eq("id", pend["id"]).execute()

    # Cancela assinatura recorrente anterior no gateway somente após o novo pagamento confirmar
    sub_antiga = ass.get("gateway_subscription_id")
    if provider and sub_antiga and subscription_id and sub_antiga != subscription_id:
        try:
            provider.cancelar_assinatura(sub_antiga)
        except HTTPException:
            pass

    base_fim = date.today()
    if ass.get("fim") and ass.get("status") == "ATIVA":
        fim_atual = date.fromisoformat(str(ass["fim"])[:10])
        if fim_atual > base_fim:
            base_fim = fim_atual
    dias_ciclo = 365 if ciclo_efetivo == "ANUAL" else 30
    novo_fim = (base_fim + timedelta(days=dias_ciclo)).isoformat()

    updates: dict[str, Any] = {
        "status": "ATIVA",
        "cancelamento_agendado": False,
        "fim": novo_fim,
        "updated_at": agora,
    }
    if provedor_nome:
        updates["gateway_provedor"] = provedor_nome
    if subscription_id:
        updates["gateway_subscription_id"] = subscription_id

    if plano_slug:
        plano_pago = _mapa_planos().get(plano_slug)
        if plano_pago:
            updates["plano"] = plano_pago["slug"]
            updates["plano_id"] = plano_pago["id"]
            updates["plano_proximo_id"] = None
            updates["ciclo"] = ciclo_efetivo
            updates["valor_mensal"] = _valor_do_ciclo(plano_pago, ciclo_efetivo)
    elif ass.get("plano_proximo_id"):
        prox_rows = supabase.table("planos").select("*").eq("id", ass["plano_proximo_id"]).limit(1).execute().data or []
        if prox_rows:
            prox = prox_rows[0]
            updates["plano"] = prox["slug"]
            updates["plano_id"] = prox["id"]
            updates["plano_proximo_id"] = None
            updates["valor_mensal"] = _valor_do_ciclo(prox, ciclo_efetivo)

    supabase.table("assinaturas").update(updates).eq("id", ass["id"]).execute()
    return {"ok": True, "duplicado": False, "status": "ATIVA", "fim": novo_fim}


def _processar_retorno_gateway(
    empresa_id: str,
    ass: dict[str, Any],
    provider: Any,
    sessao: dict[str, Any],
    ref_id: str,
) -> dict[str, Any]:
    if str(sessao.get("empresa_id") or "") != str(empresa_id):
        raise HTTPException(status_code=403, detail="Sessão de pagamento não pertence a esta oficina.")

    mapa = _mapa_planos()
    plano_slug = sessao.get("plano_slug")
    plano_alvo = (
        mapa.get(str(plano_slug)) if plano_slug else None
    ) or mapa.get(str(ass.get("plano_id") or "")) or mapa.get(ass.get("plano") or "") or {}
    plano_nome = plano_alvo.get("nome") or str(plano_slug or ass.get("plano") or "").title()
    ciclo = sessao.get("ciclo") or ass.get("ciclo") or "MENSAL"
    valor = sessao.get("valor") if sessao.get("valor") is not None else float(ass.get("valor_mensal") or 0)

    if sessao.get("payment_status") == "paid":
        res = _ativar_assinatura_paga(
            ass,
            payment_id=sessao.get("payment_id"),
            session_id=sessao.get("session_id"),
            subscription_id=sessao.get("subscription_id"),
            valor=valor,
            forma_pagamento=sessao.get("forma_pagamento"),
            provedor_nome=provider.nome,
            plano_slug=plano_alvo.get("slug") or plano_slug,
            ciclo=ciclo,
            provider=provider,
        )
        return {
            "status": "PAGO",
            "ja_confirmado": bool(res.get("duplicado")),
            "plano_nome": plano_nome,
            "ciclo": ciclo,
            "valor": valor,
            "forma_pagamento": sessao.get("forma_pagamento") or "CARTAO",
            "fim": res.get("fim"),
            "detalhes": obter_assinatura_detalhada(empresa_id),
        }

    if sessao.get("boleto"):
        boleto = sessao["boleto"]
        supabase.table("assinatura_pagamentos").update(
            {
                "forma_pagamento": "BOLETO",
                "checkout_url": boleto.get("pdf_url") or boleto.get("hosted_url"),
            }
        ).eq("gateway_payment_id", ref_id).execute()
        return {
            "status": "AGUARDANDO_BOLETO",
            "plano_nome": plano_nome,
            "ciclo": ciclo,
            "valor": valor,
            "forma_pagamento": "BOLETO",
            "boleto": boleto,
            "detalhes": obter_assinatura_detalhada(empresa_id),
        }

    if sessao.get("pix"):
        pix = sessao["pix"]
        supabase.table("assinatura_pagamentos").update(
            {
                "forma_pagamento": "PIX",
                "checkout_url": pix.get("hosted_url"),
            }
        ).eq("gateway_payment_id", ref_id).execute()
        return {
            "status": "AGUARDANDO_PIX",
            "plano_nome": plano_nome,
            "ciclo": ciclo,
            "valor": valor,
            "forma_pagamento": "PIX",
            "pix": pix,
            "detalhes": obter_assinatura_detalhada(empresa_id),
        }

    if sessao.get("redirect_url"):
        return {
            "status": "REQUER_ACAO_3DS",
            "plano_nome": plano_nome,
            "ciclo": ciclo,
            "valor": valor,
            "forma_pagamento": sessao.get("forma_pagamento") or "CARTAO",
            "redirect_url": sessao.get("redirect_url"),
            "detalhes": obter_assinatura_detalhada(empresa_id),
        }

    return {
        "status": "PENDENTE",
        "plano_nome": plano_nome,
        "ciclo": ciclo,
        "valor": valor,
        "forma_pagamento": sessao.get("forma_pagamento") or "CARTAO",
        "detalhes": obter_assinatura_detalhada(empresa_id),
    }


def confirmar_sessao_checkout(empresa_id: str, session_id: str) -> dict[str, Any]:
    _carregar_empresa(empresa_id)
    ass = _carregar_assinatura_crua(empresa_id)
    provider = obter_provedor_billing()
    consultar = getattr(provider, "consultar_sessao_checkout", None)
    if not callable(consultar):
        raise HTTPException(status_code=400, detail="Provedor atual não suporta consulta de sessão de checkout.")

    sessao = consultar(session_id)
    return _processar_retorno_gateway(empresa_id, ass, provider, sessao, session_id)


def confirmar_pagamento_checkout(empresa_id: str, payment_id: str, confirmation_token: str) -> dict[str, Any]:
    _carregar_empresa(empresa_id)
    ass = _carregar_assinatura_crua(empresa_id)
    pag_dono = (
        supabase.table("assinatura_pagamentos")
        .select("id")
        .eq("assinatura_id", ass["id"])
        .eq("gateway_payment_id", payment_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not pag_dono:
        raise HTTPException(status_code=403, detail="Pagamento não pertence a esta oficina.")
    provider = obter_provedor_billing()
    confirmar = getattr(provider, "confirmar_payment_intent", None)
    if not callable(confirmar):
        raise HTTPException(status_code=400, detail="Provedor atual não suporta confirmação direta de pagamento.")

    sessao = confirmar(payment_id, confirmation_token)
    return _processar_retorno_gateway(empresa_id, ass, provider, sessao, payment_id)


def processar_webhook_pagamento(
    provedor: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    raw_body: bytes = b"",
) -> dict[str, Any]:
    provider = obter_provedor_billing(provedor)
    provider.validar_webhook(headers, raw_body)
    evento = provider.interpretar_evento(payload)

    ass = None
    if evento.subscription_id:
        rows = (
            supabase.table("assinaturas")
            .select("*")
            .eq("gateway_subscription_id", evento.subscription_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        ass = rows[0] if rows else None
    if not ass and evento.empresa_id:
        rows = (
            supabase.table("assinaturas")
            .select("*")
            .eq("empresa_id", evento.empresa_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        ass = rows[0] if rows else None

    if not ass:
        return {"ok": True, "ignorado": True, "motivo": "Assinatura não localizada."}

    agora = datetime.now(timezone.utc).isoformat()
    if evento.subscription_id and not ass.get("gateway_subscription_id"):
        supabase.table("assinaturas").update(
            {
                "gateway_provedor": provider.nome,
                "gateway_subscription_id": evento.subscription_id,
                "updated_at": agora,
            }
        ).eq("id", ass["id"]).execute()
        ass["gateway_subscription_id"] = evento.subscription_id

    if evento.event_type in ("PAYMENT_CONFIRMED", "PAYMENT_RECEIVED"):
        raw_obj = ((evento.raw.get("data") or {}).get("object") or {})
        raw_meta = raw_obj.get("metadata") or {}
        sub_meta = ((raw_obj.get("parent") or {}).get("subscription_details") or {}).get("metadata") or {}
        return _ativar_assinatura_paga(
            ass,
            payment_id=evento.payment_id,
            subscription_id=evento.subscription_id,
            valor=evento.valor,
            forma_pagamento=evento.forma_pagamento,
            checkout_url=evento.checkout_url,
            pago_em=evento.pago_em,
            provedor_nome=provider.nome,
            plano_slug=raw_meta.get("plano_slug") or sub_meta.get("plano_slug"),
            ciclo=raw_meta.get("ciclo") or sub_meta.get("ciclo"),
            provider=provider,
        )

    if evento.event_type == "PAYMENT_OVERDUE":
        supabase.table("assinaturas").update({"status": "ATRASADA", "updated_at": agora}).eq("id", ass["id"]).execute()
        return {"ok": True, "status": "ATRASADA"}

    if evento.event_type in ("PAYMENT_REFUNDED", "PAYMENT_DELETED") and evento.payment_id:
        novo_st = "ESTORNADO" if evento.event_type == "PAYMENT_REFUNDED" else "FALHOU"
        supabase.table("assinatura_pagamentos").update({"status": novo_st}).eq("gateway_payment_id", evento.payment_id).execute()
        status_ass = "CANCELADA" if evento.event_type == "PAYMENT_REFUNDED" else "ATRASADA"
        supabase.table("assinaturas").update({"status": status_ass, "cancelamento_agendado": False, "updated_at": agora}).eq("id", ass["id"]).execute()
        return {"ok": True, "status": status_ass}

    if evento.event_type in (
        "PAYMENT_CHARGEBACK_REQUESTED",
        "PAYMENT_CHARGEBACK_DISPUTE",
        "CHARGE.DISPUTE.CREATED",
        "SUBSCRIPTION_DELETED",
        "SUBSCRIPTION_INACTIVATED",
        "CUSTOMER.SUBSCRIPTION.DELETED",
    ):
        supabase.table("assinaturas").update(
            {"status": "CANCELADA", "gateway_subscription_id": None, "cancelamento_agendado": False, "updated_at": agora}
        ).eq("id", ass["id"]).execute()
        return {"ok": True, "status": "CANCELADA"}

    return {"ok": True, "evento": evento.event_type}


def admin_listar_assinaturas() -> dict[str, Any]:
    empresas = supabase.table("empresas").select("id, nome_fantasia, cnpj, email, telefone, ativo").order("nome_fantasia").execute().data or []
    assinaturas = supabase.table("assinaturas").select("*").execute().data or []
    mapa_ass = {str(a["empresa_id"]): a for a in assinaturas}
    mapa_planos = _mapa_planos()
    planos = listar_planos_catalogo(apenas_publicos=False)

    itens = []
    for emp in empresas:
        eid = str(emp["id"])
        ass = mapa_ass.get(eid) or {"empresa_id": eid, "plano": "fundador", "status": "ATIVA", "ciclo": "MENSAL"}
        resumo = _montar_resumo_assinatura(ass, mapa_planos)
        itens.append({"empresa": emp, "assinatura": resumo})

    return {"itens": itens, "planos": planos}


def admin_atualizar_assinatura(empresa_id: str, dados: AdminAtualizarAssinaturaRequest) -> dict[str, Any]:
    _carregar_empresa(empresa_id)
    ass = _carregar_assinatura_crua(empresa_id)
    updates: dict[str, Any] = {"updated_at": datetime.now(timezone.utc).isoformat()}

    ciclo = dados.ciclo or ass.get("ciclo") or "MENSAL"
    if dados.ciclo:
        updates["ciclo"] = dados.ciclo

    if dados.plano_slug:
        plano = obter_plano_por_slug(dados.plano_slug)
        if not plano:
            raise HTTPException(status_code=404, detail="Plano informado não encontrado.")
        updates["plano"] = plano["slug"]
        updates["plano_id"] = plano["id"]
        updates["plano_proximo_id"] = None
        updates["valor_mensal"] = _valor_do_ciclo(plano, ciclo)

    if dados.status:
        updates["status"] = dados.status
        if dados.status in ("ATIVA", "TESTE"):
            updates["cancelamento_agendado"] = False

    if dados.dias_cortesia:
        hoje = date.today()
        base = hoje
        if ass.get("fim"):
            fim_atual = date.fromisoformat(str(ass["fim"])[:10])
            if fim_atual > base:
                base = fim_atual
        updates["fim"] = (base + timedelta(days=dados.dias_cortesia)).isoformat()
        if ass.get("status") in ("ATRASADA", "CANCELADA") and not dados.status:
            updates["status"] = "ATIVA"

    if dados.limites_override is not None:
        updates["limites_override"] = dados.limites_override

    supabase.table("assinaturas").update(updates).eq("id", ass["id"]).execute()
    return obter_assinatura_detalhada(empresa_id)


def admin_gerar_link_cobranca(empresa_id: str, dados: AdminLinkCobrancaRequest) -> dict[str, Any]:
    empresa = _carregar_empresa(empresa_id)
    doc = re.sub(r"\D", "", empresa.get("cnpj") or "")
    if len(doc) not in (11, 14):
        raise HTTPException(
            status_code=400,
            detail="A oficina precisa ter CPF ou CNPJ válido cadastrado antes de gerar cobrança.",
        )

    ass = _carregar_assinatura_crua(empresa_id)
    provider = obter_provedor_billing()
    customer_id = (
        ass.get("gateway_customer_id")
        if ass.get("gateway_customer_id") and ass.get("gateway_provedor") == provider.nome
        else None
    ) or provider.garantir_cliente(
        ClienteBilling(
            empresa_id=empresa_id,
            nome=empresa.get("razao_social") or empresa.get("nome_fantasia") or "Oficina Mecanify",
            cpf_cnpj=doc,
            email=empresa.get("email"),
            telefone=empresa.get("telefone"),
        )
    )

    venc = (dados.vencimento or (date.today() + timedelta(days=3))).isoformat()
    res = provider.criar_cobranca_avulsa(
        customer_id=customer_id,
        empresa_id=empresa_id,
        descricao=dados.descricao,
        valor=dados.valor,
        forma_pagamento=dados.forma_pagamento,
        vencimento=venc,
    )

    supabase.table("assinatura_pagamentos").insert(
        {
            "assinatura_id": ass["id"],
            "competencia": _primeiro_dia_mes(),
            "valor": dados.valor,
            "status": "PENDENTE",
            "gateway_id": res.payment_id,
            "gateway_payment_id": res.payment_id,
            "forma_pagamento": dados.forma_pagamento,
            "checkout_url": res.checkout_url,
            "ciclo": ass.get("ciclo") or "MENSAL",
        }
    ).execute()

    return {"checkout_url": res.checkout_url, "client_secret": res.client_secret, "payment_id": res.payment_id}

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from typing import List
from uuid import UUID

from core.assinaturas import listar_planos_catalogo
from core.security import exigir_cargos, exigir_equipe, ler_body_limitado
from modules.admin.auditoria import registrar
from . import schemas, service

planos_router = APIRouter()
router = APIRouter()
webhooks_router = APIRouter()
admin_router = APIRouter()
_financeiro = exigir_equipe("FINANCEIRO")


@planos_router.get("", response_model=List[schemas.PlanoResponse])
def get_planos():
    """Lista pública dos planos ativos e visíveis."""
    return listar_planos_catalogo(apenas_publicos=True)


@router.get("/{empresa_id}")
def get_assinatura(
    empresa_id: UUID,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.obter_assinatura_detalhada(str(empresa_id))


@router.post("/{empresa_id}/checkout")
def post_checkout(
    empresa_id: UUID,
    dados: schemas.CheckoutAssinaturaRequest,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.iniciar_checkout(str(empresa_id), dados)


@router.post("/{empresa_id}/confirmar-sessao")
def post_confirmar_sessao(
    empresa_id: UUID,
    dados: schemas.ConfirmarSessaoRequest,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.confirmar_sessao_checkout(str(empresa_id), dados.session_id)


@router.post("/{empresa_id}/confirmar-pagamento")
def post_confirmar_pagamento(
    empresa_id: UUID,
    dados: schemas.ConfirmarPagamentoRequest,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.confirmar_pagamento_checkout(str(empresa_id), dados.payment_id, dados.confirmation_token)


@router.post("/{empresa_id}/trocar-plano")
def post_trocar_plano(
    empresa_id: UUID,
    dados: schemas.TrocarPlanoRequest,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.trocar_plano(str(empresa_id), dados)


@router.post("/{empresa_id}/cancelar")
def post_cancelar(
    empresa_id: UUID,
    dados: schemas.CancelarAssinaturaRequest,
    _u: dict = Depends(exigir_cargos("DONO", "FINANCEIRO", "master")),
):
    return service.cancelar_assinatura_oficina(str(empresa_id), dados)


@webhooks_router.post("/pagamentos/{provedor}")
async def post_webhook_pagamento(provedor: str, request: Request):
    raw_body = await ler_body_limitado(request, 1_048_576)
    headers = dict(request.headers)
    service.obter_provedor_billing(provedor).validar_webhook(headers, raw_body)
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    return service.processar_webhook_pagamento(provedor, headers, payload, raw_body)


@admin_router.get("", dependencies=[Depends(_financeiro)])
def get_admin_assinaturas():
    return service.admin_listar_assinaturas()


@admin_router.patch("/{empresa_id}")
def patch_admin_assinatura(empresa_id: UUID, dados: schemas.AdminAtualizarAssinaturaRequest, membro: dict = Depends(_financeiro)):
    registrar(membro, "ASSINATURA_EDITAR", "assinatura", str(empresa_id), dados.model_dump(exclude_unset=True, mode="json"))
    return service.admin_atualizar_assinatura(str(empresa_id), dados)


@admin_router.post("/{empresa_id}/link-cobranca")
def post_admin_link_cobranca(empresa_id: UUID, dados: schemas.AdminLinkCobrancaRequest, membro: dict = Depends(_financeiro)):
    registrar(membro, "COBRANCA_EMITIR", "assinatura", str(empresa_id), dados.model_dump(mode="json"))
    return service.admin_gerar_link_cobranca(str(empresa_id), dados)

import base64
import json
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile

from core.security import exigir_cargos, ler_body_limitado, ler_upload_limitado, validar_passaporte
from core.assinaturas import exigir_recurso
from . import config_service, emissao_service, schemas

config_router = APIRouter()
notas_router = APIRouter()


@config_router.get("/{empresa_id}", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "master"))])
def get_fiscal_config(empresa_id: UUID):
    return config_service.obter_config_fiscal(str(empresa_id))


@config_router.put("/{empresa_id}", dependencies=[Depends(exigir_cargos("DONO", "master")), Depends(exigir_recurso("emissao_nfe"))])
def put_fiscal_config(
    empresa_id: UUID,
    dados: schemas.FiscalConfigUpdate,
    usuario: dict = Depends(validar_passaporte),
):
    return config_service.atualizar_config_fiscal(str(empresa_id), dados, usuario)


@config_router.post("/{empresa_id}/certificado", dependencies=[Depends(exigir_cargos("DONO", "master")), Depends(exigir_recurso("emissao_nfe"))])
async def post_certificado_a1(
    empresa_id: UUID,
    arquivo: UploadFile = File(...),
    senha: str = Form(""),
):
    pfx_bytes = await ler_upload_limitado(arquivo, 2 * 1024 * 1024)
    return config_service.enviar_certificado_a1(str(empresa_id), pfx_bytes, senha)


@config_router.post("/{empresa_id}/link-contador", dependencies=[Depends(exigir_cargos("DONO", "master")), Depends(exigir_recurso("emissao_nfe"))])
def post_link_contador(empresa_id: UUID):
    return config_service.gerar_link_contador(str(empresa_id))


# Rotas públicas assinadas do contador (token HMAC com validade de 7 dias)
@config_router.get("/contador/{token}")
def get_contador_publico(token: str):
    return config_service.obter_info_contador(token)


@config_router.post("/contador/{token}")
def post_contador_publico(token: str, dados: schemas.ContadorOnboardingSubmit):
    return config_service.salvar_onboarding_contador(token, dados)


# ------------------------------------------------------------------ Notas Fiscais
@notas_router.get("/{empresa_id}", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "ATENDENTE", "master"))])
def get_notas_fiscais(
    empresa_id: UUID,
    tipo: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    mes: Optional[str] = Query(None, description="AAAA-MM"),
    busca: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=200),
):
    return emissao_service.listar_notas_fiscais(str(empresa_id), tipo, status, mes, busca, skip, limit)


@notas_router.get("/{empresa_id}/os/{os_id}", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "ATENDENTE", "master"))])
def get_precheck_os(empresa_id: UUID, os_id: UUID, usuario: dict = Depends(validar_passaporte)):
    return emissao_service.precheck_emissao_os(str(empresa_id), str(os_id), usuario)


@notas_router.post("/{empresa_id}/emitir-os/{os_id}", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "ATENDENTE", "master"))])
def post_emitir_os(
    empresa_id: UUID,
    os_id: UUID,
    dados: schemas.EmitirOSRequest,
    usuario: dict = Depends(validar_passaporte),
):
    return emissao_service.emitir_notas_os(str(empresa_id), str(os_id), dados, usuario)


@notas_router.get("/{empresa_id}/exportar-zip", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "master"))])
def get_exportar_zip(empresa_id: UUID, mes: str = Query(..., description="AAAA-MM")):
    zip_bytes, nome = emissao_service.exportar_zip_xmls(str(empresa_id), mes)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{nome}"'},
    )


@notas_router.get("/{empresa_id}/{nota_id}/pdf", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "ATENDENTE", "master"))])
def get_pdf_nota(empresa_id: UUID, nota_id: UUID):
    pdf, nome = emissao_service.obter_pdf_nota(str(empresa_id), str(nota_id))
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{nome}"'},
    )


@notas_router.get("/{empresa_id}/{nota_id}/xml", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "master"))])
def get_xml_nota(empresa_id: UUID, nota_id: UUID):
    xml, nome = emissao_service.obter_xml_nota(str(empresa_id), str(nota_id))
    return Response(
        content=xml.encode("utf-8"),
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{nome}"'},
    )


@notas_router.post("/{empresa_id}/{nota_id}/sincronizar", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "ATENDENTE", "master"))])
def post_sincronizar_nota(
    empresa_id: UUID,
    nota_id: UUID,
    usuario: dict = Depends(validar_passaporte),
):
    return emissao_service.sincronizar_nota(str(empresa_id), str(nota_id), usuario)


@notas_router.post("/{empresa_id}/{nota_id}/cancelar", dependencies=[Depends(exigir_cargos("DONO", "FINANCEIRO", "master"))])
def post_cancelar_nota(
    empresa_id: UUID,
    nota_id: UUID,
    dados: schemas.CancelarNotaRequest,
    usuario: dict = Depends(validar_passaporte),
):
    return emissao_service.cancelar_nota(str(empresa_id), str(nota_id), dados.motivo, usuario)


@notas_router.post("/webhook/corvo")
async def post_webhook_corvo(request: Request):
    raw_body = await ler_body_limitado(request, 1_048_576)
    headers = dict(request.headers)
    prov = emissao_service.obter_provedor_fiscal()
    if hasattr(prov, "validar_webhook") and prov.nome != "mock":
        prov.validar_webhook(headers, raw_body)
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    return emissao_service.processar_webhook_corvo(headers, raw_body, payload)

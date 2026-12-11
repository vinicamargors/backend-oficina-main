from fastapi import APIRouter, Depends, File, Query, UploadFile
from typing import Literal, Optional
from uuid import UUID
from . import kardex, schemas, service
from modules.fiscal.schemas import XmlImportarRequest
from core.security import validar_passaporte, empresa_do_usuario, ler_upload_limitado

router = APIRouter(dependencies=[Depends(validar_passaporte)])

@router.get("/{empresa_id}", response_model=schemas.EstoqueListResponse)
def get_estoque(empresa_id: UUID, categoria: Optional[str] = None, filtro_saldo: Literal["todos", "em_estoque", "zerados"] = "todos"):
    return service.listar_estoque(str(empresa_id), categoria, filtro_saldo)

# Antes de /{empresa_id}/{item_id}, senão "categorias" seria lido como id do item
@router.get("/{empresa_id}/categorias", response_model=list[str])
def get_categorias(empresa_id: UUID):
    return service.listar_categorias(str(empresa_id))

@router.post("/{empresa_id}/categorias", response_model=schemas.CategoriaResponse)
def post_categoria(empresa_id: UUID, dados: schemas.CategoriaCreate):
    return service.criar_categoria(str(empresa_id), dados.nome)

@router.delete("/{empresa_id}/categorias/{nome}")
def delete_categoria(empresa_id: UUID, nome: str):
    return service.excluir_categoria(str(empresa_id), nome)

@router.get("/{empresa_id}/paginado", response_model=schemas.EstoquePaginatedResponse)
def get_estoque_paginado(
    empresa_id: UUID,
    categoria: Optional[str] = None,
    busca: Optional[str] = None,
    filtro_saldo: Literal["todos", "em_estoque", "zerados"] = "todos",
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
):
    return service.listar_estoque_paginado(str(empresa_id), categoria, busca, skip, limit, filtro_saldo)

@router.get("/{empresa_id}/resumo", response_model=schemas.EstoqueStats)
def get_resumo_estoque(empresa_id: UUID, categoria: Optional[str] = None):
    return service.resumo_estoque(str(empresa_id), categoria)

@router.post("/{empresa_id}/xml/preview")
async def post_xml_preview(empresa_id: UUID, arquivo: UploadFile = File(...)):
    conteudo = await ler_upload_limitado(arquivo, 5 * 1024 * 1024)
    return kardex.preview_xml_estoque(str(empresa_id), conteudo)

@router.post("/{empresa_id}/xml/importar")
def post_xml_importar(empresa_id: UUID, dados: XmlImportarRequest, usuario: dict = Depends(validar_passaporte)):
    return kardex.importar_xml(str(empresa_id), dados, usuario=usuario, os_id=None)

@router.get("/{empresa_id}/{item_id}/kardex")
def get_kardex_item(empresa_id: UUID, item_id: UUID):
    return kardex.listar_kardex_item(str(empresa_id), str(item_id))

@router.get("/{empresa_id}/{item_id}", response_model=schemas.EstoqueResponse)
def get_item_estoque(empresa_id: UUID, item_id: UUID):
    return service.obter_item(str(item_id), str(empresa_id))

@router.post("/", response_model=schemas.EstoqueResponse)
def post_item(item: schemas.EstoqueCreate, usuario: dict = Depends(validar_passaporte)):
    item.empresa_id = empresa_do_usuario(usuario, item.empresa_id)
    return service.criar_item(item)

@router.put("/{empresa_id}/{item_id}", response_model=schemas.EstoqueResponse)
def put_item(empresa_id: UUID, item_id: UUID, item: schemas.EstoqueUpdate):
    return service.atualizar_item(str(item_id), str(empresa_id), item)

@router.patch("/{empresa_id}/{item_id}/ajustar", response_model=schemas.EstoqueResponse)
def patch_ajustar_estoque(empresa_id: UUID, item_id: UUID, ajuste: schemas.EstoqueAjuste, usuario: dict = Depends(validar_passaporte)):
    return service.ajustar_estoque(str(item_id), str(empresa_id), ajuste, usuario=usuario)

@router.delete("/{empresa_id}/{item_id}")
def delete_item(empresa_id: UUID, item_id: UUID):
    return service.deletar_item(str(item_id), str(empresa_id))
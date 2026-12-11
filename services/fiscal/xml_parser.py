"""Parser seguro (apenas stdlib) de XML de NF-e (Modelo 55 — entrada de fornecedores)."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from fastapi import HTTPException


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_first(el: ET.Element | None, *nomes: str) -> ET.Element | None:
    if el is None:
        return None
    cur: ET.Element | None = el
    for nome in nomes:
        if cur is None:
            return None
        encontrado = None
        for child in cur:
            if _strip_ns(child.tag) == nome:
                encontrado = child
                break
        cur = encontrado
    return cur


def _txt(el: ET.Element | None, *nomes: str, default: str = "") -> str:
    alvo = _find_first(el, *nomes) if nomes else el
    if alvo is None or alvo.text is None:
        return default
    return alvo.text.strip()


def _num(valor: str, default: float = 0.0) -> float:
    try:
        return float((valor or "").replace(",", "."))
    except ValueError:
        return default


MAX_XML_BYTES = 5 * 1024 * 1024


def parse_xml_nfe(xml_bytes: bytes) -> dict[str, Any]:
    """Extrai cabeçalho e itens de um XML de NF-e de compra do fornecedor."""
    if not xml_bytes:
        raise HTTPException(status_code=400, detail="Arquivo XML vazio.")
    if len(xml_bytes) > MAX_XML_BYTES:
        raise HTTPException(status_code=413, detail="Arquivo XML excede o limite de 5 MB.")

    texto = xml_bytes.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if "<!DOCTYPE" in texto.upper() or "<!ENTITY" in texto.upper():
        raise HTTPException(status_code=400, detail="Arquivo XML rejeitado por conter declarações externas não permitidas.")

    try:
        root = ET.fromstring(texto)
    except ET.ParseError:
        raise HTTPException(status_code=400, detail="Arquivo XML inválido ou malformado.")

    inf_nfe = None
    for elem in root.iter():
        if _strip_ns(elem.tag) == "infNFe":
            inf_nfe = elem
            break
    if inf_nfe is None:
        raise HTTPException(status_code=400, detail="XML não reconhecido como NF-e válida (tag infNFe ausente).")

    chave_attr = (inf_nfe.attrib.get("Id") or "").replace("NFe", "").strip()
    chave_prot = ""
    for elem in root.iter():
        if _strip_ns(elem.tag) == "chNFe" and elem.text:
            chave_prot = re.sub(r"\D", "", elem.text)
            break
    chave = re.sub(r"\D", "", chave_prot or chave_attr)[:44]
    if len(chave) != 44:
        raise HTTPException(status_code=400, detail="Não foi possível identificar a chave de acesso de 44 dígitos no XML.")

    ide = _find_first(inf_nfe, "ide")
    emit = _find_first(inf_nfe, "emit")
    total_node = _find_first(inf_nfe, "total", "ICMSTot")

    fornecedor_cnpj = re.sub(r"\D", "", _txt(emit, "CNPJ") or _txt(emit, "CPF"))[:14]
    fornecedor_nome = _txt(emit, "xNome") or _txt(emit, "xFant") or "Fornecedor"
    numero = _txt(ide, "nNF") or chave[25:34].lstrip("0") or "0"
    serie = _txt(ide, "serie") or "1"
    data_emissao = _txt(ide, "dhEmi") or _txt(ide, "dEmi")
    valor_total = round(_num(_txt(total_node, "vNF")), 2)

    itens: list[dict[str, Any]] = []
    for child in inf_nfe:
        if _strip_ns(child.tag) != "det":
            continue
        prod = _find_first(child, "prod")
        if prod is None:
            continue
        imposto = _find_first(child, "imposto")
        icms = _find_first(imposto, "ICMS")
        origem = 0
        csosn_cst = "500"
        if icms is not None and len(icms) > 0:
            grupo = icms[0]
            origem = int(_num(_txt(grupo, "orig"), 0))
            csosn_cst = _txt(grupo, "CSOSN") or _txt(grupo, "CST") or "500"

        ean_raw = _txt(prod, "cEAN")
        ean = ean_raw if ean_raw and ean_raw.upper() != "SEM GTIN" and ean_raw.isdigit() else None
        qtd_raw = _num(_txt(prod, "qCom"), 1.0)
        qtd = max(1, int(round(qtd_raw)))
        v_prod = _num(_txt(prod, "vProd"), 0.0)
        custo_unit = _num(_txt(prod, "vUnCom"), 0.0)
        if custo_unit <= 0 and v_prod > 0 and qtd > 0:
            custo_unit = v_prod / qtd

        itens.append(
            {
                "codigo": (_txt(prod, "cProd") or "")[:50] or None,
                "ean": ean[:14] if ean else None,
                "nome": (_txt(prod, "xProd") or "Peça importada")[:200],
                "ncm": re.sub(r"\D", "", _txt(prod, "NCM"))[:8] or None,
                "cest": re.sub(r"\D", "", _txt(prod, "CEST"))[:7] or None,
                "cfop": re.sub(r"\D", "", _txt(prod, "CFOP"))[:4] or "5405",
                "csosn_cst": csosn_cst[:4],
                "origem": origem,
                "unidade": (_txt(prod, "uCom") or "UN")[:6].upper(),
                "quantidade": qtd,
                "custo_unitario": round(custo_unit, 2),
                "valor_total": round(v_prod or (custo_unit * qtd), 2),
            }
        )

    if not itens:
        raise HTTPException(status_code=400, detail="Nenhum produto encontrado no XML da NF-e.")

    return {
        "chave_acesso": chave,
        "numero": numero,
        "serie": serie,
        "fornecedor_cnpj": fornecedor_cnpj or "00000000000000",
        "fornecedor_nome": fornecedor_nome,
        "data_emissao": data_emissao,
        "valor_total": valor_total,
        "xml_conteudo": texto,
        "itens": itens,
    }

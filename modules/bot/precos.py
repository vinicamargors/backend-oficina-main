"""Regras de preço, quantidade e peça-no-estoque do bot. Sem banco, sem IA."""
import math
import re
from typing import Optional

from . import camada0

TIPOS_SEM_CUSTO = ("MAO_OBRA", "TERCEIRIZADO")
_ARTIGOS = {"de", "do", "da", "dos", "das", "para", "pra", "com", "e", "o", "a", "os", "as", "um", "uma"}


def brl(valor: float) -> str:
    return "R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def qtd_inteira(q) -> tuple[int, bool]:
    """Estoque e itens da OS são inteiros: 1,5 vira 2. Devolve (quantidade, foi_arredondada)."""
    try:
        v = float(q)
    except (TypeError, ValueError):
        return 1, False
    if not v > 0:
        return 1, False
    n = max(1, math.ceil(v - 1e-9))
    return n, abs(v - n) > 1e-9


def qtd_falada(q) -> str:
    """1.5 → '1,5'; 4.0 → '4'."""
    f = float(q)
    return str(int(f)) if f == int(f) else str(f).replace(".", ",")


def calcular_preco(tipo: str, custo_falado: Optional[float], venda_falada: Optional[float],
                   margem_pct: Optional[float], estoque: Optional[dict]) -> dict:
    """{custo, venda, a_definir, custo_falado}.

    Só um preço = venda. Custo e venda = os dois. Só o custo = venda pela margem cadastrada (sem margem: preço do estoque, ou a definir).
    Mão de obra e terceirizado nunca guardam custo. O preço falado sempre vale mais que o do estoque.
    """
    if tipo in TIPOS_SEM_CUSTO:
        return {"custo": None, "venda": venda_falada or 0.0, "a_definir": venda_falada is None, "custo_falado": False}
    custo = custo_falado if custo_falado is not None else (float(estoque["custo"]) if estoque and estoque.get("custo") is not None else None)
    if venda_falada is not None:
        venda, definida = venda_falada, True
    elif custo_falado is not None and margem_pct is not None:
        venda, definida = round(custo_falado * (1 + float(margem_pct) / 100), 2), True
    elif estoque and float(estoque.get("venda") or 0) > 0:
        venda, definida = float(estoque["venda"]), True
    else:
        venda, definida = 0.0, False
    return {"custo": custo, "venda": venda, "a_definir": not definida, "custo_falado": custo_falado is not None}


def _palavras(texto: str) -> list[str]:
    return [p for p in camada0.tokens(texto or "") if len(p) > 1 and p not in _ARTIGOS]


def achar_no_estoque(descricao: str, estoque: list[dict]) -> Optional[dict]:
    """A peça do estoque que casa com o que o mecânico disse, ou None (0 ou 2+ candidatas: vira item avulso).

    Casa quando TODAS as palavras ditas aparecem no nome (sem acento/maiúscula). Com várias candidatas só vale a de nome idêntico.
    """
    palavras = _palavras(descricao)
    if not palavras:
        return None
    candidatas = [e for e in estoque if all(p in " ".join(camada0.tokens(e.get("nome", ""))) for p in palavras)]
    if len(candidatas) > 1:
        alvo = " ".join(camada0.tokens(descricao))
        candidatas = [e for e in candidatas if " ".join(camada0.tokens(e["nome"])) == alvo]
    return candidatas[0] if len(candidatas) == 1 else None


def montar_item(extraido: dict, estoque: list[dict], margem_pct: Optional[float]) -> dict:
    """Item pronto para confirmar: preço, quantidade e vínculo com o estoque, com os avisos que o mecânico precisa ver."""
    tipo = extraido["tipo"]
    qtd, arredondou = qtd_inteira(extraido.get("quantidade", 1))
    avisos: list[str] = []
    if arredondou:
        avisos.append(f"você disse {qtd_falada(extraido['quantidade'])}, arredondei para {qtd}")
    achada = achar_no_estoque(extraido["descricao"], estoque) if tipo == "PECA" else None
    estoque_id = None
    if achada is not None:
        if int(achada.get("quantidade") or 0) >= qtd:
            estoque_id = achada["id"]
        else:
            avisos.append(f"saldo {int(achada.get('quantidade') or 0)}, lancei sem baixar do estoque")
            achada = None  # sem baixa: o preço de cadastro também não vale
    elif tipo == "PECA":
        avisos.append("não identifiquei no estoque, vincule pelo sistema")
    p = calcular_preco(tipo, extraido.get("valor_custo"), extraido.get("valor_venda"), margem_pct, achada)
    return {"nome_item": (achada or {}).get("nome") or extraido["descricao"][:200], "tipo": tipo, "quantidade": qtd,
            "custo_unitario": p["custo"], "venda_unitario": p["venda"], "estoque_id": estoque_id,
            "a_definir": p["a_definir"], "custo_falado": p["custo_falado"], "avisos": avisos}


def montar_item_nota(item: dict, margem_pct: Optional[float]) -> dict:
    """Item vindo da foto: sempre avulso (sem baixa de estoque). Custo = valor da nota; venda = custo + margem, ou a definir.

    O custo da nota nunca é mostrado ao mecânico (custo_falado=False).
    """
    qtd, arredondou = qtd_inteira(item.get("quantidade", 1))
    custo = item.get("valor_unitario")
    avisos = [f"a nota diz {qtd_falada(item['quantidade'])}, arredondei para {qtd}"] if arredondou else []
    if custo is None:
        avisos.append("não consegui ler o valor na nota")
    venda = round(custo * (1 + float(margem_pct) / 100), 2) if custo is not None and margem_pct is not None else 0.0
    return {"nome_item": item["descricao"][:200], "tipo": "PECA", "quantidade": qtd, "custo_unitario": custo, "venda_unitario": venda,
            "estoque_id": None, "a_definir": venda == 0.0, "custo_falado": False, "avisos": avisos}


def linha_item(it: dict, ver_custo: bool) -> str:
    preco = "preço a definir no balcão" if it["a_definir"] else brl(it["venda_unitario"]) + ("/un" if it["quantidade"] > 1 else "")
    if it.get("estoque_id"):
        preco = "Estoque — " + preco
    if it.get("custo_unitario") is not None and (ver_custo or it.get("custo_falado")):
        preco += f" · custo {brl(it['custo_unitario'])}"
    texto = f"• {it['quantidade']}x {it['nome_item']} _({preco})_"
    return texto + "".join(f"\n   ⚠ {a}" for a in it.get("avisos", []))

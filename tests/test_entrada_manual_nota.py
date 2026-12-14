"""Nota de compra digitada do papel: chave de acesso com DV e CNPJ do fornecedor validados."""
import pytest
from pydantic import ValidationError

from modules.fiscal.schemas import XmlImportarRequest, chave_acesso_valida

CHAVE_OK = "35241211222333000181550010000000011000000006"


def _req(**kw):
    base = dict(chave_acesso=CHAVE_OK, numero="1", fornecedor_cnpj="11.222.333/0001-81", fornecedor_nome="Fornecedor",
                data_emissao="2026-12-10", itens=[{"nome": "Pastilha", "quantidade": 2, "custo_unitario": 50, "venda_unitario": 80, "ncm": "87083090"}])
    base.update(kw)
    return XmlImportarRequest(**base)


def test_chave_valida_e_digitos_extraidos():
    r = _req(chave_acesso="3524 1211 2223 3300 0181 5500 1000 0000 0110 0000 0006")
    assert r.chave_acesso == CHAVE_OK and r.fornecedor_cnpj == "11222333000181"


@pytest.mark.parametrize("chave", [CHAVE_OK[:-1] + "7", "1" * 44, CHAVE_OK[:43]])
def test_chave_invalida_recusada(chave):
    with pytest.raises(ValidationError):
        _req(chave_acesso=chave)


def test_cnpj_fornecedor_curto_recusado():
    with pytest.raises(ValidationError):
        _req(fornecedor_cnpj="123")



def test_importacao_falha_sem_itens_libera_a_chave():
    from unittest.mock import MagicMock, patch
    from modules.estoque import kardex

    tabela = MagicMock()
    tabela.insert.return_value.execute.return_value.data = [{"id": "nota-1"}]
    with patch.object(kardex.supabase, "table", return_value=tabela), \
         patch.object(kardex, "_importar_item", side_effect=RuntimeError("falhou")):
        with pytest.raises(RuntimeError):
            kardex.importar_xml("emp", _req())
    tabela.delete.assert_called_once()


def test_nota_digitada_reaproveita_peca_por_codigo():
    from unittest.mock import MagicMock, patch
    from modules.estoque import kardex

    tabela = MagicMock()
    tabela.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "est-1"}]
    it = _req(itens=[{"nome": "Pastilha", "codigo": "PX1", "quantidade": 1, "custo_unitario": 1, "venda_unitario": 2}]).itens[0]
    with patch.object(kardex.supabase, "table", return_value=tabela):
        assert kardex._peca_existente("emp", it) == "est-1"

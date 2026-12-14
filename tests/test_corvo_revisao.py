"""Revisão Corvo: ambiente pela chave, retry seguro, alíquota, chave de idempotência estável."""
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from modules.fiscal.emissao_service import _chave_idempotencia
from services.fiscal.corvo import CorvoFiscalProvider, _formatar_aliquota
from services.fiscal.mock_provider import MockFiscalProvider


def test_ambiente_vem_do_prefixo_da_chave():
    assert CorvoFiscalProvider(api_key="corvo_test_x").ambiente == "HOMOLOGACAO"
    assert CorvoFiscalProvider(api_key="corvo_live_x").ambiente == "PRODUCAO"
    assert MockFiscalProvider().ambiente == "HOMOLOGACAO"


def test_aliquota_padrao_e_limites():
    assert _formatar_aliquota(None) == "6.00"
    assert _formatar_aliquota(4) == "4.00"
    assert _formatar_aliquota(0) == "6.00"
    assert _formatar_aliquota(99) == "6.00"


def test_chave_idempotencia_estavel_ate_haver_nota_anterior():
    assert _chave_idempotencia("e", "o", "NFSE", []) == _chave_idempotencia("e", "o", "NFSE", [])
    k0 = _chave_idempotencia("e", "o", "NFSE", [])
    k1 = _chave_idempotencia("e", "o", "NFSE", [{"tipo": "NFSE", "status": "REJEITADA"}])
    assert k0 != k1
    # nota de outro tipo não muda a chave
    assert _chave_idempotencia("e", "o", "NFSE", [{"tipo": "NFE", "status": "AUTORIZADA"}]) == k0


def _resp(status, body="{}"):
    r = MagicMock()
    r.status_code = status
    r.text = body
    r.json.return_value = {}
    return r


def _cliente_http(respostas):
    cli = MagicMock()
    cli.request.side_effect = respostas
    ctx = MagicMock()
    ctx.__enter__.return_value = cli
    return ctx, cli


@patch("services.fiscal.corvo.time.sleep")
def test_post_com_idempotency_key_repete_em_503(_sleep):
    ctx, cli = _cliente_http([_resp(503), _resp(200)])
    with patch("services.fiscal.corvo.httpx.Client", return_value=ctx):
        r = CorvoFiscalProvider(api_key="corvo_test_x")._request("POST", "/v1/invoices", json_body={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 200 and cli.request.call_count == 2


@patch("services.fiscal.corvo.time.sleep")
def test_post_sem_idempotency_key_nao_repete(_sleep):
    ctx, cli = _cliente_http([httpx.ConnectError("x"), _resp(200)])
    with patch("services.fiscal.corvo.httpx.Client", return_value=ctx):
        with pytest.raises(HTTPException) as e:
            CorvoFiscalProvider(api_key="corvo_test_x")._request("POST", "/v1/companies", json_body={})
    assert e.value.status_code == 502 and cli.request.call_count == 1


def test_erro_4xx_guarda_status_para_decidir_recriar_empresa():
    ctx, _ = _cliente_http([_resp(404, '{"code":"X"}')])
    with patch("services.fiscal.corvo.httpx.Client", return_value=ctx):
        with pytest.raises(HTTPException) as e:
            CorvoFiscalProvider(api_key="corvo_test_x")._request("GET", "/v1/companies/abc")
    assert e.value.corvo_status == 404


def test_patch_400_nao_recria_empresa():
    from services.fiscal.provider import EmitentePayload

    prov = CorvoFiscalProvider(api_key="corvo_test_x")
    erro = HTTPException(status_code=400, detail="validação")
    erro.corvo_status = 400
    dados = EmitentePayload(cnpj="11222333000181", razao_social="X", inscricao_estadual=None, inscricao_municipal=None,
                            regime_tributario=1, endereco={"city_code": "3534401"})
    with patch.object(prov, "_request", side_effect=erro) as req:
        with pytest.raises(HTTPException):
            prov.cadastrar_ou_atualizar_emitente(dados, "cid-existente")
    assert all(c.args[0] == "PATCH" for c in req.call_args_list)  # nenhum POST /companies


def test_chave_muda_quando_payload_corrigido_e_nao_quando_igual():
    a = _chave_idempotencia("e", "o", "NFE", [], {"items": [{"ncm": "1"}]})
    assert a == _chave_idempotencia("e", "o", "NFE", [], {"items": [{"ncm": "1"}]})
    assert a != _chave_idempotencia("e", "o", "NFE", [], {"items": [{"ncm": "2"}]})


def test_unique_na_persistencia_devolve_nota_existente():
    from modules.fiscal import emissao_service as es
    from services.fiscal.provider import ResultadoEmissao

    existente = {"id": "n1", "empresa_id": "e", "tipo": "NFSE", "status": "AUTORIZADA", "created_at": "2026-01-01"}
    tabela = MagicMock()
    tabela.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [existente]
    with patch.object(es, "_inserir_nota", side_effect=Exception("duplicate key")), patch.object(es.supabase, "table", return_value=tabela):
        nota = es._persistir_emissao("e", "o", None, "NFSE", "HOMOLOGACAO", 10.0, "corvo", "k", ResultadoEmissao(provider_doc_id="d", status="AUTORIZADA"), None)
    assert nota["id"] == "n1"


def test_mock_nao_grava_ambiente_nem_invalida_certificado():
    from modules.fiscal import config_service as cs

    cfg = {"fiscal_provider": "corvo", "fiscal_provider_id": "cid", "fiscal_ambiente": "PRODUCAO",
           "certificado_titular": "X", "certificado_validade": "2027-01-01"}
    # com o mock (sem chave) o certificado é dispensado e nada é regravado
    assert cs.certificado_valido_no_ambiente(cfg) is True
    with patch.object(cs, "obter_provedor_fiscal", return_value=CorvoFiscalProvider(api_key="corvo_test_x")):
        assert cs.certificado_valido_no_ambiente(cfg) is False  # PRODUCAO gravado, chave de teste atual
    cfg["fiscal_ambiente"] = "HOMOLOGACAO"
    with patch.object(cs, "obter_provedor_fiscal", return_value=CorvoFiscalProvider(api_key="corvo_test_x")):
        assert cs.certificado_valido_no_ambiente(cfg) is True

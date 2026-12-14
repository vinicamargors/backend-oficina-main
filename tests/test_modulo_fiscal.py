import io
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from modules.estoque import kardex, service as estoque_service
from modules.fiscal import config_service, emissao_service, schemas as f_schemas
from modules.os import historico as os_historico
from services.fiscal.token_contador import gerar_token_contador, ler_token_contador
from services.fiscal.xml_parser import parse_xml_nfe

XML_NFE_EXEMPLO = b"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
  <NFe>
    <infNFe Id="NFe35261212345678000199550010000001421000001423" versao="4.00">
      <ide>
        <nNF>142</nNF>
        <serie>1</serie>
        <dhEmi>2026-12-08T10:15:00-03:00</dhEmi>
      </ide>
      <emit>
        <CNPJ>12345678000199</CNPJ>
        <xNome>Auto Pecas Brasil Ltda</xNome>
      </emit>
      <det nItem="1">
        <prod>
          <cProd>FLT-001</cProd>
          <cEAN>7891234567890</cEAN>
          <xProd>Filtro de Oleo Fram</xProd>
          <NCM>84212300</NCM>
          <CEST>0105800</CEST>
          <CFOP>5405</CFOP>
          <uCom>UN</uCom>
          <qCom>2.0000</qCom>
          <vUnCom>25.50</vUnCom>
          <vProd>51.00</vProd>
        </prod>
        <imposto>
          <ICMS><ICMSSN500><orig>0</orig><CSOSN>500</CSOSN></ICMSSN500></ICMS>
        </imposto>
      </det>
      <total>
        <ICMSTot><vNF>51.00</vNF></ICMSTot>
      </total>
    </infNFe>
  </NFe>
</nfeProc>
"""


def _tbl(dados=None):
    t = MagicMock()
    for m in ("select", "eq", "neq", "gt", "lt", "gte", "lte", "in_", "is_", "order", "limit", "insert", "update", "delete"):
        getattr(t, m).return_value = t
    t.execute.return_value = SimpleNamespace(data=dados if dados is not None else [], count=len(dados) if dados else 0)
    return t


def test_parse_xml_nfe_extrai_campos_e_bloqueia_doctype():
    parsed = parse_xml_nfe(XML_NFE_EXEMPLO)
    assert parsed["chave_acesso"] == "35261212345678000199550010000001421000001423"
    assert parsed["numero"] == "142"
    assert parsed["fornecedor_cnpj"] == "12345678000199"
    assert len(parsed["itens"]) == 1
    item = parsed["itens"][0]
    assert item["codigo"] == "FLT-001"
    assert item["ean"] == "7891234567890"
    assert item["ncm"] == "84212300"
    assert item["csosn_cst"] == "500"
    assert item["quantidade"] == 2
    assert item["custo_unitario"] == 25.50

    with pytest.raises(HTTPException) as exc:
        parse_xml_nfe(b"<!DOCTYPE foo><root/>")
    assert exc.value.status_code == 400


def test_token_contador_valido_e_invalido():
    emp = str(uuid4())
    with patch.dict("os.environ", {"FISCAL_CONTADOR_SECRET": "segredo-contador-123"}):
        tok, _ = gerar_token_contador(emp, dias_validade=7)
        assert ler_token_contador(tok) == emp
        assert ler_token_contador(tok + "x") is None


def test_estoque_stats_ignora_minimo_alerta_zero():
    stats = estoque_service._stats(
        [
            {"quantidade": 0, "custo": 50.0, "venda": 100.0, "minimo_alerta": 0},
            {"quantidade": 3, "custo": 10.0, "venda": 20.0, "minimo_alerta": 5},
        ]
    )
    assert stats["total_itens"] == 2
    assert stats["estoque_baixo"] == 1


def test_os_historico_nao_expoe_custos_e_grava_autor():
    inserts = []
    fake_sb = MagicMock()

    def _tbl_fn(nome):
        t = _tbl([{"id": 1}])
        if nome == "os_historico":
            def _ins(payload):
                inserts.append(payload)
                return t
            t.insert.side_effect = _ins
        return t

    fake_sb.table.side_effect = _tbl_fn
    with patch.object(os_historico, "supabase", fake_sb):
        os_historico.registrar_historico(
            empresa_id=str(uuid4()),
            os_id=str(uuid4()),
            tipo="ITEM_ADICIONADO",
            descricao="Adicionou 2x Filtro de Óleo.",
            usuario={"id": str(uuid4()), "nome": "Marcos Mecânico"},
        )
    assert len(inserts) == 1
    assert inserts[0]["autor_nome"] == "Marcos Mecânico"
    assert "custo" not in inserts[0]["descricao"].lower()


def test_preview_xml_preserva_preco_venda_quando_peca_ja_existe():
    emp = str(uuid4())
    est_id = str(uuid4())
    fake_sb = MagicMock()

    def _table(name):
        if name == "notas_entrada":
            return _tbl([])
        if name == "configuracoes_empresa":
            return _tbl([{"margem_padrao_pct": 50.0}])
        if name == "estoque":
            return _tbl(
                [
                    {
                        "id": est_id,
                        "nome": "Filtro de Oleo Fram",
                        "codigo": "FLT-001",
                        "ean": "7891234567890",
                        "venda": 79.90,
                        "custo": 20.0,
                        "quantidade": 3,
                        "ncm": "84212300",
                        "categoria": "PECAS",
                    }
                ]
            )
        return _tbl([])

    fake_sb.table.side_effect = _table
    with patch.object(kardex, "supabase", fake_sb):
        prev = kardex.preview_xml_estoque(emp, XML_NFE_EXEMPLO)

    assert prev["ja_importada"] is False
    assert prev["itens"][0]["estoque_id_vinculado"] == est_id
    assert prev["itens"][0]["venda_unitario"] == 79.90


def test_emissao_split_mock_plano_e_lastro():
    emp_id = str(uuid4())
    os_id = str(uuid4())
    cli_id = str(uuid4())
    est_id = str(uuid4())
    nota_id = str(uuid4())

    empresa_row = {"id": emp_id, "cnpj": "12345678000199", "nome_fantasia": "Oficina Teste", "razao_social": "Oficina Teste Ltda"}
    cfg_row = {
        "id": str(uuid4()),
        "empresa_id": emp_id,
        "cep": "06000000",
        "cidade_ibge": "3534401",
        "uf": "SP",
        "certificado_validade": "2027-12-01",
        "certificado_titular": "Oficina Teste",
        "fiscal_ambiente": "HOMOLOGACAO",
    }
    os_row = {
        "id": os_id,
        "numero": 21,
        "empresa_id": emp_id,
        "status": "FINALIZADO",
        "clientes": {
            "id": cli_id,
            "nome": "João Silva",
            "cpf_cnpj": "12345678909",
            "cep": "06000010",
            "logradouro": "Rua A",
            "numero_endereco": "10",
            "bairro": "Centro",
            "cidade_ibge": "3534401",
            "uf": "SP",
        },
        "veiculos": {"modelo": "Gol", "placa": "ABC1D23"},
    }
    itens_os = [
        {"id": str(uuid4()), "tipo": "PECA", "estoque_id": est_id, "nome_item": "Filtro", "quantidade": 1, "venda_unitario": 50.0},
        {"id": str(uuid4()), "tipo": "MAO_OBRA", "estoque_id": None, "nome_item": "Troca", "quantidade": 1, "venda_unitario": 100.0},
    ]

    fake_sb = MagicMock()
    movs_xml = []

    def _table(name):
        if name == "empresas":
            return _tbl([empresa_row])
        if name == "configuracoes_empresa":
            return _tbl([cfg_row])
        if name == "ordens_servico":
            return _tbl([os_row])
        if name == "os_itens":
            return _tbl(itens_os)
        if name == "estoque":
            return _tbl([{"id": est_id, "nome": "Filtro", "ncm": "84212300", "cfop_padrao": "5405", "csosn_cst": "500", "origem": 0, "unidade": "UN", "codigo": "FLT1"}])
        if name == "estoque_movimentacoes":
            return _tbl(movs_xml)
        if name == "notas_fiscais":
            t = _tbl([])
            def _ins(payload):
                r = _tbl([{**payload, "id": nota_id, "created_at": "2026-12-09T18:00:00+00:00"}])
                return r
            t.insert.side_effect = _ins
            return t
        return _tbl([])

    fake_sb.table.side_effect = _table

    with (
        patch.dict("os.environ", {"FISCAL_PROVIDER": "mock"}),
        patch.object(config_service, "supabase", fake_sb),
        patch.object(emissao_service, "supabase", fake_sb),
        patch.object(os_historico, "supabase", fake_sb),
        patch.object(emissao_service, "obter_contexto_limites", return_value=({"plano": "basico"}, {"max_notas_mes": 0, "recursos": {"emissao_nfe": False}})),
    ):
        with pytest.raises(HTTPException) as exc_plano:
            emissao_service.emitir_notas_os(emp_id, os_id, f_schemas.EmitirOSRequest(), {"id": str(uuid4()), "cargo": "DONO", "nome": "Dono"})
        assert exc_plano.value.status_code == 403

    with (
        patch.dict("os.environ", {"FISCAL_PROVIDER": "mock"}),
        patch.object(config_service, "supabase", fake_sb),
        patch.object(emissao_service, "supabase", fake_sb),
        patch.object(os_historico, "supabase", fake_sb),
        patch.object(emissao_service, "obter_contexto_limites", return_value=({"plano": "pro"}, {"max_notas_mes": 50, "recursos": {"emissao_nfe": True}})),
    ):
        # Sem XML no Kardex: bloqueia com 409 até confirmar_sem_lastro=True
        with pytest.raises(HTTPException) as exc_lastro:
            emissao_service.emitir_notas_os(emp_id, os_id, f_schemas.EmitirOSRequest(), {"id": str(uuid4()), "cargo": "DONO", "nome": "Dono"})
        assert exc_lastro.value.status_code == 409

        # Com confirmar_sem_lastro=True: emite NF-e + NFS-e
        res = emissao_service.emitir_notas_os(
            emp_id,
            os_id,
            f_schemas.EmitirOSRequest(emitir_nfe=True, emitir_nfse=True, confirmar_sem_lastro=True),
            {"id": str(uuid4()), "cargo": "DONO", "nome": "Dono"},
        )
        assert res["sucesso"] is True
        assert [n["tipo"] for n in res["notas"]] == ["NFE", "NFSE"]
        assert all(n["status"] == "AUTORIZADA" for n in res["notas"])


def test_exportar_zip_xmls_gera_arquivo_valido():
    fake_sb = MagicMock()
    fake_sb.table.return_value = _tbl(
        [{"id": "n1", "tipo": "NFE", "numero": 101, "xml_conteudo": "<NFe>ok</NFe>"}]
    )
    with patch.object(emissao_service, "supabase", fake_sb):
        raw_zip, nome = emissao_service.exportar_zip_xmls(str(uuid4()), "2026-12")
    assert nome == "notas-fiscais-2026-12.zip"
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        assert zf.namelist() == ["NFE_101.xml"]
        assert zf.read("NFE_101.xml") == b"<NFe>ok</NFe>"


def test_extrair_cep_oficina_cliente_e_ambiente_apenas_master():
    resp = config_service._formatar_resposta_config(
        {"id": str(uuid4()), "cnpj": "12345678000199", "endereco": "Rua Doutor Elcio, 240, Osasco - SP, 06080-100", "inscricao_estadual": "110042490114"},
        {},
    )
    assert resp["cep"] == "06080100"
    assert resp["numero_endereco"] == "240"
    assert resp["inscricao_estadual"] == "110042490114"

    cli = emissao_service._enriquecer_cliente_cadastro(
        {"id": str(uuid4()), "nome": "Carlos", "endereco": "Av Brasil, 55 — CEP 06010-060"}
    )
    assert cli["cep"] == "06010060"
    assert cli["numero_endereco"] == "55"

    # Non-master cannot alter fiscal_ambiente
    fake_sb = MagicMock()
    tbl_cfg = _tbl([{"id": "c1", "empresa_id": "e1", "fiscal_ambiente": "HOMOLOGACAO"}])
    fake_sb.table.side_effect = lambda n: _tbl([{"id": "e1", "cnpj": "12345678000199"}]) if n == "empresas" else tbl_cfg
    with patch.object(config_service, "supabase", fake_sb):
        config_service.atualizar_config_fiscal(
            "e1",
            f_schemas.FiscalConfigUpdate(inscricao_estadual="999", fiscal_ambiente="PRODUCAO"),
            usuario={"cargo": "DONO"},
        )
    upd_payload = tbl_cfg.update.call_args[0][0]
    assert "fiscal_ambiente" not in upd_payload
    assert upd_payload["inscricao_estadual"] == "999"


def test_corvo_provider_headers_envelope_e_webhook():
    import hashlib
    import hmac
    from services.fiscal.corvo import CorvoFiscalProvider

    prov = CorvoFiscalProvider(api_key="corvo_test_abc", webhook_secret="wh_corvo_123")
    assert prov.eh_sandbox is True
    h = prov._headers({"Idempotency-Key": "idem-1"})
    assert h["X-API-Key"] == "corvo_test_abc"
    assert "Authorization" not in h

    chamadas = []

    class _FakeResp:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body
            self.text = str(body)

        def json(self):
            return self._body

    class _FakeCli:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, headers=None, json=None, files=None, data=None):
            chamadas.append((method, url, headers, json, files, data))
            if url.endswith("/v1/invoices") and json and json.get("type") == "nfe":
                return _FakeResp(202, {"data": {"id": "inv-nfe-1", "type": "nfe", "status": "queued"}})
            if url.endswith("/v1/invoices"):
                return _FakeResp(202, {"data": {"id": "inv-nfse-1", "status": "queued"}})
            return _FakeResp(200, {"data": {"id": "inv-nfse-1", "status": "authorized", "nfseNumber": 77, "accessKey": "CHAVE77"}})

    with patch("services.fiscal.corvo.httpx.Client", return_value=_FakeCli()):
        r_nfse = prov.emitir_nfse(
            "comp-1",
            {
                "external_id": "os-1",
                "competence_date": "2026-12-09",
                "customer": {"document": "52998224725", "name": "Maria", "address": {"city": "Osasco", "state": "SP", "city_code": "3534401", "zip_code": "06000000"}},
                "service": {"code": "14.01", "municipality_code": "3534401", "description": "Revisao", "amount": 200.0},
            },
            "idem-nfse",
        )
        r_nfe = prov.emitir_nfe(
            "comp-1",
            {
                "external_id": "os-2",
                "tPag": "17",
                "customer": {"document": "52998224725", "name": "Maria", "address": {"street": "Rua A", "number": "10", "neighborhood": "Centro", "city": "Osasco", "state": "SP", "city_code": "3534401", "zip_code": "06000000"}},
                "items": [{"code": "FLT1", "description": "Filtro", "ncm": "84212300", "cfop": "5405", "unit": "UN", "quantity": 1, "unit_price": 80.0, "csosn": "500"}],
            },
            "idem-nfe",
        )
        r_get = prov.consultar_nota("inv-nfse-1")

    assert r_nfse.provider_doc_id == "inv-nfse-1"
    assert r_nfse.status == "PROCESSANDO"
    assert chamadas[0][3]["service"]["code"] == "140101"
    assert r_nfe.provider_doc_id == "inv-nfe-1"
    assert chamadas[1][3]["type"] == "nfe"
    assert chamadas[1][3]["recipient"]["taxId"] == "52998224725"
    assert chamadas[1][3]["payments"] == [{"tPag": "17", "amount": 80.0}]
    assert r_get.status == "AUTORIZADA"
    assert r_get.numero == 77

    raw = b'{"type":"nfse.invoice.authorized","data":{"invoiceId":"inv-nfse-1"}}'
    sig = hmac.new(b"wh_corvo_123", raw, hashlib.sha256).hexdigest()
    prov.validar_webhook({"X-Corvo-Signature": f"sha256={sig}"}, raw)
    with pytest.raises(HTTPException):
        prov.validar_webhook({"X-Corvo-Signature": "sha256=invalido"}, raw)

    # PJ contribuinte ICMS (indIeDest=1 + IE) vs CPF (padrao 9)
    cust_pj = emissao_service._montar_customer(
        {"cpf_cnpj": "12345678000199", "nome": "Auto Ltda", "indicador_ie": 1, "inscricao_estadual": "110.042.490.114", "cep": "06000000", "cidade_ibge": "3534401", "uf": "SP"}
    )
    assert cust_pj["indIeDest"] == 1
    assert cust_pj["state_registration"] == "110042490114"
    cust_pf = emissao_service._montar_customer(
        {"cpf_cnpj": "52998224725", "nome": "Vinicius", "indicador_ie": 1, "inscricao_estadual": "999", "cep": "06000000", "cidade_ibge": "3534401", "uf": "SP"}
    )
    assert cust_pf["indIeDest"] == 9
    assert cust_pf["state_registration"] is None
    assert "Inscrição Estadual (IE) do cliente" in emissao_service._pendencias_cliente(
        {"cpf_cnpj": "12345678000199", "indicador_ie": 1, "cep": "06000000", "logradouro": "R A", "numero_endereco": "1", "bairro": "B", "cidade_ibge": "3534401", "uf": "SP"}
    )

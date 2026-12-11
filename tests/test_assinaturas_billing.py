"""Testes unitários do módulo de Assinaturas, Planos, Limites e Billing Asaas."""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from core import assinaturas as core_ass
from modules.assinaturas import schemas, service
from services.billing.asaas import AsaasProvider
from services.billing.stripe_provider import StripeProvider


class _Chain:
    def __init__(self, table_name, store):
        self.table_name = table_name
        self.store = store
        self.op = "select"
        self.payload = None
        self.filters = []
        self._limit = None

    def select(self, *_a, **_kw):
        self.op = "select"
        return self

    def insert(self, data):
        self.op = "insert"
        self.payload = data
        return self

    def update(self, data):
        self.op = "update"
        self.payload = data
        return self

    def delete(self):
        self.op = "delete"
        return self

    def eq(self, k, v):
        self.filters.append(("eq", k, v))
        return self

    def in_(self, k, vs):
        self.filters.append(("in", k, set(vs)))
        return self

    def order(self, *_a, **_kw):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        rows = self.store.setdefault(self.table_name, [])
        if self.op == "insert":
            item = {"id": str(uuid4()), **self.payload}
            rows.append(item)
            self.store.setdefault("calls", []).append(("insert", self.table_name, self.payload))
            return SimpleNamespace(data=[item])

        matched = [
            r
            for r in rows
            if all(
                (r.get(k) == v if kind == "eq" else r.get(k) in v)
                for kind, k, v in self.filters
            )
        ]
        if self.op == "update":
            for r in matched:
                r.update(self.payload)
            self.store.setdefault("calls", []).append(("update", self.table_name, self.payload))
            return SimpleNamespace(data=matched)

        if self.op == "delete":
            for r in matched:
                rows.remove(r)
            self.store.setdefault("calls", []).append(("delete", self.table_name, len(matched)))
            return SimpleNamespace(data=matched)

        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=matched)


class _FakeSupa:
    def __init__(self, initial=None):
        self.store = initial or {}

    def table(self, name):
        return _Chain(name, self.store)


def test_resolver_limites_override_e_ilimitado():
    plano = {"max_funcionarios": 5, "max_notas_mes": 0, "recursos": {"emissao_nfe": False, "ponto_gps": True}}
    lim = core_ass.resolver_limites(plano, {"max_funcionarios": None, "recursos": {"emissao_nfe": True}})
    assert lim["max_funcionarios"] is None
    assert lim["max_notas_mes"] == 0
    assert lim["recursos"]["emissao_nfe"] is True
    assert lim["recursos"]["ponto_gps"] is True


def test_calcular_situacao_teste_expirado_vira_aviso():
    ontem = (date.today() - timedelta(days=1)).isoformat()
    amanha = (date.today() + timedelta(days=10)).isoformat()

    exp = core_ass.calcular_situacao_assinatura({"status": "TESTE", "fim": ontem})
    assert exp["teste_expirado"] is True
    assert exp["status_efetivo"] == "ATRASADA"
    assert exp["aviso_inadimplencia"] is True

    ativo = core_ass.calcular_situacao_assinatura({"status": "TESTE", "fim": amanha})
    assert ativo["teste_expirado"] is False
    assert ativo["status_efetivo"] == "TESTE"
    assert ativo["dias_restantes"] == 10


def test_exigir_limite_funcionarios_bloqueia_acima_do_limite(monkeypatch):
    emp_id = str(uuid4())
    fake = _FakeSupa(
        {
            "planos": [{"id": "p1", "slug": "basico", "nome": "Básico", "max_funcionarios": 2}],
            "assinaturas": [{"id": "a1", "empresa_id": emp_id, "plano": "basico", "plano_id": "p1", "limites_override": {}}],
            "usuarios": [
                {"id": "u1", "empresa_id": emp_id, "ativo": True},
                {"id": "u2", "empresa_id": emp_id, "ativo": True},
                {"id": "u3", "empresa_id": emp_id, "ativo": False},
            ],
        }
    )
    monkeypatch.setattr(core_ass, "supabase", fake)

    with pytest.raises(HTTPException) as exc:
        core_ass.exigir_limite_funcionarios(emp_id)
    assert exc.value.status_code == 403
    assert "2 usuários ativos" in exc.value.detail

    # Override ilimitado libera cadastro
    fake.store["assinaturas"][0]["limites_override"] = {"max_funcionarios": None}
    core_ass.exigir_limite_funcionarios(emp_id)


def test_asaas_provider_checkout_e_webhook_sem_boleto(monkeypatch):
    prov = AsaasProvider(api_key="sandbox_key", webhook_token="segredo_wh", env="sandbox")
    chamadas = []

    def fake_request(method, path, *, json=None, params=None):
        chamadas.append((method, path, json, params))
        if method == "GET" and path == "/customers":
            return {"data": [{"id": "cus_123"}]}
        if method == "POST" and path == "/subscriptions":
            return {"id": "sub_456", "status": "ACTIVE"}
        if method == "GET" and path == "/subscriptions/sub_456/payments":
            return {"data": [{"id": "pay_789", "invoiceUrl": "https://sandbox.asaas.com/i/pay_789"}]}
        return {}

    monkeypatch.setattr(prov, "_request", fake_request)
    res = prov.criar_assinatura(
        customer_id="cus_123",
        empresa_id="emp_1",
        plano_nome="PRO",
        valor=129.99,
        ciclo="MENSAL",
        forma_pagamento="PIX",
        primeiro_vencimento="2026-12-10",
    )
    assert res.checkout_url == "https://sandbox.asaas.com/i/pay_789"
    sub_payload = chamadas[0][2]
    assert sub_payload["billingType"] == "PIX"
    assert sub_payload["billingType"] != "BOLETO"

    prov.validar_webhook({"Asaas-Access-Token": "segredo_wh"})
    with pytest.raises(HTTPException) as err:
        prov.validar_webhook({"Asaas-Access-Token": "errado"})
    assert err.value.status_code == 401

    ev = prov.interpretar_evento(
        {
            "event": "PAYMENT_CONFIRMED",
            "payment": {
                "id": "pay_789",
                "subscription": "sub_456",
                "externalReference": "emp_1",
                "value": 129.99,
                "billingType": "PIX",
                "invoiceUrl": "https://sandbox.asaas.com/i/pay_789",
            },
        }
    )
    assert ev.event_type == "PAYMENT_CONFIRMED"
    assert ev.payment_id == "pay_789"
    assert ev.subscription_id == "sub_456"


def test_trocar_plano_upgrade_imediato_e_downgrade_agendado(monkeypatch):
    emp_id = str(uuid4())
    p_basico = {"id": "pb", "slug": "basico", "nome": "Básico", "valor_mensal": 49.99, "valor_anual": 499.90, "ativo": True, "visivel_publico": True}
    p_pro = {"id": "pp", "slug": "pro", "nome": "PRO", "valor_mensal": 129.99, "valor_anual": 1299.90, "ativo": True, "visivel_publico": True}
    fake = _FakeSupa(
        {
            "empresas": [{"id": emp_id, "nome_fantasia": "Oficina Teste", "cnpj": "12345678000190"}],
            "planos": [p_basico, p_pro],
            "assinaturas": [
                {
                    "id": "a1",
                    "empresa_id": emp_id,
                    "plano": "basico",
                    "plano_id": "pb",
                    "plano_proximo_id": None,
                    "status": "ATIVA",
                    "ciclo": "MENSAL",
                    "valor_mensal": 49.99,
                    "gateway_provedor": "asaas",
                    "gateway_subscription_id": "sub_1",
                }
            ],
            "usuarios": [],
            "assinatura_pagamentos": [],
        }
    )
    mock_prov = MagicMock()
    monkeypatch.setattr(service, "supabase", fake)
    monkeypatch.setattr(core_ass, "supabase", fake)
    monkeypatch.setattr(service, "obter_provedor_billing", lambda *_a: mock_prov)

    up = service.trocar_plano(emp_id, schemas.TrocarPlanoRequest(plano_slug="pro", ciclo="MENSAL"))
    assert up["tipo_troca"] == "UPGRADE"
    assert fake.store["assinaturas"][0]["plano"] == "pro"
    assert fake.store["assinaturas"][0]["plano_proximo_id"] is None
    mock_prov.atualizar_assinatura.assert_called_once()

    down = service.trocar_plano(emp_id, schemas.TrocarPlanoRequest(plano_slug="basico", ciclo="MENSAL"))
    assert down["tipo_troca"] == "DOWNGRADE"
    assert fake.store["assinaturas"][0]["plano"] == "pro"
    assert fake.store["assinaturas"][0]["plano_proximo_id"] == "pb"


def test_webhook_idempotente_e_cancelamento_com_alerta(monkeypatch):
    emp_id = str(uuid4())
    p_basico = {"id": "pb", "slug": "basico", "nome": "Básico", "valor_mensal": 49.99, "valor_anual": 499.90, "ativo": True, "visivel_publico": True}
    p_pro = {"id": "pp", "slug": "pro", "nome": "PRO", "valor_mensal": 129.99, "valor_anual": 1299.90, "ativo": True, "visivel_publico": True}
    fake = _FakeSupa(
        {
            "empresas": [{"id": emp_id, "nome_fantasia": "Oficina Alerta", "email": "dono@oficina.test", "telefone": "11999990000"}],
            "planos": [p_basico, p_pro],
            "assinaturas": [
                {
                    "id": "a1",
                    "empresa_id": emp_id,
                    "plano": "pro",
                    "plano_id": "pp",
                    "plano_proximo_id": "pb",
                    "status": "TESTE",
                    "ciclo": "MENSAL",
                    "valor_mensal": 129.99,
                    "fim": (date.today() + timedelta(days=5)).isoformat(),
                    "gateway_provedor": "asaas",
                    "gateway_subscription_id": "sub_wh",
                }
            ],
            "usuarios": [],
            "assinatura_pagamentos": [],
        }
    )
    prov = AsaasProvider(api_key="k", webhook_token="tok_ok", env="sandbox")
    monkeypatch.setattr(prov, "cancelar_assinatura", MagicMock())
    monkeypatch.setattr(service, "supabase", fake)
    monkeypatch.setattr(core_ass, "supabase", fake)
    monkeypatch.setattr(service, "obter_provedor_billing", lambda *_a: prov)

    alertas = []
    monkeypatch.setattr(service, "enviar_alerta_cancelamento", lambda **kw: alertas.append(kw) or True)

    payload_wh = {
        "event": "PAYMENT_CONFIRMED",
        "payment": {
            "id": "pay_idemp_1",
            "subscription": "sub_wh",
            "externalReference": emp_id,
            "value": 129.99,
            "billingType": "PIX",
        },
    }
    r1 = service.processar_webhook_pagamento("asaas", {"asaas-access-token": "tok_ok"}, payload_wh)
    assert r1["ok"] is True
    assert r1["status"] == "ATIVA"
    assert fake.store["assinaturas"][0]["plano"] == "basico"  # aplicou downgrade agendado na renovação

    r2 = service.processar_webhook_pagamento("asaas", {"asaas-access-token": "tok_ok"}, payload_wh)
    assert r2["duplicado"] is True
    assert len(fake.store["assinatura_pagamentos"]) == 1

    canc = service.cancelar_assinatura_oficina(
        emp_id,
        schemas.CancelarAssinaturaRequest(
            motivo_principal="Preço alto para o porte atual",
            submotivo="Uso poucas OS no mês",
            o_que_faltou="Plano intermediário mais enxuto",
            comentario="Vou pausar por 2 meses.",
            aceita_contato=True,
        ),
    )
    assert canc["alerta_enviado"] is True
    assert len(alertas) == 1
    assert alertas[0]["motivo_principal"] == "Preço alto para o porte atual"
    assert fake.store["assinaturas"][0]["cancelamento_agendado"] is True


def test_permissoes_rotas_assinaturas(monkeypatch):
    import main
    from core.security import validar_passaporte

    emp_id = str(uuid4())
    usuario_atual = {"id": "u1", "cargo": "MECANICO", "empresa_id": emp_id, "ativo": True}
    main.app.dependency_overrides[validar_passaporte] = lambda: usuario_atual
    monkeypatch.setattr(service, "obter_assinatura_detalhada", lambda _eid: {"assinatura": {}, "planos_disponiveis": [], "pagamentos": []})
    monkeypatch.setattr(service, "admin_listar_assinaturas", lambda: {"itens": [], "planos": []})

    try:
        cli = TestClient(main.app)
        assert cli.get(f"/api/v1/assinaturas/{emp_id}").status_code == 403
        assert cli.get("/api/v1/admin/assinaturas").status_code == 403

        usuario_atual["cargo"] = "FINANCEIRO"
        assert cli.get(f"/api/v1/assinaturas/{emp_id}").status_code == 200
        assert cli.get("/api/v1/admin/assinaturas").status_code == 403

        usuario_atual["cargo"] = "master"
        assert cli.get("/api/v1/admin/assinaturas").status_code == 200
    finally:
        main.app.dependency_overrides.clear()


def test_stripe_provider_checkout_e_webhook_hmac(monkeypatch):
    import hashlib
    import hmac

    prov = StripeProvider(
        secret_key="sk_test_123",
        webhook_secret="whsec_segredo_teste",
        return_url="http://localhost:5173/?tab=checkout&checkout=sucesso",
    )
    chamadas = []

    def fake_request(method, path, *, data=None, params=None):
        chamadas.append((method, path, data, params))
        if path == "/customers/search":
            return {"data": [{"id": "cus_stripe_1"}]}
        if path == "/prices":
            return {"id": "price_123"}
        if path == "/subscriptions":
            return {
                "id": "sub_stripe_1",
                "latest_invoice": {
                    "id": "in_1",
                    "hosted_invoice_url": "https://invoice.stripe.com/i/1",
                    "confirmation_secret": {"type": "payment_intent", "client_secret": "pi_sub_1_secret_abc"},
                },
            }
        return {}

    monkeypatch.setattr(prov, "_request", fake_request)
    cid = prov.garantir_cliente(
        service.ClienteBilling(empresa_id="emp_1", nome="Oficina Mecanify", cpf_cnpj="12345678000190")
    )
    assert cid == "cus_stripe_1"

    res = prov.criar_assinatura(
        customer_id=cid,
        empresa_id="emp_1",
        plano_nome="PRO",
        valor=129.99,
        ciclo="MENSAL",
        forma_pagamento="CARTAO",
        primeiro_vencimento="2026-12-10",
        plano_slug="pro",
    )
    assert res.client_secret == "pi_sub_1_secret_abc"
    assert res.payment_id == "pi_sub_1"
    assert res.subscription_id == "sub_stripe_1"
    sub_enviado = chamadas[2][2]
    assert sub_enviado["payment_behavior"] == "default_incomplete"
    assert sub_enviado["metadata[plano_slug]"] == "pro"
    assert chamadas[3][1] == "/payment_intents/pi_sub_1"
    assert chamadas[3][2]["metadata[subscription_id]"] == "sub_stripe_1"

    import time
    corpo = b'{"type":"invoice.paid","data":{"object":{"id":"in_1","subscription":"sub_1","amount_paid":12999,"parent":{"subscription_details":{"metadata":{"empresa_id":"emp_1"}}}}}}'
    ts = str(int(time.time()))
    v1 = hmac.new(b"whsec_segredo_teste", f"{ts}.".encode() + corpo, hashlib.sha256).hexdigest()
    prov.validar_webhook({"Stripe-Signature": f"t={ts},v1={v1}"}, corpo)

    with pytest.raises(HTTPException) as err:
        prov.validar_webhook({"Stripe-Signature": f"t={ts},v1=assinatura_invalida"}, corpo)
    assert err.value.status_code == 401

    ev = prov.interpretar_evento(
        {
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": "pi_sub_1",
                    "amount_received": 12999,
                    "payment_method_types": ["pix"],
                    "metadata": {"empresa_id": "emp_1", "subscription_id": "sub_1"},
                }
            },
        }
    )
    assert ev.event_type == "PAYMENT_CONFIRMED"
    assert ev.valor == 129.99
    assert ev.subscription_id == "sub_1"
    assert ev.empresa_id == "emp_1"
    assert ev.forma_pagamento == "PIX"


def test_stripe_checkout_pix_usa_cobranca_avulsa(monkeypatch):
    emp_id = str(uuid4())
    plano_basico = {"id": "pb", "slug": "basico", "nome": "Básico", "valor_mensal": 49.99, "valor_anual": 499.90, "ativo": True, "visivel_publico": True}
    plano_pro = {"id": "pp", "slug": "pro", "nome": "PRO", "valor_mensal": 129.99, "valor_anual": 1299.90, "ativo": True, "visivel_publico": True}
    fake = _FakeSupa(
        {
            "empresas": [{"id": emp_id, "nome_fantasia": "Oficina Teste", "cnpj": "12345678000190"}],
            "planos": [plano_basico, plano_pro],
            "assinaturas": [
                {
                    "id": "a1",
                    "empresa_id": emp_id,
                    "plano": "basico",
                    "plano_id": "pb",
                    "status": "TESTE",
                    "ciclo": "MENSAL",
                    "valor_mensal": 49.99,
                }
            ],
            "assinatura_pagamentos": [],
        }
    )
    prov = StripeProvider(secret_key="sk_test_123", webhook_secret="whsec_123", return_url="http://localhost:5173/?tab=checkout")
    chamadas = []

    def fake_req(method, path, *, data=None, params=None):
        chamadas.append((method, path, data))
        if path == "/customers/search":
            return {"data": [{"id": "cus_pix_1"}]}
        if path == "/payment_intents":
            return {"id": "pi_avista_1", "client_secret": "pi_avista_1_secret"}
        return {}

    monkeypatch.setattr(prov, "_request", fake_req)
    monkeypatch.setattr(service, "supabase", fake)
    monkeypatch.setattr(core_ass, "supabase", fake)
    monkeypatch.setattr(service, "obter_provedor_billing", lambda *_a: prov)

    res = service.iniciar_checkout(
        emp_id,
        schemas.CheckoutAssinaturaRequest(plano_slug="pro", ciclo="MENSAL", forma_pagamento="PIX"),
    )
    assert res["client_secret"] == "pi_avista_1_secret"
    assert res["payment_id"] == "pi_avista_1"
    assert res["subscription_id"] is None
    assert chamadas[-1][1] == "/payment_intents"
    assert chamadas[-1][2]["automatic_payment_methods[enabled]"] == "true"
    assert chamadas[-1][2]["metadata[plano_slug]"] == "pro"
    # Abrir checkout NÃO troca o plano antes de pagar
    assert fake.store["assinaturas"][0]["plano"] == "basico"


def test_plano_teste_2_reais_so_libera_com_flag(monkeypatch):
    emp_id = str(uuid4())
    p_basico = {"id": "pb", "slug": "basico", "nome": "Básico", "valor_mensal": 49.99, "valor_anual": 499.90, "ativo": True, "visivel_publico": True}
    p_teste = {"id": "pt", "slug": "teste", "nome": "Teste R$ 2", "valor_mensal": 2.0, "valor_anual": 2.0, "ativo": True, "visivel_publico": False}
    fake = _FakeSupa(
        {
            "empresas": [{"id": emp_id, "nome_fantasia": "Oficina Teste", "cnpj": "12345678000190"}],
            "planos": [p_basico, p_teste],
            "assinaturas": [{"id": "a1", "empresa_id": emp_id, "plano": "basico", "plano_id": "pb", "status": "TESTE", "ciclo": "MENSAL"}],
            "assinatura_pagamentos": [],
            "usuarios": [],
        }
    )
    monkeypatch.setattr(service, "supabase", fake)
    monkeypatch.setattr(core_ass, "supabase", fake)
    monkeypatch.setattr(service, "listar_planos_catalogo", lambda apenas_publicos=True: [p_basico])
    monkeypatch.setattr(service, "obter_plano_por_slug", lambda slug: p_teste if slug == "teste" else p_basico)

    monkeypatch.delenv("BILLING_PLANO_TESTE", raising=False)
    det_sem = service.obter_assinatura_detalhada(emp_id)
    assert [p["slug"] for p in det_sem["planos_disponiveis"]] == ["basico"]
    with pytest.raises(HTTPException) as err:
        service.iniciar_checkout(emp_id, schemas.CheckoutAssinaturaRequest(plano_slug="teste", ciclo="MENSAL", forma_pagamento="PIX"))
    assert err.value.status_code == 404

    monkeypatch.setenv("BILLING_PLANO_TESTE", "1")
    det_com = service.obter_assinatura_detalhada(emp_id)
    assert [p["slug"] for p in det_com["planos_disponiveis"]] == ["basico", "teste"]


def test_idempotencia_checkout_revoga_pendentes_e_confirma_sessao(monkeypatch):
    emp_id = str(uuid4())
    p_basico = {"id": "pb", "slug": "basico", "nome": "Básico", "valor_mensal": 49.99, "valor_anual": 499.90, "ativo": True, "visivel_publico": True}
    p_pro = {"id": "pp", "slug": "pro", "nome": "PRO", "valor_mensal": 129.99, "valor_anual": 1299.90, "ativo": True, "visivel_publico": True}
    fake = _FakeSupa(
        {
            "empresas": [{"id": emp_id, "nome_fantasia": "Oficina Idemp", "cnpj": "12345678000190"}],
            "planos": [p_basico, p_pro],
            "assinaturas": [
                {
                    "id": "a1",
                    "empresa_id": emp_id,
                    "plano": "basico",
                    "plano_id": "pb",
                    "status": "TESTE",
                    "ciclo": "MENSAL",
                    "valor_mensal": 49.99,
                }
            ],
            "assinatura_pagamentos": [
                {"id": "pg_antigo", "assinatura_id": "a1", "status": "PENDENTE", "gateway_payment_id": "pi_antigo_1", "valor": 129.99}
            ],
            "usuarios": [],
        }
    )
    prov = StripeProvider(secret_key="sk_test_123", webhook_secret="whsec_123", return_url="http://localhost:5173/?tab=checkout")
    canceladas = []

    def fake_req(method, path, *, data=None, params=None):
        if path == "/customers/search":
            return {"data": [{"id": "cus_1"}]}
        if path == "/payment_intents/pi_antigo_1" and method == "GET":
            return {"id": "pi_antigo_1", "status": "requires_payment_method", "metadata": {}}
        if path.endswith("/cancel"):
            canceladas.append(path)
            return {"id": "pi_antigo_1", "status": "canceled"}
        if path == "/prices":
            return {"id": "price_pro_1"}
        if path == "/subscriptions":
            return {
                "id": "sub_novo_2",
                "latest_invoice": {
                    "id": "in_2",
                    "confirmation_secret": {"type": "payment_intent", "client_secret": "pi_novo_2_secret_xyz"},
                },
            }
        if path == "/payment_intents/pi_novo_2/confirm":
            return {
                "id": "pi_novo_2",
                "status": "requires_action",
                "amount": 12999,
                "metadata": {"empresa_id": emp_id, "plano_slug": "pro", "ciclo": "MENSAL", "subscription_id": "sub_novo_2"},
                "next_action": {"type": "boleto_display_details", "boleto_display_details": {"number": "23793...", "pdf": "https://pdf.test/b.pdf"}},
            }
        if path == "/payment_intents/pi_novo_2" and method == "GET":
            return {
                "id": "pi_novo_2",
                "status": "succeeded",
                "amount": 12999,
                "metadata": {"empresa_id": emp_id, "plano_slug": "pro", "ciclo": "MENSAL", "subscription_id": "sub_novo_2"},
                "latest_charge": {"payment_method_details": {"type": "card"}},
            }
        return {}

    monkeypatch.setattr(prov, "_request", fake_req)
    monkeypatch.setattr(service, "supabase", fake)
    monkeypatch.setattr(core_ass, "supabase", fake)
    monkeypatch.setattr(service, "obter_provedor_billing", lambda *_a: prov)

    # Novo checkout expira/cancela pendente antigo e NÃO altera plano antes do pagamento
    res_chk = service.iniciar_checkout(emp_id, schemas.CheckoutAssinaturaRequest(plano_slug="pro", ciclo="MENSAL", forma_pagamento="CARTAO"))
    assert res_chk["payment_id"] == "pi_novo_2"
    assert canceladas == ["/payment_intents/pi_antigo_1/cancel"]
    assert len(fake.store["assinatura_pagamentos"]) == 1
    assert fake.store["assinaturas"][0]["plano"] == "basico"

    # Gerar Boleto mantém o plano anterior (não ativa PRO ainda!)
    r_bol = service.confirmar_pagamento_checkout(emp_id, "pi_novo_2", "ctok_123")
    assert r_bol["status"] == "AGUARDANDO_BOLETO"
    assert fake.store["assinaturas"][0]["plano"] == "basico"
    assert fake.store["assinaturas"][0]["status"] == "TESTE"

    # Quando pagamento confirma (PAGO), ativa o plano PRO e é idempotente
    c1 = service.confirmar_sessao_checkout(emp_id, "pi_novo_2")
    assert c1["status"] == "PAGO"
    assert c1["ja_confirmado"] is False
    assert fake.store["assinaturas"][0]["status"] == "ATIVA"
    assert fake.store["assinaturas"][0]["plano"] == "pro"

    c2 = service.confirmar_sessao_checkout(emp_id, "pi_novo_2")
    assert c2["status"] == "PAGO"
    assert c2["ja_confirmado"] is True

    # Plano já ativo no mesmo ciclo bloqueia checkout duplicado com 409
    with pytest.raises(HTTPException) as err:
        service.iniciar_checkout(emp_id, schemas.CheckoutAssinaturaRequest(plano_slug="pro", ciclo="MENSAL", forma_pagamento="PIX"))
    assert err.value.status_code == 409

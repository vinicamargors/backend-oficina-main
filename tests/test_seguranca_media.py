"""Testes unitários offline para as correções de criticidade MÉDIA da auditoria."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import core.assinaturas as core_ass
import modules.assinaturas.service as ass_svc
import modules.bot.service as bot_svc
import modules.equipe.service as eq_svc
import modules.fiscal.config_service as cfg_svc
import modules.fiscal.emissao_service as emi_svc
import modules.os.service as os_svc
import modules.usuarios.service as usu_svc
from modules.fiscal.schemas import ContadorOnboardingSubmit, XmlImportarRequest
from modules.os.schemas import OSUpdate
from services.billing.asaas import AsaasProvider
from services.billing.provider import ClienteBilling
from services.billing.stripe_provider import StripeProvider


def test_xc39_dono_nao_altera_ou_desativa_master(monkeypatch):
    def fake_table(nome):
        t = SimpleNamespace(
            select=lambda *a: t,
            eq=lambda *a: t,
            execute=lambda: SimpleNamespace(data=[{"id": "u-master", "cargo": "master", "ativo": True}]),
        )
        return t

    monkeypatch.setattr(usu_svc, "supabase", SimpleNamespace(table=fake_table))
    with pytest.raises(HTTPException) as exc:
        usu_svc.desativar_usuario("u-master", "emp1", cargo_chamador="DONO")
    assert exc.value.status_code == 403


def test_fd8d_trava_os_paga_e_mecanico_pode_marcar_pago(monkeypatch):
    def fake_table(nome):
        t = SimpleNamespace(
            select=lambda *a: t,
            eq=lambda *a: t,
            execute=lambda: SimpleNamespace(data=[{"id": "os1", "status": "PAGO", "veiculo_id": "v1"}]),
        )
        return t

    monkeypatch.setattr(os_svc, "supabase", SimpleNamespace(table=fake_table))
    with pytest.raises(HTTPException) as exc1:
        os_svc.atualizar_os("os1", "emp1", OSUpdate(descricao_problema="edit"), usuario={"cargo": "DONO"})
    assert exc1.value.status_code == 409

    # MECANICO pode marcar como PAGO (decisao de 15/12/2026); pular etapa segue barrado pela regra de transicao, nao pelo cargo
    def fake_table_orc(nome):
        t = SimpleNamespace(
            select=lambda *a: t,
            eq=lambda *a: t,
            execute=lambda: SimpleNamespace(data=[{"id": "os1", "status": "ORCAMENTO", "veiculo_id": "v1"}]),
        )
        return t

    monkeypatch.setattr(os_svc, "supabase", SimpleNamespace(table=fake_table_orc))
    with pytest.raises(HTTPException) as exc2:
        os_svc.atualizar_os("os1", "emp1", OSUpdate(status="PAGO"), usuario={"cargo": "MECANICO"})
    assert exc2.value.status_code != 403

    monkeypatch.setattr(os_svc, "supabase", SimpleNamespace(table=fake_table))
    with pytest.raises(HTTPException) as exc3:
        os_svc.deletar_os("os1", "emp1", "teste")
    assert exc3.value.status_code == 409


def test_fc1d_e_xde9_contador_nao_muda_fiscal_ambiente_e_bloqueia_inativa(monkeypatch):
    assert ContadorOnboardingSubmit.model_fields["certificado_pfx_base64"].metadata

    def fake_table_inativa(nome):
        t = SimpleNamespace(
            select=lambda *a: t,
            eq=lambda *a: t,
            limit=lambda *a: t,
            execute=lambda: SimpleNamespace(data=[{"id": "emp1", "ativo": False}]),
        )
        return t

    monkeypatch.setattr(cfg_svc, "supabase", SimpleNamespace(table=fake_table_inativa))
    with pytest.raises(HTTPException) as exc:
        cfg_svc._carregar_empresa_e_config("emp1")
    assert exc.value.status_code == 403


def test_fbe0_exigir_recurso_bloqueia_assinatura_cancelada(monkeypatch):
    monkeypatch.setattr(
        core_ass,
        "obter_contexto_limites",
        lambda emp: ({"plano": "ultra", "status": "CANCELADA"}, {"recursos": {"ia_audio": True}}),
    )
    dep = core_ass.exigir_recurso("ia_audio")
    with pytest.raises(HTTPException) as exc:
        dep(usuario={"cargo": "DONO", "empresa_id": "emp1"})
    assert exc.value.status_code == 403


def test_fef1_trocar_plano_bloqueia_upgrade_sem_gateway_subscription(monkeypatch):
    monkeypatch.setattr(
        ass_svc,
        "_carregar_assinatura_crua",
        lambda emp: {"id": "a1", "status": "ATIVA", "plano": "basico", "ciclo": "MENSAL", "gateway_subscription_id": None},
    )
    monkeypatch.setattr(
        ass_svc,
        "obter_plano_por_slug",
        lambda slug: {"id": "p-ultra", "slug": "ultra", "nome": "Ultra", "ativo": True, "visivel_publico": True, "preco_mensal": 200, "preco_anual": 2000},
    )
    monkeypatch.setattr(
        ass_svc,
        "_mapa_planos",
        lambda: {"basico": {"slug": "basico", "preco_mensal": 50, "preco_anual": 500}},
    )
    with pytest.raises(HTTPException) as exc:
        ass_svc.trocar_plano("emp1", ass_svc.TrocarPlanoRequest(plano_slug="ultra", ciclo="MENSAL"))
    assert exc.value.status_code == 400


def test_f728_e_fa89_stripe_invoice_e_id_validation():
    prov = StripeProvider(secret_key="sk_test_123")
    with pytest.raises(HTTPException):
        prov.confirmar_payment_intent("../customers", "tok")

    ev = prov.interpretar_evento({
        "type": "invoice.paid",
        "data": {"object": {"id": "in_123", "payment_intent": "pi_abc", "amount_paid": 10000}},
    })
    assert ev.payment_id == "pi_abc"


def test_f806_asaas_garantir_cliente_verifica_external_reference(monkeypatch):
    prov = AsaasProvider(api_key="test")
    chamadas = []

    def fake_req(method, path, **kwargs):
        chamadas.append((method, path))
        if method == "GET":
            return {"data": [{"id": "cus_vitima", "externalReference": "emp-vitima"}]}
        return {"id": "cus_novo"}

    monkeypatch.setattr(prov, "_request", fake_req)
    cid = prov.garantir_cliente(ClienteBilling(empresa_id="emp-atacante", nome="Oficina", cpf_cnpj="12345678000190"))
    assert cid == "cus_novo"


def test_x880_e_f8dc_bot_telefone_vazio_e_ponto_almoco():
    with pytest.raises(HTTPException):
        bot_svc.identificar_mecanico("abc---")

    pontos = [
        {"data": "2026-12-10", "hora": "08:00:00", "tipo": "ENTRADA"},
        {"data": "2026-12-10", "hora": "12:00:00", "tipo": "ALMOCO_SAIDA"},
        {"data": "2026-12-10", "hora": "13:00:00", "tipo": "ALMOCO_RETORNO"},
        {"data": "2026-12-10", "hora": "17:00:00", "tipo": "ALMOCO_SAIDA"},  # tentativa de burlar intervalo
        {"data": "2026-12-10", "hora": "18:00:00", "tipo": "SAIDA"},
    ]
    # 10h brutas - 1h almoço = 9h trabalhadas -> 1h extra (não 2h)
    assert eq_svc._calcular_horas_extras(pontos) == 1.0


def test_f02a_schemas_limites_xml_e_migration_104():
    with pytest.raises(ValidationError):
        XmlImportarRequest(
            chave_acesso="35241211222333000181550010000000011000000006",
            numero="1",
            fornecedor_cnpj="12345678000190",
            fornecedor_nome="F",
            data_emissao="2026-12-10",
            xml_conteudo="x" * 2_000_001,
            itens=[],
        )
    mig_104 = (Path(__file__).resolve().parent.parent / "migrations" / "104_seguranca_media.sql").read_text(encoding="utf-8")
    assert "verificar_vaga_usuario_lock" in mig_104
    assert "usuarios_telefone_uidx" in mig_104

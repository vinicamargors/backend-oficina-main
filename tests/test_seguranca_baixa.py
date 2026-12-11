import hashlib
import hmac
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from core import assinaturas as ass_core
from core import security as sec
from modules.bot.schemas import ItemOS
from modules.empresas.schemas import ConfigUpdate
from modules.equipe.schemas import EnviarAvaliacaoRequest
from modules.fiscal import emissao_service
from modules.logs import service as logs_svc
from services import notificacoes as notif_svc
from services.billing.stripe_provider import StripeProvider
from services.fiscal.xml_parser import MAX_XML_BYTES, parse_xml_nfe


def test_f5a0_gravar_plano_atualiza_plano_id(monkeypatch):
    updates = []

    def fake_table(nome):
        if nome == "planos":
            t = SimpleNamespace(
                select=lambda *a: t,
                eq=lambda *a: t,
                limit=lambda *a: t,
                execute=lambda: SimpleNamespace(data=[{"id": "uuid-pro", "slug": "pro"}]),
            )
            return t
        t = SimpleNamespace(
            select=lambda *a: t,
            eq=lambda *a: t,
            update=lambda payload: SimpleNamespace(
                eq=lambda *a: SimpleNamespace(execute=lambda: updates.append(payload))
            ),
            execute=lambda: SimpleNamespace(data=[{"id": "ass-1"}]),
        )
        return t

    monkeypatch.setattr(ass_core, "supabase", SimpleNamespace(table=fake_table))
    ass_core.gravar_plano("emp-1", "pro")
    assert updates == [{"plano": "pro", "plano_id": "uuid-pro"}]


def test_f50c_validar_chave_bot_valida_e_rejeita(monkeypatch):
    monkeypatch.setenv("BOT_API_KEY", "segredo-bot-123")
    sec.validar_chave_bot("segredo-bot-123")
    with pytest.raises(HTTPException) as exc:
        sec.validar_chave_bot("segredo-errado")
    assert exc.value.status_code == 403


def test_fa65_enviar_avaliacao_exige_email_valido():
    with pytest.raises(ValidationError):
        EnviarAvaliacaoRequest(canal="EMAIL", email_destino="a@b.com, c@d.com")
    req = EnviarAvaliacaoRequest(canal="EMAIL", email_destino="cliente@oficina.com.br")
    assert req.email_destino == "cliente@oficina.com.br"


def test_f1f0_verificar_plano_e_cota_falha_fechado_503(monkeypatch):
    monkeypatch.setattr(
        emissao_service,
        "obter_contexto_limites",
        lambda emp: (_ for _ in ()).throw(RuntimeError("supabase fora")),
    )
    with pytest.raises(HTTPException) as exc:
        emissao_service._verificar_plano_e_cota("emp-1", {"cargo": "DONO"})
    assert exc.value.status_code == 503


def test_fec3_item_os_rejeita_qtd_zero_e_valor_negativo():
    with pytest.raises(ValidationError):
        ItemOS(nome_item="Filtro", tipo="PECA", quantidade=0, venda_unitario=10.0)
    with pytest.raises(ValidationError):
        ItemOS(nome_item="Filtro", tipo="PECA", quantidade=1, venda_unitario=-5.0)


def test_f327_logo_b64_rejeita_svg_e_aceita_png():
    with pytest.raises(ValidationError):
        ConfigUpdate(logo_b64="data:image/svg+xml;base64,PHN2Zz4=")
    cfg = ConfigUpdate(logo_b64="data:image/png;base64,iVBORw0KGgo=")
    assert cfg.logo_b64.startswith("data:image/png;base64,")


def test_f688_parse_xml_nfe_rejeita_acima_limite():
    with pytest.raises(HTTPException) as exc:
        parse_xml_nfe(b"<xml/>" + b"a" * MAX_XML_BYTES)
    assert exc.value.status_code == 413


def test_f231_stripe_webhook_rejeita_timestamp_expirado():
    prov = StripeProvider(secret_key="sk_test_1", webhook_secret="whsec_test_1")
    body = b'{"id":"evt_1"}'
    ts_antigo = int(time.time()) - 600
    assinado = f"{ts_antigo}.".encode("utf-8") + body
    sig = hmac.new(b"whsec_test_1", assinado, hashlib.sha256).hexdigest()
    with pytest.raises(HTTPException) as exc:
        prov.validar_webhook({"Stripe-Signature": f"t={ts_antigo},v1={sig}"}, body)
    assert exc.value.status_code == 401


def test_fcfc_exportar_logs_txt_sanitiza_crlf(monkeypatch):
    monkeypatch.setattr(
        logs_svc,
        "listar_logs",
        lambda *a: [
            {
                "criado_em": "2026-12-10T10:00:00",
                "operacao": "DELETE",
                "tabela": "ordens_servico",
                "registro_id": "os-1",
                "dados_antes": {"motivo_exclusao": "erro\n[FAKE] linha forjada"},
            }
        ],
    )
    resp = logs_svc.exportar_logs_txt("emp-1")
    texto = resp.body.decode("utf-8")
    assert "\n[FAKE]" not in texto
    assert "erro [FAKE] linha forjada" in texto


def test_f730_smtp_rejeita_multiplos_destinatarios(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.delenv("BREVO_API_KEY", raising=False)
    ok, canal = notif_svc.enviar_email_avaliacao(
        destino="vitima@teste.com, atacante@evil.com",
        nome_cliente="João",
        nome_oficina="Oficina",
        veiculo="Gol",
        link="https://app.mecanify.com.br/?modo=avaliar&token=x",
    )
    assert ok is False
    assert canal == "email_invalido"

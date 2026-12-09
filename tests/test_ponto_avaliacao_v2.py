from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from core.avaliacao_token import gerar_token
from modules.equipe import schemas as eq_schemas
from modules.equipe import service as eq_service
from modules.usuarios import schemas as usr_schemas
from modules.usuarios import service as usr_service


def _tabela_mock(dados=None):
    tbl = MagicMock()
    for m in ("select", "eq", "is_", "lte", "gte", "order", "limit", "insert", "update", "delete"):
        getattr(tbl, m).return_value = tbl
    tbl.execute.return_value = SimpleNamespace(data=dados if dados is not None else [])
    return tbl


def test_ponto_bloqueado_para_usuario_dispensado():
    dono = {"id": str(uuid4()), "nome": "Vinicius", "cargo": "DONO", "bate_ponto": False}
    payload = eq_schemas.PontoEletronicoCreate(tipo="ENTRADA", latitude=-23.5, longitude=-46.6)
    with pytest.raises(HTTPException) as exc:
        eq_service.registrar_ponto(str(uuid4()), dono, payload)
    assert exc.value.status_code == 403


def test_criar_usuario_define_bate_ponto_por_cargo_e_media_null():
    fake_sb = MagicMock()
    fake_admin = MagicMock()
    fake_admin.auth.admin.create_user.return_value = SimpleNamespace(user=SimpleNamespace(id=str(uuid4())))
    inserido = []

    def _insert(data):
        inserido.append(data)
        tbl = MagicMock()
        tbl.execute.return_value = SimpleNamespace(data=[{**data, "empresa_id": str(uuid4())}])
        return tbl

    fake_sb.table.return_value.insert.side_effect = _insert

    with (
        patch.object(usr_service, "supabase", fake_sb),
        patch.object(usr_service, "supabase_admin", fake_admin),
        patch.object(usr_service, "exigir_limite_funcionarios"),
    ):
        usr_service.criar_usuario(
            usr_schemas.UsuarioCreate(
                nome="Dono Teste",
                email="dono@teste.com",
                cargo="DONO",
                senha="segredo123",
            ),
            str(uuid4()),
        )
        usr_service.criar_usuario(
            usr_schemas.UsuarioCreate(
                nome="Mecanico Teste",
                email="mec@teste.com",
                cargo="MECANICO",
                senha="segredo123",
            ),
            str(uuid4()),
        )

    assert inserido[0]["bate_ponto"] is False
    assert inserido[0]["estrelas_media"] is None
    assert inserido[1]["bate_ponto"] is True
    assert inserido[1]["estrelas_media"] is None


def test_avaliacao_3_categorias_exige_comentario_em_nota_baixa():
    token = gerar_token(str(uuid4()))
    with pytest.raises(ValidationError):
        eq_schemas.AvaliacaoPublicaCreate(
            token=token,
            nota_servico=5,
            nota_atendimento=2,
            nota_prazo=5,
            comentario="",
        )

    ok = eq_schemas.AvaliacaoPublicaCreate(
        token=token,
        nota_servico=5,
        nota_atendimento=2,
        nota_prazo=5,
        comentario="Demorou na recepção",
    )
    assert ok.nota_atendimento == 2

    ok_alta = eq_schemas.AvaliacaoPublicaCreate(
        token=token,
        nota_servico=5,
        nota_atendimento=4,
        nota_prazo=5,
    )
    assert ok_alta.comentario is None


def test_registrar_avaliacao_expirada_retorna_410_e_calcula_media():
    os_id = str(uuid4())
    emp_id = str(uuid4())
    token = gerar_token(os_id)
    expirada = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    os_row = {
        "id": os_id,
        "empresa_id": emp_id,
        "mecanico_responsavel_id": None,
        "avaliacao_enviada_em": expirada,
        "avaliacao_expira_em": expirada,
        "clientes": {"nome": "João"},
        "veiculos": {"modelo": "Onix", "placa": "ABC1D23"},
        "usuarios": None,
    }
    with (
        patch.object(eq_service, "_os_do_token", return_value=os_row),
        pytest.raises(HTTPException) as exc,
    ):
        eq_service.registrar_avaliacao(
            eq_schemas.AvaliacaoPublicaCreate(
                token=token,
                nota_servico=5,
                nota_atendimento=5,
                nota_prazo=4,
            )
        )
    assert exc.value.status_code == 410

    valida = (datetime.now(timezone.utc) + timedelta(days=6)).isoformat()
    os_row["avaliacao_expira_em"] = valida
    fake_sb = MagicMock()
    fake_sb.table.return_value = _tabela_mock(
        [
            {
                "id": str(uuid4()),
                "empresa_id": emp_id,
                "os_id": os_id,
                "cliente_nome": "João",
                "veiculo_modelo": "Onix",
                "veiculo_placa": "ABC1D23",
                "nota": 4.67,
                "nota_servico": 5,
                "nota_atendimento": 5,
                "nota_prazo": 4,
            }
        ]
    )

    with (
        patch.object(eq_service, "_os_do_token", return_value=os_row),
        patch.object(eq_service, "_ja_avaliada", return_value=False),
        patch.object(eq_service, "supabase", fake_sb),
    ):
        res = eq_service.registrar_avaliacao(
            eq_schemas.AvaliacaoPublicaCreate(
                token=token,
                nota_servico=5,
                nota_atendimento=5,
                nota_prazo=4,
            )
        )
    assert res["nota"] == 4.67


def test_envio_manual_marca_os_e_auto_disparo_usa_whatsapp_mock():
    os_id = str(uuid4())
    emp_id = str(uuid4())
    tbl_os = _tabela_mock(
        [
            {
                "id": os_id,
                "empresa_id": emp_id,
                "status": "PAGO",
                "clientes": {"id": str(uuid4()), "nome": "Maria", "telefone": "11999990000", "email": None},
                "veiculos": {"modelo": "Gol", "placa": "XYZ9999"},
                "empresas": {"nome_fantasia": "Oficina Teste"},
            }
        ]
    )
    fake_sb = MagicMock()
    fake_sb.table.return_value = tbl_os

    with (
        patch.dict("os.environ", {"AVALIACAO_SECRET": "segredo-teste-123", "WHATSAPP_MODE": "mock"}),
        patch.object(eq_service, "garantir_da_empresa"),
        patch.object(eq_service, "supabase", fake_sb),
    ):
        res_manual = eq_service.enviar_convite_avaliacao(emp_id, os_id, "WHATSAPP")
        assert res_manual["sucesso"] is True
        assert tbl_os.update.called

        with patch.object(eq_service, "_ja_avaliada", return_value=False):
            res_auto = eq_service.processar_avaliacoes_automaticas()
        assert res_auto["enviadas"] == 1

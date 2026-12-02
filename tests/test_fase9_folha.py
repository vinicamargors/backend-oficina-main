"""Fase 9 — cálculo real de comissões (OS paga no mês) e hora extra (ponto > 8h/dia)."""
from datetime import date
from types import SimpleNamespace

from modules.equipe import service
from modules.equipe.schemas import LancarFolhaInput


class _Tabela:
    def __init__(self, banco, nome):
        self.banco = banco
        self.nome = nome

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def gte(self, *_):
        return self

    def lte(self, *_):
        return self

    def insert(self, dados):
        self.banco.inserido = dados
        return self

    def execute(self):
        if self.banco.inserido is not None and self.nome == "transacoes_financeiras":
            return SimpleNamespace(data=[{"id": "00000000-0000-0000-0000-000000000099"}])
        return SimpleNamespace(data=self.banco.dados.get(self.nome, []))


class _FakeBanco:
    def __init__(self, dados):
        self.dados = dados
        self.inserido = None

    def table(self, nome):
        return _Tabela(self, nome)


MEC_ID = "11111111-1111-1111-1111-111111111111"
ATEND_ID = "22222222-2222-2222-2222-222222222222"


def test_previa_e_lancamento_folha_com_comissao_e_hora_extra(monkeypatch):
    banco = _FakeBanco(
        {
            "usuarios": [
                {
                    "id": MEC_ID,
                    "nome": "Tiago",
                    "cargo": "MECANICO",
                    "salario_base": 3000.0,
                    "vale_transporte": 200.0,
                    "vale_refeicao": 400.0,
                    "comissao_servico_pct": 10.0,
                    "comissao_peca_pct": 5.0,
                    "paga_hora_extra": True,
                    "valor_hora_extra": 40.0,
                },
                {
                    "id": ATEND_ID,
                    "nome": "Carla",
                    "cargo": "ATENDENTE",
                    "salario_base": 2000.0,
                    "vale_transporte": 0.0,
                    "vale_refeicao": 0.0,
                    "comissao_servico_pct": 0.0,
                    "comissao_peca_pct": 0.0,
                    "paga_hora_extra": False,
                    "valor_hora_extra": 50.0,
                },
            ],
            "ordens_servico": [
                # No mês 11/2026 (23:30 BRT de 30/11 = 02:30Z de 01/12) -> entra!
                {
                    "mecanico_responsavel_id": MEC_ID,
                    "total_mao_obra": 1000.0,
                    "total_pecas": 2000.0,
                    "data_fechamento": "2026-12-01T02:30:00Z",
                    "data_abertura": "2026-11-30T10:00:00Z",
                },
                # Outro mês -> não entra
                {
                    "mecanico_responsavel_id": MEC_ID,
                    "total_mao_obra": 5000.0,
                    "total_pecas": 5000.0,
                    "data_fechamento": "2026-10-15T15:00:00Z",
                    "data_abertura": "2026-10-15T10:00:00Z",
                },
            ],
            "pontos_eletronicos": [
                # Dia 01: 08:00 -> 19:00 com 1h de almoço = 10h trabalhadas -> 2h extras
                {"usuario_id": MEC_ID, "data": "2026-11-01", "hora": "08:00:00", "tipo": "ENTRADA"},
                {"usuario_id": MEC_ID, "data": "2026-11-01", "hora": "12:00:00", "tipo": "ALMOCO_SAIDA"},
                {"usuario_id": MEC_ID, "data": "2026-11-01", "hora": "13:00:00", "tipo": "ALMOCO_RETORNO"},
                {"usuario_id": MEC_ID, "data": "2026-11-01", "hora": "19:00:00", "tipo": "SAIDA"},
                # Dia 02: 08:00 -> 16:00 sem almoço registrado = 8h -> 0h extra
                {"usuario_id": MEC_ID, "data": "2026-11-02", "hora": "08:00:00", "tipo": "ENTRADA"},
                {"usuario_id": MEC_ID, "data": "2026-11-02", "hora": "16:00:00", "tipo": "SAIDA"},
                # Atendente não recebe hora extra mesmo com 10h
                {"usuario_id": ATEND_ID, "data": "2026-11-01", "hora": "08:00:00", "tipo": "ENTRADA"},
                {"usuario_id": ATEND_ID, "data": "2026-11-01", "hora": "18:00:00", "tipo": "SAIDA"},
            ],
            "configuracoes_empresa": [{"dia_pagamento_folha": 5}],
        }
    )
    monkeypatch.setattr(service, "supabase", banco)

    previa = service.calcular_previa_folha("emp-1", "11/2026")
    tiago, carla = previa.colaboradores

    assert tiago.comissao_servico == 100.0  # 10% de 1000
    assert tiago.comissao_peca == 100.0     # 5% de 2000
    assert tiago.total_comissoes == 200.0
    assert tiago.horas_extras == 2.0
    assert tiago.valor_horas_extras == 80.0  # 2h * 40
    assert tiago.total_liquido == 3880.0     # 3000 + 200 + 400 + 200 + 80

    assert carla.total_comissoes == 0.0
    assert carla.horas_extras == 0.0
    assert carla.valor_horas_extras == 0.0
    assert carla.total_liquido == 2000.0
    assert previa.valor_total_folha == 5880.0

    res = service.lancar_folha_contas_a_pagar(
        "emp-1",
        LancarFolhaInput(mes_referencia="11/2026", data_vencimento=date(2026, 12, 5), incluir_vales=True),
    )
    assert res.valor_total_folha == 5880.0
    assert banco.inserido["valor"] == 5880.0

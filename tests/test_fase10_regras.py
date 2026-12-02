"""Fase 10 — padronização de placas, custo opcional (None vs 0 gratuito) e margem padrão."""
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from modules.veiculos.service import normalizar_placa
from modules.os import service as os_service
from modules.os.schemas import OSItemCreate
from modules.empresas.schemas import ConfigUpdate


def test_normalizar_placa():
    assert normalizar_placa("abc-1234") == "ABC1234"
    assert normalizar_placa("  fer9b96 ") == "FER9B96"
    with pytest.raises(HTTPException) as e:
        normalizar_placa("QSD7A70B")
    assert e.value.status_code == 422


def test_recalcular_totais_os_ignora_lucro_sem_custo(monkeypatch):
    atualizado = {}

    class _Tabela:
        def __init__(self, nome):
            self.nome = nome
            self.payload = None

        def select(self, *_):
            return self

        def update(self, d):
            self.payload = d
            return self

        def eq(self, *_):
            return self

        def execute(self):
            if self.nome == "os_itens":
                return SimpleNamespace(data=[
                    # Peça sem custo informado (None): faturamento 200, lucro NÃO calculado
                    {"tipo": "PECA", "quantidade": 2, "custo_unitario": None, "venda_unitario": 100.0},
                    # Peça com custo 0 (gratuito): faturamento 50, lucro 50
                    {"tipo": "PECA", "quantidade": 1, "custo_unitario": 0.0, "venda_unitario": 50.0},
                    # Peça com custo 60: faturamento 100, lucro 40
                    {"tipo": "PECA", "quantidade": 1, "custo_unitario": 60.0, "venda_unitario": 100.0},
                    # Mão de obra: faturamento 120, lucro 120
                    {"tipo": "MAO_OBRA", "quantidade": 1, "custo_unitario": None, "venda_unitario": 120.0},
                ])
            atualizado.update(self.payload or {})
            return SimpleNamespace(data=[atualizado])

    monkeypatch.setattr(os_service, "supabase", SimpleNamespace(table=lambda n: _Tabela(n)))
    os_service.recalcular_totais_os("os-1")
    assert atualizado["total_pecas"] == 350.0
    assert atualizado["total_mao_obra"] == 120.0
    assert atualizado["total_geral"] == 470.0
    assert atualizado["lucro_estimado"] == 210.0  # 50 + 40 + 120 (os 200 sem custo ficam fora)


def test_schemas_fase10():
    item = OSItemCreate(tipo="PECA", nome_item="Filtro", custo_unitario=None, venda_unitario=150.0)
    assert item.custo_unitario is None
    cfg = ConfigUpdate(margem_padrao_pct=50.0)
    assert cfg.margem_padrao_pct == 50.0

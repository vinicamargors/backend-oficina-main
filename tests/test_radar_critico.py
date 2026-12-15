from modules.dashboards.service import _critico


def test_minimo_zero_nao_e_critico_como_na_tela_de_estoque():
    assert not _critico({"quantidade": 0, "minimo_alerta": 0})
    assert _critico({"quantidade": 3, "minimo_alerta": 5})
    assert _critico({"quantidade": 5, "minimo_alerta": None})
    assert not _critico({"quantidade": 6, "minimo_alerta": None})

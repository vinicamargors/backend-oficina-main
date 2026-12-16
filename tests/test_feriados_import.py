"""Importador de feriados: normalização da fonte, chave única e nacionais calculados."""
from datetime import date

from scripts.importar_feriados_brasil import gerar_sql, nacionais_calculados, normalizar_registros, pascoa

AMOSTRA = [
    {"id": "1", "data": "01/01/2026", "nome": "Ano Novo", "tipo": "NACIONAL", "uf": "", "codigo_ibge": None},
    {"id": "2", "data": "15/06/2026", "nome": "Aniversário do Acre", "tipo": "ESTADUAL", "uf": "ac", "codigo_ibge": None},
    {"id": "3", "data": "23/01/2026", "nome": "Feriado Municipal", "tipo": "MUNICIPAL", "uf": "AC", "codigo_ibge": 1200013},
    {"id": "4", "data": "28/10/2026", "nome": "Dia do Servidor Público", "tipo": "FACULTATIVO", "uf": "", "codigo_ibge": None},
    {"id": "5", "data": "99/99/2026", "nome": "Data ruim", "tipo": "NACIONAL"},
    {"id": "6", "data": "10/05/2026", "nome": "Dia das Mães", "tipo": "COMEMORATIVA"},
]


def test_normaliza_nacional_estadual_municipal():
    assert normalizar_registros(AMOSTRA) == [
        {"data": "2026-01-01", "ano": 2026, "nome": "Ano Novo", "tipo": "NACIONAL", "uf": "", "codigo_ibge": ""},
        {"data": "2026-06-15", "ano": 2026, "nome": "Aniversário do Acre", "tipo": "ESTADUAL", "uf": "AC", "codigo_ibge": ""},
        {"data": "2026-01-23", "ano": 2026, "nome": "Feriado Municipal", "tipo": "MUNICIPAL", "uf": "AC", "codigo_ibge": "1200013"},
    ]


def test_reimportar_nao_duplica():
    # a chave única do banco é (data, tipo, uf, codigo_ibge): o mesmo registro duas vezes vira uma linha só
    assert len(normalizar_registros(AMOSTRA + AMOSTRA)) == 3
    linhas = normalizar_registros(AMOSTRA)
    assert "ON CONFLICT (data, tipo, uf, codigo_ibge) DO UPDATE" in gerar_sql(linhas)


def test_nome_com_aspas_nao_quebra_o_sql():
    linhas = normalizar_registros([{"data": "01/01/2026", "nome": "Dia d'Água", "tipo": "NACIONAL"}])
    assert "'Dia d''Água'" in gerar_sql(linhas)


def test_nacionais_calculados_batem_com_a_fonte():
    assert pascoa(2026) == date(2026, 4, 5) and pascoa(2027) == date(2027, 3, 28)
    datas = {r["data"]: r["nome"] for r in nacionais_calculados(2027)}
    assert datas["2027-01-01"] == "Ano Novo" and datas["2027-03-26"] == "Sexta-Feira Santa" and len(datas) == 10

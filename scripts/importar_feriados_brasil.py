"""Importa os feriados do Brasil para a tabela `feriados_brasil` (migration 114). Rodar uma vez por ano:

    python -m scripts.importar_feriados_brasil            # ano corrente e os 2 seguintes
    python -m scripts.importar_feriados_brasil 2027 2028  # anos escolhidos

Fonte: github.com/joaopbini/feriados-brasil (JSON por ano). É idempotente (upsert pela chave única) e só o importador
fala com a internet: o sistema lê da tabela. A fonte ainda não publicou todos os anos; para o ano que falta, só os
feriados nacionais entram, calculados aqui (datas fixas + Sexta-Feira Santa), e uma nova rodada completa o resto.
"""
import sys
from datetime import date, datetime, timedelta

import httpx

BASE = "https://raw.githubusercontent.com/joaopbini/feriados-brasil/master/dados/feriados"
TIPOS = ("nacional", "estadual", "municipal")  # "facultativo" é ponto facultativo, não feriado
_ESCOPO = ("data", "tipo", "uf", "codigo_ibge")
_FIXOS = [(1, 1, "Ano Novo"), (21, 4, "Dia de Tiradentes"), (1, 5, "Dia do Trabalho"), (7, 9, "Independência do Brasil"),
          (12, 10, "Nossa Senhora Aparecida"), (2, 11, "Dia de Finados"), (15, 11, "Proclamação da República"),
          (20, 11, "Consciência Negra"), (25, 12, "Natal")]


def normalizar_registros(bruto: list[dict]) -> list[dict]:
    """Registros do JSON da fonte -> linhas da tabela. Descarta facultativos, datas ruins e repetidos."""
    saida: dict[tuple, dict] = {}
    for r in bruto:
        tipo = (r.get("tipo") or "").upper()
        try:
            d = datetime.strptime(r["data"], "%d/%m/%Y").date()
        except (KeyError, ValueError, TypeError):
            continue
        uf = (r.get("uf") or "").upper()
        ibge = str(r.get("codigo_ibge") or "").strip()
        nome = (r.get("nome") or "").strip()
        if not nome or (tipo == "ESTADUAL" and not uf) or (tipo == "MUNICIPAL" and not ibge.isdigit()) or tipo not in {t.upper() for t in TIPOS}:
            continue
        if tipo != "MUNICIPAL":
            ibge = ""
        if tipo == "NACIONAL":
            uf = ""
        linha = {"data": d.isoformat(), "ano": d.year, "nome": nome, "tipo": tipo, "uf": uf, "codigo_ibge": ibge.zfill(7) if ibge else ""}
        saida.setdefault(tuple(linha[c] for c in _ESCOPO), linha)  # a chave única é a mesma do banco
    return list(saida.values())


def pascoa(ano: int) -> date:
    """Algoritmo gregoriano anônimo."""
    a, (b, c) = ano % 19, divmod(ano, 100)
    d, e = divmod(b, 4)
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    mes, dia = divmod(h + l - 7 * ((a + 11 * h + 22 * l) // 451) + 114, 31)
    return date(ano, mes, dia + 1)


def nacionais_calculados(ano: int) -> list[dict]:
    brutos = [{"data": f"{d:02d}/{m:02d}/{ano}", "nome": n, "tipo": "NACIONAL"} for d, m, n in _FIXOS]
    sexta = pascoa(ano) - timedelta(days=2)
    brutos.append({"data": sexta.strftime("%d/%m/%Y"), "nome": "Sexta-Feira Santa", "tipo": "NACIONAL"})
    return normalizar_registros(brutos)


def buscar_registros(anos: list[int], so_municipios: set[str] | None = None) -> list[dict]:
    """Baixa e normaliza. `so_municipios` limita os municipais a esses códigos IBGE (carga parcial)."""
    linhas: list[dict] = []
    with httpx.Client(timeout=60, follow_redirects=True) as http:
        for ano in anos:
            achou_nacional = False
            for tipo in TIPOS:
                resp = http.get(f"{BASE}/{tipo}/json/{ano}.json")
                if resp.status_code == 404:
                    print(f"  {ano} {tipo}: a fonte ainda não publicou")
                    continue
                resp.raise_for_status()
                novos = normalizar_registros(resp.json())
                if tipo == "municipal" and so_municipios is not None:
                    novos = [n for n in novos if n["codigo_ibge"] in so_municipios]
                achou_nacional |= tipo == "nacional"
                linhas += novos
            if not achou_nacional:
                linhas += nacionais_calculados(ano)
    return linhas


def gerar_sql(linhas: list[dict]) -> str:
    """INSERT idempotente, para carregar sem as credenciais do banco (via painel/MCP)."""
    def q(v) -> str:
        return "'" + str(v).replace("'", "''") + "'"
    valores = ",".join(f"({q(r['data'])},{r['ano']},{q(r['nome'])},{q(r['tipo'])},{q(r['uf'])},{q(r['codigo_ibge'])})" for r in linhas)
    return ("INSERT INTO public.feriados_brasil (data, ano, nome, tipo, uf, codigo_ibge) VALUES " + valores +
            " ON CONFLICT (data, tipo, uf, codigo_ibge) DO UPDATE SET nome = EXCLUDED.nome;")


def main(anos: list[int]) -> None:
    from core.database import supabase  # só aqui: importar o módulo não exige credenciais

    linhas = buscar_registros(anos)
    for i in range(0, len(linhas), 1000):
        supabase.table("feriados_brasil").upsert(linhas[i:i + 1000], on_conflict=",".join(_ESCOPO)).execute()
    por_tipo = {t: sum(1 for r in linhas if r["tipo"] == t) for t in ("NACIONAL", "ESTADUAL", "MUNICIPAL")}
    print(f"Importados {len(linhas)} feriados para {anos}: {por_tipo}")


if __name__ == "__main__":
    hoje = date.today().year
    main([int(a) for a in sys.argv[1:]] or [hoje, hoje + 1, hoje + 2])

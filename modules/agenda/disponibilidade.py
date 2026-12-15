"""Conta de vagas da agenda: funções puras, sem banco. Datetimes sempre aware (America/Sao_Paulo)."""
from datetime import date, datetime, time, timedelta
from typing import Literal

from core.tempo import FUSO_BR

Intervalo = tuple[datetime, datetime]
_OCUPAM = {"CHEGADA", "RESERVA"}
_STATUS_ATIVOS = {"CONFIRMADO", "CHEGOU"}


def dia_semana(d: date) -> int:
    """0 = domingo ... 6 = sábado."""
    return (d.weekday() + 1) % 7


def _em(d: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=FUSO_BR)


def _unir(intervalos: list[Intervalo]) -> list[Intervalo]:
    saida: list[Intervalo] = []
    for ini, fim in sorted(intervalos):
        if saida and ini <= saida[-1][1]:
            saida[-1] = (saida[-1][0], max(saida[-1][1], fim))
        else:
            saida.append((ini, fim))
    return saida


def _subtrair(intervalos: list[Intervalo], corte: Intervalo) -> list[Intervalo]:
    saida: list[Intervalo] = []
    for ini, fim in intervalos:
        if corte[1] <= ini or corte[0] >= fim:
            saida.append((ini, fim))
            continue
        if ini < corte[0]:
            saida.append((ini, corte[0]))
        if corte[1] < fim:
            saida.append((corte[1], fim))
    return saida


def janelas_abertas(d: date, grade: dict, eventos: list[dict], feriado: bool, trabalhar_feriados: bool) -> list[Intervalo]:
    g = grade.get(str(dia_semana(d))) or {}
    janelas: list[Intervalo] = []
    if g.get("ativo") and g.get("inicio") and g.get("fim") and not (feriado and not trabalhar_feriados):
        janelas = [(_em(d, g["inicio"]), _em(d, g["fim"]))]
        if g.get("almoco_inicio") and g.get("almoco_fim"):
            janelas = _subtrair(janelas, (_em(d, g["almoco_inicio"]), _em(d, g["almoco_fim"])))
    dia = (_em(d, "00:00"), _em(d + timedelta(days=1), "00:00"))
    for e in eventos:
        if e["tipo"] == "BLOQUEIO" and e["inicio"] < dia[1] and e["fim"] > dia[0]:
            janelas = _subtrair(janelas, (e["inicio"], e["fim"]))
    for e in eventos:
        if e["tipo"] == "ABERTURA" and e["inicio"] < dia[1] and e["fim"] > dia[0]:
            janelas.append((max(e["inicio"], dia[0]), min(e["fim"], dia[1])))
    return _unir(janelas)


def pico_ocupacao(inicio: datetime, fim: datetime, eventos: list[dict]) -> int:
    ativos = [
        e for e in eventos
        if e["tipo"] in _OCUPAM and e["status"] in _STATUS_ATIVOS and e["inicio"] < fim and e["fim"] > inicio
    ]
    # a ocupação só sobe no início de algum evento: basta medir nesses pontos
    pontos = {max(e["inicio"], inicio) for e in ativos}
    return max((sum(1 for e in ativos if e["inicio"] <= p < e["fim"]) for p in pontos), default=0)


def horarios_livres(
    d: date, duracao_min: int, cfg: dict, eventos: list[dict], agora: datetime,
    feriado: bool = False, passo_min: int = 30,
) -> list[str]:
    agora = agora.astimezone(FUSO_BR)
    if d > agora.date() + timedelta(days=cfg["janela_max_dias"]):
        return []
    minimo = agora + timedelta(hours=cfg["antecedencia_min_horas"])
    dur, passo = timedelta(minutes=duracao_min), timedelta(minutes=passo_min)
    zero = _em(d, "00:00")
    livres: list[str] = []
    for ini, fim in janelas_abertas(d, cfg["grade_semanal"], eventos, feriado, cfg["trabalhar_feriados"]):
        t = zero + passo * -(-(ini - zero) // passo)  # primeiro ponto da grade a partir de ini
        while t + dur <= fim:
            if t >= minimo and pico_ocupacao(t, t + dur, eventos) < cfg["vagas"]:
                livres.append(t.strftime("%H:%M"))
            t += passo
    return livres


def avisos_encaixe(inicio: datetime, fim: datetime, cfg: dict, eventos: list[dict], feriado: bool) -> list[str]:
    avisos: list[str] = []
    if pico_ocupacao(inicio, fim, eventos) >= cfg["vagas"]:
        avisos.append("LOTADO")
    janelas = janelas_abertas(inicio.astimezone(FUSO_BR).date(), cfg["grade_semanal"], eventos, feriado, cfg["trabalhar_feriados"])
    if not any(ini <= inicio and fim <= f for ini, f in janelas):
        avisos.append("FECHADO")
    if any(e["tipo"] == "BLOQUEIO" and e["inicio"] < fim and e["fim"] > inicio for e in eventos):
        avisos.append("BLOQUEADO")
    abertura = any(e["tipo"] == "ABERTURA" and e["inicio"] <= inicio and e["fim"] >= fim for e in eventos)
    if feriado and not cfg["trabalhar_feriados"] and not abertura:
        avisos.append("FERIADO")
    return avisos


def status_dia(
    d: date, duracao_min: int, cfg: dict, eventos: list[dict], agora: datetime, feriado: bool,
) -> Literal["LIVRE", "LOTADO", "FECHADO", "FERIADO"]:
    if not janelas_abertas(d, cfg["grade_semanal"], eventos, feriado, cfg["trabalhar_feriados"]):
        return "FERIADO" if feriado else "FECHADO"
    return "LIVRE" if horarios_livres(d, duracao_min, cfg, eventos, agora, feriado) else "LOTADO"

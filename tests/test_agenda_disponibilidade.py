from datetime import date, datetime, timedelta

import pytest

from core.tempo import FUSO_BR
from modules.agenda.disponibilidade import (
    avisos_encaixe, dia_semana, horarios_livres, janelas_abertas, pico_ocupacao, status_dia,
)

SEG, TER, QUA, DOM = date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16), date(2026, 12, 13)
_DIA = {"ativo": True, "inicio": "08:00", "fim": "18:00", "almoco_inicio": "12:00", "almoco_fim": "13:00"}
CFG = {
    "vagas": 4,
    "grade_semanal": {
        "0": {**_DIA, "ativo": False, "almoco_inicio": None, "almoco_fim": None},
        **{str(i): dict(_DIA) for i in range(1, 6)},
        "6": {**_DIA, "fim": "12:00", "almoco_inicio": None, "almoco_fim": None},
    },
    "antecedencia_min_horas": 2,
    "janela_max_dias": 45,
    "trabalhar_feriados": False,
}
AGORA = datetime(2026, 12, 14, 6, 0, tzinfo=FUSO_BR)


def dt(d, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=FUSO_BR)


def ev(tipo, d, ini, fim, status="CONFIRMADO", d_fim=None):
    return {"tipo": tipo, "status": status, "inicio": dt(d, ini), "fim": dt(d_fim or d, fim)}


def livres(d, eventos=(), agora=AGORA, feriado=False, dur=60):
    return horarios_livres(d, dur, CFG, list(eventos), agora, feriado)


def slots(ini, fim):
    """HH:MM de ini a fim (inclusive), de 30 em 30."""
    t, saida = dt(SEG, ini), []
    while t <= dt(SEG, fim):
        saida.append(t.strftime("%H:%M"))
        t += timedelta(minutes=30)
    return saida


def test_dia_semana_domingo_e_zero():
    assert dia_semana(DOM) == 0 and dia_semana(SEG) == 1 and dia_semana(date(2026, 12, 19)) == 6


def test_segunda_padrao_tem_horarios_de_8_a_17_sem_almoco():
    r = livres(SEG)
    assert r[0] == "08:00" and r[-1] == "17:00"
    assert not {"11:30", "12:00", "12:30"} & set(r)
    assert "11:00" in r and "13:00" in r


def test_domingo_fechado():
    assert livres(DOM) == []
    assert status_dia(DOM, 60, CFG, [], AGORA, False) == "FECHADO"


def test_lotado_com_4_chegadas_no_mesmo_horario():
    r = livres(SEG, [ev("CHEGADA", SEG, "09:00", "10:00")] * 4)
    # 08:30 também cai: [08:30, 09:30) encosta nas 4 chegadas
    assert r == ["08:00", "10:00", "10:30", "11:00"] + slots("13:00", "17:00")


def test_reserva_de_varios_dias_ocupa_todos_os_dias():
    evs = [ev("RESERVA", SEG, "08:00", "18:00", d_fim=QUA)] * 4
    assert livres(TER, evs) == []
    assert status_dia(TER, 60, CFG, evs, AGORA, False) == "LOTADO"
    assert pico_ocupacao(dt(TER, "03:00"), dt(TER, "04:00"), evs) == 4


def test_cancelada_nao_ocupa():
    evs = [ev("CHEGADA", SEG, "09:00", "10:00", status="CANCELADO")] * 4
    assert "09:00" in livres(SEG, evs)
    assert pico_ocupacao(dt(SEG, "09:00"), dt(SEG, "10:00"), evs) == 0


def test_bloqueio_de_faixa_remove_so_a_faixa():
    r = livres(SEG, [ev("BLOQUEIO", SEG, "14:00", "16:00")])
    assert r == slots("08:00", "11:00") + ["13:00", "16:00", "16:30", "17:00"]


def test_antecedencia_e_janela():
    agora = dt(SEG, "10:10")
    assert livres(SEG, agora=agora)[0] == "13:00"
    assert livres(SEG + timedelta(days=45), agora=agora) != []
    assert livres(SEG + timedelta(days=46), agora=agora) == []


def test_antecedencia_na_borda():
    assert livres(SEG, agora=dt(SEG, "06:00"))[0] == "08:00"
    assert livres(SEG, agora=dt(SEG, "06:01"))[0] == "08:30"


def test_fechamento_17_30():
    assert livres(SEG)[-1] == "17:00" and "17:30" not in livres(SEG)
    assert livres(SEG, dur=30)[-1] == "17:30"


def test_bloqueio_vence_abertura_em_feriado():
    evs = [ev("ABERTURA", SEG, "08:00", "18:00"), ev("BLOQUEIO", SEG, "14:00", "16:00")]
    # a ABERTURA reabre o almoço; o BLOQUEIO tira 14:00..15:30 mesmo assim
    assert livres(SEG, evs, feriado=True) == slots("08:00", "13:00") + ["16:00", "16:30", "17:00"]


def test_bloqueio_do_dia_inteiro_vence_abertura():
    evs = [ev("ABERTURA", SEG, "08:00", "18:00"), ev("BLOQUEIO", SEG, "00:00", "00:00", d_fim=TER)]
    assert janelas_abertas(SEG, CFG["grade_semanal"], evs, True, False) == []
    assert livres(SEG, evs, feriado=True) == []


def test_hora_com_segundos_na_grade():
    grade = {"1": {**_DIA, "inicio": "08:00:00", "fim": "10:00:00", "almoco_inicio": None, "almoco_fim": None}}
    assert janelas_abertas(SEG, grade, [], False, False) == [(dt(SEG, "08:00"), dt(SEG, "10:00"))]


def test_pico_e_o_maximo_real_e_nao_a_soma():
    dom = date(2026, 12, 20)
    cfg = {**CFG, "vagas": 2}
    evs = [ev("ABERTURA", dom, "09:00", "12:00")] + [
        ev("CHEGADA", dom, a, b) for a, b in [("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00")]
    ]
    assert pico_ocupacao(dt(dom, "09:00"), dt(dom, "12:00"), evs) == 1
    assert horarios_livres(dom, 180, cfg, evs, AGORA) == ["09:00"]


def test_datetime_sem_fuso_levanta_erro():
    ingenuo = datetime(2026, 12, 14, 9, 0)
    with pytest.raises(ValueError):
        horarios_livres(SEG, 60, CFG, [], ingenuo)
    with pytest.raises(ValueError):
        avisos_encaixe(ingenuo, dt(SEG, "10:00"), CFG, [], False)
    with pytest.raises(ValueError):
        avisos_encaixe(dt(SEG, "09:00"), ingenuo, CFG, [], False)


def test_abertura_libera_feriado():
    assert livres(SEG, feriado=True) == []
    assert status_dia(SEG, 60, CFG, [], AGORA, True) == "FERIADO"
    r = livres(SEG, [ev("ABERTURA", SEG, "08:00", "12:00")], feriado=True)
    assert r == ["08:00", "08:30", "09:00", "09:30", "10:00", "10:30", "11:00"]


def test_abertura_libera_dia_inativo():
    assert janelas_abertas(DOM, CFG["grade_semanal"], [ev("ABERTURA", DOM, "09:00", "11:00")], False, False) == [
        (dt(DOM, "09:00"), dt(DOM, "11:00"))
    ]


def test_janelas_da_grade_cortam_almoco():
    assert janelas_abertas(SEG, CFG["grade_semanal"], [], False, False) == [
        (dt(SEG, "08:00"), dt(SEG, "12:00")), (dt(SEG, "13:00"), dt(SEG, "18:00"))
    ]


def test_atendimento_que_encosta_no_almoco_nao_e_oferecido_mas_gera_aviso():
    assert "11:30" not in livres(SEG)
    assert avisos_encaixe(dt(SEG, "11:30"), dt(SEG, "12:30"), CFG, [], False) == ["FECHADO"]


def test_avisos_encaixe():
    quatro = [ev("CHEGADA", SEG, "09:00", "10:00")] * 4
    assert avisos_encaixe(dt(SEG, "09:00"), dt(SEG, "10:00"), CFG, quatro, False) == ["LOTADO"]
    assert avisos_encaixe(dt(DOM, "09:00"), dt(DOM, "10:00"), CFG, [], False) == ["FECHADO"]
    bloq = [ev("BLOQUEIO", SEG, "14:00", "16:00")]
    assert avisos_encaixe(dt(SEG, "14:30"), dt(SEG, "15:30"), CFG, bloq, False) == ["FECHADO", "BLOQUEADO"]
    assert avisos_encaixe(dt(SEG, "14:30"), dt(SEG, "15:30"), CFG, [], False) == []
    assert avisos_encaixe(dt(SEG, "09:00"), dt(SEG, "10:00"), CFG, [], True) == ["FECHADO", "FERIADO"]

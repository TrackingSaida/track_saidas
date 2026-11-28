"""Prazo D+0 / D+1 relativo à data de saída."""
from datetime import date, datetime

from saida_prazo_entrega_pure import (
    agregar_prazo,
    classificar_prazo,
    dia_civil_sp,
    escolher_rota_status,
    estado_d1,
)


def test_dia_civil_sp_naive_e_aware():
    assert dia_civil_sp(datetime(2026, 11, 27, 23, 30)) == date(2026, 11, 27)
    assert dia_civil_sp(date(2026, 11, 27)) == date(2026, 11, 27)
    assert dia_civil_sp(None) is None


def test_classificar_mesmo_dia_e_d1():
    saida = date(2026, 11, 27)
    hoje = date(2026, 11, 28)
    assert classificar_prazo(saida, date(2026, 11, 27), hoje) == "d0"
    assert classificar_prazo(saida, date(2026, 11, 28), hoje) == "d1"
    assert classificar_prazo(saida, date(2026, 11, 29), hoje) == "fora"


def test_classificar_em_aberto_no_dia_e_no_d1():
    saida = date(2026, 11, 27)
    assert classificar_prazo(saida, None, date(2026, 11, 27)) == "em_aberto"
    assert classificar_prazo(saida, None, date(2026, 11, 28)) == "em_aberto"
    assert classificar_prazo(saida, None, date(2026, 11, 29)) == "fora"


def test_estado_d1():
    ref = date(2026, 11, 27)
    assert estado_d1(date(2026, 11, 27), ref) == "em_aberto"
    assert estado_d1(date(2026, 11, 28), ref) == "em_andamento"
    assert estado_d1(date(2026, 11, 29), ref) == "fechado"


def test_agregar_prazo_percentuais():
    pares = [
        (date(2026, 11, 27), date(2026, 11, 27)),
        (date(2026, 11, 27), date(2026, 11, 27)),
        (date(2026, 11, 27), date(2026, 11, 28)),
        (date(2026, 11, 27), None),
    ]
    resumo = agregar_prazo(pares, date(2026, 11, 28), data_referencia=date(2026, 11, 27))
    assert resumo.total == 4
    assert resumo.entregues_d0 == 2
    assert resumo.entregues_d1 == 1
    assert resumo.em_aberto == 1
    assert resumo.pct_d0 == 50.0
    assert resumo.pct_d1 == 25.0
    assert resumo.estado_d1 == "em_andamento"


def test_escolher_rota_status_prioridade():
    assert escolher_rota_status(["finalizada", "ativa"]) == "ativa"
    assert escolher_rota_status(["cancelada", "preparando"]) == "preparando"
    assert escolher_rota_status(["finalizada"]) == "finalizada"
    assert escolher_rota_status([]) == "sem_rota"

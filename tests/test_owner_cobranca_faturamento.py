"""Prazo de faturamento e textos da fatia 3."""
from datetime import date

from owner_cobranca_faturamento_pure import (
    calcular_data_faturamento,
    estado_faturamento,
    normalizar_dias_faturamento,
)


def test_normalizar_dias_faturamento():
    assert normalizar_dias_faturamento(None) is None
    assert normalizar_dias_faturamento(0) == 0
    assert normalizar_dias_faturamento("15") == 15
    assert normalizar_dias_faturamento(365) == 365


def test_dias_faturamento_acima_do_teto():
    import pytest

    with pytest.raises(ValueError):
        normalizar_dias_faturamento(366)


def test_estado_gerado_prevalece():
    assert estado_faturamento(date(2026, 1, 1), date(2026, 2, 1), gerada=True) == "gerado"


def test_quinze_dias_depois_do_fim():
    assert calcular_data_faturamento(date(2026, 10, 15), 15) == date(2026, 10, 30)

"""Contagem leve de pendentes/atraso (Fase 2 — resumo mobile)."""
from datetime import date, datetime

from saida_operacional_pure import contar_pendentes_atraso_operacional


def _ts(dia: int, hora: int = 10) -> datetime:
    return datetime(2026, 11, dia, hora, 0, 0)


def test_separa_hoje_atraso_e_ignora_nulos():
    hoje = date(2026, 11, 30)
    pendentes, atraso = contar_pendentes_atraso_operacional(
        [
            _ts(30, 8),
            _ts(30, 18),
            _ts(29, 9),
            _ts(28, 11),
            None,
        ],
        hoje,
    )
    assert pendentes == 2
    assert atraso == 2


def test_futuro_nao_entra_em_pendentes_nem_atraso():
    hoje = date(2026, 11, 30)
    futuro = datetime(2026, 12, 1, 10, 0, 0)
    pendentes, atraso = contar_pendentes_atraso_operacional([_ts(30), futuro], hoje)
    assert pendentes == 1
    assert atraso == 0


def test_lista_vazia():
    assert contar_pendentes_atraso_operacional([], date(2026, 11, 30)) == (0, 0)

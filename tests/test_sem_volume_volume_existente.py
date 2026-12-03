"""Sem volume não pode sobrescrever base/dia que já tem coleta."""

import os

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from coleta_operacional_service import (
    atualizar_status_execucao,
    base_dia_tem_leitura,
    execucao_tem_quantidade,
    exigir_pode_marcar_sem_volume,
)


def _participante(*, shopee=0, mercado_livre=0, avulso=0, sem_volume=False, status="finalizado"):
    return SimpleNamespace(
        shopee=shopee,
        mercado_livre=mercado_livre,
        avulso=avulso,
        sem_volume=sem_volume,
        status=status,
        atualizado_em=None,
    )


def test_execucao_tem_quantidade_qualquer_participante():
    vazia = SimpleNamespace(participantes=[_participante()])
    com_volume = SimpleNamespace(participantes=[_participante(), _participante(shopee=2)])
    assert execucao_tem_quantidade(vazia) is False
    assert execucao_tem_quantidade(com_volume) is True


def test_atualizar_status_volume_prevalece_sobre_sem_volume():
    execucao = SimpleNamespace(
        participantes=[
            _participante(shopee=3, sem_volume=False),
            _participante(sem_volume=True),
        ],
        status="em_coleta",
        atualizado_em=None,
    )
    atualizar_status_execucao(execucao)
    assert execucao.status == "coletado"


def test_atualizar_status_todos_sem_volume_sem_quantidade():
    execucao = SimpleNamespace(
        participantes=[_participante(sem_volume=True), _participante(sem_volume=True)],
        status="em_coleta",
        atualizado_em=None,
    )
    atualizar_status_execucao(execucao)
    assert execucao.status == "sem_volume"


def test_base_dia_tem_leitura_consulta_saida():
    db = MagicMock()
    db.scalar.return_value = 99
    assert (
        base_dia_tem_leitura(
            db,
            sub_base="SB",
            base_nome="BASE A",
            data_operacao=date(2026, 3, 3),
        )
        is True
    )
    db.scalar.return_value = None
    assert (
        base_dia_tem_leitura(
            db,
            sub_base="SB",
            base_nome="BASE A",
            data_operacao=date(2026, 3, 3),
        )
        is False
    )


def test_exigir_pode_marcar_sem_volume_recusa_quando_ha_quantidade():
    execucao = SimpleNamespace(participantes=[_participante(shopee=1)])
    db = MagicMock()
    db.scalar.return_value = None
    with pytest.raises(HTTPException) as exc:
        exigir_pode_marcar_sem_volume(
            db,
            execucao=execucao,
            base_nome="BASE A",
            sub_base="SB",
            data_operacao=date(2026, 3, 3),
        )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "VOLUME_EXISTENTE"


def test_exigir_pode_marcar_sem_volume_recusa_quando_ha_leitura():
    execucao = SimpleNamespace(participantes=[_participante()])
    db = MagicMock()
    db.scalar.return_value = 10
    with pytest.raises(HTTPException) as exc:
        exigir_pode_marcar_sem_volume(
            db,
            execucao=execucao,
            base_nome="BASE A",
            sub_base="SB",
            data_operacao=date(2026, 3, 3),
        )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "VOLUME_EXISTENTE"


def test_exigir_pode_marcar_sem_volume_permite_base_vazia():
    execucao = SimpleNamespace(participantes=[_participante(status="em_coleta")])
    db = MagicMock()
    db.scalar.return_value = None
    exigir_pode_marcar_sem_volume(
        db,
        execucao=execucao,
        base_nome="BASE A",
        sub_base="SB",
        data_operacao=date(2026, 3, 3),
    )

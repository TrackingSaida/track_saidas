"""resolve_avulso_exige_foto: obrigatória só para motoboy; staff isento."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from types import SimpleNamespace
from unittest.mock import MagicMock

from leitura_manual_auth import resolve_avulso_exige_foto


def test_global_foto_obriga_motoboy_sem_flag_propria():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(default_avulso_exige_foto=True)
    assert resolve_avulso_exige_foto(db, sub_base="RUB_TEST1", motoboy=None, role=4) is True


def test_global_off_motoboy_on():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(default_avulso_exige_foto=False)
    motoboy = SimpleNamespace(avulso_exige_foto=True)
    assert resolve_avulso_exige_foto(db, sub_base="RUB_TEST1", motoboy=motoboy, role=4) is True


def test_global_and_motoboy_off():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(default_avulso_exige_foto=False)
    motoboy = SimpleNamespace(avulso_exige_foto=False)
    assert resolve_avulso_exige_foto(db, sub_base="RUB_TEST1", motoboy=motoboy, role=4) is False


def test_global_on_ignores_motoboy_false():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(default_avulso_exige_foto=True)
    motoboy = SimpleNamespace(avulso_exige_foto=False)
    assert resolve_avulso_exige_foto(db, sub_base="Giro", motoboy=motoboy, role=4) is True


def test_staff_nunca_obrigado_mesmo_com_global():
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(default_avulso_exige_foto=True)
    for role in (0, 1, 2):
        assert (
            resolve_avulso_exige_foto(db, sub_base="RUB_TEST1", motoboy=None, role=role) is False
        )

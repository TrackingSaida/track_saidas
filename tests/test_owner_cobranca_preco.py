"""Edição e remoção de preço da Cobrança de Owners."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from owner_cobranca_service import (
    MSG_PRECO_FECHADO,
    carregar_preco,
    editar_preco,
    religar_vigencias,
    remover_preco,
)


def _preco(**kw):
    base = dict(
        id=1,
        owner_id=10,
        escopo="bases",
        valor=Decimal("0.05"),
        inicio=date(2000, 1, 1),
        fim=None,
        motivo=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_religar_fecha_a_anterior_e_abre_a_ultima():
    antiga = _preco(id=1, inicio=date(2000, 1, 1), fim=date(2026, 11, 19))
    nova = _preco(id=2, inicio=date(2026, 11, 20), fim=None, valor=Decimal("0.13"), escopo="bases")
    religar_vigencias([nova, antiga])
    assert antiga.fim == date(2026, 11, 19)
    assert nova.fim is None


def test_carregar_preco_de_outro_owner_responde_404():
    db = MagicMock()
    db.get.return_value = _preco(owner_id=99)
    with pytest.raises(HTTPException) as exc:
        carregar_preco(db, 10, 1)
    assert exc.value.status_code == 404


def test_editar_valor_sem_fechamento(monkeypatch):
    atual = _preco()
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [atual])
    owner = SimpleNamespace(id_owner=10)
    editado = editar_preco(
        db, owner, 1, valor=Decimal("0.08"), inicio=date(2000, 1, 1), motivo="correção"
    )
    assert editado.valor == Decimal("0.08")
    assert editado.motivo == "correção"
    assert editado.escopo == "bases"


def test_editar_inicio_religa_a_cadeia(monkeypatch):
    antiga = _preco(id=1, inicio=date(2000, 1, 1), fim=date(2026, 11, 19))
    atual = _preco(id=2, inicio=date(2026, 11, 20), fim=None, valor=Decimal("0.10"))
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [atual, antiga])
    owner = SimpleNamespace(id_owner=10)
    editar_preco(db, owner, 2, valor=Decimal("0.10"), inicio=date(2026, 12, 1), motivo=None)
    assert atual.inicio == date(2026, 12, 1)
    assert antiga.fim == date(2026, 11, 30)
    assert atual.fim is None


def test_editar_bloqueia_periodo_fechado(monkeypatch):
    atual = _preco(inicio=date(2026, 11, 20), fim=None)
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = 77
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [atual])
    with pytest.raises(HTTPException) as exc:
        editar_preco(
            db,
            SimpleNamespace(id_owner=10),
            1,
            valor=Decimal("0.20"),
            inicio=date(2026, 11, 20),
            motivo=None,
        )
    assert exc.value.status_code == 409
    assert exc.value.detail == MSG_PRECO_FECHADO
    assert atual.valor == Decimal("0.05")


def test_editar_recusa_inicio_duplicado(monkeypatch):
    antiga = _preco(id=1, inicio=date(2000, 1, 1), fim=date(2026, 11, 19))
    atual = _preco(id=2, inicio=date(2026, 11, 20), fim=None)
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [atual, antiga])
    with pytest.raises(HTTPException) as exc:
        editar_preco(
            db,
            SimpleNamespace(id_owner=10),
            2,
            valor=Decimal("0.10"),
            inicio=date(2000, 1, 1),
            motivo=None,
        )
    assert exc.value.status_code == 409


def test_remover_religa_a_vigencia_anterior(monkeypatch):
    antiga = _preco(id=1, inicio=date(2000, 1, 1), fim=date(2026, 11, 19))
    atual = _preco(id=2, inicio=date(2026, 11, 20), fim=None, escopo="bases")
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None
    restantes = [antiga]

    def _listar(*_a, **_k):
        return list(restantes)

    monkeypatch.setattr("owner_cobranca_service.listar_precos", _listar)
    remover_preco(db, SimpleNamespace(id_owner=10), 2)
    db.delete.assert_called_once_with(atual)
    assert antiga.fim is None


def test_remover_bloqueia_periodo_fechado():
    atual = _preco()
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = 77
    with pytest.raises(HTTPException) as exc:
        remover_preco(db, SimpleNamespace(id_owner=10), 1)
    assert exc.value.status_code == 409
    db.delete.assert_not_called()


def test_editar_bloqueia_novo_intervalo_fechado(monkeypatch):
    atual = _preco(inicio=date(2026, 12, 1), fim=None)
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.side_effect = [None, 77]
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [atual])
    with pytest.raises(HTTPException) as exc:
        editar_preco(
            db,
            SimpleNamespace(id_owner=10),
            1,
            valor=Decimal("0.05"),
            inicio=date(2026, 11, 1),
            motivo=None,
        )
    assert exc.value.status_code == 409
    assert exc.value.detail == MSG_PRECO_FECHADO


def test_remover_ultimo_preco_bases_e_permitido(monkeypatch):
    atual = _preco()
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None
    monkeypatch.setattr("owner_cobranca_service.listar_precos", lambda *_a, **_k: [])
    remover_preco(db, SimpleNamespace(id_owner=10), 1)
    db.delete.assert_called_once_with(atual)


def test_editar_lista_somente_o_mesmo_escopo(monkeypatch):
    atual = _preco(escopo="sellers")
    visto = {}
    db = MagicMock()
    db.get.return_value = atual
    db.scalar.return_value = None

    def _listar(_db, owner_id, escopo=None):
        visto["owner_id"] = owner_id
        visto["escopo"] = escopo
        return [atual]

    monkeypatch.setattr("owner_cobranca_service.listar_precos", _listar)
    editar_preco(
        db, SimpleNamespace(id_owner=10), 1, valor=Decimal("0.20"), inicio=date(2000, 1, 1), motivo=None
    )
    assert visto == {"owner_id": 10, "escopo": "sellers"}
    assert atual.escopo == "sellers"

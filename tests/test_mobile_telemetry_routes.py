"""Validação e allowlist do batch de telemetria mobile (PRD-018) + ator staff."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "pytest-secret-key")

import pytest
from fastapi import HTTPException

from mobile_telemetry_policy import (
    ALLOWED_EVENT_NAMES,
    is_allowed_event_name,
    sanitize_props,
    telemetry_sub_base_allowlist,
)
from mobile_telemetry_routes import (
    TelemetryBatchIn,
    TelemetryEventIn,
    get_current_telemetry_actor,
    post_telemetry_events,
)


def test_eventos_permitidos_incluem_funil_e_device():
    assert "baixa_confirm_tap" in ALLOWED_EVENT_NAMES
    assert "baixa_foto_stage" in ALLOWED_EVENT_NAMES
    assert "outbox_sync_stage" in ALLOWED_EVENT_NAMES
    assert "coleta_finalize_enqueued" in ALLOWED_EVENT_NAMES
    assert "coleta_sync_fail" in ALLOWED_EVENT_NAMES
    assert "device_snapshot" in ALLOWED_EVENT_NAMES


def test_is_allowed_event_name():
    assert is_allowed_event_name("baixa_confirm_tap")
    assert is_allowed_event_name("baixa_foto_stage")
    assert is_allowed_event_name("coleta_finalize_enqueued")
    assert not is_allowed_event_name("hack_event")


def test_sanitize_props_so_whitelist():
    props = sanitize_props(
        {
            "kind": "entregue",
            "secret": "x",
            "photo_count": 2,
            "attempt_id": "foto_abc",
            "source": "camera",
            "bytes_in": 1200000,
            "bytes_out": 180000,
            "skipped_resize": False,
            "timeout_ms": 25000,
            "base_id": 42,
        }
    )
    assert props == {
        "kind": "entregue",
        "photo_count": 2,
        "attempt_id": "foto_abc",
        "source": "camera",
        "bytes_in": 1200000,
        "bytes_out": 180000,
        "skipped_resize": False,
        "timeout_ms": 25000,
        "base_id": 42,
    }
    assert sanitize_props({"secret": 1}) is None


def test_allowlist_padrao_gg_flex_jcm_elaia(monkeypatch):
    monkeypatch.delenv("MOBILE_TELEMETRY_SUB_BASES", raising=False)
    assert telemetry_sub_base_allowlist() == {"GG FLEX", "JCM EXPRESS", "Elaia"}


def test_allowlist_env(monkeypatch):
    monkeypatch.setenv("MOBILE_TELEMETRY_SUB_BASES", "GG FLEX, Outra Base")
    assert telemetry_sub_base_allowlist() == {"GG FLEX", "Outra Base"}


def _actor(**kwargs):
    defaults = {
        "id": 10,
        "role": 2,
        "sub_base": "GG FLEX",
        "coletador": False,
        "motoboy_id": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_telemetry_actor_aceita_admin_com_sub_base(monkeypatch):
    user = _actor(role=2, sub_base="GG FLEX")
    db = MagicMock()
    out = get_current_telemetry_actor(user=user, db=db)
    assert out is user


def test_telemetry_actor_aceita_coletador_sem_role_staff(monkeypatch):
    user = _actor(role=None, coletador=True, sub_base="GG FLEX")
    db = MagicMock()
    out = get_current_telemetry_actor(user=user, db=db)
    assert out is user


def test_telemetry_actor_rejeita_sem_papel(monkeypatch):
    user = _actor(role=None, coletador=False, sub_base="GG FLEX")
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        get_current_telemetry_actor(user=user, db=db)
    assert exc.value.status_code == 403


def test_telemetry_actor_staff_exige_sub_base(monkeypatch):
    user = _actor(role=1, sub_base="")
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        get_current_telemetry_actor(user=user, db=db)
    assert exc.value.status_code == 400


def test_telemetry_actor_motoboy_delega_ensure(monkeypatch):
    user = _actor(role=4, motoboy_id=99, sub_base="GG FLEX")
    db = MagicMock()
    ensured = _actor(role=4, motoboy_id=99, sub_base="GG FLEX", id=10)

    def _fake_ensure(_db, _user):
        return ensured

    monkeypatch.setattr(
        "mobile_telemetry_routes.ensure_motoboy_session",
        _fake_ensure,
    )
    out = get_current_telemetry_actor(user=user, db=db)
    assert out is ensured


def _batch_coleta() -> TelemetryBatchIn:
    return TelemetryBatchIn(
        events=[
            TelemetryEventIn(
                event_name="coleta_finalize_enqueued",
                props={"kind": "coleta_finalizar", "base_id": 7, "source": "coletado"},
            )
        ]
    )


def test_post_telemetry_staff_grava_user_id(monkeypatch):
    monkeypatch.delenv("MOBILE_TELEMETRY_SUB_BASES", raising=False)
    db = MagicMock()
    db.scalar.return_value = 55
    staff = _actor(role=2, id=10, sub_base="GG FLEX", motoboy_id=None)

    out = post_telemetry_events(
        payload=_batch_coleta(),
        db=db,
        current_user=staff,
    )
    assert out.accepted == 1
    assert out.skipped == 0
    db.add_all.assert_called_once()
    rows = db.add_all.call_args[0][0]
    assert len(rows) == 1
    row = rows[0]
    assert row.user_id == 10
    assert row.motoboy_id is None
    assert row.sub_base == "GG FLEX"
    assert row.owner_id == 55
    assert row.event_name == "coleta_finalize_enqueued"
    db.commit.assert_called_once()


def test_post_telemetry_motoboy_grava_motoboy_id(monkeypatch):
    monkeypatch.delenv("MOBILE_TELEMETRY_SUB_BASES", raising=False)
    db = MagicMock()
    db.scalar.return_value = 55
    motoboy = _actor(role=4, id=10, motoboy_id=99, sub_base="GG FLEX")

    out = post_telemetry_events(
        payload=_batch_coleta(),
        db=db,
        current_user=motoboy,
    )
    assert out.accepted == 1
    rows = db.add_all.call_args[0][0]
    row = rows[0]
    assert row.motoboy_id == 99
    assert row.user_id is None
    db.commit.assert_called_once()


def test_jwt_claims_e_user_hidratam_coletador():
    import auth as auth_mod

    user = SimpleNamespace(
        id=3,
        username="coleta1",
        email="c@x.com",
        contato=None,
        role=2,
        sub_base="GG FLEX",
        coletador=True,
        must_change_password=False,
    )
    owner = SimpleNamespace(
        sub_base="GG FLEX",
        ignorar_coleta=False,
        ativo=True,
        modo_operacao="codigo",
        valor=0,
        entrada_obrigatoria_habilitada=False,
        conferencia_saida_habilitada=False,
        confirmacao_saida_sessoes_habilitada=False,
        bloquear_saida_sem_coleta=False,
        default_avulso_exige_foto=False,
        tipo_owner="subbase",
    )
    claims = auth_mod._claims(user, owner)
    assert claims["coletador"] is True
    hydrated = auth_mod._user_from_claims(claims)
    assert hydrated.coletador is True
    actor = get_current_telemetry_actor(user=hydrated, db=MagicMock())
    assert actor is hydrated

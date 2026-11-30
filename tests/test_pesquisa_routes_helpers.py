"""Helpers e regras de acesso da pesquisa (sem DB)."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import pesquisa_routes as routes


def test_require_root_aceita_role_0():
    routes._require_root(SimpleNamespace(role=0))


def test_require_root_recusa_admin_base():
    with pytest.raises(HTTPException) as ei:
        routes._require_root(SimpleNamespace(role=1))
    assert ei.value.status_code == 403


def test_perfil_or_404():
    assert routes._perfil_or_404("Admin") == "admin"
    with pytest.raises(HTTPException) as ei:
        routes._perfil_or_404("seller")
    assert ei.value.status_code == 404


def test_hash_token_estavel():
    a = routes._hash_token("abc")
    b = routes._hash_token("abc")
    c = routes._hash_token("xyz")
    assert a == b
    assert a != c
    assert len(a) == 64

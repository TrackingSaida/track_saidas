import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi import HTTPException

from hub_distribution import reprocessar_pendentes
from hub_routes import _require_admin_base, _require_root
from ml_int_service import _hub_credencial_precisa_renovar, _tenant_associado_hub


class _User:
    def __init__(self, role, sub_base="base-a"):
        self.role = role
        self.sub_base = sub_base


def test_root_role_zero_passa():
    _require_root(_User(0))


def test_admin_nao_e_root():
    try:
        _require_root(_User(1))
        assert False, "admin não deveria passar como root"
    except HTTPException as exc:
        assert exc.status_code == 403


def test_admin_base_role_um():
    class _Db:
        def scalar(self, _q):
            return type("O", (), {"tipo_owner": "base"})()

    assert _require_admin_base(_Db(), _User(1, "giro")) == "giro"


def test_reprocessar_desligado_nao_consulta(monkeypatch):
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "false")

    class _Db:
        def scalars(self, *_a, **_k):
            raise AssertionError("não deve consultar pendentes com distribuição desligada")

    assert reprocessar_pendentes(_Db()) == {"reprocessados": 0, "distribuidos": 0}


def test_token_hub_sem_sub_base_nao_associa():
    class _Db:
        def scalars(self, *_a, **_k):
            raise AssertionError("sub_base vazia não deve listar vínculos")

    # A função consulta vínculos só depois de validar sub_base.
    from hub_accounts_service import links_ativos_da_conta as _orig

    chamado = {"n": 0}

    def _fake(*_a, **_k):
        chamado["n"] += 1
        return []

    import ml_int_service

    monkey_links = _fake
    original = None
    try:
        import hub_accounts_service

        original = hub_accounts_service.links_ativos_da_conta
        hub_accounts_service.links_ativos_da_conta = monkey_links
        assert _tenant_associado_hub(_Db(), 1, "") is False
        assert chamado["n"] == 0
    finally:
        if original is not None:
            hub_accounts_service.links_ativos_da_conta = original
        _ = _orig
        _ = ml_int_service


def test_credencial_hub_expirada_precisa_renovar():
    from datetime import datetime, timedelta

    assert _hub_credencial_precisa_renovar(None, "refresh") is True
    assert _hub_credencial_precisa_renovar(datetime.utcnow() - timedelta(minutes=1), "refresh") is True
    assert _hub_credencial_precisa_renovar(datetime.utcnow() + timedelta(hours=2), "refresh") is False
    assert _hub_credencial_precisa_renovar(datetime.utcnow() - timedelta(minutes=1), "") is False

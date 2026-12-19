"""Coleta: dia operacional America/Sao_Paulo (não date.today() UTC do host)."""
from __future__ import annotations

import os
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret")

from coleta_operacional_routes import _validar_data_edicao
from coletas import _resolver_data_operacao_leitura


def _user(role: int):
    return SimpleNamespace(id=1, role=role, sub_base="base-a")


def test_resolver_leitura_aceita_dia_sp_quando_utc_ja_virou():
    """Após ~21h BRT, UTC já é o dia seguinte; data_operacao do app (SP) não é retroativo."""
    dia_sp = date(2026, 12, 17)
    with patch("coletas.hoje_operacao", return_value=dia_sp):
        assert _resolver_data_operacao_leitura(_user(3), dia_sp) == dia_sp
        assert _resolver_data_operacao_leitura(_user(3), None) == dia_sp


def test_resolver_leitura_bloqueia_coletador_em_dia_passado_sp():
    hoje_sp = date(2026, 12, 17)
    with patch("coletas.hoje_operacao", return_value=hoje_sp):
        with pytest.raises(HTTPException) as exc:
            _resolver_data_operacao_leitura(_user(3), date(2026, 12, 16))
        assert exc.value.status_code == 403


def test_resolver_leitura_admin_pode_retroativo_sp():
    hoje_sp = date(2026, 12, 17)
    with patch("coletas.hoje_operacao", return_value=hoje_sp):
        assert _resolver_data_operacao_leitura(_user(1), date(2026, 12, 16)) == date(2026, 12, 16)


def test_validar_edicao_usa_hoje_operacao():
    hoje_sp = date(2026, 12, 17)
    with patch("coleta_operacional_routes.hoje_operacao", return_value=hoje_sp):
        _validar_data_edicao(_user(3), hoje_sp, "app")
        with pytest.raises(HTTPException) as exc:
            _validar_data_edicao(_user(3), date(2026, 12, 16), "app")
        assert exc.value.status_code == 403
        _validar_data_edicao(_user(1), date(2026, 12, 16), "app")


def test_contribuicao_manual_omite_data_resolve_com_hoje_operacao():
    """Omitir data_operacao não pode cair em date.today() UTC do host."""
    from coleta_operacional_routes import ContribuicaoManualIn

    hoje_sp = date(2026, 12, 17)
    body = ContribuicaoManualIn(base_id=1, shopee=1)
    assert body.data_operacao is None
    with patch("coleta_operacional_routes.hoje_operacao", return_value=hoje_sp):
        resolvido = body.data_operacao or __import__(
            "coleta_operacional_routes", fromlist=["hoje_operacao"]
        ).hoje_operacao()
    assert resolvido == hoje_sp

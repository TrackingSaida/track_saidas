"""Callback de produção resolve state sc1. para a sub_base do convite."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from oauth_state_owner import (
    eh_state_onboarding,
    nome_operacao_exibivel,
    resolver_sub_base_do_state,
)

ROOT = Path(__file__).resolve().parents[1]


def _html_sucesso() -> Path:
    for base in Path(__file__).resolve().parents:
        candidato = base / "track_saidas_html" / "Master" / "src" / "autenticacao-sucesso.html"
        if candidato.is_file():
            return candidato
    raise FileNotFoundError("autenticacao-sucesso.html")


class _Db:
    def __init__(self, uso=None, convite=None):
        self.uso = uso
        self.convite = convite

    def scalar(self, stmt):
        sql = " ".join(str(stmt.compile(compile_kwargs={"literal_binds": True})).lower().split())
        if "from seller_convite_uso" in sql:
            return self.uso
        if "from seller_convite" in sql:
            return self.convite
        return None

    def get(self, _model, convite_id):
        if self.convite is not None and int(self.convite.id) == int(convite_id):
            return self.convite
        return None


def test_state_sc1_nao_e_nome_de_operacao():
    state = "sc1.HwFvLNMX759jNxagmfgpMVVfhu3j9-Oo"
    assert eh_state_onboarding(state)
    assert not eh_state_onboarding("RUB_TEST1")
    assert nome_operacao_exibivel(state) is None
    assert nome_operacao_exibivel("Rotevo Tecnologia") == "Rotevo Tecnologia"


def test_resolve_sc1_para_sub_base_do_convite():
    state = "sc1.HwFvLNMX759jNxagmfgpMVVfhu3j9-Oo"
    uso = SimpleNamespace(convite_id=1, sub_base="RUB_TEST1", oauth_state=state)
    convite = SimpleNamespace(
        id=1,
        sub_base="RUB_TEST1",
        ativo=True,
        expira_em=datetime.utcnow() + timedelta(days=1),
        oauth_state=state,
    )
    assert resolver_sub_base_do_state(_Db(uso, convite), state) == "RUB_TEST1"


def test_sc1_sem_convite_e_recusado():
    with pytest.raises(ValueError):
        resolver_sub_base_do_state(_Db(), "sc1.sem-convite")


def test_state_comum_nao_passa_pelo_convite():
    assert resolver_sub_base_do_state(_Db(), "RUB_TEST1") is None


def test_callback_resolve_sc1_antes_de_gravar():
    ml = (ROOT / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    html = _html_sucesso().read_text(encoding="utf-8")
    callback_ml = ml[ml.find("def ml_int_callback"):]
    callback_shopee = shopee[shopee.find("def shopee_callback"):]
    assert "resolver_state_onboarding" in callback_ml
    assert callback_ml.find("resolver_state_onboarding") < callback_ml.find("exchange_code_for_token(code")
    assert callback_ml.find("resolver_state_onboarding") < callback_ml.find("_upsert_ml_conexao(")
    assert 'if not (sub_base_value or "").strip()' in callback_ml
    assert callback_ml.find('if not (sub_base_value or "").strip()') < callback_ml.find("exchange_code_for_token(code")
    assert 'if not (sub_base_val or "").strip()' in callback_shopee
    assert callback_shopee.find('if not (sub_base_val or "").strip()') < callback_shopee.find('path = "/api/v2/auth/token/get"')
    assert "resolver_state_onboarding" in callback_shopee
    assert callback_shopee.find("resolver_state_onboarding") < callback_shopee.find('path = "/api/v2/auth/token/get"')
    assert 'nome.indexOf("sc1.") === 0' in html
    assert "decodeURIComponent(subBase)" not in html

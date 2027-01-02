"""Callback de produção devolve o onboarding e vincula a loja da operação."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from seller_onboarding_oauth import (
    OnboardingOAuth,
    origem_retorno_segura,
    url_retorno_invalido,
    url_retorno_onboarding,
    url_sucesso_onboarding,
)

ROOT = Path(__file__).resolve().parents[1]


def test_origem_homol_e_aceita_e_origem_externa_e_recusada():
    assert origem_retorno_segura("https://rotevo-web-homol.onrender.com/") == (
        "https://rotevo-web-homol.onrender.com"
    )
    assert origem_retorno_segura("https://evil.example") is None
    assert origem_retorno_segura("https://rotevo-web-homol.onrender.com/onboarding-seller.html") is None


def test_retorno_usa_frontend_gravado_e_uso_token():
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(
            uso_token="uso-fluxo",
            retorno_origem="https://rotevo-web-homol.onrender.com",
        ),
        sub_base="RUB_TEST1",
        id_base=0,
        token="convite",
    )
    url = url_retorno_onboarding(ctx, ml="ok", ja="1")
    assert url.startswith("https://rotevo-web-homol.onrender.com/onboarding-seller.html?")
    assert "c=convite" in url
    assert "u=uso-fluxo" in url
    assert "ml=ok" in url
    assert "ja=1" in url
    assert "sc1." not in url


def test_retorno_sem_origem_gravada_usa_frontend_seguro(monkeypatch):
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://rotevo-web-homol.onrender.com")
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(uso_token="uso-fluxo", retorno_origem=None),
        sub_base="RUB_TEST1",
        id_base=0,
        token="convite",
    )
    url = url_retorno_onboarding(ctx, ml="ok")
    assert url.startswith("https://rotevo-web-homol.onrender.com/onboarding-seller.html?")
    assert "c=convite" in url
    assert "u=uso-fluxo" in url
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://evil.example")
    try:
        url_retorno_onboarding(ctx, ml="ok")
    except ValueError:
        return
    raise AssertionError("retorno sem origem segura deveria ser recusado")


def test_callback_onboarding_vincula_e_volta_ao_wizard():
    ml = (ROOT / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    callback_ml = ml[ml.find("def ml_int_callback") :]
    callback_shopee = shopee[shopee.find("def shopee_callback") :]
    assert "resolver_state_onboarding" in callback_ml
    assert callback_ml.find("resolver_state_onboarding") < callback_ml.find("exchange_code_for_token(code")
    assert "vincular_ml_onboarding" in callback_ml
    assert "url_sucesso_onboarding" in callback_ml
    assert "url_retorno_onboarding" in callback_ml
    assert 'params_sucesso["ja"] = "1"' in callback_ml
    assert "resolver_state_onboarding" in callback_shopee
    assert callback_shopee.find("resolver_state_onboarding") < callback_shopee.find(
        'path = "/api/v2/auth/token/get"'
    )
    assert "vincular_shopee_onboarding" in callback_shopee
    assert "url_sucesso_onboarding" in callback_shopee
    assert "url_retorno_onboarding" in callback_shopee
    sucesso_comum = callback_ml[callback_ml.find("def success_url") :]
    assert "autenticacao-sucesso.html" in ml
    assert "return RedirectResponse(url=success_url())" in sucesso_comum
    bind = (ROOT / "seller_onboarding_bind.py").read_text(encoding="utf-8")
    assert 'startswith("sc1.")' in bind
    assert 'if not (sub_base_value or "").strip()' in callback_ml
    assert "onboarding_ctx is not None and sub_base_value and cobertura_conflita_ml" in callback_ml
    assert "if not vinculado:" in callback_ml
    assert "db.rollback()" in callback_ml
    assert "not conexao_ja_existia" in callback_ml
    assert "registrar_oauth_ml" in callback_ml
    assert 'detalhe.get("areas")' in callback_ml
    assert "areas=areas" in callback_ml
    assert 'if not (sub_base_val or "").strip()' in callback_shopee
    assert 'onboarding_ctx is not None and (sub_base_val or "") and cobertura_conflita_shopee' in callback_shopee
    assert "if not vinculado:" in callback_shopee
    assert "db.rollback()" in callback_shopee
    assert "existente is None" in callback_shopee
    assert 'detalhe.get("areas")' in callback_shopee


def test_retorno_invalido_nao_usa_origem_fora_da_lista(monkeypatch):
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://evil.example")
    url = url_retorno_invalido(SimpleNamespace(scalar=lambda _stmt: None, get=lambda *_a: None), "sc1.sem-origem")
    assert url.startswith("https://rotevo-web-homol.onrender.com/onboarding-seller.html?")
    assert "erro=link" in url
    assert "evil.example" not in url


def test_sucesso_onboarding_leva_continuar_e_recusa_origem_ausente():
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(
            uso_token="uso-fluxo",
            retorno_origem="https://rotevo-web-homol.onrender.com",
        ),
        sub_base="RUB_TEST1",
        id_base=0,
        token="convite",
    )
    url = url_sucesso_onboarding(
        ctx,
        "https://rotevo-app.com.br/autenticacao-sucesso.html",
        ml="ok",
        ja="1",
    )
    assert url.startswith("https://rotevo-app.com.br/autenticacao-sucesso.html?")
    assert "continuar=1" in url
    assert "retorno=https%3A%2F%2Frotevo-web-homol.onrender.com" in url
    assert "c=convite" in url
    assert "u=uso-fluxo" in url
    assert "ml=ok" in url
    assert "ja=1" in url
    ctx_sem_origem = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(uso_token="uso-fluxo", retorno_origem="https://evil.example"),
        sub_base="RUB_TEST1",
        id_base=0,
        token="convite",
    )
    try:
        url_sucesso_onboarding(ctx_sem_origem, "https://rotevo-app.com.br/autenticacao-sucesso.html", ml="ok")
    except ValueError:
        return
    raise AssertionError("origem externa deveria ser recusada")


def test_conflito_informa_loja_e_areas():
    from seller_onboarding_bind import detalhe_conflito_loja

    class Db:
        def scalars(self, _stmt):
            return self

        def all(self):
            return []

    detalhe = detalhe_conflito_loja(Db(), "RUB_TEST1", canal="ml", canal_id=1, nickname="ANDREEYCESAR")
    assert detalhe["loja"] == "ANDREEYCESAR"
    assert "areas" in detalhe

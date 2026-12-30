import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

from hub_crypto import decrypt_secret, encrypt_secret, secret_parece_cifrado
from hub_flags import (
    hub_accounts_enabled,
    hub_distribution_enabled,
    hub_flex_stages_enabled,
    hub_sync_enabled,
)
from hub_registry import get_connector


def test_flags_nascem_desligadas(monkeypatch):
    for name in (
        "HUB_ACCOUNTS_ENABLED",
        "HUB_SYNC_ENABLED",
        "HUB_DISTRIBUTION_ENABLED",
        "HUB_FLEX_STAGES_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    assert hub_accounts_enabled() is False
    assert hub_sync_enabled() is False
    assert hub_distribution_enabled() is False
    assert hub_flex_stages_enabled() is False


def test_cifra_e_decifra(monkeypatch):
    monkeypatch.setenv("HUB_CREDENTIALS_KEY", "chave-de-teste-hub")
    enc = encrypt_secret("token-secreto")
    assert secret_parece_cifrado(enc)
    assert "token-secreto" not in enc
    assert decrypt_secret(enc) == "token-secreto"


def test_conector_ml_registrado():
    conn = get_connector("mercado_livre")
    assert conn is not None
    assert conn.provider_id() == "mercado_livre"
    assert get_connector("shopee") is None
    assert get_connector("api_publica") is None

"""Flags do Hub de Integrações. Todas nascem desligadas para rollback por ambiente."""
from __future__ import annotations

import os


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def hub_accounts_enabled() -> bool:
    return _flag("HUB_ACCOUNTS_ENABLED")


def hub_sync_enabled() -> bool:
    return _flag("HUB_SYNC_ENABLED")


def hub_distribution_enabled() -> bool:
    return _flag("HUB_DISTRIBUTION_ENABLED")


def hub_flex_stages_enabled() -> bool:
    return _flag("HUB_FLEX_STAGES_ENABLED")


def hub_ownership_check_enabled() -> bool:
    """Propriedade exclusiva entra junto com distribuição ou contas centrais."""
    return hub_distribution_enabled() or hub_accounts_enabled()


def hub_dois_owners_enabled() -> bool:
    """Cópia, transferência e visão ROOT do pacote. Só com sync e distribuição."""
    return hub_sync_enabled() and hub_distribution_enabled()


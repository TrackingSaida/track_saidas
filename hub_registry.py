"""Registro de conectores. Novos canais entram aqui sem mudar o motor de distribuição.

Shopee e a API pública ficam reservadas: o provider já é genérico, mas o conector
operacional entra só depois, com conta real.
"""
from __future__ import annotations

from typing import Any

import ml_connector

CONNECTORS = {
    ml_connector.provider_id(): ml_connector,
}

PROVIDERS_FUTUROS = ("shopee", "api_publica", "amazon", "vtex")


def get_connector(provider: str) -> Any:
    return CONNECTORS.get(provider)

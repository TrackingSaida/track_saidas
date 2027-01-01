"""Conector Mercado Livre do Hub. A bipagem não importa este módulo."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.orm import Session

from hub_accounts_service import PROVIDER_ML
from ml_int_service import listar_envios_flex_pendentes

CAPABILITIES = ("oauth", "pull_shipments", "inbound_status")


def provider_id() -> str:
    return PROVIDER_ML


def puxar_envios(
    db: Session,
    *,
    user_id_ml: int,
    sub_base: str,
    dias: int = 7,
    max_pedidos: int = 300,
) -> dict[str, Any]:
    return listar_envios_flex_pendentes(db, user_id_ml, sub_base, dias=dias, max_pedidos=max_pedidos)

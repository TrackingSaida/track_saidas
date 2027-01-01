"""Modo de clientes da operação: bases, sellers ou ambos."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Owner, User

MODOS_CLIENTES = frozenset({"bases", "sellers", "ambos"})
MSG_SOMENTE_SELLERS = "Disponível apenas quando a operação trabalha com sellers."


def _tipo_owner(owner: Optional[Owner]) -> str:
    v = (getattr(owner, "tipo_owner", None) or "subbase") if owner is not None else "subbase"
    return "base" if str(v).strip().lower() == "base" else "subbase"


def normalizar_clientes_modo(value: Optional[str], *, tipo_owner: Optional[str] = None) -> str:
    tipo = "base" if str(tipo_owner or "").strip().lower() == "base" else "subbase"
    if tipo == "base":
        return "sellers"
    raw = (value or "").strip().lower()
    if raw in MODOS_CLIENTES:
        return raw
    return "bases"


def clientes_modo_do_owner(owner: Optional[Owner]) -> str:
    if owner is None:
        return "bases"
    return normalizar_clientes_modo(
        getattr(owner, "clientes_modo", None),
        tipo_owner=_tipo_owner(owner),
    )


def owner_trabalha_com_sellers(owner: Optional[Owner]) -> bool:
    return clientes_modo_do_owner(owner) in ("sellers", "ambos")


def exigir_owner_trabalha_sellers(owner: Optional[Owner]) -> None:
    if not owner_trabalha_com_sellers(owner):
        raise HTTPException(403, MSG_SOMENTE_SELLERS)


def owner_trabalha_com_bases(owner: Optional[Owner]) -> bool:
    return clientes_modo_do_owner(owner) in ("bases", "ambos")


def owner_trabalha_com_ambos(owner: Optional[Owner]) -> bool:
    return clientes_modo_do_owner(owner) == "ambos"


def aplicar_clientes_modo(owner: Owner, value: Optional[str] = None) -> str:
    modo = normalizar_clientes_modo(
        value if value is not None else getattr(owner, "clientes_modo", None),
        tipo_owner=_tipo_owner(owner),
    )
    owner.clientes_modo = modo
    return modo


def require_owner_trabalha_sellers(db: Session, current_user: User) -> Owner:
    sub_base = (getattr(current_user, "sub_base", None) or "").strip()
    if not sub_base:
        raise HTTPException(403, "Usuário sem sub_base definida.")
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    if not owner:
        raise HTTPException(404, "Owner não encontrado para esta sub_base.")
    if not owner_trabalha_com_sellers(owner):
        raise HTTPException(403, MSG_SOMENTE_SELLERS)
    return owner


def exigir_staff_trabalha_sellers(db: Session, current_user: User) -> None:
    """Root segue podendo inspecionar; admin só entra se a operação trabalha com sellers."""
    role = getattr(current_user, "role", None)
    if role is not None and int(role) == 0:
        return
    require_owner_trabalha_sellers(db, current_user)

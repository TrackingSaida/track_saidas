"""Marca persistente de seller no cliente, para a cobrança do owner."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from cobranca_seller_pure import pode_marcar_cobranca_seller
from clientes_modo import clientes_modo_do_owner
from models import BasePreco, Owner


def marcar_cobranca_seller(base: Optional[BasePreco]) -> None:
    """Autenticação ou convite: grava seller. Não mexe em base que entrega."""
    if base is None:
        return
    if bool(getattr(base, "entrega_pedidos", False)):
        return
    base.cobranca_seller = True


def aplicar_cobranca_seller(
    db: Session,
    *,
    owner: Optional[Owner],
    base: BasePreco,
    cobranca_seller: bool,
) -> None:
    marcar = bool(cobranca_seller)
    erro = pode_marcar_cobranca_seller(
        clientes_modo=clientes_modo_do_owner(owner),
        entrega_pedidos=bool(getattr(base, "entrega_pedidos", False)),
        marcar=marcar,
    )
    if erro:
        raise HTTPException(status_code=422, detail=erro)
    if marcar:
        base.cobranca_seller = True
        return
    # Desconectar a loja não passa por aqui. O admin pode desmarcar no modo Ambos/Sellers.
    if clientes_modo_do_owner(owner) == "bases":
        return
    base.cobranca_seller = False


def padrao_cobranca_seller_ao_criar(owner: Optional[Owner]) -> bool:
    return clientes_modo_do_owner(owner) == "sellers"

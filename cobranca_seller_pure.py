"""Classificação seller/base para a cobrança do owner. Sem acesso a banco."""
from __future__ import annotations

from typing import Optional

MSG_SELLER_COM_ENTREGA = "Base que entrega pedidos não pode ser marcada como seller."
MSG_SELLER_MODO_BASES = "Nesta operação os clientes contam como base. O selo de seller vale no modo Ambos ou Sellers."


def normalizar_modo(modo: Optional[str]) -> str:
    raw = (modo or "").strip().lower()
    if raw in ("sellers", "ambos", "bases"):
        return raw
    return "bases"


def cliente_conta_como_seller(
    *,
    clientes_modo: Optional[str],
    cobranca_seller: bool,
    entrega_pedidos: bool = False,
    tem_autenticacao: bool = False,
) -> bool:
    """Resolve se o cliente da origem conta como seller na cobrança.

    - sellers: todo cliente, salvo base que entrega;
    - bases: o cadastro conta como base (o código sincronizado é regra da fatia 2);
    - ambos: autenticação ou marca gravada, salvo base que entrega.
    """
    if entrega_pedidos:
        return False
    modo = normalizar_modo(clientes_modo)
    if modo == "sellers":
        return True
    if modo == "bases":
        return False
    return bool(cobranca_seller) or bool(tem_autenticacao)


def pode_marcar_cobranca_seller(
    *,
    clientes_modo: Optional[str],
    entrega_pedidos: bool,
    marcar: bool,
) -> Optional[str]:
    if not marcar:
        return None
    if entrega_pedidos:
        return MSG_SELLER_COM_ENTREGA
    if normalizar_modo(clientes_modo) == "bases":
        return MSG_SELLER_MODO_BASES
    return None

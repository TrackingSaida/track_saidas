"""Base parceira no modo Ambos: autenticação, marca de entrega e destino da saída."""
from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence, Set

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from clientes_modo import clientes_modo_do_owner, owner_trabalha_com_ambos
from models import BasePreco, MLConexao, Owner, ShopeeToken

MSG_SOMENTE_AMBOS = "A marca de base que entrega só vale quando a operação trabalha com bases e sellers."
MSG_COM_AUTENTICACAO = "Cliente com autenticação de loja não pode ser marcado para entregar pedidos."
MSG_PARCEIRA_NAO_AUTENTICA = "Esta base está marcada para entregar pedidos e não pode receber autenticação de loja."
MSG_BASE_NAO_ENTREGA = "Esta base não está marcada para entregar pedidos."
MSG_BASE_INATIVA = "Esta base está inativa."
STATUS_ENVIADO_PARA_BASE = "ENVIADO_PARA_BASE"


def ids_base_autenticados(db: Session, sub_base: str, base_ids: Sequence[int]) -> Set[int]:
    ids = [int(i) for i in base_ids if i is not None]
    if not ids:
        return set()
    sub = (sub_base or "").strip()
    autenticados: Set[int] = set()
    ml_rows = db.scalars(
        select(MLConexao.id_base).where(
            MLConexao.sub_base == sub,
            MLConexao.id_base.in_(ids),
        )
    ).all()
    autenticados.update(int(i) for i in ml_rows if i is not None)
    shopee_rows = db.scalars(
        select(ShopeeToken.id_base).where(
            ShopeeToken.sub_base == sub,
            ShopeeToken.id_base.in_(ids),
        )
    ).all()
    autenticados.update(int(i) for i in shopee_rows if i is not None)
    return autenticados


def base_tem_autenticacao(db: Session, sub_base: str, id_base: int) -> bool:
    return int(id_base) in ids_base_autenticados(db, sub_base, [int(id_base)])


def owner_da_sub_base(db: Session, sub_base: str) -> Optional[Owner]:
    sub = (sub_base or "").strip()
    if not sub:
        return None
    return db.scalar(select(Owner).where(Owner.sub_base == sub).limit(1))


def pode_marcar_entrega_pedidos(
    db: Session,
    *,
    owner: Optional[Owner],
    base: BasePreco,
) -> Optional[str]:
    if not owner_trabalha_com_ambos(owner):
        return MSG_SOMENTE_AMBOS
    if base_tem_autenticacao(db, getattr(base, "sub_base", None) or "", int(base.id_base)):
        return MSG_COM_AUTENTICACAO
    return None


def aplicar_entrega_pedidos(
    db: Session,
    *,
    owner: Optional[Owner],
    base: BasePreco,
    entrega_pedidos: bool,
) -> None:
    if not entrega_pedidos:
        base.entrega_pedidos = False
        return
    erro = pode_marcar_entrega_pedidos(db, owner=owner, base=base)
    if erro:
        raise HTTPException(status_code=422, detail=erro)
    base.entrega_pedidos = True
    base.cobranca_seller = False


def recusar_autenticacao_se_parceira(base: Optional[BasePreco]) -> None:
    if base is not None and bool(getattr(base, "entrega_pedidos", False)):
        raise HTTPException(status_code=422, detail=MSG_PARCEIRA_NAO_AUTENTICA)


def desmarcar_se_autenticou(db: Session, base: Optional[BasePreco]) -> None:
    """Se a loja for vinculada depois, a marca de parceira deixa de valer."""
    if base is None:
        return
    if bool(getattr(base, "entrega_pedidos", False)):
        base.entrega_pedidos = False
    from cobranca_seller_service import marcar_cobranca_seller

    marcar_cobranca_seller(base)


def validar_destino_repasse(
    db: Session,
    *,
    owner: Optional[Owner],
    base: Optional[BasePreco],
    sub_base: str,
) -> Optional[str]:
    if base is None or (base.sub_base or "").strip() != (sub_base or "").strip():
        return "Base não encontrada nesta operação."
    if not owner_trabalha_com_ambos(owner):
        return MSG_SOMENTE_AMBOS
    if not bool(getattr(base, "entrega_pedidos", False)):
        return MSG_BASE_NAO_ENTREGA
    if not bool(base.ativo):
        return MSG_BASE_INATIVA
    if base_tem_autenticacao(db, sub_base, int(base.id_base)):
        return MSG_COM_AUTENTICACAO
    return None


def saida_enviada_para_base(saida: Any) -> bool:
    return getattr(saida, "repasse_base_id", None) is not None


def nome_base_repasse(db: Session, repasse_base_id: Optional[int]) -> Optional[str]:
    if repasse_base_id is None:
        return None
    base = db.get(BasePreco, int(repasse_base_id))
    if base is None:
        return None
    nome = (base.base or "").strip()
    return nome or f"#{int(base.id_base)}"


def nomes_base_por_ids(db: Session, ids: Iterable[int]) -> dict[int, str]:
    wanted = sorted({int(i) for i in ids if i is not None})
    if not wanted:
        return {}
    rows = db.scalars(select(BasePreco).where(BasePreco.id_base.in_(wanted))).all()
    out: dict[int, str] = {}
    for row in rows:
        nome = (row.base or "").strip() or f"#{int(row.id_base)}"
        out[int(row.id_base)] = nome
    return out


def modo_clientes(owner: Optional[Owner]) -> str:
    return clientes_modo_do_owner(owner)

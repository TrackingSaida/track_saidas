"""API do mapa de cobertura: admin de operação que trabalha com sellers."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth import _coerce_role_int, get_current_user
from cobertura_mapa_service import desmarcar_regiao, listar_mapa, marcar_regiao
from db import get_db
from models import User

router = APIRouter(prefix="/cobertura-mapa", tags=["Mapa de cobertura"])


def _assert_admin(current_user: User) -> None:
    if _coerce_role_int(getattr(current_user, "role", None)) not in (0, 1):
        raise HTTPException(403, "Acesso restrito a administradores.")


class MarcarIn(BaseModel):
    codigo: str = Field(min_length=1, max_length=80)


class DesmarcarIn(BaseModel):
    codigo: str = Field(min_length=1, max_length=80)
    confirmar_manuais: bool = False


@router.get("")
@router.get("/")
def get_mapa(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _assert_admin(current_user)
    from clientes_modo import require_owner_trabalha_sellers

    owner = require_owner_trabalha_sellers(db, current_user)
    out = listar_mapa(db, (owner.sub_base or "").strip())
    db.commit()
    return out


@router.post("/marcar")
def post_marcar(
    body: MarcarIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _assert_admin(current_user)
    from clientes_modo import require_owner_trabalha_sellers

    owner = require_owner_trabalha_sellers(db, current_user)
    sub_base = (owner.sub_base or "").strip()
    out = marcar_regiao(db, sub_base, body.codigo)
    from seller_minimo_service import cobertura_atual_conflita_com_outras, mensagem_conflito_cobertura_operacao

    db.flush()
    if cobertura_atual_conflita_com_outras(db, sub_base):
        db.rollback()
        raise HTTPException(409, mensagem_conflito_cobertura_operacao(db, sub_base))
    db.commit()
    return out


@router.post("/desmarcar")
def post_desmarcar(
    body: DesmarcarIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _assert_admin(current_user)
    from clientes_modo import require_owner_trabalha_sellers

    owner = require_owner_trabalha_sellers(db, current_user)
    sub_base = (owner.sub_base or "").strip()
    out = desmarcar_regiao(
        db,
        sub_base,
        body.codigo,
        confirmar_manuais=bool(body.confirmar_manuais),
    )
    from seller_minimo_service import cobertura_atual_conflita_com_outras, mensagem_conflito_cobertura_operacao

    db.flush()
    if cobertura_atual_conflita_com_outras(db, sub_base):
        db.rollback()
        raise HTTPException(409, mensagem_conflito_cobertura_operacao(db, sub_base))
    db.commit()
    return out

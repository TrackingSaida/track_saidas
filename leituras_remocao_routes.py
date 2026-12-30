"""Endpoints unificados de remoção de leitura."""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth import get_current_user
from base import _resolve_user_sub_base
from db import get_db
from leitura_remocao_service import (
    obter_avaliacao_por_id,
    remover_leitura_por_codigo,
    remover_leitura_por_id,
)
from models import User

router = APIRouter(prefix="/leituras", tags=["Leituras"])


class RemoverPorCodigoIn(BaseModel):
    codigo: str = Field(min_length=1)
    fluxo: Literal["coleta", "entrada", "saida"]
    base_id: Optional[int] = None
    base: Optional[str] = None
    data_operacao: Optional[date] = None
    motoboy_id: Optional[int] = None
    repasse_base_id: Optional[int] = None
    motivo: Optional[str] = Field(default=None, max_length=500)


class RemoverPorIdIn(BaseModel):
    motivo: Optional[str] = Field(default=None, max_length=500)


def _sub_base(db: Session, user: User) -> str:
    return _resolve_user_sub_base(db, user)


@router.post("/remover-por-codigo")
def post_remover_por_codigo(
    body: RemoverPorCodigoIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return remover_leitura_por_codigo(
            db,
            sub_base=_sub_base(db, current_user),
            current_user=current_user,
            codigo=body.codigo,
            fluxo=body.fluxo,
            base_id=body.base_id,
            base_nome=body.base,
            data_operacao=body.data_operacao,
            motoboy_id=body.motoboy_id,
            repasse_base_id=body.repasse_base_id,
            motivo=body.motivo,
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(500, "Falha ao remover leitura.")


@router.get("/{id_saida}/remocao")
def get_avaliacao_remocao(
    id_saida: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return obter_avaliacao_por_id(
        db,
        sub_base=_sub_base(db, current_user),
        current_user=current_user,
        id_saida=id_saida,
    )


@router.post("/{id_saida}/remover")
def post_remover_por_id(
    id_saida: int,
    body: Optional[RemoverPorIdIn] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return remover_leitura_por_id(
            db,
            sub_base=_sub_base(db, current_user),
            current_user=current_user,
            id_saida=id_saida,
            motivo=(body.motivo if body else None),
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(500, "Falha ao remover leitura.")

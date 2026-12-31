"""Resolve o state sc1. do onboarding para a sub_base do convite."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import SellerConvite, SellerConviteUso

OAUTH_STATE_PREFIX = "sc1."


def eh_state_onboarding(state: Optional[str]) -> bool:
    return (state or "").strip().startswith(OAUTH_STATE_PREFIX)


def nome_operacao_exibivel(valor: Optional[str]) -> Optional[str]:
    nome = (valor or "").strip()
    if not nome or eh_state_onboarding(nome):
        return None
    return nome


def resolver_sub_base_do_state(db: Session, state: Optional[str]) -> Optional[str]:
    """None = state comum, usar como sub_base. Levanta ValueError se sc1. for inválido."""
    st = (state or "").strip()
    if not eh_state_onboarding(st):
        return None
    uso = db.scalar(select(SellerConviteUso).where(SellerConviteUso.oauth_state == st))
    convite = None
    if uso is not None:
        convite = db.get(SellerConvite, int(uso.convite_id))
    if convite is None:
        convite = db.scalar(select(SellerConvite).where(SellerConvite.oauth_state == st))
        if convite is not None:
            uso = db.scalar(
                select(SellerConviteUso)
                .where(
                    SellerConviteUso.convite_id == convite.id,
                    SellerConviteUso.sub_base == convite.sub_base,
                    SellerConviteUso.oauth_state == st,
                )
                .order_by(SellerConviteUso.id.desc())
                .limit(1)
            )
    if convite is None or not convite.ativo:
        raise ValueError("invalido")
    if convite.expira_em is None or convite.expira_em <= datetime.utcnow():
        raise ValueError("expirado")
    if uso is None:
        raise ValueError("invalido")
    sub_uso = (uso.sub_base or "").strip()
    sub_convite = (convite.sub_base or "").strip()
    if not sub_uso or sub_uso != sub_convite or eh_state_onboarding(sub_uso):
        raise ValueError("invalido")
    return sub_uso

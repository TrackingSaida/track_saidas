"""OAuth do onboarding do seller: state opaco, vínculo e redirecionamento."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import (
    BasePreco,
    MLConexao,
    Owner,
    SellerConvite,
    SellerConviteUso,
    ShopeeToken,
)

OAUTH_STATE_PREFIX = "sc1."


@dataclass
class OnboardingOAuth:
    convite: SellerConvite
    uso: SellerConviteUso
    sub_base: str
    id_base: int
    token: str


def novo_oauth_state() -> str:
    return OAUTH_STATE_PREFIX + secrets.token_urlsafe(24)


def eh_state_onboarding(state: Optional[str]) -> bool:
    return (state or "").strip().startswith(OAUTH_STATE_PREFIX)


def frontend_base() -> str:
    return (os.getenv("ML_AFTER_CALLBACK", "https://tracking-saidas.com.br/") or "").rstrip("/")


def url_onboarding(token: str, **params: str) -> str:
    q = ["c=" + quote(token, safe="")]
    for k, v in params.items():
        if v:
            q.append(f"{k}=" + quote(str(v), safe=""))
    return frontend_base() + "/onboarding-seller.html?" + "&".join(q)


def url_onboarding_invalido() -> str:
    return frontend_base() + "/onboarding-seller.html?erro=link"


def resolver_state_onboarding(db: Session, state: Optional[str]) -> Optional[OnboardingOAuth]:
    """None = fluxo atual com state=sub_base. Levanta ValueError se state de onboarding inválido."""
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
        raise ValueError("cadastro")
    if (uso.sub_base or "").strip() != (convite.sub_base or "").strip():
        raise ValueError("invalido")
    if uso.id_base is None and convite.tipo == "seller" and convite.id_base:
        uso.id_base = int(convite.id_base)
    if uso.id_base is not None:
        base = db.get(BasePreco, int(uso.id_base))
        if base is None or (base.sub_base or "").strip() != (convite.sub_base or "").strip():
            raise ValueError("invalido")
    return OnboardingOAuth(
        convite=convite,
        uso=uso,
        sub_base=(convite.sub_base or "").strip(),
        id_base=int(uso.id_base) if uso.id_base is not None else 0,
        token=convite.token,
    )


def _seller_da_sub(db: Session, sub_base: str, id_base: int) -> Optional[BasePreco]:
    return db.scalar(
        select(BasePreco).where(BasePreco.id_base == id_base, BasePreco.sub_base == sub_base)
    )


def vincular_ml_onboarding(
    db: Session,
    ctx: OnboardingOAuth,
    user_id_ml: int,
    *,
    nickname: Optional[str] = None,
) -> bool:
    from seller_minimo_service import cobertura_conflita_ml, garantir_seller_minimo

    if cobertura_conflita_ml(db, int(user_id_ml), ctx.sub_base):
        return False
    if ctx.id_base:
        base_alvo = _seller_da_sub(db, ctx.sub_base, ctx.id_base)
        if base_alvo is None:
            return False
        if bool(getattr(base_alvo, "entrega_pedidos", False)):
            return False
        garantir_seller_minimo(
            db,
            ctx.sub_base,
            id_base=ctx.id_base,
            canal="ml",
            canal_id=int(user_id_ml),
            nickname=nickname,
        )
    else:
        base = garantir_seller_minimo(
            db, ctx.sub_base, canal="ml", canal_id=int(user_id_ml), nickname=nickname
        )
        ctx.id_base = int(base.id_base)
        ctx.uso.id_base = ctx.id_base
    conflito = (
        db.query(MLConexao)
        .filter(
            MLConexao.sub_base == ctx.sub_base,
            MLConexao.id_base == ctx.id_base,
            MLConexao.user_id_ml != user_id_ml,
        )
        .first()
    )
    if conflito is not None:
        db.rollback()
        return False
    conexoes = (
        db.query(MLConexao)
        .filter(MLConexao.sub_base == ctx.sub_base, MLConexao.user_id_ml == user_id_ml)
        .all()
    )
    if any(c.id_base not in (None, ctx.id_base) for c in conexoes):
        db.rollback()
        return False
    agora = datetime.utcnow()
    for c in conexoes:
        c.id_base = ctx.id_base
        c.atualizado_em = agora
    ctx.uso.ml_autorizado = True
    ctx.uso.oauth_state = None
    db.add(ctx.uso)
    db.commit()
    return True


def vincular_shopee_onboarding(
    db: Session,
    ctx: OnboardingOAuth,
    shop_id: int,
    *,
    nickname: Optional[str] = None,
) -> bool:
    from seller_minimo_service import cobertura_conflita_shopee, garantir_seller_minimo

    if cobertura_conflita_shopee(db, int(shop_id), ctx.sub_base):
        return False
    if ctx.id_base:
        base_alvo = _seller_da_sub(db, ctx.sub_base, ctx.id_base)
        if base_alvo is None:
            return False
        if bool(getattr(base_alvo, "entrega_pedidos", False)):
            return False
        garantir_seller_minimo(
            db,
            ctx.sub_base,
            id_base=ctx.id_base,
            canal="shopee",
            canal_id=int(shop_id),
            nickname=nickname,
        )
    else:
        base = garantir_seller_minimo(
            db, ctx.sub_base, canal="shopee", canal_id=int(shop_id), nickname=nickname
        )
        ctx.id_base = int(base.id_base)
        ctx.uso.id_base = ctx.id_base
    conflito = (
        db.query(ShopeeToken)
        .filter(
            ShopeeToken.sub_base == ctx.sub_base,
            ShopeeToken.id_base == ctx.id_base,
            ShopeeToken.shop_id != shop_id,
        )
        .first()
    )
    if conflito is not None:
        db.rollback()
        return False
    tokens = (
        db.query(ShopeeToken)
        .filter(ShopeeToken.sub_base == ctx.sub_base, ShopeeToken.shop_id == shop_id)
        .all()
    )
    if any(tk.id_base not in (None, ctx.id_base) for tk in tokens):
        db.rollback()
        return False
    for tk in tokens:
        tk.id_base = ctx.id_base
    ctx.uso.shopee_autorizado = True
    ctx.uso.oauth_state = None
    db.add(ctx.uso)
    db.commit()
    return True


def owner_nome(db: Session, sub_base: str) -> Optional[str]:
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base).limit(1))
    if not owner:
        return None
    return (getattr(owner, "nome_fantasia", None) or "").strip() or None

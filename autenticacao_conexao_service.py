"""Remove a autenticação de marketplace somente na sub_base informada."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import MLConexao, SellerConviteUso, ShopeeToken


def _utcnow() -> datetime:
    return datetime.utcnow()


def _usos_em_andamento(db: Session, sub_base: str, id_base: int) -> list[SellerConviteUso]:
    return list(
        db.scalars(
            select(SellerConviteUso).where(
                SellerConviteUso.sub_base == sub_base,
                SellerConviteUso.id_base == int(id_base),
                SellerConviteUso.portal_criado.is_(False),
                SellerConviteUso.portal_pulado.is_(False),
            )
        ).all()
    )


def _limpar_canal_em_andamento(db: Session, sub_base: str, ids_base: set[int], canal: str) -> None:
    for id_base in ids_base:
        for uso in _usos_em_andamento(db, sub_base, id_base):
            if canal == "ml":
                uso.ml_autorizado = False
            else:
                uso.shopee_autorizado = False


def _desativar_vinculo_hub(db: Session, *, provider: str, external_id: str, sub_base: str) -> None:
    from hub_accounts_service import registrar_auth_event
    from hub_flags import hub_accounts_enabled
    from hub_models import IntegrationAccount, IntegrationCommercialLink

    if not hub_accounts_enabled():
        return
    account = db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == provider,
            IntegrationAccount.external_account_id == str(external_id),
        )
    )
    if account is None:
        return
    link = db.scalar(
        select(IntegrationCommercialLink).where(
            IntegrationCommercialLink.account_id == account.id,
            IntegrationCommercialLink.sub_base == sub_base,
        )
    )
    if link is None or link.status != "ativo":
        return
    link.status = "inativo"
    link.updated_at = _utcnow()
    registrar_auth_event(
        db,
        account_id=int(account.id),
        sub_base=sub_base,
        evento="autenticacao_removida",
        detalhe=provider,
    )


def desconectar_ml_na_sub_base(
    db: Session,
    sub_base: str,
    user_id_ml: int,
    *,
    obrigatorio: bool = True,
    desativar_hub: bool = True,
) -> list[MLConexao]:
    sub = (sub_base or "").strip()
    if not sub:
        raise HTTPException(400, "Usuário sem sub_base.")
    conexoes = list(
        db.scalars(
            select(MLConexao).where(
                MLConexao.sub_base == sub,
                MLConexao.user_id_ml == int(user_id_ml),
            )
        ).all()
    )
    if not conexoes:
        if obrigatorio:
            raise HTTPException(404, "Conta do Mercado Livre não conectada a esta operação.")
        return []
    ids_base = {int(c.id_base) for c in conexoes if c.id_base is not None}
    for conexao in conexoes:
        db.delete(conexao)
    _limpar_canal_em_andamento(db, sub, ids_base, "ml")
    if desativar_hub:
        _desativar_vinculo_hub(db, provider="mercado_livre", external_id=str(int(user_id_ml)), sub_base=sub)
    return conexoes


def desconectar_shopee_na_sub_base(
    db: Session,
    sub_base: str,
    shop_id: int,
    *,
    obrigatorio: bool = True,
    desativar_hub: bool = True,
) -> list[ShopeeToken]:
    sub = (sub_base or "").strip()
    if not sub:
        raise HTTPException(400, "Usuário sem sub_base.")
    tokens = list(
        db.scalars(
            select(ShopeeToken).where(
                ShopeeToken.sub_base == sub,
                ShopeeToken.shop_id == int(shop_id),
            )
        ).all()
    )
    if not tokens:
        if obrigatorio:
            raise HTTPException(404, "Loja Shopee não conectada a esta operação.")
        return []
    ids_base = {int(t.id_base) for t in tokens if t.id_base is not None}
    for token in tokens:
        db.delete(token)
    _limpar_canal_em_andamento(db, sub, ids_base, "shopee")
    if desativar_hub:
        _desativar_vinculo_hub(db, provider="shopee", external_id=str(int(shop_id)), sub_base=sub)
    return tokens


def remover_autenticacao_ml(db: Session, sub_base: str, user_id_ml: int) -> dict:
    desconectar_ml_na_sub_base(db, sub_base, user_id_ml)
    db.commit()
    return {"ok": True, "user_id_ml": int(user_id_ml)}


def remover_autenticacao_shopee(db: Session, sub_base: str, shop_id: int) -> dict:
    desconectar_shopee_na_sub_base(db, sub_base, shop_id)
    db.commit()
    return {"ok": True, "shop_id": int(shop_id)}

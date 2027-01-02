"""Transferência root da autenticação de uma loja entre owners."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from autenticacao_conexao_service import desconectar_ml_na_sub_base, desconectar_shopee_na_sub_base
from clientes_modo import owner_trabalha_com_sellers
from hub_accounts_service import (
    PROVIDER_ML,
    PROVIDER_SHOPEE,
    registrar_auth_event,
    upsert_commercial_link,
    upsert_oauth_credential,
)
from hub_coverage_service import backfill_cobertura_owner, desativar_faixas_link, listar_faixas_link, lock_conta
from hub_distribution import reprocessar_pendentes
from hub_flags import hub_distribution_enabled
from hub_models import IntegrationAccount, IntegrationCommercialLink
from models import MLConexao, Owner, ShopeeToken
from seller_minimo_service import (
    _outras_subs_em_conflito,
    _subs_ml,
    _subs_shopee,
    mensagem_conflito_loja,
    vincular_ml_apos_autenticacao,
    vincular_shopee_apos_autenticacao,
)


def _utcnow() -> datetime:
    return datetime.utcnow()


def _sub_operacao(valor: Optional[str]) -> Optional[str]:
    sub = (valor or "").strip()
    if not sub or sub.startswith("sc1."):
        return None
    return sub


def _owner_por_sub(db: Session, sub_base: str) -> Optional[Owner]:
    return db.scalar(select(Owner).where(Owner.sub_base == sub_base))


def _conexoes_ml(db: Session, user_id_ml: int) -> list[MLConexao]:
    rows = list(db.scalars(select(MLConexao).where(MLConexao.user_id_ml == int(user_id_ml))).all())
    return [row for row in rows if _sub_operacao(row.sub_base)]


def _tokens_shopee(db: Session, shop_id: int) -> list[ShopeeToken]:
    rows = list(db.scalars(select(ShopeeToken).where(ShopeeToken.shop_id == int(shop_id))).all())
    return [row for row in rows if _sub_operacao(row.sub_base)]


def _origem_da_conta(db: Session, account: IntegrationAccount) -> str:
    origem = _sub_operacao(account.origem_sub_base)
    if origem:
        return origem
    if account.provider == PROVIDER_ML:
        subs = sorted({_sub_operacao(c.sub_base) for c in _conexoes_ml(db, int(account.external_account_id)) if _sub_operacao(c.sub_base)})
    elif account.provider == PROVIDER_SHOPEE:
        subs = sorted({_sub_operacao(t.sub_base) for t in _tokens_shopee(db, int(account.external_account_id)) if _sub_operacao(t.sub_base)})
    else:
        subs = []
    if len(subs) == 1:
        return subs[0]
    raise HTTPException(409, "Não foi possível identificar o owner de origem desta loja.")


def _conexao_ml_origem(db: Session, user_id_ml: int, origem: str) -> MLConexao:
    row = db.scalar(
        select(MLConexao)
        .where(MLConexao.user_id_ml == int(user_id_ml), MLConexao.sub_base == origem)
        .order_by(MLConexao.id.desc())
        .limit(1)
    )
    if row is None:
        raise HTTPException(404, "Esta loja não está conectada no owner de origem.")
    return row


def _token_shopee_origem(db: Session, shop_id: int, origem: str) -> ShopeeToken:
    row = db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.shop_id == int(shop_id), ShopeeToken.sub_base == origem)
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )
    if row is None:
        raise HTTPException(404, "Esta loja não está conectada no owner de origem.")
    return row


def _garantir_conexao_ml_destino(db: Session, origem_row: MLConexao, dest: str) -> MLConexao:
    local = db.scalar(
        select(MLConexao)
        .where(MLConexao.sub_base == dest, MLConexao.user_id_ml == int(origem_row.user_id_ml))
        .order_by(MLConexao.id.desc())
        .limit(1)
    )
    agora = _utcnow()
    if local is not None:
        local.user_nickname_ml = origem_row.user_nickname_ml or local.user_nickname_ml
        local.access_token = origem_row.access_token
        local.refresh_token = origem_row.refresh_token
        local.expires_at = origem_row.expires_at
        local.atualizado_em = agora
        return local
    local = MLConexao(
        sub_base=dest,
        user_id_ml=int(origem_row.user_id_ml),
        user_nickname_ml=origem_row.user_nickname_ml,
        access_token=origem_row.access_token,
        refresh_token=origem_row.refresh_token,
        expires_at=origem_row.expires_at,
        atualizado_em=agora,
    )
    db.add(local)
    db.flush()
    return local


def _garantir_token_shopee_destino(db: Session, origem_row: ShopeeToken, dest: str) -> ShopeeToken:
    local = db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.sub_base == dest, ShopeeToken.shop_id == int(origem_row.shop_id))
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )
    if local is not None:
        local.shop_name = origem_row.shop_name or local.shop_name
        local.main_account_id = origem_row.main_account_id or local.main_account_id
        local.access_token = origem_row.access_token
        local.refresh_token = origem_row.refresh_token
        local.expires_at = origem_row.expires_at
        return local
    local = ShopeeToken(
        shop_id=int(origem_row.shop_id),
        main_account_id=origem_row.main_account_id,
        sub_base=dest,
        shop_name=origem_row.shop_name,
        access_token=origem_row.access_token,
        refresh_token=origem_row.refresh_token,
        expires_at=origem_row.expires_at,
    )
    db.add(local)
    db.flush()
    return local


def _inativar_origem_hub(db: Session, account: IntegrationAccount, origem: str) -> None:
    link = db.scalar(
        select(IntegrationCommercialLink).where(
            IntegrationCommercialLink.account_id == account.id,
            IntegrationCommercialLink.sub_base == origem,
        )
    )
    if link is None:
        return
    link.status = "inativo"
    link.updated_at = _utcnow()
    desativar_faixas_link(db, int(link.id))


def _preparar_cobertura_destino(db: Session, link: IntegrationCommercialLink) -> None:
    if listar_faixas_link(db, int(link.id), somente_ativas=True):
        return
    for row in listar_faixas_link(db, int(link.id), somente_ativas=False):
        db.delete(row)
    db.flush()
    backfill_cobertura_owner(db, link)


def _conflito_restante(db: Session, *, canal: str, canal_id: int, origem: str, dest: str) -> bool:
    if canal == "ml":
        outras = [sub for sub in _subs_ml(db, canal_id) if sub not in {origem, dest}]
    else:
        outras = [sub for sub in _subs_shopee(db, canal_id) if sub not in {origem, dest}]
    return bool(_outras_subs_em_conflito(db, dest, outras))


def _marcar_cobranca(db: Session, sub_base: str, id_base: Optional[int]) -> None:
    if not id_base:
        return
    from cobranca_seller_service import marcar_cobranca_seller
    from models import BasePreco

    base = db.scalar(select(BasePreco).where(BasePreco.id_base == int(id_base), BasePreco.sub_base == sub_base))
    if base is not None:
        marcar_cobranca_seller(base)


def transferir_origem_conta(
    db: Session,
    *,
    account_id: int,
    dest_sub_base: str,
    user_id: Optional[int] = None,
) -> dict[str, Any]:
    dest = _sub_operacao(dest_sub_base)
    if not dest:
        raise HTTPException(422, "Informe o owner de destino.")
    account = db.get(IntegrationAccount, int(account_id))
    if account is None:
        raise HTTPException(404, "Conta não encontrada.")
    if account.provider not in (PROVIDER_ML, PROVIDER_SHOPEE):
        raise HTTPException(422, "Canal não suportado para transferência.")

    origem = _origem_da_conta(db, account)
    if origem == dest:
        raise HTTPException(422, "O owner de destino deve ser diferente do owner de origem.")

    owner_dest = _owner_por_sub(db, dest)
    if owner_dest is None:
        raise HTTPException(404, "Owner de destino não encontrado.")
    if not bool(getattr(owner_dest, "ativo", False)):
        raise HTTPException(422, "O owner de destino está inativo.")
    if not owner_trabalha_com_sellers(owner_dest):
        raise HTTPException(422, "O owner de destino precisa trabalhar com sellers.")

    lock_conta(db, int(account.id))
    nickname = (account.nickname or "").strip() or None
    canal = "ml" if account.provider == PROVIDER_ML else "shopee"
    canal_id = int(account.external_account_id)

    try:
        if account.provider == PROVIDER_ML:
            origem_row = _conexao_ml_origem(db, canal_id, origem)
            nickname = nickname or (origem_row.user_nickname_ml or "").strip() or None
            if _conflito_restante(db, canal="ml", canal_id=canal_id, origem=origem, dest=dest):
                raise HTTPException(
                    409,
                    mensagem_conflito_loja(db, dest, canal="ml", canal_id=canal_id, nickname=nickname),
                )
            access_token = origem_row.access_token
            refresh_token = origem_row.refresh_token
            expires_at = origem_row.expires_at
            _garantir_conexao_ml_destino(db, origem_row, dest)
            desconectar_ml_na_sub_base(db, origem, canal_id, desativar_hub=False)
            id_base = vincular_ml_apos_autenticacao(db, dest, canal_id, nickname=nickname)
        else:
            origem_row = _token_shopee_origem(db, canal_id, origem)
            nickname = nickname or (origem_row.shop_name or "").strip() or None
            if _conflito_restante(db, canal="shopee", canal_id=canal_id, origem=origem, dest=dest):
                raise HTTPException(
                    409,
                    mensagem_conflito_loja(db, dest, canal="shopee", canal_id=canal_id, nickname=nickname),
                )
            access_token = origem_row.access_token
            refresh_token = origem_row.refresh_token
            expires_at = origem_row.expires_at
            _garantir_token_shopee_destino(db, origem_row, dest)
            desconectar_shopee_na_sub_base(db, origem, canal_id, desativar_hub=False)
            id_base = vincular_shopee_apos_autenticacao(db, dest, canal_id, nickname=nickname)

        if id_base is None:
            raise HTTPException(409, "Não foi possível criar o cadastro do seller no owner de destino.")
        _marcar_cobranca(db, dest, id_base)
        upsert_oauth_credential(
            db,
            account_id=int(account.id),
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
        )

        origem_anterior = account.origem_sub_base
        account.origem_sub_base = dest
        account.status = "conectado"
        account.updated_at = _utcnow()
        if nickname:
            account.nickname = nickname

        _inativar_origem_hub(db, account, origem)
        link_dest = upsert_commercial_link(
            db,
            account_id=int(account.id),
            sub_base=dest,
            id_base=int(id_base),
            origem="transferencia_root",
        )
        _preparar_cobertura_destino(db, link_dest)
        registrar_auth_event(
            db,
            account_id=int(account.id),
            sub_base=dest,
            evento="origem_transferida",
            detalhe=f"{origem}->{dest}",
            user_id=user_id,
        )
        if hub_distribution_enabled():
            reprocessar_pendentes(db, int(account.id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "ok": True,
        "account_id": int(account.id),
        "provider": account.provider,
        "canal": canal,
        "origem_anterior": origem_anterior or origem,
        "origem_sub_base": dest,
        "id_base": int(id_base),
        "nickname": account.nickname,
    }

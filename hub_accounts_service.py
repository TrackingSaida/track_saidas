"""Contas centrais, credenciais, associações e backfill ML."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from hub_crypto import decrypt_secret, encrypt_secret
from hub_flags import hub_accounts_enabled
from hub_models import (
    IntegrationAccount,
    IntegrationAuthEvent,
    IntegrationCommercialLink,
    IntegrationCredential,
)
from models import MLConexao, ShopeeToken

logger = logging.getLogger("hub_accounts")

PROVIDER_ML = "mercado_livre"
PROVIDER_SHOPEE = "shopee"


def _utcnow() -> datetime:
    return datetime.utcnow()


def registrar_auth_event(
    db: Session,
    *,
    account_id: Optional[int],
    sub_base: Optional[str],
    evento: str,
    detalhe: Optional[str] = None,
    user_id: Optional[int] = None,
) -> None:
    db.add(
        IntegrationAuthEvent(
            account_id=account_id,
            sub_base=sub_base,
            evento=evento,
            detalhe=(detalhe or "")[:500] or None,
            user_id=user_id,
        )
    )


def upsert_account(
    db: Session,
    *,
    provider: str,
    external_account_id: str,
    nickname: Optional[str] = None,
    origem_sub_base: Optional[str] = None,
    status: str = "conectado",
) -> IntegrationAccount:
    ext = str(external_account_id).strip()
    row = db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == provider,
            IntegrationAccount.external_account_id == ext,
        )
    )
    if row is None:
        row = IntegrationAccount(
            provider=provider,
            external_account_id=ext,
            nickname=(nickname or "").strip() or None,
            origem_sub_base=(origem_sub_base or "").strip() or None,
            status=status,
        )
        db.add(row)
        db.flush()
        return row
    if nickname:
        row.nickname = nickname.strip()
    row.status = status
    row.updated_at = _utcnow()
    return row


def upsert_oauth_credential(
    db: Session,
    *,
    account_id: int,
    access_token: str,
    refresh_token: Optional[str],
    expires_at: Optional[datetime],
) -> IntegrationCredential:
    cred = db.scalar(
        select(IntegrationCredential).where(
            IntegrationCredential.account_id == account_id,
            IntegrationCredential.auth_type == "oauth",
        )
    )
    access_enc = encrypt_secret(access_token)
    refresh_enc = encrypt_secret(refresh_token or "")
    if cred is None:
        cred = IntegrationCredential(
            account_id=account_id,
            auth_type="oauth",
            access_token_enc=access_enc,
            refresh_token_enc=refresh_enc,
            expires_at=expires_at,
        )
        db.add(cred)
        db.flush()
        return cred
    cred.access_token_enc = access_enc
    if refresh_token:
        cred.refresh_token_enc = refresh_enc
    cred.expires_at = expires_at
    cred.updated_at = _utcnow()
    return cred


def upsert_commercial_link(
    db: Session,
    *,
    account_id: int,
    sub_base: str,
    id_base: Optional[int] = None,
    origem: str = "oauth",
) -> IntegrationCommercialLink:
    sub = (sub_base or "").strip()
    link = db.scalar(
        select(IntegrationCommercialLink).where(
            IntegrationCommercialLink.account_id == account_id,
            IntegrationCommercialLink.sub_base == sub,
        )
    )
    if link is None:
        link = IntegrationCommercialLink(
            account_id=account_id,
            sub_base=sub,
            id_base=id_base,
            origem=origem,
            status="ativo",
        )
        db.add(link)
        db.flush()
        return link
    if id_base is not None:
        link.id_base = id_base
    link.status = "ativo"
    link.updated_at = _utcnow()
    return link


def registrar_oauth_ml(
    db: Session,
    *,
    user_id_ml: int,
    sub_base: str,
    access_token: str,
    refresh_token: Optional[str],
    expires_at: datetime,
    nickname: Optional[str],
    id_base: Optional[int] = None,
) -> Optional[IntegrationAccount]:
    """Cria/reusa a conta central e a associação do Owner. Não duplica provider+id."""
    if not hub_accounts_enabled():
        return None
    account = upsert_account(
        db,
        provider=PROVIDER_ML,
        external_account_id=str(user_id_ml),
        nickname=nickname,
        origem_sub_base=sub_base,
    )
    upsert_oauth_credential(
        db,
        account_id=int(account.id),
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
    )
    upsert_commercial_link(
        db,
        account_id=int(account.id),
        sub_base=sub_base,
        id_base=id_base,
        origem="oauth",
    )
    registrar_auth_event(
        db,
        account_id=int(account.id),
        sub_base=sub_base,
        evento="oauth_ml",
        detalhe="conta reutilizada ou criada",
    )
    return account


def credencial_ml_da_conta(db: Session, user_id_ml: int) -> Optional[dict[str, Any]]:
    account = db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == PROVIDER_ML,
            IntegrationAccount.external_account_id == str(user_id_ml),
        )
    )
    if account is None:
        return None
    cred = db.scalar(
        select(IntegrationCredential).where(
            IntegrationCredential.account_id == account.id,
            IntegrationCredential.auth_type == "oauth",
        )
    )
    if cred is None:
        return None
    return {
        "account": account,
        "access_token": decrypt_secret(cred.access_token_enc),
        "refresh_token": decrypt_secret(cred.refresh_token_enc),
        "expires_at": cred.expires_at,
        "credential": cred,
    }


def lock_refresh_conta(db: Session, account_id: int) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 810000000 + int(account_id)})


def sincronizar_tokens_ml_legado(
    db: Session,
    *,
    user_id_ml: int,
    access_token: str,
    refresh_token: Optional[str],
    expires_at: datetime,
) -> None:
    """Espelha o token central nas conexões legadas da mesma conta, sem cruzar leitura de tenant."""
    rows = db.scalars(select(MLConexao).where(MLConexao.user_id_ml == user_id_ml)).all()
    agora = _utcnow()
    for row in rows:
        row.access_token = access_token
        if refresh_token:
            row.refresh_token = refresh_token
        row.expires_at = expires_at
        row.atualizado_em = agora


def backfill_ml(db: Session) -> dict[str, int]:
    """Cada user_id_ml vira uma conta; cada ml_conexoes vira associação. Não redistribui pacotes."""
    conexoes = db.scalars(select(MLConexao).order_by(MLConexao.criado_em.asc(), MLConexao.id.asc())).all()
    contas = 0
    links = 0
    vistos: set[int] = set()
    for conexao in conexoes:
        account = upsert_account(
            db,
            provider=PROVIDER_ML,
            external_account_id=str(conexao.user_id_ml),
            nickname=conexao.user_nickname_ml,
            origem_sub_base=conexao.sub_base,
        )
        if conexao.user_id_ml not in vistos:
            upsert_oauth_credential(
                db,
                account_id=int(account.id),
                access_token=conexao.access_token,
                refresh_token=conexao.refresh_token,
                expires_at=conexao.expires_at,
            )
            vistos.add(conexao.user_id_ml)
            contas += 1
        upsert_commercial_link(
            db,
            account_id=int(account.id),
            sub_base=conexao.sub_base,
            id_base=conexao.id_base,
            origem="backfill",
        )
        links += 1
    registrar_auth_event(db, account_id=None, sub_base=None, evento="backfill_ml", detalhe=f"contas={contas} links={links}")
    db.commit()
    return {"contas": contas, "associacoes": links}


def backfill_shopee(db: Session) -> dict[str, int]:
    """Cada shop_id vira uma conta; cada shopee_tokens com sub_base vira associação."""
    tokens = db.scalars(select(ShopeeToken).order_by(ShopeeToken.criado_em.asc(), ShopeeToken.id.asc())).all()
    contas = 0
    links = 0
    vistos: set[int] = set()
    for token in tokens:
        sub = (token.sub_base or "").strip()
        if not sub or sub.startswith("sc1."):
            continue
        account = upsert_account(
            db,
            provider=PROVIDER_SHOPEE,
            external_account_id=str(token.shop_id),
            nickname=token.shop_name,
            origem_sub_base=sub,
        )
        if int(token.shop_id) not in vistos:
            upsert_oauth_credential(
                db,
                account_id=int(account.id),
                access_token=token.access_token,
                refresh_token=token.refresh_token,
                expires_at=token.expires_at,
            )
            vistos.add(int(token.shop_id))
            contas += 1
        upsert_commercial_link(
            db,
            account_id=int(account.id),
            sub_base=sub,
            id_base=token.id_base,
            origem="backfill",
        )
        links += 1
    registrar_auth_event(
        db, account_id=None, sub_base=None, evento="backfill_shopee", detalhe=f"contas={contas} links={links}"
    )
    db.commit()
    return {"contas": contas, "associacoes": links}


def links_ativos_da_conta(db: Session, account_id: int) -> list[IntegrationCommercialLink]:
    return list(
        db.scalars(
            select(IntegrationCommercialLink).where(
                IntegrationCommercialLink.account_id == account_id,
                IntegrationCommercialLink.status == "ativo",
            )
        ).all()
    )


def contas_ml_da_sub_base(db: Session, sub_base: str) -> list[dict[str, Any]]:
    """Contas ML associadas ao tenant, inclusive quando o token vive só no Hub."""
    sub = (sub_base or "").strip()
    links = list(
        db.scalars(
            select(IntegrationCommercialLink).where(
                IntegrationCommercialLink.sub_base == sub,
                IntegrationCommercialLink.status == "ativo",
            )
        ).all()
    )
    out: list[dict[str, Any]] = []
    vistos: set[str] = set()
    for link in links:
        account = db.get(IntegrationAccount, link.account_id)
        if account is None or account.provider != PROVIDER_ML:
            continue
        if account.external_account_id in vistos:
            continue
        vistos.add(account.external_account_id)
        out.append(
            {
                "user_id_ml": int(account.external_account_id),
                "id_base": link.id_base,
                "nickname": account.nickname,
                "account_id": int(account.id),
            }
        )
    return out


def conta_ml_por_sender(db: Session, sender_id: str) -> Optional[IntegrationAccount]:
    return db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == PROVIDER_ML,
            IntegrationAccount.external_account_id == str(sender_id).strip(),
        )
    )

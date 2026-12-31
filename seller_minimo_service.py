"""Cadastro mínimo do seller, reuso de autenticação e cobertura entre owners."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from cobertura_cep_service import list_prefixos_ativos
from hub_coverage import faixas_sobrepoem, prefixo_para_faixa
from models import BasePreco, MLConexao, ShopeeToken

MSG_COBERTURA_SOBREPOSTA = (
    "Esta operação cobre a mesma área de outra operação já autenticada para a sua loja."
)


def nome_placeholder_seller(base: Optional[BasePreco]) -> bool:
    if base is None:
        return True
    nome = (getattr(base, "base", None) or "").strip()
    if not nome:
        return True
    id_base = getattr(base, "id_base", None)
    return bool(id_base) and nome == f"Seller {int(id_base)}"


def nome_exibicao_seller(
    base: Optional[BasePreco],
    *,
    nickname: Optional[str] = None,
    canal: Optional[str] = None,
    canal_id: Optional[int] = None,
) -> str:
    nome = ((getattr(base, "base", None) or "") if base is not None else "").strip()
    if nome and not nome_placeholder_seller(base):
        return nome
    nick = (nickname or "").strip()
    if nick:
        return nick
    if canal == "ml" and canal_id:
        return f"Mercado Livre {int(canal_id)}"
    if canal == "shopee" and canal_id:
        return f"Shopee {int(canal_id)}"
    if base is not None and getattr(base, "id_base", None):
        return f"Seller {int(base.id_base)}"
    return "Seller"


def _nome_operacional_minimo(
    *,
    canal: Optional[str] = None,
    canal_id: Optional[int] = None,
    nickname: Optional[str] = None,
) -> Optional[str]:
    nick = (nickname or "").strip()
    if nick:
        return nick[:80]
    if canal == "ml" and canal_id:
        return f"Mercado Livre {int(canal_id)}"
    if canal == "shopee" and canal_id:
        return f"Shopee {int(canal_id)}"
    return None


def _nome_livre(db: Session, sub_base: str, nome: str, id_base: Optional[int] = None) -> bool:
    stmt = select(BasePreco.id_base).where(BasePreco.sub_base == sub_base, BasePreco.base == nome)
    if id_base:
        stmt = stmt.where(BasePreco.id_base != int(id_base))
    return db.scalar(stmt.limit(1)) is None


def _escolher_nome_minimo(
    db: Session,
    sub_base: str,
    *,
    canal: Optional[str] = None,
    canal_id: Optional[int] = None,
    nickname: Optional[str] = None,
    id_base: Optional[int] = None,
) -> Optional[str]:
    candidatos = []
    nick = _nome_operacional_minimo(nickname=nickname)
    if nick:
        candidatos.append(nick)
    canal_nome = _nome_operacional_minimo(canal=canal, canal_id=canal_id)
    if canal_nome and canal_nome not in candidatos:
        candidatos.append(canal_nome)
    for nome in candidatos:
        if _nome_livre(db, sub_base, nome, id_base=id_base):
            return nome
    return canal_nome or nick


def _seller_existente_do_canal(
    db: Session,
    sub_base: str,
    *,
    canal: Optional[str] = None,
    canal_id: Optional[int] = None,
    nickname: Optional[str] = None,
) -> Optional[BasePreco]:
    """Reusa o cadastro da mesma loja nesta sub_base, inclusive depois de desvincular."""
    if canal == "ml" and canal_id:
        conexao = db.scalar(
            select(MLConexao)
            .where(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == int(canal_id))
            .order_by(MLConexao.id.desc())
            .limit(1)
        )
        if conexao is not None and conexao.id_base:
            row = db.scalar(
                select(BasePreco).where(
                    BasePreco.id_base == int(conexao.id_base),
                    BasePreco.sub_base == sub_base,
                )
            )
            if row is not None:
                return row
    if canal == "shopee" and canal_id:
        token = db.scalar(
            select(ShopeeToken)
            .where(ShopeeToken.sub_base == sub_base, ShopeeToken.shop_id == int(canal_id))
            .order_by(ShopeeToken.id.desc())
            .limit(1)
        )
        if token is not None and token.id_base:
            row = db.scalar(
                select(BasePreco).where(
                    BasePreco.id_base == int(token.id_base),
                    BasePreco.sub_base == sub_base,
                )
            )
            if row is not None:
                return row
    nomes = []
    nick = _nome_operacional_minimo(nickname=nickname)
    if nick:
        nomes.append(nick)
    canal_nome = _nome_operacional_minimo(canal=canal, canal_id=canal_id)
    if canal_nome and canal_nome not in nomes:
        nomes.append(canal_nome)
    for candidato in nomes:
        row = db.scalar(
            select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.base == candidato).limit(1)
        )
        if row is not None:
            return row
    return None


def garantir_seller_minimo(
    db: Session,
    sub_base: str,
    *,
    id_base: Optional[int] = None,
    canal: Optional[str] = None,
    canal_id: Optional[int] = None,
    nickname: Optional[str] = None,
) -> BasePreco:
    sub = (sub_base or "").strip()
    nome = _escolher_nome_minimo(
        db, sub, canal=canal, canal_id=canal_id, nickname=nickname, id_base=id_base
    )
    if id_base:
        row = db.scalar(
            select(BasePreco).where(BasePreco.id_base == int(id_base), BasePreco.sub_base == sub)
        )
        if row is not None:
            if not row.ativo:
                row.ativo = True
            if nome_placeholder_seller(row) and nome:
                row.base = nome
            return row
        raise ValueError("Seller não encontrado nesta sub_base.")
    existente = _seller_existente_do_canal(
        db, sub, canal=canal, canal_id=canal_id, nickname=nickname
    )
    if existente is not None:
        if not existente.ativo:
            existente.ativo = True
        if nome_placeholder_seller(existente) and nome:
            existente.base = nome
        return existente
    row = BasePreco(
        base=nome,
        sub_base=sub,
        username=None,
        shopee=0,
        ml=0,
        avulso=0,
        ativo=True,
    )
    db.add(row)
    db.flush()
    if not (row.base or "").strip():
        row.base = f"Seller {int(row.id_base)}"
        db.flush()
    return row


def _faixas_da_sub(db: Session, sub_base: str) -> Optional[list[tuple[int, int]]]:
    prefixos = list_prefixos_ativos(db, sub_base)
    if not prefixos:
        return None
    faixas: list[tuple[int, int]] = []
    for prefixo in prefixos:
        faixa = prefixo_para_faixa(prefixo)
        if faixa:
            faixas.append((int(faixa[0]), int(faixa[1])))
    return faixas or None


def coberturas_sobrepoem(db: Session, sub_a: str, sub_b: str) -> bool:
    faixas_a = _faixas_da_sub(db, sub_a)
    faixas_b = _faixas_da_sub(db, sub_b)
    if faixas_a is None or faixas_b is None:
        return True
    for a in faixas_a:
        for b in faixas_b:
            if faixas_sobrepoem(a, b):
                return True
    return False


def _subs_ml(db: Session, user_id_ml: int) -> list[str]:
    rows = db.scalars(select(MLConexao.sub_base).where(MLConexao.user_id_ml == int(user_id_ml))).all()
    return sorted({(s or "").strip() for s in rows if (s or "").strip()})


def _subs_shopee(db: Session, shop_id: int) -> list[str]:
    rows = db.scalars(select(ShopeeToken.sub_base).where(ShopeeToken.shop_id == int(shop_id))).all()
    return sorted({(s or "").strip() for s in rows if (s or "").strip()})


def cobertura_conflita_ml(db: Session, user_id_ml: int, sub_base: str) -> bool:
    atual = (sub_base or "").strip()
    for outra in _subs_ml(db, user_id_ml):
        if outra != atual and coberturas_sobrepoem(db, atual, outra):
            return True
    return False


def cobertura_conflita_shopee(db: Session, shop_id: int, sub_base: str) -> bool:
    atual = (sub_base or "").strip()
    for outra in _subs_shopee(db, shop_id):
        if outra != atual and coberturas_sobrepoem(db, atual, outra):
            return True
    return False


def cobertura_atual_conflita_com_outras(db: Session, sub_base: str) -> bool:
    """Revalida lojas já autenticadas desta sub_base contra os outros owners."""
    atual = (sub_base or "").strip()
    if not atual:
        return False
    ids_ml = db.scalars(select(MLConexao.user_id_ml).where(MLConexao.sub_base == atual)).all()
    for user_id_ml in {int(v) for v in ids_ml if v is not None}:
        if cobertura_conflita_ml(db, user_id_ml, atual):
            return True
    ids_shopee = db.scalars(select(ShopeeToken.shop_id).where(ShopeeToken.sub_base == atual)).all()
    for shop_id in {int(v) for v in ids_shopee if v is not None}:
        if cobertura_conflita_shopee(db, shop_id, atual):
            return True
    return False


def ml_ja_autenticado(db: Session, user_id_ml: int) -> bool:
    return bool(_subs_ml(db, user_id_ml))


def shopee_ja_autenticado(db: Session, shop_id: int) -> bool:
    return bool(_subs_shopee(db, shop_id))


def conexao_ml_local(db: Session, sub_base: str, id_base: Optional[int]) -> Optional[MLConexao]:
    if not id_base:
        return None
    return db.scalar(
        select(MLConexao)
        .where(MLConexao.sub_base == sub_base, MLConexao.id_base == int(id_base))
        .order_by(MLConexao.id.desc())
        .limit(1)
    )


def conexao_shopee_local(db: Session, sub_base: str, id_base: Optional[int]) -> Optional[ShopeeToken]:
    if not id_base:
        return None
    return db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.sub_base == sub_base, ShopeeToken.id_base == int(id_base))
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )


def reusar_ml_na_sub_base(db: Session, user_id_ml: int, sub_base: str) -> Optional[MLConexao]:
    """Copia tokens de outra sub_base só para esta, sem devolver dado do outro tenant."""
    local = db.scalar(
        select(MLConexao)
        .where(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == int(user_id_ml))
        .order_by(MLConexao.id.desc())
        .limit(1)
    )
    if local is not None:
        return local
    origem = db.scalar(
        select(MLConexao)
        .where(MLConexao.user_id_ml == int(user_id_ml), MLConexao.sub_base != sub_base)
        .order_by(MLConexao.atualizado_em.desc(), MLConexao.id.desc())
        .limit(1)
    )
    if origem is None:
        return None
    row = MLConexao(
        sub_base=sub_base,
        user_id_ml=int(user_id_ml),
        user_nickname_ml=origem.user_nickname_ml,
        access_token=origem.access_token,
        refresh_token=origem.refresh_token,
        expires_at=origem.expires_at,
        atualizado_em=datetime.utcnow(),
    )
    db.add(row)
    db.flush()
    return row


def reusar_shopee_na_sub_base(db: Session, shop_id: int, sub_base: str) -> Optional[ShopeeToken]:
    local = db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.sub_base == sub_base, ShopeeToken.shop_id == int(shop_id))
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )
    if local is not None:
        return local
    origem = db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.shop_id == int(shop_id), ShopeeToken.sub_base != sub_base)
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )
    if origem is None:
        return None
    row = ShopeeToken(
        shop_id=int(shop_id),
        main_account_id=origem.main_account_id,
        sub_base=sub_base,
        shop_name=origem.shop_name,
        access_token=origem.access_token,
        refresh_token=origem.refresh_token,
        expires_at=origem.expires_at,
    )
    db.add(row)
    db.flush()
    return row


def replicar_tokens_ml(db: Session, user_id_ml: int, access_token: str, refresh_token: Optional[str], expires_at) -> None:
    """Mantém o mesmo access/refresh da loja em todas as conexões já existentes."""
    rows = db.scalars(select(MLConexao).where(MLConexao.user_id_ml == int(user_id_ml))).all()
    agora = datetime.utcnow()
    for row in rows:
        row.access_token = access_token
        if refresh_token:
            row.refresh_token = refresh_token
        row.expires_at = expires_at
        row.atualizado_em = agora


def replicar_tokens_shopee(
    db: Session,
    shop_id: int,
    access_token: str,
    refresh_token: Optional[str],
    expires_at,
) -> None:
    rows = db.scalars(select(ShopeeToken).where(ShopeeToken.shop_id == int(shop_id))).all()
    for row in rows:
        row.access_token = access_token
        if refresh_token:
            row.refresh_token = refresh_token
        if expires_at is not None:
            row.expires_at = expires_at

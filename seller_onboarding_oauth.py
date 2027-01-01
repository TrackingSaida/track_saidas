"""OAuth do onboarding do seller: state opaco, vínculo e redirecionamento."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import quote, urlparse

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


ORIGENS_RETORNO = {
    "https://rotevo-web-homol.onrender.com",
    "https://rotevo-app.com.br",
    "https://www.rotevo-app.com.br",
    "https://tracking-saidas.com.br",
    "https://www.tracking-saidas.com.br",
}


def frontend_base() -> str:
    return (os.getenv("ML_AFTER_CALLBACK", "https://tracking-saidas.com.br/") or "").rstrip("/")


def origem_retorno_segura(valor: Optional[str]) -> Optional[str]:
    bruto = (valor or "").strip().rstrip("/")
    if not bruto:
        return None
    parsed = urlparse(bruto)
    if parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.path not in ("", "/"):
        return None
    origem = f"{parsed.scheme}://{parsed.netloc}"
    if origem in ORIGENS_RETORNO:
        return origem
    if parsed.hostname in ("127.0.0.1", "localhost") and parsed.scheme == "http":
        return origem
    return None


def origem_do_pedido(valor: Optional[str]) -> Optional[str]:
    bruto = (valor or "").strip()
    if not bruto:
        return None
    parsed = urlparse(bruto)
    if parsed.scheme and parsed.netloc:
        return origem_retorno_segura(f"{parsed.scheme}://{parsed.netloc}")
    return origem_retorno_segura(bruto)


def frontend_inicio_oauth() -> Optional[str]:
    return origem_retorno_segura(frontend_base())


def origem_inicio_oauth(origem_pedido: Optional[str] = None, referer: Optional[str] = None) -> Optional[str]:
    return origem_do_pedido(origem_pedido) or origem_do_pedido(referer) or frontend_inicio_oauth()


def uso_token_do_ctx(ctx: OnboardingOAuth) -> str:
    uso = ctx.uso
    tk = (getattr(uso, "uso_token", None) or "").strip()
    if not tk:
        tk = secrets.token_urlsafe(24)
        uso.uso_token = tk
    return tk


def url_onboarding(
    token: str,
    uso_token: Optional[str] = None,
    origem: Optional[str] = None,
    **params: str,
) -> str:
    q = ["c=" + quote(token, safe="")]
    uso = (uso_token or "").strip()
    if uso:
        q.append("u=" + quote(uso, safe=""))
    for k, v in params.items():
        if v:
            q.append(f"{k}=" + quote(str(v), safe=""))
    base = origem_retorno_segura(origem) or origem_retorno_segura(frontend_base())
    if not base:
        raise ValueError("retorno")
    return base + "/onboarding-seller.html?" + "&".join(q)


def url_retorno_onboarding(ctx: OnboardingOAuth, **params: str) -> str:
    origem = origem_retorno_segura(getattr(ctx.uso, "retorno_origem", None))
    return url_onboarding(ctx.token, uso_token=uso_token_do_ctx(ctx), origem=origem, **params)


def url_sucesso_onboarding(ctx: OnboardingOAuth, success_page: str, **params: str) -> str:
    origem = origem_retorno_segura(getattr(ctx.uso, "retorno_origem", None))
    pagina = (success_page or "").strip().split("?")[0]
    parsed = urlparse(pagina)
    if not origem or not ctx.token or parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("retorno")
    q = [
        "continuar=1",
        "retorno=" + quote(origem, safe=""),
        "c=" + quote(ctx.token, safe=""),
        "u=" + quote(uso_token_do_ctx(ctx), safe=""),
    ]
    for k, v in params.items():
        if v:
            q.append(f"{k}=" + quote(str(v), safe=""))
    return pagina + "?" + "&".join(q)


def url_onboarding_invalido() -> str:
    base = origem_retorno_segura(frontend_base())
    if not base:
        base = "https://rotevo-web-homol.onrender.com"
    return base + "/onboarding-seller.html?erro=link"


def url_retorno_invalido(db: Session, state: Optional[str]) -> str:
    """Devolve o convite original quando o state sc1. não puder seguir o fluxo."""
    st = (state or "").strip()
    token = None
    uso_token = None
    origem = None
    if eh_state_onboarding(st):
        uso = db.scalar(select(SellerConviteUso).where(SellerConviteUso.oauth_state == st))
        convite = None
        if uso is not None:
            convite = db.get(SellerConvite, int(uso.convite_id))
            uso_token = (uso.uso_token or "").strip() or None
            origem = origem_retorno_segura(getattr(uso, "retorno_origem", None))
        if convite is None:
            convite = db.scalar(select(SellerConvite).where(SellerConvite.oauth_state == st))
        if convite is not None:
            token = (convite.token or "").strip() or None
    if token:
        try:
            return url_onboarding(token, uso_token=uso_token, origem=origem, erro="link")
        except ValueError:
            return url_onboarding_invalido()
    return url_onboarding_invalido()


def aplicar_cep_pendente(db: Session, ctx: OnboardingOAuth) -> None:
    cep = (getattr(ctx.uso, "cep_informado", None) or "").strip()
    if not cep or not ctx.id_base:
        return
    from seller_convite_routes import _owner_da_sub_base, _upsert_dados

    owner = _owner_da_sub_base(db, ctx.sub_base)
    if owner is None:
        return
    _upsert_dados(
        db,
        owner,
        int(ctx.id_base),
        {
            "cnpj": "",
            "cep": cep,
            "rua": "",
            "numero": "",
            "complemento": "",
            "bairro": "",
            "cidade": "",
            "estado": "",
        },
    )


def nome_operacao_exibivel(valor: Optional[str]) -> Optional[str]:
    nome = (valor or "").strip()
    if not nome or eh_state_onboarding(nome):
        return None
    return nome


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
        if bool(getattr(base, "entrega_pedidos", False)):
            return False
        ctx.id_base = int(base.id_base)
        ctx.uso.id_base = ctx.id_base
    aplicar_cep_pendente(db, ctx)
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
    # Reaproveita a conexão desta sub_base, inclusive com id_base nulo. Não copia token de outro tenant.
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
        if bool(getattr(base, "entrega_pedidos", False)):
            return False
        ctx.id_base = int(base.id_base)
        ctx.uso.id_base = ctx.id_base
    aplicar_cep_pendente(db, ctx)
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
    # Reaproveita a conexão desta sub_base, inclusive com id_base nulo. Não copia token de outro tenant.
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
    db.add(ctx.uso)
    db.commit()
    return True


def owner_nome(db: Session, sub_base: str) -> Optional[str]:
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base).limit(1))
    if not owner:
        return None
    return (getattr(owner, "nome_fantasia", None) or "").strip() or None

"""Retorno OAuth do onboarding: resolve o convite e devolve o seller ao wizard."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote, urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import SellerConvite, SellerConviteUso
from oauth_state_owner import eh_state_onboarding, nome_operacao_exibivel, resolver_sub_base_do_state

ORIGENS_RETORNO = {
    "https://rotevo-web-homol.onrender.com",
    "https://rotevo-app.com.br",
    "https://www.rotevo-app.com.br",
    "https://tracking-saidas.com.br",
    "https://www.tracking-saidas.com.br",
    "http://127.0.0.1",
    "http://localhost",
}


@dataclass
class OnboardingOAuth:
    convite: SellerConvite
    uso: SellerConviteUso
    sub_base: str
    id_base: int
    token: str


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


def frontend_inicio_oauth() -> Optional[str]:
    return origem_retorno_segura(os.getenv("ML_AFTER_CALLBACK", ""))


def resolver_state_onboarding(db: Session, state: Optional[str]) -> Optional[OnboardingOAuth]:
    sub_base = resolver_sub_base_do_state(db, state)
    if sub_base is None:
        return None
    st = (state or "").strip()
    uso = db.scalar(select(SellerConviteUso).where(SellerConviteUso.oauth_state == st))
    convite = db.get(SellerConvite, int(uso.convite_id)) if uso is not None else None
    if uso is None or convite is None:
        raise ValueError("invalido")
    if uso.id_base is None and convite.tipo == "seller" and convite.id_base:
        uso.id_base = int(convite.id_base)
    return OnboardingOAuth(
        convite=convite,
        uso=uso,
        sub_base=sub_base,
        id_base=int(uso.id_base) if uso.id_base is not None else 0,
        token=(convite.token or "").strip(),
    )


def uso_token_do_ctx(ctx: OnboardingOAuth) -> str:
    tk = (getattr(ctx.uso, "uso_token", None) or "").strip()
    if not tk:
        tk = secrets.token_urlsafe(24)
        ctx.uso.uso_token = tk
    return tk


def origem_do_ctx(ctx: OnboardingOAuth) -> Optional[str]:
    return origem_retorno_segura(getattr(ctx.uso, "retorno_origem", None))


def url_onboarding(origem: str, token: str, uso_token: Optional[str] = None, **params: str) -> str:
    q = ["c=" + quote(token, safe="")]
    uso = (uso_token or "").strip()
    if uso:
        q.append("u=" + quote(uso, safe=""))
    for k, v in params.items():
        if v:
            q.append(f"{k}=" + quote(str(v), safe=""))
    return origem.rstrip("/") + "/onboarding-seller.html?" + "&".join(q)


def gravar_uso_retorno(db: Session, ctx: OnboardingOAuth) -> None:
    uso_token_do_ctx(ctx)
    db.add(ctx.uso)
    db.commit()


def url_retorno_onboarding(ctx: OnboardingOAuth, **params: str) -> str:
    origem = origem_do_ctx(ctx)
    if not origem or not ctx.token:
        raise ValueError("retorno")
    return url_onboarding(origem, ctx.token, uso_token=uso_token_do_ctx(ctx), **params)


def url_sucesso_onboarding(ctx: OnboardingOAuth, success_page: str, **params: str) -> str:
    origem = origem_do_ctx(ctx)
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


def url_retorno_invalido(db: Session, state: Optional[str]) -> str:
    st = (state or "").strip()
    uso = None
    convite = None
    if eh_state_onboarding(st):
        uso = db.scalar(select(SellerConviteUso).where(SellerConviteUso.oauth_state == st))
        if uso is not None:
            convite = db.get(SellerConvite, int(uso.convite_id))
        if convite is None:
            convite = db.scalar(select(SellerConvite).where(SellerConvite.oauth_state == st))
    origem = origem_retorno_segura(getattr(uso, "retorno_origem", None) if uso is not None else None)
    token = (getattr(convite, "token", None) or "").strip() if convite is not None else ""
    uso_token = (getattr(uso, "uso_token", None) or "").strip() if uso is not None else ""
    if origem and token:
        return url_onboarding(origem, token, uso_token=uso_token or None, erro="link")
    base = origem_retorno_segura(os.getenv("ML_AFTER_CALLBACK", "")) or "https://rotevo-app.com.br"
    return f"{base}/autenticacao-sucesso.html?ml=erro&erro=1"

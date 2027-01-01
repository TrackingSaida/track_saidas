# ml_int_routes.py - Rotas ML Int (OAuth, sellers, envios, volume, etiqueta)
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlencode

import requests
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from sqlalchemy import select

from auth import get_current_user
from cobertura_cep_service import cep_coberto, list_prefixos_ativos
from db import get_db
from models import BasePreco, MLConexao, Owner, User
from ml_int_envios_pure import ml_shipment_destinatario
from ml_int_service import (
    saidas_existentes_por_shipment,
    exchange_code_for_token,
    fetch_orders_search,
    fetch_shipment,
    fetch_shipments_by_tracking,
    get_me,
    get_valid_access_token,
    listar_envios_flex_pendentes,
    ml_conexao_status,
    sync_envios_sub_base,
)


def _normalize_sub_base(value: str | None) -> str:
    return (value or "").strip()


def _upsert_ml_conexao(
    db: Session,
    *,
    user_id_ml: int,
    sub_base_value: str,
    access_token: str,
    refresh_token: str | None,
    expires_at: datetime,
    nickname: str,
) -> MLConexao:
    """
    Atualiza a conexão mais recente do par (user_id_ml, sub_base) e remove duplicatas.
    Evita múltiplas linhas do mesmo seller na mesma sub_base.
    """
    existentes = (
        db.query(MLConexao)
        .filter(
            MLConexao.user_id_ml == user_id_ml,
            MLConexao.sub_base == sub_base_value,
        )
        .order_by(MLConexao.criado_em.desc(), MLConexao.id.desc())
        .all()
    )
    if existentes:
        principal = existentes[0]
        principal.access_token = access_token
        if refresh_token:
            principal.refresh_token = refresh_token
        principal.expires_at = expires_at
        principal.atualizado_em = datetime.utcnow()
        if nickname:
            principal.user_nickname_ml = nickname
        for dup in existentes[1:]:
            db.delete(dup)
        db.commit()
        db.refresh(principal)
        return principal

    novo = MLConexao(
        sub_base=sub_base_value,
        user_id_ml=user_id_ml,
        user_nickname_ml=nickname or None,
        access_token=access_token,
        refresh_token=refresh_token or "",
        expires_at=expires_at,
    )
    db.add(novo)
    db.commit()
    db.refresh(novo)
    return novo

router = APIRouter(prefix="/ml-int", tags=["ML Int"])

ML_AUTH_BASE = "https://auth.mercadolivre.com.br/authorization"
ML_REDIRECT_URI_INT = os.getenv("ML_REDIRECT_URI_ML_INT") or os.getenv("ML_REDIRECT_URI")
FRONTEND_AFTER_CALLBACK = os.getenv("ML_AFTER_CALLBACK", "https://tracking-saidas.com.br/")


# ---------- OAuth: connect (sem auth) ----------
@router.get("/connect")
def ml_int_connect(state: str = Query("", alias="state")):
    """Gera URL de autorização ML. Frontend deve passar state=sub_base (ou valor codificado)."""
    client_id = os.getenv("ML_CLIENT_ID")
    redirect_uri = ML_REDIRECT_URI_INT
    if not client_id or not redirect_uri:
        raise HTTPException(500, "ML_CLIENT_ID ou ML_REDIRECT_URI não configurados.")
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri}
    if state:
        q["state"] = state
    params = urlencode(q)
    return {"auth_url": f"{ML_AUTH_BASE}?{params}"}


# ---------- OAuth: callback (sem auth) ----------
@router.get("/callback")
def ml_int_callback(
    code: str = Query(...),
    state: str = Query(""),
    db: Session = Depends(get_db),
):
    """Troca code por token, grava ml_conexoes com sub_base = state, redireciona para sucesso."""
    if not ML_REDIRECT_URI_INT:
        raise HTTPException(500, "ML_REDIRECT_URI não configurado.")

    onboarding_ctx = None
    from seller_onboarding_oauth import (
        eh_state_onboarding,
        resolver_state_onboarding,
        url_retorno_invalido,
        url_retorno_onboarding,
        url_sucesso_onboarding,
        vincular_ml_onboarding,
    )

    if eh_state_onboarding(state):
        try:
            onboarding_ctx = resolver_state_onboarding(db, state)
        except ValueError:
            return RedirectResponse(url=url_retorno_invalido(db, state))
        if onboarding_ctx is None or not (onboarding_ctx.sub_base or "").strip():
            return RedirectResponse(url=url_retorno_invalido(db, state))
        sub_base_value = onboarding_ctx.sub_base
    else:
        sub_base_value = _normalize_sub_base(state)
        if eh_state_onboarding(sub_base_value):
            return RedirectResponse(url=url_retorno_invalido(db, state))

    try:
        token_data = exchange_code_for_token(code, ML_REDIRECT_URI_INT)
    except requests.HTTPError as e:
        raise HTTPException(e.response.status_code, e.response.text or "Erro ao obter token")
    access_token = token_data["access_token"]
    refresh_token = token_data.get("refresh_token")
    expires_in = token_data.get("expires_in", 3600)
    user_me = get_me(access_token)
    user_id_ml = user_me["id"]

    base_url = (FRONTEND_AFTER_CALLBACK or "").rstrip("/")
    success_page = f"{base_url}/autenticacao-sucesso.html"

    expires_at = datetime.utcnow() + timedelta(seconds=expires_in)
    nickname = (user_me.get("nickname") or "").strip()
    ja_autenticado = False
    from seller_minimo_service import cobertura_conflita_ml, detalhe_conflito_loja, ml_ja_autenticado

    ja_autenticado = bool(ml_ja_autenticado(db, int(user_id_ml)))
    if sub_base_value and cobertura_conflita_ml(db, int(user_id_ml), sub_base_value):
        detalhe = detalhe_conflito_loja(
            db, sub_base_value, canal="ml", canal_id=int(user_id_ml), nickname=nickname
        ) or {}
        loja = detalhe.get("loja") or nickname or f"Mercado Livre {int(user_id_ml)}"
        areas = detalhe.get("areas") or ""
        if onboarding_ctx is not None:
            try:
                return RedirectResponse(
                    url=url_retorno_onboarding(
                        onboarding_ctx, ml="erro", motivo="cobertura", loja=loja, areas=areas
                    )
                )
            except ValueError:
                return RedirectResponse(url=url_retorno_invalido(db, state))
        return RedirectResponse(
            url=(
                f"{base_url}/tracking-autenticacao.html?ml=erro&motivo=cobertura"
                f"&loja={quote(loja, safe='')}&areas={quote(areas, safe='')}"
            )
        )

    # Nome fantasia do owner para exibir na página de sucesso (prioridade sobre sub_base)
    nome_fantasia = None
    if sub_base_value:
        owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base_value))
        if owner:
            nome_fantasia = (getattr(owner, "nome_fantasia", None) or "").strip() or None
        if onboarding_ctx is None and owner is not None:
            from clientes_modo import owner_trabalha_com_sellers

            if not owner_trabalha_com_sellers(owner):
                return RedirectResponse(
                    url=f"{base_url}/tracking-autenticacao.html?ml=erro&motivo=modo"
                )

    def success_url() -> str:
        params = ["ml=ok"]
        if sub_base_value:
            params.append("sub_base=" + quote(sub_base_value, safe=""))
        from seller_onboarding_oauth import nome_operacao_exibivel

        nome_ok = nome_operacao_exibivel(nome_fantasia)
        if nome_ok:
            params.append("nome_fantasia=" + quote(nome_ok, safe=""))
        if nickname:
            params.append("seller_name=" + quote(nickname, safe=""))
        params.append("v=2")
        params.append("_t=" + str(int(time.time())))
        return success_page + "?" + "&".join(params)

    conexao_ja_existia = False
    if onboarding_ctx is not None and sub_base_value:
        conexao_ja_existia = (
            db.query(MLConexao)
            .filter(
                MLConexao.sub_base == sub_base_value,
                MLConexao.user_id_ml == int(user_id_ml),
            )
            .first()
            is not None
        )
    _upsert_ml_conexao(
        db,
        user_id_ml=user_id_ml,
        sub_base_value=sub_base_value,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        nickname=nickname,
    )
    from seller_minimo_service import replicar_tokens_ml

    replicar_tokens_ml(db, int(user_id_ml), access_token, refresh_token, expires_at)
    db.commit()
    id_base_hub = None
    if (
        onboarding_ctx is None
        and sub_base_value
        and not eh_state_onboarding(state)
        and not eh_state_onboarding(sub_base_value)
    ):
        try:
            from seller_minimo_service import vincular_ml_apos_autenticacao

            id_base_hub = vincular_ml_apos_autenticacao(
                db, sub_base_value, int(user_id_ml), nickname=nickname
            )
            db.commit()
        except Exception:
            db.rollback()
            id_base_hub = None
    try:
        from hub_accounts_service import registrar_oauth_ml

        registrar_oauth_ml(
            db,
            user_id_ml=int(user_id_ml),
            sub_base=sub_base_value,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            nickname=nickname,
            id_base=id_base_hub,
        )
        db.commit()
    except Exception:
        db.rollback()
    if onboarding_ctx is not None:
        vinculado = False
        try:
            vinculado = bool(
                vincular_ml_onboarding(db, onboarding_ctx, int(user_id_ml), nickname=nickname)
            )
        except Exception:
            db.rollback()
        if not vinculado:
            db.rollback()
            if not conexao_ja_existia:
                orfas = (
                    db.query(MLConexao)
                    .filter(MLConexao.sub_base == sub_base_value, MLConexao.user_id_ml == int(user_id_ml), MLConexao.id_base.is_(None))
                    .all()
                )
                for orfa in orfas:
                    db.delete(orfa)
                db.commit()
        elif onboarding_ctx.id_base:
            try:
                from hub_accounts_service import registrar_oauth_ml

                registrar_oauth_ml(
                    db,
                    user_id_ml=int(user_id_ml),
                    sub_base=sub_base_value,
                    access_token=access_token,
                    refresh_token=refresh_token,
                    expires_at=expires_at,
                    nickname=nickname,
                    id_base=int(onboarding_ctx.id_base),
                )
                db.commit()
            except Exception:
                db.rollback()
        from seller_onboarding_oauth import uso_token_do_ctx

        uso_token_do_ctx(onboarding_ctx)
        db.add(onboarding_ctx.uso)
        db.commit()
        try:
            params_sucesso = {
                "ml": "ok" if vinculado else "erro",
                "nome_fantasia": nome_fantasia or "",
                "seller_name": nickname or "",
            }
            if vinculado and ja_autenticado:
                params_sucesso["ja"] = "1"
            return RedirectResponse(
                url=url_sucesso_onboarding(onboarding_ctx, success_page, **params_sucesso)
            )
        except ValueError:
            return RedirectResponse(url=url_retorno_invalido(db, state))
    if eh_state_onboarding(state) or eh_state_onboarding(sub_base_value):
        return RedirectResponse(url=url_retorno_invalido(db, state))
    return RedirectResponse(url=success_url())


# ---------- Sellers (auth, filtro por sub_base) ----------
@router.get("/sellers")
def ml_int_sellers(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Lista conexões (sellers) da sub_base do usuário (1 linha por user_id_ml)."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a root e admin.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    q = db.query(MLConexao).filter(MLConexao.sub_base == sub_base)
    conexoes = q.order_by(MLConexao.criado_em.desc(), MLConexao.id.desc()).all()
    # Deduplica por seller: mantém a conexão mais recente
    vistos: set[int] = set()
    unicos: list[MLConexao] = []
    for c in conexoes:
        if c.user_id_ml in vistos:
            continue
        vistos.add(c.user_id_ml)
        unicos.append(c)
    ids_base = {c.id_base for c in unicos if c.id_base is not None}
    nomes_base = {}
    if ids_base:
        nomes_base = {
            b.id_base: b.base
            for b in db.scalars(
                select(BasePreco).where(BasePreco.id_base.in_(ids_base), BasePreco.sub_base == sub_base)
            ).all()
        }
    return [
        {
            "id": c.id,
            "user_id_ml": c.user_id_ml,
            "user_nickname_ml": c.user_nickname_ml,
            "sub_base": c.sub_base,
            "status": ml_conexao_status(c),
            "criado_em": c.criado_em.isoformat() if c.criado_em else None,
            "id_base": c.id_base,
            "base_nome": (nomes_base.get(c.id_base) or "").strip() or None,
        }
        for c in unicos
    ]


def _conexao_da_sub_base(db: Session, sub_base: str | None, user_id_ml: int) -> MLConexao | None:
    return (
        db.query(MLConexao)
        .filter(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == user_id_ml)
        .order_by(MLConexao.criado_em.desc(), MLConexao.id.desc())
        .first()
    )


def _base_vinculada(db: Session, sub_base: str | None, id_base: int | None) -> BasePreco | None:
    if id_base is None:
        return None
    return db.scalar(
        select(BasePreco).where(BasePreco.id_base == id_base, BasePreco.sub_base == sub_base)
    )


def _conta_ml_do_seller(
    db: Session, sub_base: str | None, id_base: int, exceto_user_id_ml: int
) -> MLConexao | None:
    return (
        db.query(MLConexao)
        .filter(
            MLConexao.sub_base == sub_base,
            MLConexao.id_base == id_base,
            MLConexao.user_id_ml != exceto_user_id_ml,
        )
        .order_by(MLConexao.criado_em.desc(), MLConexao.id.desc())
        .first()
    )


class VinculoSellerIn(BaseModel):
    id_base: int | None = None


@router.patch("/sellers/{user_id_ml:int}/vinculo")
def ml_int_vincular_seller(
    user_id_ml: int,
    body: VinculoSellerIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Associa (ou desassocia, com id_base=null) a conta ML a um seller cadastrado da mesma sub_base."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a root e admin.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    if not sub_base:
        raise HTTPException(400, "Usuário sem sub_base.")
    conexoes = (
        db.query(MLConexao)
        .filter(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == user_id_ml)
        .all()
    )
    if not conexoes:
        raise HTTPException(404, "Seller ML não conectado a esta sub_base.")
    base_row = None
    if body.id_base is not None:
        base_row = _base_vinculada(db, sub_base, body.id_base)
        if base_row is None:
            raise HTTPException(404, "Seller cadastrado não encontrado nesta sub_base.")
        from base_parceira_service import recusar_autenticacao_se_parceira

        recusar_autenticacao_se_parceira(base_row)
        conflito = _conta_ml_do_seller(db, sub_base, body.id_base, user_id_ml)
        if conflito is not None:
            nick = (conflito.user_nickname_ml or "").strip() or str(conflito.user_id_ml)
            raise HTTPException(
                409,
                detail={
                    "code": "seller_ja_vinculado",
                    "message": (
                        f'O seller "{base_row.base}" já está vinculado à conta {nick} do Mercado Livre. '
                        'Desvincule essa conta (selecione "Não associado") antes de vincular a esta.'
                    ),
                    "user_id_ml": conflito.user_id_ml,
                    "nickname": nick,
                    "base_nome": base_row.base,
                },
            )
    for c in conexoes:
        c.id_base = body.id_base
        c.atualizado_em = datetime.utcnow()
    if base_row is not None:
        from base_parceira_service import desmarcar_se_autenticou

        desmarcar_se_autenticou(db, base_row)
    db.commit()
    return {
        "user_id_ml": user_id_ml,
        "id_base": body.id_base,
        "base_nome": base_row.base if base_row else None,
    }


@router.delete("/sellers/{user_id_ml:int}")
def ml_int_remover_autenticacao(
    user_id_ml: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Remove a autenticação ML desta sub_base. Não apaga o seller nem outra operação."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a root e admin.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    from autenticacao_conexao_service import remover_autenticacao_ml

    return remover_autenticacao_ml(db, getattr(user, "sub_base", None), user_id_ml)


# ---------- Volume pendente (auth) ----------
@router.get("/sellers/{user_id_ml:int}/volume-pendente")
def ml_int_volume_pendente(
    user_id_ml: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Pedidos do seller ainda não entregues (para dimensionar coleta)."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    try:
        token = get_valid_access_token(db, user_id_ml, sub_base)
    except (LookupError, RuntimeError) as e:
        raise HTTPException(404, str(e))
    # Status que indicam pedido não entregue: paid, ready_to_ship, in_transit, etc.
    try:
        data = fetch_orders_search(
            token,
            user_id_ml,
            order_status="paid",
            limit=100,
            db=db,
            sub_base=sub_base,
        )
    except requests.HTTPError as e:
        raise HTTPException(e.response.status_code, e.response.text or "Erro na API ML")
    results = data.get("results") or []
    total = data.get("paging", {}).get("total", len(results))
    return {"total": total, "results": results, "seller_id": user_id_ml}


# ---------- Vendas do seller (histórico via /orders/search) ----------
@router.get("/sellers/{user_id_ml:int}/vendas")
def ml_int_vendas_seller(
    user_id_ml: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    order_status: str | None = Query(
        None,
        description="Filtro de status (ex.: paid, shipped, delivered). Se vazio, traz todos.",
    ),
    date_from: str | None = Query(
        None,
        description="Data inicial de criação do pedido (ISO 8601, ex.: 2026-03-01T00:00:00).",
    ),
    date_to: str | None = Query(
        None,
        description="Data final de criação do pedido (ISO 8601).",
    ),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, le=100),
):
    """
    Lista vendas do seller diretamente do /orders/search do Mercado Livre.
    Permite filtrar por status e intervalo de datas.
    """
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    try:
        token = get_valid_access_token(db, user_id_ml, sub_base)
    except (LookupError, RuntimeError) as e:
        raise HTTPException(404, str(e))
    try:
        data = fetch_orders_search(
            token,
            user_id_ml,
            order_status=order_status,
            date_from=date_from,
            date_to=date_to,
            offset=offset,
            limit=limit,
            db=db,
            sub_base=sub_base,
        )
    except requests.HTTPError as e:
        raise HTTPException(e.response.status_code, e.response.text or "Erro na API ML")
    return {
        "seller_id": user_id_ml,
        "paging": data.get("paging"),
        "results": data.get("results") or [],
    }


# ---------- Envios do seller (tracking + destination) ----------
@router.get("/sellers/{user_id_ml:int}/envios")
def ml_int_envios_seller(
    user_id_ml: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    dias: int = Query(7, ge=1, le=30, description="Janela de vendas (dias) a considerar."),
    max_pedidos: int = Query(300, ge=50, le=1000),
):
    """
    Prévia (somente leitura) dos envios Flex do seller prontos para coleta,
    com destinatário normalizado, indicação se já existem no sistema e se o CEP
    está na cobertura da sub_base (sem cobertura configurada, todos são cobertos).
    """
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    data = _listar_pendentes_ou_http(db, user_id_ml, sub_base, dias=dias, max_pedidos=max_pedidos)
    ja_registrados = saidas_existentes_por_shipment(db, sub_base, data["envios"])
    prefixos = list_prefixos_ativos(db, sub_base) if sub_base else []
    for envio in data["envios"]:
        envio["ja_registrado"] = envio["shipment_id"] in ja_registrados
        envio["coberto"] = cep_coberto((envio.get("destinatario") or {}).get("cep"), prefixos)
    conexao = _conexao_da_sub_base(db, sub_base, user_id_ml)
    base_row = _base_vinculada(db, sub_base, conexao.id_base if conexao else None)
    data["vinculado"] = base_row is not None
    data["base_nome"] = base_row.base if base_row else None
    return data


# ---------- Detalhe envio por id ou tracking ----------
@router.get("/envios/{shipment_id:int}")
def ml_int_envio_detail(
    shipment_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Detalhes do envio (roteirização). Requer que o shipment pertença a um seller conectado à sub_base."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    conexoes = db.query(MLConexao).filter(MLConexao.sub_base == sub_base).all()
    if not conexoes:
        raise HTTPException(404, "Nenhuma conexão ML para esta sub_base.")
    last_error = None
    for c in conexoes:
        try:
            token = get_valid_access_token(db, c.user_id_ml, sub_base)
            ship = fetch_shipment(
                token, shipment_id, db=db, user_id_ml=c.user_id_ml, sub_base=sub_base,
            )
            dest = ship.get("destination") or {}
            return {
                "shipment_id": shipment_id,
                "tracking_number": ship.get("tracking_number"),
                "status": ship.get("status"),
                "substatus": ship.get("substatus"),
                "destination": dest,
                "destinatario": ml_shipment_destinatario(ship),
                "origin": ship.get("origin"),
            }
        except Exception as e:
            last_error = e
            continue
    raise HTTPException(404, str(last_error) if last_error else "Envio não encontrado.")


@router.get("/envios")
def ml_int_envio_by_tracking(
    tracking_number: str = Query(..., description="Código de rastreio"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Busca envio por tracking_number. Retorna primeiro encontrado entre os sellers da sub_base."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    conexoes = db.query(MLConexao).filter(MLConexao.sub_base == sub_base).all()
    for c in conexoes:
        try:
            token = get_valid_access_token(db, c.user_id_ml, sub_base)
            data = fetch_shipments_by_tracking(
                token, tracking_number, db=db, user_id_ml=c.user_id_ml, sub_base=sub_base,
            )
            results = data.get("results") or []
            if not results:
                continue
            sid = results[0].get("id")
            if sid:
                ship = fetch_shipment(
                    token, int(sid), db=db, user_id_ml=c.user_id_ml, sub_base=sub_base,
                )
                dest = ship.get("destination") or {}
                return {
                    "shipment_id": sid,
                    "tracking_number": ship.get("tracking_number"),
                    "status": ship.get("status"),
                    "substatus": ship.get("substatus"),
                    "destination": dest,
                    "destinatario": ml_shipment_destinatario(ship),
                }
        except Exception:
            continue
    raise HTTPException(404, f"Nenhum envio encontrado para tracking '{tracking_number}'.")


# ---------- Etiqueta (placeholder até confirmar endpoint BR) ----------
@router.get("/envios/{shipment_id:int}/etiqueta")
def ml_int_etiqueta(
    shipment_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Geração/reimpressão de etiqueta. Endpoint oficial BR a confirmar na doc ML."""
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    conexoes = db.query(MLConexao).filter(MLConexao.sub_base == sub_base).all()
    for c in conexoes:
        try:
            token = get_valid_access_token(db, c.user_id_ml, sub_base)
            ship = fetch_shipment(
                token, shipment_id, db=db, user_id_ml=c.user_id_ml, sub_base=sub_base,
            )
            # Doc ML BR: endpoint de etiqueta a confirmar; por ora retornar dados do envio
            return {
                "shipment_id": shipment_id,
                "tracking_number": ship.get("tracking_number"),
                "status": ship.get("status"),
                "message": "Endpoint de PDF/URL de etiqueta a implementar conforme doc Mercado Envíos BR.",
            }
        except Exception:
            continue
    raise HTTPException(404, "Envio não encontrado.")


# ---------- Sync: envios Flex pendentes de coleta → saidas (aguardando_coleta) ----------
def _listar_pendentes_ou_http(
    db: Session, user_id_ml: int, sub_base: str | None, *, dias: int, max_pedidos: int,
) -> dict:
    try:
        return listar_envios_flex_pendentes(
            db, user_id_ml, sub_base or "", dias=dias, max_pedidos=max_pedidos,
        )
    except (LookupError, RuntimeError) as e:
        raise HTTPException(404, str(e))
    except requests.HTTPError as e:
        raise HTTPException(e.response.status_code, e.response.text or "Erro na API ML")


@router.post("/sync-envios")
def ml_int_sync_envios(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    user_id_ml: int | None = Query(None, description="Sincroniza só este seller; vazio = todos da sub_base."),
    dias: int = Query(7, ge=1, le=30),
    max_pedidos: int = Query(300, ge=50, le=1000),
):
    """
    Para cada conta ML autenticada da sub_base, busca envios Flex prontos para coleta
    e cria Saida (aguardando_coleta) + SaidaDetail (destinatário). Sem vínculo manual,
    o cadastro mínimo nasce do id da conta.
    """
    if user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, user)
    sub_base = getattr(user, "sub_base", None)
    if not sub_base:
        raise HTTPException(400, "Usuário sem sub_base.")
    if user_id_ml is not None and _conexao_da_sub_base(db, sub_base, user_id_ml) is None:
        raise HTTPException(404, "Seller não conectado a esta sub_base.")
    return sync_envios_sub_base(
        db,
        sub_base,
        user_id_ml=user_id_ml,
        user_id=getattr(user, "id", None),
        dias=dias,
        max_pedidos=max_pedidos,
    )

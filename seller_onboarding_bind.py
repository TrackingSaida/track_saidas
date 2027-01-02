"""Vínculo mínimo da loja no retorno OAuth do onboarding."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from cobertura_cep_service import list_prefixos_ativos, normalize_cep_digits
from models import BasePreco, BaseSellerDados, MLConexao, Owner, ShopeeToken


def _faixa_prefixo(prefixo: str) -> Optional[tuple[int, int]]:
    digits = normalize_cep_digits(prefixo)
    if not digits:
        return None
    if len(digits) > 8:
        digits = digits[:8]
    return int(digits.ljust(8, "0")), int(digits.ljust(8, "9"))


def _faixas_da_sub(db: Session, sub_base: str) -> Optional[list[tuple[int, int]]]:
    prefixos = list_prefixos_ativos(db, sub_base)
    if not prefixos:
        return None
    faixas = [faixa for faixa in (_faixa_prefixo(p) for p in prefixos) if faixa]
    return faixas or None


def coberturas_sobrepoem(db: Session, sub_a: str, sub_b: str) -> bool:
    faixas_a = _faixas_da_sub(db, sub_a)
    faixas_b = _faixas_da_sub(db, sub_b)
    if faixas_a is None or faixas_b is None:
        return True
    for a in faixas_a:
        for b in faixas_b:
            if a[0] <= b[1] and b[0] <= a[1]:
                return True
    return False


def _outras_subs(db: Session, sub_base: str, outras: list[str]) -> list[str]:
    atual = (sub_base or "").strip()
    return [outra for outra in outras if outra != atual and coberturas_sobrepoem(db, atual, outra)]


def cobertura_conflita_ml(db: Session, user_id_ml: int, sub_base: str) -> bool:
    rows = db.scalars(select(MLConexao.sub_base).where(MLConexao.user_id_ml == int(user_id_ml))).all()
    outras = sorted({(s or "").strip() for s in rows if (s or "").strip() and not (s or "").strip().startswith("sc1.")})
    return bool(_outras_subs(db, sub_base, outras))


def cobertura_conflita_shopee(db: Session, shop_id: int, sub_base: str) -> bool:
    rows = db.scalars(select(ShopeeToken.sub_base).where(ShopeeToken.shop_id == int(shop_id))).all()
    outras = sorted({(s or "").strip() for s in rows if (s or "").strip() and not (s or "").strip().startswith("sc1.")})
    return bool(_outras_subs(db, sub_base, outras))


def _subs_ml(db: Session, user_id_ml: int) -> list[str]:
    rows = db.scalars(select(MLConexao.sub_base).where(MLConexao.user_id_ml == int(user_id_ml))).all()
    return sorted({(s or "").strip() for s in rows if (s or "").strip() and not (s or "").strip().startswith("sc1.")})


def _subs_shopee(db: Session, shop_id: int) -> list[str]:
    rows = db.scalars(select(ShopeeToken.sub_base).where(ShopeeToken.shop_id == int(shop_id))).all()
    return sorted({(s or "").strip() for s in rows if (s or "").strip() and not (s or "").strip().startswith("sc1.")})


def _prefixo_cruza_faixas(prefixo: str, faixas_outra: Optional[list[tuple[int, int]]]) -> bool:
    if faixas_outra is None:
        return True
    faixa = _faixa_prefixo(prefixo)
    if faixa is None:
        return False
    return any(faixa[0] <= outra[1] and outra[0] <= faixa[1] for outra in faixas_outra)


def areas_em_conflito_cobertura(db: Session, sub_base: str, outras: list[str]) -> list[str]:
    from cobertura_mapa_catalogo import catalogo_regioes, prefixo_coberto

    atual = (sub_base or "").strip()
    if not atual or not outras:
        return []
    if _faixas_da_sub(db, atual) is None:
        return ["qualquer CEP"]
    prefixos_atuais = list_prefixos_ativos(db, atual)
    faixas_outras = [_faixas_da_sub(db, outra) for outra in outras]
    areas: list[str] = []
    prefixos_das_zonas: list[str] = []
    for item in catalogo_regioes():
        prefs = [p for p in (item.get("prefixos") or []) if p]
        if not prefs or not all(prefixo_coberto(p, prefixos_atuais) for p in prefs):
            continue
        if any(
            faixas is None or any(_prefixo_cruza_faixas(p, faixas) for p in prefs)
            for faixas in faixas_outras
        ):
            nome = (item.get("nome") or "").strip()
            if nome and nome not in areas:
                areas.append(nome)
            prefixos_das_zonas.extend(prefs)
    for prefixo in prefixos_atuais:
        if not any(faixas is None or _prefixo_cruza_faixas(prefixo, faixas) for faixas in faixas_outras):
            continue
        if any(prefixo.startswith(zona) or zona.startswith(prefixo) for zona in prefixos_das_zonas):
            continue
        rotulo = f"prefixo {prefixo}"
        if rotulo not in areas:
            areas.append(rotulo)
    return areas


def detalhe_conflito_loja(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str] = None,
) -> dict[str, str]:
    if canal == "ml":
        outras = _outras_subs(db, sub_base, _subs_ml(db, int(canal_id)))
        loja = (nickname or "").strip() or f"Mercado Livre {int(canal_id)}"
    else:
        outras = _outras_subs(db, sub_base, _subs_shopee(db, int(canal_id)))
        loja = (nickname or "").strip() or f"Shopee {int(canal_id)}"
    areas = areas_em_conflito_cobertura(db, sub_base, outras)
    return {"loja": loja, "areas": ", ".join(areas) if areas else "a mesma área"}


def _nome_minimo(nickname: Optional[str], canal: str, canal_id: int) -> str:
    nick = (nickname or "").strip()
    if nick:
        return nick[:80]
    if canal == "ml":
        return f"Mercado Livre {int(canal_id)}"
    return f"Shopee {int(canal_id)}"


def _nome_livre(db: Session, sub_base: str, nome: str, id_base: Optional[int] = None) -> bool:
    stmt = select(BasePreco.id_base).where(BasePreco.sub_base == sub_base, BasePreco.base == nome)
    if id_base:
        stmt = stmt.where(BasePreco.id_base != int(id_base))
    return db.scalar(stmt.limit(1)) is None


def _seller_da_sub(db: Session, sub_base: str, id_base: int) -> Optional[BasePreco]:
    return db.scalar(
        select(BasePreco).where(BasePreco.id_base == int(id_base), BasePreco.sub_base == sub_base)
    )


def _parceira(base: Optional[BasePreco]) -> bool:
    return base is not None and bool(getattr(base, "entrega_pedidos", False))


def _seller_existente(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str],
) -> Optional[BasePreco]:
    if canal == "ml":
        conexao = db.scalar(
            select(MLConexao)
            .where(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == int(canal_id))
            .order_by(MLConexao.id.desc())
            .limit(1)
        )
        if conexao is not None and conexao.id_base:
            row = _seller_da_sub(db, sub_base, int(conexao.id_base))
            if row is not None:
                return row
    else:
        token = db.scalar(
            select(ShopeeToken)
            .where(ShopeeToken.sub_base == sub_base, ShopeeToken.shop_id == int(canal_id))
            .order_by(ShopeeToken.id.desc())
            .limit(1)
        )
        if token is not None and token.id_base:
            row = _seller_da_sub(db, sub_base, int(token.id_base))
            if row is not None:
                return row
    for candidato in (_nome_minimo(nickname, canal, canal_id), _nome_minimo(None, canal, canal_id)):
        row = db.scalar(
            select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.base == candidato).limit(1)
        )
        if row is not None:
            return row
    return None


def _criar_seller(db: Session, sub_base: str, nome: str) -> BasePreco:
    row = BasePreco(
        base=nome,
        sub_base=sub_base,
        username=None,
        shopee=0,
        ml=0,
        avulso=0,
        ativo=True,
        cobranca_seller=True,
    )
    db.add(row)
    db.flush()
    if not (row.base or "").strip():
        row.base = f"Seller {int(row.id_base)}"
        db.flush()
    return row


def _resolver_seller(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str],
    id_base: Optional[int],
) -> Optional[BasePreco]:
    if id_base:
        row = _seller_da_sub(db, sub_base, int(id_base))
        if row is None or _parceira(row):
            return None
        if not row.ativo:
            row.ativo = True
        return row
    existente = _seller_existente(db, sub_base, canal=canal, canal_id=canal_id, nickname=nickname)
    nome = _nome_minimo(nickname, canal, canal_id)
    if existente is not None:
        if _parceira(existente):
            return None
        ocupado = False
        if canal == "ml":
            ocupado = (
                db.scalar(
                    select(MLConexao.id)
                    .where(
                        MLConexao.sub_base == sub_base,
                        MLConexao.id_base == int(existente.id_base),
                        MLConexao.user_id_ml != int(canal_id),
                    )
                    .limit(1)
                )
                is not None
            )
        else:
            ocupado = (
                db.scalar(
                    select(ShopeeToken.id)
                    .where(
                        ShopeeToken.sub_base == sub_base,
                        ShopeeToken.id_base == int(existente.id_base),
                        ShopeeToken.shop_id != int(canal_id),
                    )
                    .limit(1)
                )
                is not None
            )
        if not ocupado:
            if not existente.ativo:
                existente.ativo = True
            return existente
    nome_novo = nome if _nome_livre(db, sub_base, nome) else f"{nome} {int(canal_id)}"[:80]
    if not _nome_livre(db, sub_base, nome_novo):
        nome_novo = _nome_minimo(None, canal, canal_id)
    return _criar_seller(db, sub_base, nome_novo)


def _aplicar_cep(db: Session, sub_base: str, id_base: int, cep: Optional[str]) -> None:
    digits = normalize_cep_digits(cep)
    if not digits:
        return
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base).limit(1))
    if owner is None:
        return
    row = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(id_base)).limit(1))
    if row is None:
        db.add(
            BaseSellerDados(
                owner_id=int(owner.id_owner),
                base_id=int(id_base),
                cnpj="",
                rua="",
                numero="",
                complemento="",
                bairro="",
                cidade="",
                estado="",
                cep=digits,
            )
        )
        return
    if not (row.cep or "").strip():
        row.cep = digits


def vincular_ml_onboarding(db: Session, ctx, user_id_ml: int, nickname: Optional[str] = None) -> bool:
    if cobertura_conflita_ml(db, int(user_id_ml), ctx.sub_base):
        return False
    base = _resolver_seller(
        db,
        ctx.sub_base,
        canal="ml",
        canal_id=int(user_id_ml),
        nickname=nickname,
        id_base=ctx.id_base or None,
    )
    if base is None:
        return False
    conflito = db.scalar(
        select(MLConexao.id)
        .where(
            MLConexao.sub_base == ctx.sub_base,
            MLConexao.id_base == int(base.id_base),
            MLConexao.user_id_ml != int(user_id_ml),
        )
        .limit(1)
    )
    if conflito is not None:
        return False
    conexoes = list(
        db.scalars(
            select(MLConexao).where(
                MLConexao.sub_base == ctx.sub_base,
                MLConexao.user_id_ml == int(user_id_ml),
            )
        ).all()
    )
    if any(c.id_base not in (None, int(base.id_base)) for c in conexoes):
        return False
    agora = datetime.utcnow()
    for conexao in conexoes:
        conexao.id_base = int(base.id_base)
        conexao.atualizado_em = agora
    from cobranca_seller_service import marcar_cobranca_seller

    marcar_cobranca_seller(base)
    ctx.id_base = int(base.id_base)
    ctx.uso.id_base = ctx.id_base
    ctx.uso.ml_autorizado = True
    _aplicar_cep(db, ctx.sub_base, ctx.id_base, getattr(ctx.uso, "cep_informado", None))
    db.add(ctx.uso)
    db.commit()
    return True


def vincular_shopee_onboarding(db: Session, ctx, shop_id: int, nickname: Optional[str] = None) -> bool:
    if cobertura_conflita_shopee(db, int(shop_id), ctx.sub_base):
        return False
    base = _resolver_seller(
        db,
        ctx.sub_base,
        canal="shopee",
        canal_id=int(shop_id),
        nickname=nickname,
        id_base=ctx.id_base or None,
    )
    if base is None:
        return False
    conflito = db.scalar(
        select(ShopeeToken.id)
        .where(
            ShopeeToken.sub_base == ctx.sub_base,
            ShopeeToken.id_base == int(base.id_base),
            ShopeeToken.shop_id != int(shop_id),
        )
        .limit(1)
    )
    if conflito is not None:
        return False
    tokens = list(
        db.scalars(
            select(ShopeeToken).where(
                ShopeeToken.sub_base == ctx.sub_base,
                ShopeeToken.shop_id == int(shop_id),
            )
        ).all()
    )
    if any(tk.id_base not in (None, int(base.id_base)) for tk in tokens):
        return False
    for token in tokens:
        token.id_base = int(base.id_base)
    from cobranca_seller_service import marcar_cobranca_seller

    marcar_cobranca_seller(base)
    ctx.id_base = int(base.id_base)
    ctx.uso.id_base = ctx.id_base
    ctx.uso.shopee_autorizado = True
    _aplicar_cep(db, ctx.sub_base, ctx.id_base, getattr(ctx.uso, "cep_informado", None))
    db.add(ctx.uso)
    db.commit()
    return True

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
            from cobranca_seller_service import marcar_cobranca_seller

            marcar_cobranca_seller(row)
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
        from cobranca_seller_service import marcar_cobranca_seller

        marcar_cobranca_seller(existente)
        return existente
    row = BasePreco(
        base=nome,
        sub_base=sub,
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


def _base_parceira(base: Optional[BasePreco]) -> bool:
    return base is not None and bool(getattr(base, "entrega_pedidos", False))


def _nome_livre_autenticacao(
    db: Session,
    sub_base: str,
    *,
    canal: Optional[str],
    canal_id: Optional[int],
    nickname: Optional[str],
) -> str:
    candidatos: list[str] = []
    nick = _nome_operacional_minimo(nickname=nickname)
    if nick:
        candidatos.append(nick)
    canal_nome = _nome_operacional_minimo(canal=canal, canal_id=canal_id)
    if canal_nome and canal_nome not in candidatos:
        candidatos.append(canal_nome)
    if nick and canal_id:
        com_id = f"{nick} {int(canal_id)}"[:80]
        if com_id not in candidatos:
            candidatos.append(com_id)
    for nome in candidatos:
        if _nome_livre(db, sub_base, nome):
            return nome
    return (canal_nome or nick or "Seller")[:80]


def _criar_seller_autenticacao(db: Session, sub_base: str, nome: str) -> BasePreco:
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


def _seller_ml_ocupado(db: Session, sub_base: str, id_base: int, user_id_ml: int) -> bool:
    return (
        db.scalar(
            select(MLConexao.id)
            .where(
                MLConexao.sub_base == sub_base,
                MLConexao.id_base == int(id_base),
                MLConexao.user_id_ml != int(user_id_ml),
            )
            .limit(1)
        )
        is not None
    )


def _seller_shopee_ocupado(db: Session, sub_base: str, id_base: int, shop_id: int) -> bool:
    return (
        db.scalar(
            select(ShopeeToken.id)
            .where(
                ShopeeToken.sub_base == sub_base,
                ShopeeToken.id_base == int(id_base),
                ShopeeToken.shop_id != int(shop_id),
            )
            .limit(1)
        )
        is not None
    )


def _preparar_seller_reusado(db: Session, base: BasePreco, nome: Optional[str]) -> BasePreco:
    if not base.ativo:
        base.ativo = True
    if nome_placeholder_seller(base) and nome:
        base.base = nome
    from cobranca_seller_service import marcar_cobranca_seller

    marcar_cobranca_seller(base)
    return base


def _resolver_seller_autenticacao(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str],
    ocupado,
) -> Optional[BasePreco]:
    existente = _seller_existente_do_canal(
        db, sub_base, canal=canal, canal_id=canal_id, nickname=nickname
    )
    nome = _nome_operacional_minimo(canal=canal, canal_id=canal_id, nickname=nickname)
    if existente is not None:
        if _base_parceira(existente):
            return None
        if not ocupado(db, sub_base, int(existente.id_base), int(canal_id)):
            return _preparar_seller_reusado(db, existente, nome)
    nome_novo = _nome_livre_autenticacao(
        db, sub_base, canal=canal, canal_id=canal_id, nickname=nickname
    )
    return _criar_seller_autenticacao(db, sub_base, nome_novo)


def vincular_ml_apos_autenticacao(
    db: Session,
    sub_base: str,
    user_id_ml: int,
    *,
    nickname: Optional[str] = None,
) -> Optional[int]:
    """Garante id_base na conexão desta operação. Preserva vínculo já existente."""
    sub = (sub_base or "").strip()
    if not sub:
        return None
    conexoes = list(
        db.scalars(
            select(MLConexao)
            .where(MLConexao.sub_base == sub, MLConexao.user_id_ml == int(user_id_ml))
            .order_by(MLConexao.id.desc())
        ).all()
    )
    if not conexoes:
        return None
    atual = next((c.id_base for c in conexoes if c.id_base is not None), None)
    if atual is not None:
        base = db.scalar(
            select(BasePreco).where(BasePreco.id_base == int(atual), BasePreco.sub_base == sub)
        )
        if base is not None:
            agora = datetime.utcnow()
            for conexao in conexoes:
                if conexao.id_base != int(atual):
                    conexao.id_base = int(atual)
                    conexao.atualizado_em = agora
            from cobranca_seller_service import marcar_cobranca_seller

            marcar_cobranca_seller(base)
            return int(atual)
    base = _resolver_seller_autenticacao(
        db,
        sub,
        canal="ml",
        canal_id=int(user_id_ml),
        nickname=nickname,
        ocupado=_seller_ml_ocupado,
    )
    if base is None:
        return None
    agora = datetime.utcnow()
    for conexao in conexoes:
        conexao.id_base = int(base.id_base)
        conexao.atualizado_em = agora
    db.flush()
    return int(base.id_base)


def vincular_shopee_apos_autenticacao(
    db: Session,
    sub_base: str,
    shop_id: int,
    *,
    nickname: Optional[str] = None,
) -> Optional[int]:
    """Garante id_base no token desta operação. Preserva vínculo já existente."""
    sub = (sub_base or "").strip()
    if not sub:
        return None
    tokens = list(
        db.scalars(
            select(ShopeeToken)
            .where(ShopeeToken.sub_base == sub, ShopeeToken.shop_id == int(shop_id))
            .order_by(ShopeeToken.id.desc())
        ).all()
    )
    if not tokens:
        return None
    atual = next((tk.id_base for tk in tokens if tk.id_base is not None), None)
    if atual is not None:
        base = db.scalar(
            select(BasePreco).where(BasePreco.id_base == int(atual), BasePreco.sub_base == sub)
        )
        if base is not None:
            for token in tokens:
                if token.id_base != int(atual):
                    token.id_base = int(atual)
            from cobranca_seller_service import marcar_cobranca_seller

            marcar_cobranca_seller(base)
            return int(atual)
    base = _resolver_seller_autenticacao(
        db,
        sub,
        canal="shopee",
        canal_id=int(shop_id),
        nickname=nickname,
        ocupado=_seller_shopee_ocupado,
    )
    if base is None:
        return None
    for token in tokens:
        token.id_base = int(base.id_base)
    db.flush()
    return int(base.id_base)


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


def _sub_operacao(valor: Optional[str]) -> Optional[str]:
    sub = (valor or "").strip()
    if not sub or sub.startswith("sc1."):
        return None
    return sub


def _subs_ml(db: Session, user_id_ml: int) -> list[str]:
    rows = db.scalars(select(MLConexao.sub_base).where(MLConexao.user_id_ml == int(user_id_ml))).all()
    return sorted({sub for sub in (_sub_operacao(s) for s in rows) if sub})


def _subs_shopee(db: Session, shop_id: int) -> list[str]:
    rows = db.scalars(select(ShopeeToken.sub_base).where(ShopeeToken.shop_id == int(shop_id))).all()
    return sorted({sub for sub in (_sub_operacao(s) for s in rows) if sub})


def _outras_subs_em_conflito(db: Session, sub_base: str, outras: list[str]) -> list[str]:
    atual = (sub_base or "").strip()
    return [outra for outra in outras if outra != atual and coberturas_sobrepoem(db, atual, outra)]


def cobertura_conflita_ml(db: Session, user_id_ml: int, sub_base: str) -> bool:
    return bool(_outras_subs_em_conflito(db, sub_base, _subs_ml(db, int(user_id_ml))))


def cobertura_conflita_shopee(db: Session, shop_id: int, sub_base: str) -> bool:
    return bool(_outras_subs_em_conflito(db, sub_base, _subs_shopee(db, int(shop_id))))


def _faixa_do_prefixo(prefixo: str) -> Optional[tuple[int, int]]:
    faixa = prefixo_para_faixa(prefixo)
    if not faixa:
        return None
    return int(faixa[0]), int(faixa[1])


def _prefixo_cruza_faixas(prefixo: str, faixas_outra: Optional[list[tuple[int, int]]]) -> bool:
    if faixas_outra is None:
        return True
    faixa = _faixa_do_prefixo(prefixo)
    if faixa is None:
        return False
    return any(faixas_sobrepoem(faixa, outra) for outra in faixas_outra)


def areas_em_conflito_cobertura(db: Session, sub_base: str, outras: list[str]) -> list[str]:
    """Áreas desta operação que cruzam a cobertura das outras. Não devolve dado do outro tenant."""
    from cobertura_mapa_catalogo import catalogo_regioes, prefixo_coberto

    atual = (sub_base or "").strip()
    if not atual or not outras:
        return []
    if _faixas_da_sub(db, atual) is None:
        return ["qualquer CEP"]
    prefixos_atuais = list_prefixos_ativos(db, atual)
    faixas_outras: list[Optional[list[tuple[int, int]]]] = [_faixas_da_sub(db, outra) for outra in outras]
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


def _nickname_ml_desta_sub(db: Session, sub_base: str, user_id_ml: int, nickname: Optional[str] = None) -> str:
    nick = (nickname or "").strip()
    if nick:
        return nick
    row = db.scalar(
        select(MLConexao)
        .where(MLConexao.sub_base == sub_base, MLConexao.user_id_ml == int(user_id_ml))
        .order_by(MLConexao.id.desc())
        .limit(1)
    )
    nick = ((getattr(row, "user_nickname_ml", None) or "") if row is not None else "").strip()
    return nick or f"Mercado Livre {int(user_id_ml)}"


def _nickname_shopee_desta_sub(db: Session, sub_base: str, shop_id: int, nickname: Optional[str] = None) -> str:
    nick = (nickname or "").strip()
    if nick:
        return nick
    row = db.scalar(
        select(ShopeeToken)
        .where(ShopeeToken.sub_base == sub_base, ShopeeToken.shop_id == int(shop_id))
        .order_by(ShopeeToken.id.desc())
        .limit(1)
    )
    nick = ((getattr(row, "shop_name", None) or "") if row is not None else "").strip()
    return nick or f"Shopee {int(shop_id)}"


def _frase_conflito(loja: str, areas: list[str]) -> str:
    texto_areas = ", ".join(areas) if areas else "a mesma área"
    return f"A loja {loja} já está autenticada em outra operação. Áreas em conflito: {texto_areas}."


def detalhe_conflito_loja(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str] = None,
) -> Optional[dict[str, str]]:
    atual = (sub_base or "").strip()
    if not atual:
        return None
    if canal == "ml":
        outras = _outras_subs_em_conflito(db, atual, _subs_ml(db, int(canal_id)))
        loja = _nickname_ml_desta_sub(db, atual, int(canal_id), nickname)
    else:
        outras = _outras_subs_em_conflito(db, atual, _subs_shopee(db, int(canal_id)))
        loja = _nickname_shopee_desta_sub(db, atual, int(canal_id), nickname)
    if not outras:
        return None
    areas = areas_em_conflito_cobertura(db, atual, outras)
    return {"loja": loja, "areas": ", ".join(areas) if areas else "a mesma área", "mensagem": _frase_conflito(loja, areas)}


def mensagem_conflito_loja(
    db: Session,
    sub_base: str,
    *,
    canal: str,
    canal_id: int,
    nickname: Optional[str] = None,
) -> str:
    detalhe = detalhe_conflito_loja(db, sub_base, canal=canal, canal_id=canal_id, nickname=nickname)
    return detalhe["mensagem"] if detalhe else MSG_COBERTURA_SOBREPOSTA


def mensagem_conflito_cobertura_operacao(db: Session, sub_base: str) -> str:
    """Mensagem das lojas desta operação que conflitam com outra cobertura."""
    atual = (sub_base or "").strip()
    if not atual:
        return MSG_COBERTURA_SOBREPOSTA
    frases: list[str] = []
    vistos_ml: set[int] = set()
    for user_id_ml in db.scalars(select(MLConexao.user_id_ml).where(MLConexao.sub_base == atual)).all():
        if user_id_ml is None or int(user_id_ml) in vistos_ml:
            continue
        vistos_ml.add(int(user_id_ml))
        detalhe = detalhe_conflito_loja(db, atual, canal="ml", canal_id=int(user_id_ml))
        if detalhe:
            frases.append(detalhe["mensagem"])
    vistos_shopee: set[int] = set()
    for shop_id in db.scalars(select(ShopeeToken.shop_id).where(ShopeeToken.sub_base == atual)).all():
        if shop_id is None or int(shop_id) in vistos_shopee:
            continue
        vistos_shopee.add(int(shop_id))
        detalhe = detalhe_conflito_loja(db, atual, canal="shopee", canal_id=int(shop_id))
        if detalhe:
            frases.append(detalhe["mensagem"])
    if not frases:
        return MSG_COBERTURA_SOBREPOSTA
    if len(frases) == 1:
        return frases[0]
    return "Estas lojas já estão autenticadas em outra operação com cobertura na mesma área. " + " ".join(frases)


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

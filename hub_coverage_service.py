"""Persistência e validação transacional da cobertura da associação."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from cobertura_cep_service import list_prefixos_ativos
from hub_coverage import cep_oito_digitos, faixa_valida, faixas_sobrepoem, prefixo_para_faixa
from hub_models import (
    IntegrationCommercialLink,
    IntegrationCoverageEvent,
    IntegrationCoverageRange,
)

logger = logging.getLogger("hub_coverage")


def _utcnow() -> datetime:
    return datetime.utcnow()


def lock_conta(db: Session, account_id: int) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": 820000000 + int(account_id)})


def listar_faixas_link(db: Session, link_id: int, *, somente_ativas: bool = True) -> list[IntegrationCoverageRange]:
    q = select(IntegrationCoverageRange).where(IntegrationCoverageRange.link_id == link_id)
    if somente_ativas:
        q = q.where(IntegrationCoverageRange.ativo.is_(True))
    return list(db.scalars(q.order_by(IntegrationCoverageRange.cep_inicio)).all())


def listar_faixas_conta(db: Session, account_id: int, *, somente_ativas: bool = True) -> list[IntegrationCoverageRange]:
    q = select(IntegrationCoverageRange).where(IntegrationCoverageRange.account_id == account_id)
    if somente_ativas:
        q = q.where(IntegrationCoverageRange.ativo.is_(True))
    return list(db.scalars(q).all())


def _gravar_cep_span(db: Session, range_id: int, inicio: str, fim: str) -> None:
    try:
        with db.begin_nested():
            db.execute(
                text(
                    "UPDATE integration_coverage_ranges "
                    "SET cep_span = int8range(CAST(:a AS bigint), CAST(:b AS bigint), '[]') "
                    "WHERE id = :id"
                ),
                {"a": inicio, "b": fim, "id": int(range_id)},
            )
    except Exception:
        logger.warning("hub_coverage: cep_span indisponível range_id=%s", range_id)


def _auditar(db: Session, *, account_id: int, link_id: int, sub_base: str, evento: str, detalhe: str, user_id: Optional[int]) -> None:
    db.add(
        IntegrationCoverageEvent(
            account_id=account_id,
            link_id=link_id,
            sub_base=sub_base,
            evento=evento,
            detalhe=detalhe[:500],
            user_id=user_id,
        )
    )


def _conflito_na_conta(
    db: Session,
    *,
    account_id: int,
    link_id: int,
    inicio: str,
    fim: str,
    ignorar_range_id: Optional[int] = None,
) -> Optional[IntegrationCoverageRange]:
    nova = (int(inicio), int(fim))
    for row in listar_faixas_conta(db, account_id, somente_ativas=True):
        if ignorar_range_id is not None and int(row.id) == int(ignorar_range_id):
            continue
        if int(row.link_id) == int(link_id):
            continue
        if faixas_sobrepoem(nova, (int(row.cep_inicio), int(row.cep_fim))):
            return row
    return None


def substituir_faixas_link(
    db: Session,
    *,
    link: IntegrationCommercialLink,
    faixas: list[dict[str, Any]],
    user_id: Optional[int] = None,
) -> list[IntegrationCoverageRange]:
    lock_conta(db, int(link.account_id))
    normalizadas: list[tuple[str, str]] = []
    for item in faixas or []:
        inicio_raw = item.get("cep_inicio") or item.get("inicio") or item.get("cep")
        fim_raw = item.get("cep_fim") or item.get("fim") or inicio_raw
        parsed = faixa_valida(str(inicio_raw or ""), str(fim_raw or ""))
        if parsed is None:
            unico = cep_oito_digitos(str(inicio_raw or ""))
            if unico:
                parsed = (unico, unico)
        if parsed is None:
            raise HTTPException(422, "Informe CEP ou faixa válida com 8 dígitos.")
        normalizadas.append(parsed)

    for i, a in enumerate(normalizadas):
        for b in normalizadas[i + 1 :]:
            if faixas_sobrepoem((int(a[0]), int(a[1])), (int(b[0]), int(b[1]))):
                raise HTTPException(409, "As faixas desta associação se sobrepõem.")
        conflito = _conflito_na_conta(
            db,
            account_id=int(link.account_id),
            link_id=int(link.id),
            inicio=a[0],
            fim=a[1],
        )
        if conflito is not None:
            raise HTTPException(409, "Esta cobertura se sobrepõe à de outra operação para a mesma conta.")

    atuais = list(
        db.scalars(select(IntegrationCoverageRange).where(IntegrationCoverageRange.link_id == link.id)).all()
    )
    for row in atuais:
        db.delete(row)
    db.flush()
    saida: list[IntegrationCoverageRange] = []
    for inicio, fim in normalizadas:
        row = IntegrationCoverageRange(
            account_id=int(link.account_id),
            link_id=int(link.id),
            cep_inicio=inicio,
            cep_fim=fim,
            ativo=True,
        )
        db.add(row)
        saida.append(row)
        db.flush()
        _gravar_cep_span(db, int(row.id), inicio, fim)
    _auditar(
        db,
        account_id=int(link.account_id),
        link_id=int(link.id),
        sub_base=link.sub_base,
        evento="cobertura_substituida",
        detalhe=f"faixas={len(saida)}",
        user_id=user_id,
    )
    return saida


def desativar_faixas_link(db: Session, link_id: int) -> int:
    rows = listar_faixas_link(db, int(link_id), somente_ativas=False)
    alteradas = 0
    agora = _utcnow()
    for row in rows:
        if not row.ativo:
            continue
        row.ativo = False
        row.updated_at = agora
        alteradas += 1
    return alteradas


def backfill_cobertura_owner(db: Session, link: IntegrationCommercialLink) -> int:
    """Prefixos atuais do Owner viram faixas da associação, só se ainda não houver faixa."""
    lock_conta(db, int(link.account_id))
    if listar_faixas_link(db, int(link.id), somente_ativas=False):
        return 0
    prefixos = list_prefixos_ativos(db, link.sub_base)
    criadas = 0
    aceitas: list[tuple[str, str]] = []
    for prefixo in prefixos:
        faixa = prefixo_para_faixa(prefixo)
        if not faixa:
            continue
        nova = (int(faixa[0]), int(faixa[1]))
        if any(faixas_sobrepoem(nova, (int(a), int(b))) for a, b in aceitas):
            continue
        if _conflito_na_conta(
            db,
            account_id=int(link.account_id),
            link_id=int(link.id),
            inicio=faixa[0],
            fim=faixa[1],
        ):
            continue
        row = IntegrationCoverageRange(
            account_id=int(link.account_id),
            link_id=int(link.id),
            cep_inicio=faixa[0],
            cep_fim=faixa[1],
            ativo=True,
        )
        db.add(row)
        db.flush()
        _gravar_cep_span(db, int(row.id), faixa[0], faixa[1])
        aceitas.append(faixa)
        criadas += 1
    return criadas

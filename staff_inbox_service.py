"""Inbox de notificações do staff (roles 0–3) na tela Avisos."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from models import DevicePushToken, StaffInboxItem, User

logger = logging.getLogger(__name__)

INBOX_DIAS = 2
STAFF_ROLES = (0, 1, 2, 3)


def _now() -> datetime:
    return datetime.utcnow()


def _cutoff(dias: int = INBOX_DIAS) -> datetime:
    return _now() - timedelta(days=max(1, int(dias)))


def _int_or_none(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def listar_staff_destinatarios(
    db: Session,
    *,
    sub_base: str,
    roles: Sequence[int],
    exclude_user_id: Optional[int] = None,
) -> List[User]:
    role_set = tuple(int(r) for r in roles if int(r) in STAFF_ROLES)
    if not role_set or not (sub_base or "").strip():
        return []
    by_id: Dict[int, User] = {}
    for user in db.scalars(
        select(User).where(
            User.sub_base == sub_base,
            User.role.in_(list(role_set)),
            User.status.is_(True),
        )
    ).all():
        by_id[int(user.id)] = user

    # Root troca de base: o token da sessão pode estar na base mesmo se o cadastro atrasar.
    token_user_ids = {
        int(uid)
        for uid in db.scalars(
            select(DevicePushToken.user_id).where(
                DevicePushToken.sub_base == sub_base,
                DevicePushToken.ativo.is_(True),
                DevicePushToken.role.in_(list(role_set)),
                DevicePushToken.motoboy_id.is_(None),
            )
        ).all()
        if uid is not None
    }
    missing = [uid for uid in token_user_ids if uid not in by_id]
    if missing:
        for user in db.scalars(
            select(User).where(
                User.id.in_(missing),
                User.role.in_(list(role_set)),
                User.status.is_(True),
            )
        ).all():
            by_id[int(user.id)] = user

    rows = list(by_id.values())
    if exclude_user_id is not None:
        rows = [u for u in rows if int(u.id) != int(exclude_user_id)]
    return rows


def registrar_item(
    db: Session,
    *,
    user_id: Optional[int],
    sub_base: Optional[str],
    kind: str,
    titulo: str,
    mensagem: str,
    ref_tipo: Optional[str] = None,
    ref_id: Optional[int] = None,
    codigo: Optional[str] = None,
    id_saida: Optional[int] = None,
    payload: Optional[Dict[str, Any]] = None,
    chave_dedupe: Optional[str] = None,
) -> Optional[StaffInboxItem]:
    """Grava item na inbox staff com savepoint; não aborta a operação principal."""
    if user_id is None or not sub_base:
        return None
    titulo_limpo = (titulo or "").strip()
    mensagem_limpa = (mensagem or "").strip()
    kind_limpo = (kind or "").strip()
    if not titulo_limpo or not mensagem_limpa or not kind_limpo:
        return None

    def _run() -> Optional[StaffInboxItem]:
        chave = (chave_dedupe or "").strip() or None
        if chave:
            existing = db.scalar(
                select(StaffInboxItem).where(
                    StaffInboxItem.user_id == int(user_id),
                    StaffInboxItem.sub_base == str(sub_base).strip(),
                    StaffInboxItem.kind == kind_limpo,
                    StaffInboxItem.chave_dedupe == chave,
                )
            )
            if existing:
                return existing
        payload_txt = json.dumps(payload, ensure_ascii=False) if payload else None
        row = StaffInboxItem(
            user_id=int(user_id),
            sub_base=str(sub_base).strip(),
            kind=kind_limpo,
            titulo=titulo_limpo[:200],
            mensagem=mensagem_limpa[:2000],
            ref_tipo=(ref_tipo or "").strip() or None,
            ref_id=_int_or_none(ref_id),
            codigo=(codigo or "").strip() or None,
            id_saida=_int_or_none(id_saida),
            payload_json=payload_txt,
            chave_dedupe=chave,
            criado_em=_now(),
        )
        db.add(row)
        db.flush()
        return row

    try:
        with db.begin_nested():
            return _run()
    except Exception:
        logger.exception(
            "staff_inbox_registrar_failed user_id=%s kind=%s", user_id, kind_limpo
        )
        return None


def registrar_para_staff_sub_base(
    db: Session,
    *,
    sub_base: str,
    kind: str,
    titulo: str,
    mensagem: str,
    data: Optional[Dict[str, Any]] = None,
    roles: Sequence[int] = STAFF_ROLES,
    exclude_user_id: Optional[int] = None,
    chave_dedupe: Optional[str] = None,
) -> int:
    payload = dict(data or {})
    id_saida = _int_or_none(payload.get("id_saida"))
    codigo = str(payload.get("codigo") or "").strip() or None
    n = 0
    for user in listar_staff_destinatarios(
        db, sub_base=sub_base, roles=roles, exclude_user_id=exclude_user_id
    ):
        row = registrar_item(
            db,
            user_id=int(user.id),
            sub_base=sub_base,
            kind=kind,
            titulo=titulo,
            mensagem=mensagem,
            ref_tipo=kind,
            ref_id=id_saida,
            codigo=codigo,
            id_saida=id_saida,
            payload=payload or None,
            chave_dedupe=chave_dedupe,
        )
        if row is not None:
            n += 1
    return n


def item_to_dict(row: StaffInboxItem) -> Dict[str, Any]:
    return {
        "id": int(row.id),
        "kind": row.kind,
        "titulo": row.titulo,
        "mensagem": row.mensagem,
        "prioridade": "urgente" if str(row.kind or "").endswith("urgente") else "normal",
        "criado_em": row.criado_em,
        "lido": row.lido_em is not None,
        "lido_em": row.lido_em,
        "codigo": row.codigo,
        "id_saida": int(row.id_saida) if row.id_saida is not None else None,
        "peer_nome": None,
        "ref_tipo": row.ref_tipo,
        "ref_id": int(row.ref_id) if row.ref_id is not None else None,
        "source": "inbox",
    }


def listar_inbox(
    db: Session,
    *,
    user_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    rows = list(
        db.scalars(
            select(StaffInboxItem)
            .where(
                StaffInboxItem.user_id == int(user_id),
                StaffInboxItem.sub_base == sub_base,
                StaffInboxItem.criado_em >= _cutoff(dias),
            )
            .order_by(StaffInboxItem.criado_em.desc(), StaffInboxItem.id.desc())
            .limit(max(1, min(int(limit or 100), 200)))
        ).all()
    )
    return [item_to_dict(r) for r in rows]


def contar_nao_lidos(
    db: Session,
    *,
    user_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
) -> int:
    n = db.scalar(
        select(func.count())
        .select_from(StaffInboxItem)
        .where(
            StaffInboxItem.user_id == int(user_id),
            StaffInboxItem.sub_base == sub_base,
            StaffInboxItem.lido_em.is_(None),
            StaffInboxItem.criado_em >= _cutoff(dias),
        )
    )
    return int(n or 0)


def marcar_lido(
    db: Session,
    *,
    item_id: int,
    user_id: int,
    sub_base: str,
) -> StaffInboxItem:
    row = db.scalar(
        select(StaffInboxItem).where(
            StaffInboxItem.id == int(item_id),
            StaffInboxItem.user_id == int(user_id),
            StaffInboxItem.sub_base == sub_base,
        )
    )
    if not row:
        from fastapi import HTTPException

        raise HTTPException(404, "Item não encontrado.")
    if row.lido_em is None:
        row.lido_em = _now()
        db.commit()
        db.refresh(row)
    return row


def marcar_todos_lidos(
    db: Session,
    *,
    user_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
) -> int:
    now = _now()
    rows = list(
        db.scalars(
            select(StaffInboxItem).where(
                StaffInboxItem.user_id == int(user_id),
                StaffInboxItem.sub_base == sub_base,
                StaffInboxItem.lido_em.is_(None),
                StaffInboxItem.criado_em >= _cutoff(dias),
            )
        ).all()
    )
    for row in rows:
        row.lido_em = now
    db.commit()
    return len(rows)


def limpar_inbox(
    db: Session,
    *,
    user_id: int,
    sub_base: str,
) -> int:
    result = db.execute(
        delete(StaffInboxItem).where(
            StaffInboxItem.user_id == int(user_id),
            StaffInboxItem.sub_base == sub_base,
        )
    )
    removed = int(result.rowcount or 0)
    db.commit()
    return removed

"""Inbox unificada do motoboy (feed Avisos)."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from models import AvisoBase, AvisoDestinatario, MotoboyInboxItem

logger = logging.getLogger(__name__)

INBOX_DIAS = 2

KIND_AVISO_BASE = "aviso_base"
KIND_AVISO_URGENTE = "aviso_urgente"
KIND_TRANSFERENCIA_ACEITA = "transferencia_aceita"
KIND_TRANSFERENCIA_RECUSADA = "transferencia_recusada"
KIND_TRANSFERENCIA_CANCELADA = "transferencia_cancelada"
KIND_ROTA_ENTROU = "rota_pedido_entrou"
KIND_ROTA_SAIU = "rota_pedido_saiu"
KIND_PACOTES_ATRIBUIDOS = "pacotes_atribuidos"
KIND_PACOTE_REMOVIDO = "pacote_removido_carga"

REF_AVISO = "aviso"
REF_TRANSFERENCIA = "transferencia"
REF_SAIDA = "saida"


def _now() -> datetime:
    return datetime.utcnow()


def _cutoff(dias: int = INBOX_DIAS) -> datetime:
    return _now() - timedelta(days=max(1, int(dias)))


def registrar_item(
    db: Session,
    *,
    motoboy_id: Optional[int],
    sub_base: Optional[str],
    kind: str,
    titulo: str,
    mensagem: str,
    ref_tipo: Optional[str] = None,
    ref_id: Optional[int] = None,
    codigo: Optional[str] = None,
    id_saida: Optional[int] = None,
    peer_nome: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> Optional[MotoboyInboxItem]:
    """Grava item na inbox com savepoint; não aborta a operação principal."""
    if motoboy_id is None or not sub_base:
        return None
    titulo_limpo = (titulo or "").strip()
    mensagem_limpa = (mensagem or "").strip()
    if not titulo_limpo or not mensagem_limpa:
        return None
    kind_limpo = (kind or "").strip()
    if not kind_limpo:
        return None

    def _run() -> Optional[MotoboyInboxItem]:
        ref_t = (ref_tipo or "").strip() or None
        ref_i = int(ref_id) if ref_id is not None else None
        codigo_limpo = (codigo or "").strip() or None
        peer_limpo = (peer_nome or "").strip() or None
        payload_txt = json.dumps(payload, ensure_ascii=False) if payload else None
        if ref_t and ref_i is not None:
            existing = db.scalar(
                select(MotoboyInboxItem).where(
                    MotoboyInboxItem.motoboy_id == int(motoboy_id),
                    MotoboyInboxItem.sub_base == sub_base,
                    MotoboyInboxItem.kind == kind_limpo,
                    MotoboyInboxItem.ref_tipo == ref_t,
                    MotoboyInboxItem.ref_id == ref_i,
                )
            )
            if existing:
                # Ciclo operacional (mesmo pacote): reativa como não lido.
                # Aviso/transferência (ref por entidade) seguem one-shot.
                if ref_t == REF_SAIDA:
                    existing.titulo = titulo_limpo[:200]
                    existing.mensagem = mensagem_limpa[:2000]
                    existing.codigo = codigo_limpo
                    existing.id_saida = int(id_saida) if id_saida is not None else existing.id_saida
                    existing.peer_nome = peer_limpo
                    existing.payload_json = payload_txt
                    existing.lido_em = None
                    existing.criado_em = _now()
                    db.flush()
                return existing
        row = MotoboyInboxItem(
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            kind=kind_limpo,
            titulo=titulo_limpo[:200],
            mensagem=mensagem_limpa[:2000],
            ref_tipo=ref_t,
            ref_id=ref_i,
            codigo=codigo_limpo,
            id_saida=int(id_saida) if id_saida is not None else None,
            peer_nome=peer_limpo,
            payload_json=payload_txt,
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
            "inbox_registrar_failed motoboy_id=%s kind=%s", motoboy_id, kind_limpo
        )
        return None


def item_to_dict(row: MotoboyInboxItem) -> Dict[str, Any]:
    return {
        "id": int(row.id),
        "kind": row.kind,
        "titulo": row.titulo,
        "mensagem": row.mensagem,
        "prioridade": "urgente" if row.kind == KIND_AVISO_URGENTE else "normal",
        "criado_em": row.criado_em,
        "lido": row.lido_em is not None,
        "lido_em": row.lido_em,
        "codigo": row.codigo,
        "id_saida": int(row.id_saida) if row.id_saida is not None else None,
        "peer_nome": row.peer_nome,
        "ref_tipo": row.ref_tipo,
        "ref_id": int(row.ref_id) if row.ref_id is not None else None,
        "source": "inbox",
    }


def listar_inbox(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    rows = list(
        db.scalars(
            select(MotoboyInboxItem)
            .where(
                MotoboyInboxItem.motoboy_id == int(motoboy_id),
                MotoboyInboxItem.sub_base == sub_base,
                MotoboyInboxItem.criado_em >= _cutoff(dias),
            )
            .order_by(MotoboyInboxItem.criado_em.desc(), MotoboyInboxItem.id.desc())
            .limit(max(1, min(int(limit or 100), 200)))
        ).all()
    )
    return [item_to_dict(r) for r in rows]


def contar_nao_lidos(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
) -> int:
    n = db.scalar(
        select(func.count())
        .select_from(MotoboyInboxItem)
        .where(
            MotoboyInboxItem.motoboy_id == int(motoboy_id),
            MotoboyInboxItem.sub_base == sub_base,
            MotoboyInboxItem.lido_em.is_(None),
            MotoboyInboxItem.criado_em >= _cutoff(dias),
        )
    )
    return int(n or 0)


def marcar_lido(
    db: Session,
    *,
    item_id: int,
    motoboy_id: int,
    sub_base: str,
) -> MotoboyInboxItem:
    row = db.scalar(
        select(MotoboyInboxItem).where(
            MotoboyInboxItem.id == int(item_id),
            MotoboyInboxItem.motoboy_id == int(motoboy_id),
            MotoboyInboxItem.sub_base == sub_base,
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
    motoboy_id: int,
    sub_base: str,
    dias: int = INBOX_DIAS,
) -> int:
    """Marca inbox não lida + espelho/legado de comunicados. Retorna qtd de inbox marcada."""
    now = _now()
    inbox_rows = list(
        db.scalars(
            select(MotoboyInboxItem).where(
                MotoboyInboxItem.motoboy_id == int(motoboy_id),
                MotoboyInboxItem.sub_base == sub_base,
                MotoboyInboxItem.lido_em.is_(None),
                MotoboyInboxItem.criado_em >= _cutoff(dias),
            )
        ).all()
    )
    aviso_ids: set[int] = set()
    for row in inbox_rows:
        row.lido_em = now
        if (
            row.kind in (KIND_AVISO_BASE, KIND_AVISO_URGENTE)
            and row.ref_tipo == REF_AVISO
            and row.ref_id is not None
        ):
            aviso_ids.add(int(row.ref_id))

    if aviso_ids:
        db.execute(
            update(AvisoDestinatario)
            .where(
                AvisoDestinatario.motoboy_id == int(motoboy_id),
                AvisoDestinatario.aviso_id.in_(aviso_ids),
                AvisoDestinatario.lido_em.is_(None),
            )
            .values(lido_em=now)
        )

    # Legado sem espelho na inbox: evita unread-count residual.
    aviso_ids_inbox = {
        int(x)
        for x in db.scalars(
            select(MotoboyInboxItem.ref_id).where(
                MotoboyInboxItem.motoboy_id == int(motoboy_id),
                MotoboyInboxItem.sub_base == sub_base,
                MotoboyInboxItem.ref_tipo == REF_AVISO,
                MotoboyInboxItem.ref_id.isnot(None),
            )
        ).all()
        if x is not None
    }
    legacy_ids = [
        int(aid)
        for (aid,) in db.execute(
            select(AvisoBase.id)
            .join(AvisoDestinatario, AvisoDestinatario.aviso_id == AvisoBase.id)
            .where(
                AvisoBase.sub_base == sub_base,
                AvisoDestinatario.motoboy_id == int(motoboy_id),
                AvisoDestinatario.lido_em.is_(None),
            )
        ).all()
        if int(aid) not in aviso_ids_inbox
    ]
    if legacy_ids:
        db.execute(
            update(AvisoDestinatario)
            .where(
                AvisoDestinatario.motoboy_id == int(motoboy_id),
                AvisoDestinatario.aviso_id.in_(legacy_ids),
                AvisoDestinatario.lido_em.is_(None),
            )
            .values(lido_em=now)
        )

    db.commit()
    return len(inbox_rows)


def limpar_inbox(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
) -> int:
    """Remove feed do motoboy e marca comunicados pendentes como lidos."""
    now = _now()
    result = db.execute(
        delete(MotoboyInboxItem).where(
            MotoboyInboxItem.motoboy_id == int(motoboy_id),
            MotoboyInboxItem.sub_base == sub_base,
        )
    )
    removed = int(result.rowcount or 0)
    db.execute(
        update(AvisoDestinatario)
        .where(
            AvisoDestinatario.motoboy_id == int(motoboy_id),
            AvisoDestinatario.lido_em.is_(None),
            AvisoDestinatario.aviso_id.in_(
                select(AvisoBase.id).where(AvisoBase.sub_base == sub_base)
            ),
        )
        .values(lido_em=now)
    )
    db.commit()
    return removed


def registrar_aviso_para_destinatarios(
    db: Session,
    *,
    aviso_id: int,
    sub_base: str,
    titulo: str,
    mensagem: str,
    prioridade: str,
    dest_ids: List[int],
) -> None:
    kind = KIND_AVISO_URGENTE if (prioridade or "").strip().lower() == "urgente" else KIND_AVISO_BASE
    for mid in dest_ids:
        registrar_item(
            db,
            motoboy_id=int(mid),
            sub_base=sub_base,
            kind=kind,
            titulo=titulo,
            mensagem=mensagem,
            ref_tipo=REF_AVISO,
            ref_id=int(aviso_id),
        )

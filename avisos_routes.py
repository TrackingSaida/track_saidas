"""
Avisos manuais da base — admin (criar/listar/editar/reenviar) e mobile motoboy (caixa/lido).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from auth import get_current_user, ensure_motoboy_session
from avisos_service import MENSAGEM_MAX_LEN, normalize_prioridade, sanitize_mensagem
from db import get_db
from models import AvisoBase, AvisoDestinatario, MotoboySubBase, User
from push_notification_service import send_to_motoboy

router = APIRouter(tags=["Avisos"])

RATE_LIMIT_PER_HOUR = 20
# Comunicado fica disponível no app do motoboy apenas por este período
AVISO_TTL_HOURS = 12

# Reexport para testes legados / imports externos
_sanitize_mensagem = sanitize_mensagem
_normalize_prioridade = normalize_prioridade


def _aviso_ttl_cutoff() -> datetime:
    return datetime.utcnow() - timedelta(hours=AVISO_TTL_HOURS)


def _role(user: User) -> int:
    """Role 0 é admin global — não usar `or` (0 é falsy em Python)."""
    raw = getattr(user, "role", None)
    if raw is None or raw == "":
        return 2
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 2


def _require_admin(user: User) -> None:
    if _role(user) not in (0, 1):
        raise HTTPException(403, "Apenas admin pode enviar avisos.")


def _require_sub_base(user: User) -> str:
    sub = (getattr(user, "sub_base", None) or "").strip()
    if not sub:
        raise HTTPException(400, "sub_base não definida na sessão.")
    return sub


def _require_motoboy(user: User) -> int:
    if _role(user) != 4 or not getattr(user, "motoboy_id", None):
        raise HTTPException(403, "Acesso restrito a motoboy.")
    return int(user.motoboy_id)


def get_current_motoboy_avisos(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Hidrata motoboy_id/sub_base — JWT staff legado (role=4 sem motoboy_id) deixa de quebrar avisos."""
    return ensure_motoboy_session(db, user)


def get_current_inbox_user(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Motoboy (role 4) ou staff da base (roles 0–3) pode usar a caixa de avisos."""
    role = _role(user)
    if role == 4:
        return ensure_motoboy_session(db, user)
    if role in (0, 1, 2, 3):
        _require_sub_base(user)
        return user
    raise HTTPException(403, "Acesso restrito.")


def _is_staff_inbox(user: User) -> bool:
    return _role(user) in (0, 1, 2, 3)


def _staff_user_id(user: User) -> int:
    try:
        uid = int(user.id)
    except (TypeError, ValueError):
        raise HTTPException(401, "Usuário inválido.")
    if uid <= 0:
        raise HTTPException(401, "Usuário inválido.")
    return uid


class AvisoCreateIn(BaseModel):
    titulo: str = Field(..., min_length=1, max_length=120)
    mensagem: str = Field(..., min_length=1, max_length=MENSAGEM_MAX_LEN)
    prioridade: str = Field("normal")
    motoboy_ids: Optional[List[int]] = None
    todos_ativos: bool = False

    @field_validator("mensagem")
    @classmethod
    def _val_mensagem(cls, v: str) -> str:
        return sanitize_mensagem(v)

    @field_validator("titulo")
    @classmethod
    def _val_titulo(cls, v: str) -> str:
        t = (v or "").strip()
        if not t:
            raise ValueError("titulo obrigatório")
        return t


class AvisoUpdateIn(BaseModel):
    titulo: Optional[str] = Field(None, min_length=1, max_length=120)
    mensagem: Optional[str] = Field(None, min_length=1, max_length=MENSAGEM_MAX_LEN)
    prioridade: Optional[str] = None

    @field_validator("mensagem")
    @classmethod
    def _val_mensagem(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        return sanitize_mensagem(v)

    @field_validator("titulo")
    @classmethod
    def _val_titulo(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        t = v.strip()
        if not t:
            raise ValueError("titulo obrigatório")
        return t


class AvisoOut(BaseModel):
    id: int
    sub_base: str
    titulo: str
    mensagem: str
    prioridade: str
    criado_em: Optional[datetime] = None
    destinatarios_count: int = 0
    lido: Optional[bool] = None
    motoboy_ids: Optional[List[int]] = None


class AvisoMotoboyOut(BaseModel):
    id: int
    titulo: str
    mensagem: str
    prioridade: str
    criado_em: Optional[datetime] = None
    lido: bool = False
    lido_em: Optional[datetime] = None
    kind: str = "aviso_base"
    source: str = "aviso"
    codigo: Optional[str] = None
    id_saida: Optional[int] = None
    peer_nome: Optional[str] = None
    ref_tipo: Optional[str] = None
    ref_id: Optional[int] = None


class UnreadCountOut(BaseModel):
    unread_count: int


class MarcarTodosLidosOut(BaseModel):
    ok: bool = True
    marked: int = 0


class LimparInboxOut(BaseModel):
    ok: bool = True
    removed: int = 0


def _check_rate_limit(db: Session, *, sub_base: str, user_id: int) -> None:
    since = datetime.utcnow() - timedelta(hours=1)
    recent = db.scalar(
        select(func.count()).select_from(AvisoBase).where(
            AvisoBase.sub_base == sub_base,
            AvisoBase.criado_por == user_id,
            AvisoBase.criado_em >= since,
        )
    ) or 0
    if int(recent) >= RATE_LIMIT_PER_HOUR:
        raise HTTPException(429, "Limite de avisos por hora atingido. Tente mais tarde.")


def _resolve_destinatarios(
    db: Session,
    *,
    sub_base: str,
    motoboy_ids: Optional[List[int]],
    todos_ativos: bool,
) -> List[int]:
    if todos_ativos:
        rows = db.scalars(
            select(MotoboySubBase.motoboy_id).where(
                MotoboySubBase.sub_base == sub_base,
                MotoboySubBase.ativo.is_(True),
            )
        ).all()
        return sorted({int(x) for x in rows if x is not None})
    ids = sorted({int(x) for x in (motoboy_ids or []) if x is not None})
    if not ids:
        raise HTTPException(400, "Informe motoboy_ids ou todos_ativos.")
    valid = db.scalars(
        select(MotoboySubBase.motoboy_id).where(
            MotoboySubBase.sub_base == sub_base,
            MotoboySubBase.ativo.is_(True),
            MotoboySubBase.motoboy_id.in_(ids),
        )
    ).all()
    valid_set = {int(x) for x in valid}
    missing = [i for i in ids if i not in valid_set]
    if missing:
        raise HTTPException(400, f"Motoboys inválidos para a sub_base: {missing[:5]}")
    return sorted(valid_set)


def _active_destinatarios_of_aviso(
    db: Session,
    *,
    aviso_id: int,
    sub_base: str,
) -> List[int]:
    """IDs do aviso original que ainda estão ativos na sub_base."""
    original_ids = list(
        db.scalars(
            select(AvisoDestinatario.motoboy_id).where(AvisoDestinatario.aviso_id == aviso_id)
        ).all()
    )
    if not original_ids:
        return []
    valid = db.scalars(
        select(MotoboySubBase.motoboy_id).where(
            MotoboySubBase.sub_base == sub_base,
            MotoboySubBase.ativo.is_(True),
            MotoboySubBase.motoboy_id.in_([int(x) for x in original_ids]),
        )
    ).all()
    return sorted({int(x) for x in valid if x is not None})


def _send_aviso_pushes(
    db: Session,
    *,
    aviso: AvisoBase,
    dest_ids: List[int],
) -> None:
    tipo = "aviso_urgente" if aviso.prioridade == "urgente" else "aviso_base"
    title = aviso.titulo if aviso.prioridade != "urgente" else "Aviso urgente da base"
    body = (aviso.mensagem or "")[:180]
    for mid in dest_ids:
        try:
            send_to_motoboy(
                db,
                motoboy_id=mid,
                sub_base=aviso.sub_base,
                tipo=tipo,
                title=title,
                body=body,
                data={
                    "aviso_id": str(aviso.id),
                    "prioridade": aviso.prioridade,
                    "titulo": aviso.titulo or "",
                    "mensagem": aviso.mensagem or "",
                },
            )
        except Exception:
            pass


def _get_aviso_admin(db: Session, *, aviso_id: int, sub_base: str) -> AvisoBase:
    aviso = db.scalar(
        select(AvisoBase).where(AvisoBase.id == aviso_id, AvisoBase.sub_base == sub_base)
    )
    if not aviso:
        raise HTTPException(404, "Aviso não encontrado.")
    return aviso


def _aviso_out(db: Session, aviso: AvisoBase, *, with_ids: bool = False) -> AvisoOut:
    dest_ids = list(
        db.scalars(
            select(AvisoDestinatario.motoboy_id).where(AvisoDestinatario.aviso_id == aviso.id)
        ).all()
    )
    ids = [int(x) for x in dest_ids if x is not None]
    return AvisoOut(
        id=aviso.id,
        sub_base=aviso.sub_base,
        titulo=aviso.titulo,
        mensagem=aviso.mensagem,
        prioridade=aviso.prioridade,
        criado_em=aviso.criado_em,
        destinatarios_count=len(ids),
        motoboy_ids=ids if with_ids else None,
    )


def _create_aviso_record(
    db: Session,
    *,
    sub_base: str,
    user_id: int,
    titulo: str,
    mensagem: str,
    prioridade: str,
    dest_ids: List[int],
) -> AvisoBase:
    aviso = AvisoBase(
        sub_base=sub_base,
        criado_por=user_id,
        titulo=titulo,
        mensagem=mensagem,
        prioridade=prioridade,
    )
    db.add(aviso)
    db.flush()
    for mid in dest_ids:
        db.add(AvisoDestinatario(aviso_id=aviso.id, motoboy_id=mid))
    try:
        from motoboy_inbox_service import registrar_aviso_para_destinatarios

        registrar_aviso_para_destinatarios(
            db,
            aviso_id=int(aviso.id),
            sub_base=sub_base,
            titulo=titulo,
            mensagem=mensagem,
            prioridade=prioridade,
            dest_ids=dest_ids,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "inbox_aviso_create_failed aviso_id=%s", getattr(aviso, "id", None)
        )
    db.commit()
    db.refresh(aviso)
    _send_aviso_pushes(db, aviso=aviso, dest_ids=dest_ids)
    db.commit()
    return aviso


@router.post("/avisos", response_model=AvisoOut, status_code=201)
def criar_aviso(
    payload: AvisoCreateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    sub_base = _require_sub_base(current_user)
    prioridade = normalize_prioridade(payload.prioridade)
    _check_rate_limit(db, sub_base=sub_base, user_id=current_user.id)

    dest_ids = _resolve_destinatarios(
        db,
        sub_base=sub_base,
        motoboy_ids=payload.motoboy_ids,
        todos_ativos=bool(payload.todos_ativos),
    )

    aviso = _create_aviso_record(
        db,
        sub_base=sub_base,
        user_id=current_user.id,
        titulo=payload.titulo,
        mensagem=payload.mensagem,
        prioridade=prioridade,
        dest_ids=dest_ids,
    )
    return _aviso_out(db, aviso)


@router.get("/avisos", response_model=List[AvisoOut])
def listar_avisos_admin(
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    sub_base = _require_sub_base(current_user)
    rows = db.scalars(
        select(AvisoBase)
        .where(AvisoBase.sub_base == sub_base)
        .order_by(AvisoBase.criado_em.desc())
        .limit(limit)
    ).all()
    return [_aviso_out(db, a) for a in rows]


@router.get("/avisos/{aviso_id}", response_model=AvisoOut)
def obter_aviso_admin(
    aviso_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    sub_base = _require_sub_base(current_user)
    aviso = _get_aviso_admin(db, aviso_id=aviso_id, sub_base=sub_base)
    return _aviso_out(db, aviso, with_ids=True)


@router.patch("/avisos/{aviso_id}", response_model=AvisoOut)
def editar_aviso(
    aviso_id: int,
    payload: AvisoUpdateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Atualiza título/mensagem/prioridade sem disparar push."""
    _require_admin(current_user)
    sub_base = _require_sub_base(current_user)
    aviso = _get_aviso_admin(db, aviso_id=aviso_id, sub_base=sub_base)

    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(400, "Nenhum campo para atualizar.")

    if "titulo" in data and data["titulo"] is not None:
        aviso.titulo = data["titulo"]
    if "mensagem" in data and data["mensagem"] is not None:
        aviso.mensagem = data["mensagem"]
    if "prioridade" in data and data["prioridade"] is not None:
        aviso.prioridade = normalize_prioridade(data["prioridade"])

    db.commit()
    db.refresh(aviso)
    return _aviso_out(db, aviso, with_ids=True)


@router.post("/avisos/{aviso_id}/reenviar", response_model=AvisoOut, status_code=201)
def reenviar_aviso(
    aviso_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cria aviso novo com o texto já salvo, só para motoboys ainda ativos do original."""
    _require_admin(current_user)
    sub_base = _require_sub_base(current_user)
    original = _get_aviso_admin(db, aviso_id=aviso_id, sub_base=sub_base)
    _check_rate_limit(db, sub_base=sub_base, user_id=current_user.id)

    dest_ids = _active_destinatarios_of_aviso(db, aviso_id=original.id, sub_base=sub_base)
    if not dest_ids:
        raise HTTPException(400, "Nenhum motoboy ativo restante entre os destinatários originais.")

    aviso = _create_aviso_record(
        db,
        sub_base=sub_base,
        user_id=current_user.id,
        titulo=original.titulo,
        mensagem=original.mensagem,
        prioridade=original.prioridade,
        dest_ids=dest_ids,
    )
    return _aviso_out(db, aviso, with_ids=True)


# ---------- Mobile motoboy ----------

mobile_router = APIRouter(prefix="/mobile/avisos", tags=["Mobile Avisos"])


def _inbox_row_to_out(item: dict) -> AvisoMotoboyOut:
    return AvisoMotoboyOut(
        id=int(item["id"]),
        titulo=item.get("titulo") or "",
        mensagem=item.get("mensagem") or "",
        prioridade=item.get("prioridade") or "normal",
        criado_em=item.get("criado_em"),
        lido=bool(item.get("lido")),
        lido_em=item.get("lido_em"),
        kind=item.get("kind") or "aviso_base",
        source=item.get("source") or "inbox",
        codigo=item.get("codigo"),
        id_saida=item.get("id_saida"),
        peer_nome=item.get("peer_nome"),
        ref_tipo=item.get("ref_tipo"),
        ref_id=item.get("ref_id"),
    )


@mobile_router.get("", response_model=List[AvisoMotoboyOut])
def listar_avisos_motoboy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    """Feed unificado: inbox (2 dias) + comunicados da base ainda sem espelho."""
    from motoboy_inbox_service import REF_AVISO, listar_inbox

    if _is_staff_inbox(current_user):
        from staff_inbox_service import listar_inbox as listar_inbox_staff

        sub_base = _require_sub_base(current_user)
        inbox = listar_inbox_staff(
            db, user_id=_staff_user_id(current_user), sub_base=sub_base, limit=100
        )
        return [_inbox_row_to_out(i) for i in inbox]

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    inbox = listar_inbox(db, motoboy_id=motoboy_id, sub_base=sub_base, limit=100)
    mirrored_aviso_ids = {
        int(i["ref_id"])
        for i in inbox
        if i.get("ref_tipo") == REF_AVISO and i.get("ref_id") is not None
    }
    out = [_inbox_row_to_out(i) for i in inbox]

    # Cutover: comunicados recentes ainda não gravados na inbox.
    # Só não-lidos: após Limpar/marcar lido, não reaparecem no feed.
    rows = db.execute(
        select(AvisoBase, AvisoDestinatario)
        .join(AvisoDestinatario, AvisoDestinatario.aviso_id == AvisoBase.id)
        .where(
            AvisoBase.sub_base == sub_base,
            AvisoDestinatario.motoboy_id == motoboy_id,
            AvisoDestinatario.lido_em.is_(None),
            AvisoBase.criado_em >= _aviso_ttl_cutoff(),
        )
        .order_by(AvisoBase.criado_em.desc())
        .limit(100)
    ).all()
    for a, d in rows:
        if int(a.id) in mirrored_aviso_ids:
            continue
        kind = "aviso_urgente" if (a.prioridade or "") == "urgente" else "aviso_base"
        out.append(
            AvisoMotoboyOut(
                id=int(a.id),
                titulo=a.titulo,
                mensagem=a.mensagem,
                prioridade=a.prioridade,
                criado_em=a.criado_em,
                lido=False,
                lido_em=None,
                kind=kind,
                source="aviso",
                ref_tipo=REF_AVISO,
                ref_id=int(a.id),
            )
        )
    out.sort(
        key=lambda x: (
            x.criado_em.isoformat() if x.criado_em else "",
            x.id,
        ),
        reverse=True,
    )
    return out[:100]


@mobile_router.get("/unread-count", response_model=UnreadCountOut)
def unread_count_motoboy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    from motoboy_inbox_service import REF_AVISO, contar_nao_lidos
    from models import MotoboyInboxItem

    if _is_staff_inbox(current_user):
        from staff_inbox_service import contar_nao_lidos as contar_staff

        sub_base = _require_sub_base(current_user)
        n = contar_staff(db, user_id=_staff_user_id(current_user), sub_base=sub_base)
        return UnreadCountOut(unread_count=int(n))

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    n = contar_nao_lidos(db, motoboy_id=motoboy_id, sub_base=sub_base)
    # Evita double-count: só conta avisos legados sem item inbox correspondente.
    aviso_ids_inbox = {
        int(x)
        for x in db.scalars(
            select(MotoboyInboxItem.ref_id).where(
                MotoboyInboxItem.motoboy_id == motoboy_id,
                MotoboyInboxItem.sub_base == sub_base,
                MotoboyInboxItem.ref_tipo == REF_AVISO,
                MotoboyInboxItem.ref_id.isnot(None),
            )
        ).all()
        if x is not None
    }
    legacy = db.execute(
        select(AvisoBase.id)
        .join(AvisoDestinatario, AvisoDestinatario.aviso_id == AvisoBase.id)
        .where(
            AvisoBase.sub_base == sub_base,
            AvisoDestinatario.motoboy_id == motoboy_id,
            AvisoDestinatario.lido_em.is_(None),
            AvisoBase.criado_em >= _aviso_ttl_cutoff(),
        )
    ).all()
    extra = sum(1 for (aid,) in legacy if int(aid) not in aviso_ids_inbox)
    return UnreadCountOut(unread_count=int(n) + int(extra))


@mobile_router.get("/urgentes-pendentes", response_model=List[AvisoMotoboyOut])
def listar_urgentes_pendentes(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    if _is_staff_inbox(current_user):
        return []
    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    rows = db.execute(
        select(AvisoBase, AvisoDestinatario)
        .join(AvisoDestinatario, AvisoDestinatario.aviso_id == AvisoBase.id)
        .where(
            AvisoBase.sub_base == sub_base,
            AvisoDestinatario.motoboy_id == motoboy_id,
            AvisoBase.prioridade == "urgente",
            AvisoDestinatario.lido_em.is_(None),
            AvisoBase.criado_em >= _aviso_ttl_cutoff(),
        )
        .order_by(AvisoBase.criado_em.asc())
    ).all()
    return [
        AvisoMotoboyOut(
            id=a.id,
            titulo=a.titulo,
            mensagem=a.mensagem,
            prioridade=a.prioridade,
            criado_em=a.criado_em,
            lido=False,
            lido_em=None,
            kind="aviso_urgente",
            source="aviso",
            ref_tipo="aviso",
            ref_id=int(a.id),
        )
        for a, d in rows
    ]


@mobile_router.post("/inbox/{item_id}/lido")
def marcar_inbox_lido(
    item_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    from motoboy_inbox_service import KIND_AVISO_BASE, KIND_AVISO_URGENTE, REF_AVISO, marcar_lido

    if _is_staff_inbox(current_user):
        from staff_inbox_service import marcar_lido as marcar_lido_staff

        sub_base = _require_sub_base(current_user)
        marcar_lido_staff(
            db,
            item_id=item_id,
            user_id=_staff_user_id(current_user),
            sub_base=sub_base,
        )
        return {"ok": True}

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    row = marcar_lido(db, item_id=item_id, motoboy_id=motoboy_id, sub_base=sub_base)
    if row.kind in (KIND_AVISO_BASE, KIND_AVISO_URGENTE) and row.ref_tipo == REF_AVISO and row.ref_id:
        dest = db.scalar(
            select(AvisoDestinatario).where(
                AvisoDestinatario.aviso_id == int(row.ref_id),
                AvisoDestinatario.motoboy_id == motoboy_id,
            )
        )
        if dest and dest.lido_em is None:
            dest.lido_em = datetime.utcnow()
            db.commit()
    return {"ok": True}


@mobile_router.post("/marcar-todos-lidos", response_model=MarcarTodosLidosOut)
def marcar_todos_avisos_lidos(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    from motoboy_inbox_service import marcar_todos_lidos

    if _is_staff_inbox(current_user):
        from staff_inbox_service import marcar_todos_lidos as marcar_todos_staff

        sub_base = _require_sub_base(current_user)
        marked = marcar_todos_staff(
            db, user_id=_staff_user_id(current_user), sub_base=sub_base
        )
        return MarcarTodosLidosOut(ok=True, marked=int(marked))

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    marked = marcar_todos_lidos(db, motoboy_id=motoboy_id, sub_base=sub_base)
    return MarcarTodosLidosOut(ok=True, marked=int(marked))


@mobile_router.post("/limpar", response_model=LimparInboxOut)
def limpar_avisos_motoboy(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    from motoboy_inbox_service import limpar_inbox

    if _is_staff_inbox(current_user):
        from staff_inbox_service import limpar_inbox as limpar_staff

        sub_base = _require_sub_base(current_user)
        removed = limpar_staff(
            db, user_id=_staff_user_id(current_user), sub_base=sub_base
        )
        return LimparInboxOut(ok=True, removed=int(removed))

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    removed = limpar_inbox(db, motoboy_id=motoboy_id, sub_base=sub_base)
    return LimparInboxOut(ok=True, removed=int(removed))


@mobile_router.get("/{aviso_id}", response_model=AvisoMotoboyOut)
def obter_aviso_motoboy(
    aviso_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    if _is_staff_inbox(current_user):
        from models import StaffInboxItem
        from staff_inbox_service import INBOX_DIAS, item_to_dict

        sub_base = _require_sub_base(current_user)

        row = db.scalar(
            select(StaffInboxItem).where(
                StaffInboxItem.id == int(aviso_id),
                StaffInboxItem.user_id == _staff_user_id(current_user),
                StaffInboxItem.sub_base == sub_base,
                StaffInboxItem.criado_em >= datetime.utcnow() - timedelta(days=INBOX_DIAS),
            )
        )
        if not row:
            raise HTTPException(404, "Aviso não encontrado.")
        return _inbox_row_to_out(item_to_dict(row))
    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    row = db.execute(
        select(AvisoBase, AvisoDestinatario)
        .join(AvisoDestinatario, AvisoDestinatario.aviso_id == AvisoBase.id)
        .where(
            AvisoBase.id == aviso_id,
            AvisoBase.sub_base == sub_base,
            AvisoDestinatario.motoboy_id == motoboy_id,
        )
    ).first()
    if not row:
        raise HTTPException(404, "Aviso não encontrado.")
    a, d = row
    if a.criado_em and a.criado_em < _aviso_ttl_cutoff():
        raise HTTPException(410, "Este aviso expirou (disponível por 12 horas).")
    kind = "aviso_urgente" if (a.prioridade or "") == "urgente" else "aviso_base"
    return AvisoMotoboyOut(
        id=a.id,
        titulo=a.titulo,
        mensagem=a.mensagem,
        prioridade=a.prioridade,
        criado_em=a.criado_em,
        lido=d.lido_em is not None,
        lido_em=d.lido_em,
        kind=kind,
        source="aviso",
        ref_tipo="aviso",
        ref_id=int(a.id),
    )


@mobile_router.post("/{aviso_id}/lido")
def marcar_aviso_lido(
    aviso_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_inbox_user),
):
    from motoboy_inbox_service import REF_AVISO
    from models import MotoboyInboxItem

    if _is_staff_inbox(current_user):
        from staff_inbox_service import marcar_lido as marcar_lido_staff

        sub_base = _require_sub_base(current_user)
        marcar_lido_staff(
            db,
            item_id=aviso_id,
            user_id=_staff_user_id(current_user),
            sub_base=sub_base,
        )
        return {"ok": True}

    motoboy_id = _require_motoboy(current_user)
    sub_base = _require_sub_base(current_user)
    dest = db.scalar(
        select(AvisoDestinatario)
        .join(AvisoBase, AvisoBase.id == AvisoDestinatario.aviso_id)
        .where(
            AvisoDestinatario.aviso_id == aviso_id,
            AvisoDestinatario.motoboy_id == motoboy_id,
            AvisoBase.sub_base == sub_base,
        )
    )
    if not dest:
        raise HTTPException(404, "Aviso não encontrado.")
    if dest.lido_em is None:
        dest.lido_em = datetime.utcnow()
    inbox = db.scalar(
        select(MotoboyInboxItem).where(
            MotoboyInboxItem.motoboy_id == motoboy_id,
            MotoboyInboxItem.sub_base == sub_base,
            MotoboyInboxItem.ref_tipo == REF_AVISO,
            MotoboyInboxItem.ref_id == int(aviso_id),
        )
    )
    if inbox and inbox.lido_em is None:
        inbox.lido_em = datetime.utcnow()
    db.commit()
    return {"ok": True}

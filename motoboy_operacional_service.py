"""Motoboy operacional vinculado a User staff (roles 0–2) para carga/crédito de entrega."""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from models import Motoboy, MotoboySubBase, Owner, User
from motoboy_cadastro_service import adicionar_registro_motoboy

CODE_SEM_MOTOBOY_OPERACIONAL = "SEM_MOTOBOY_OPERACIONAL"
MSG_SEM_MOTOBOY_OPERACIONAL = (
    "Cadastre o perfil Motoboy operacional deste usuário para montar carga e creditar entregas."
)

# Endereço placeholder — perfil só para crédito/carga; não é endereço de entrega real.
_PLACEHOLDER_ENDERECO: Dict[str, Any] = {
    "documento": "",
    "cnpj": "",
    "chave_pix": "",
    "rua": "Operacional",
    "numero": "S/N",
    "complemento": "Perfil operacional staff",
    "bairro": "Centro",
    "cidade": "Nao informado",
    "estado": None,
    "cep": "00000000",
}


def resolve_motoboy_operacional(
    db: Session,
    user: User,
    *,
    sub_base: Optional[str] = None,
) -> Optional[Motoboy]:
    uid = getattr(user, "id", None)
    if uid is None:
        return None
    motoboy = db.scalar(select(Motoboy).where(Motoboy.user_id == int(uid)).limit(1))
    if motoboy is None:
        return None
    sb = (sub_base or getattr(user, "sub_base", None) or "").strip()
    if not sb:
        return motoboy
    mb_sb = (getattr(motoboy, "sub_base", None) or "").strip()
    if mb_sb == sb:
        return motoboy
    link = db.scalar(
        select(MotoboySubBase).where(
            MotoboySubBase.motoboy_id == int(motoboy.id_motoboy),
            MotoboySubBase.sub_base == sb,
            MotoboySubBase.ativo.is_(True),
        )
    )
    if link is None:
        return None
    return motoboy


def require_motoboy_operacional(
    db: Session,
    user: User,
    *,
    sub_base: Optional[str] = None,
) -> Motoboy:
    sb = (sub_base or getattr(user, "sub_base", None) or "").strip() or None
    motoboy = resolve_motoboy_operacional(db, user, sub_base=sb)
    if motoboy is None or not bool(getattr(motoboy, "ativo", True)):
        raise HTTPException(
            status_code=422,
            detail={
                "code": CODE_SEM_MOTOBOY_OPERACIONAL,
                "message": MSG_SEM_MOTOBOY_OPERACIONAL,
            },
        )
    return motoboy


def ensure_motoboy_operacional(
    db: Session,
    *,
    user: User,
    sub_base: str,
    owner: Optional[Owner] = None,
) -> Motoboy:
    """Garante Motoboy ligado ao user staff; cria com endereço placeholder se faltar."""
    sb = (sub_base or getattr(user, "sub_base", None) or "").strip()
    existing = resolve_motoboy_operacional(db, user, sub_base=None)
    if existing is not None:
        if not bool(getattr(existing, "ativo", True)):
            existing.ativo = True
        if sb:
            existing.sub_base = sb
            # Mantém um vínculo ativo por sub_base; desativa outras bases do perfil operacional.
            links = db.scalars(
                select(MotoboySubBase).where(
                    MotoboySubBase.motoboy_id == int(existing.id_motoboy)
                )
            ).all()
            found = False
            for link in links:
                if (link.sub_base or "").strip() == sb:
                    link.ativo = True
                    found = True
                elif bool(getattr(link, "ativo", True)):
                    link.ativo = False
            if not found:
                db.add(MotoboySubBase(motoboy_id=int(existing.id_motoboy), sub_base=sb, ativo=True))
            # Perfil operacional staff: permissões restritas (não herda motoboy de rua legado).
            for key, val in {
                "pode_ler_saida": True,
                "pode_digitar_codigo_manual": True,
                "pode_lancar_avulso": False,
                "pode_criar_avulso_coleta": False,
                "pode_criar_avulso_saida": False,
                "pode_realizar_coleta": False,
                "pode_ler_coleta": False,
                "pode_realizar_entrada": False,
                "avulso_exige_foto": False,
            }.items():
                if hasattr(existing, key):
                    setattr(existing, key, val)
        db.flush()
        return existing

    if not sb:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    if owner is None:
        owner = db.scalar(select(Owner).where(Owner.sub_base == sb))
    if owner is None:
        raise HTTPException(status_code=404, detail="Owner da sub-base não encontrado.")

    return adicionar_registro_motoboy(
        db,
        user=user,
        owner=owner,
        sub_base=sb,
        dados=_PLACEHOLDER_ENDERECO,
        overrides={
            "pode_ler_saida": True,
            "pode_digitar_codigo_manual": True,
            "pode_lancar_avulso": False,
            "pode_criar_avulso_coleta": False,
            "pode_criar_avulso_saida": False,
            "pode_realizar_coleta": False,
            "pode_ler_coleta": False,
            "pode_realizar_entrada": False,
            "avulso_exige_foto": False,
        },
    )


def ensure_motoboy_operacional_with_meta(
    db: Session,
    *,
    user: User,
    sub_base: str,
    owner: Optional[Owner] = None,
) -> Dict[str, Any]:
    """Garante operacional e retorna motoboy_id, created e sub_base."""
    # Existência do registro Motoboy (qualquer base); ensure ajusta vínculo ativo.
    existed = resolve_motoboy_operacional(db, user, sub_base=None) is not None
    motoboy = ensure_motoboy_operacional(db, user=user, sub_base=sub_base, owner=owner)
    sb = (sub_base or "").strip() or (getattr(motoboy, "sub_base", None) or "")
    return {
        "ok": True,
        "created": not existed,
        "motoboy_id": int(motoboy.id_motoboy),
        "sub_base": (motoboy.sub_base or sb),
    }


def attach_motoboy_operacional_to_user(db: Session, user: User) -> int:
    """Define user.motoboy_id com o operacional (exige perfil existente)."""
    motoboy = require_motoboy_operacional(db, user)
    mid = int(motoboy.id_motoboy)
    user.motoboy_id = mid
    return mid

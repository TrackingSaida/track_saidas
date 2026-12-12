"""Autorização da devolução sub_base → base coletada."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException


def pode_devolver_pacotes(
    *,
    role: Optional[int],
    config_ligada: bool,
    pode_realizar_coleta: bool = False,
) -> bool:
    """
    Staff (0–3): só config do owner.
    Motoboy (4): config + permissão \"Pode realizar coleta\".
    """
    if not config_ligada:
        return False
    try:
        role_int = int(role or 0)
    except (TypeError, ValueError):
        return False
    if role_int in (0, 1, 2, 3):
        return True
    if role_int == 4:
        return bool(pode_realizar_coleta)
    return False


def raise_unless_pode_devolver(
    *,
    role: Optional[int],
    config_ligada: bool,
    pode_realizar_coleta: bool = False,
) -> None:
    if pode_devolver_pacotes(
        role=role,
        config_ligada=config_ligada,
        pode_realizar_coleta=pode_realizar_coleta,
    ):
        return
    if not config_ligada:
        raise HTTPException(
            status_code=403,
            detail="Devolução pelo app não está habilitada para esta base.",
        )
    try:
        role_int = int(role or 0)
    except (TypeError, ValueError):
        role_int = -1
    if role_int == 4:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "SEM_PERMISSAO_COLETA",
                "message": "É necessário ter permissão para realizar coleta para devolver pacotes.",
            },
        )
    raise HTTPException(
        status_code=403,
        detail="Perfil sem permissão para devolução pelo app.",
    )


def assert_user_pode_devolver(user: Any, *, config_ligada: bool) -> None:
    raise_unless_pode_devolver(
        role=getattr(user, "role", None),
        config_ligada=config_ligada,
        pode_realizar_coleta=bool(getattr(user, "pode_realizar_coleta", False)),
    )

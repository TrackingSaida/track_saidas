"""Flexibilização de etapas só para pacote integrado atribuído."""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from hub_flags import hub_flex_stages_enabled
from hub_ownership import saida_e_integrada
from models import Saida, SaidaHistorico

EVENTO_COLETA_ENTRADA = "coleta_considerada_entrada"
EVENTO_COLETA_SAIDA = "coleta_considerada_saida"


def flex_aplicavel(saida: Optional[Saida]) -> bool:
    return bool(hub_flex_stages_enabled() and saida_e_integrada(saida))


def registrar_coleta_implicita(
    db: Session,
    saida: Saida,
    *,
    origem: str,
    user_id: Optional[int],
    status_anterior: Optional[str],
) -> None:
    evento = EVENTO_COLETA_ENTRADA if origem == "entrada" else EVENTO_COLETA_SAIDA
    db.add(
        SaidaHistorico(
            id_saida=saida.id_saida,
            evento=evento,
            status_anterior=status_anterior,
            status_novo=saida.status,
            user_id=user_id,
        )
    )

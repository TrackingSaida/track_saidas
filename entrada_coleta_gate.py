"""Controle opcional: coleta bipada antes da entrada na base."""
from __future__ import annotations

from typing import Any, Dict, Optional

MSG_NAO_COLETADO = "Este pacote não foi coletado. Registre a coleta antes da entrada."
MSG_AVULSO = "Lance o avulso na coleta e depois bipa na entrada."

STATUS_COLETADO = "coletado"
STATUS_NA_BASE = "NA_BASE"


def controle_coleta_antes_da_entrada(owner: Any) -> bool:
    """True só com a chave e com coleta e entrada ligadas."""
    if owner is None:
        return False
    if bool(getattr(owner, "ignorar_coleta", False)):
        return False
    if not bool(getattr(owner, "entrada_obrigatoria_habilitada", False)):
        return False
    return bool(getattr(owner, "exigir_coleta_antes_da_entrada", False))


def exigir_coleta_persistido(
    *,
    coleta_habilitada: bool,
    entrada_habilitada: bool,
    solicitado: bool,
) -> bool:
    """A chave não permanece ligada se coleta ou entrada estiverem desligadas."""
    if not coleta_habilitada or not entrada_habilitada:
        return False
    return bool(solicitado)


def rejeitar_entrada_sem_coleta(
    *,
    controle_ativo: bool,
    existe: bool,
    status_norm: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    None deixa o fluxo atual seguir.
    Com o controle ativo, código inexistente, etiqueta ou aguardando coleta são recusados.
    coletado e NA_BASE seguem (promoção ou idempotência). Outros status ficam com a regra atual.
    """
    if not controle_ativo:
        return None
    if not existe:
        return {"code": "NAO_COLETADO", "message": MSG_NAO_COLETADO}
    st = (status_norm or "").strip()
    if st == STATUS_COLETADO or st.upper() in (STATUS_NA_BASE, "RECEBIDO_TRANSPORTADORA"):
        return None
    if st.upper() == "ETIQUETADO" or st == "aguardando_coleta":
        return {"code": "NAO_COLETADO", "message": MSG_NAO_COLETADO}
    return None

"""Propriedade na bipagem. Consulta local, sem HTTP externo."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub_accounts_service import conta_ml_por_sender, links_ativos_da_conta
from hub_copia import localizar_envio_unico, regra_dois_owners_ativa
from hub_distribution import buscar_shipment_por_codigo
from hub_flags import hub_ownership_check_enabled
from hub_models import HubScanAudit, HubShipment
from hub_qr import extrair_qr_ml
from models import Saida

MSG_PACOTE_INDISPONIVEL = "Este pacote não está disponível para movimentação nesta operação."
CODE_PACOTE_INDISPONIVEL = "PACOTE_INDISPONIVEL"


def raise_pacote_indisponivel() -> None:
    raise HTTPException(
        status_code=422,
        detail={"code": CODE_PACOTE_INDISPONIVEL, "message": MSG_PACOTE_INDISPONIVEL},
    )


def resposta_pacote_indisponivel() -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"code": CODE_PACOTE_INDISPONIVEL, "message": MSG_PACOTE_INDISPONIVEL},
    )


def _auditar(db: Session, sub_base: str, codigo: str, motivo: str) -> None:
    try:
        db.add(HubScanAudit(sub_base=sub_base, codigo=codigo, motivo=motivo[:200]))
        db.flush()
    except Exception:
        pass


def _bloquear(db: Session, sub_base: str, codigo: str, motivo: str) -> JSONResponse:
    _auditar(db, sub_base, codigo, motivo)
    return resposta_pacote_indisponivel()


def checar_propriedade_bipagem(
    db: Session,
    *,
    sub_base: str,
    codigo: str,
    qr_payload_raw: Optional[str] = None,
    saida_local: Optional[Saida] = None,
) -> Optional[JSONResponse]:
    """None libera o fluxo atual. JSONResponse bloqueia sem vazar tenant alheio."""
    if not hub_ownership_check_enabled():
        return None
    sub = (sub_base or "").strip()
    qr = extrair_qr_ml(qr_payload_raw)

    if regra_dois_owners_ativa():
        if saida_local is not None:
            return None
        shipment = localizar_envio_unico(db, codigo, qr_payload_raw)
        if shipment is not None:
            # Envio único: a coletora pode copiar. Sem revelar o Owner do sync.
            return None
        sender_id = qr.get("sender_id")
        if sender_id:
            account = conta_ml_por_sender(db, sender_id)
            if account is not None:
                links = links_ativos_da_conta(db, int(account.id))
                associados = {l.sub_base for l in links}
                if associados and sub not in associados and shipment is None:
                    # Sem envio único, segue o fluxo local do tenant. Não lista carteira alheia.
                    return None
        return None

    shipment = None
    if saida_local is not None and getattr(saida_local, "hub_shipment_id", None):
        shipment = db.get(HubShipment, saida_local.hub_shipment_id)
    if shipment is None:
        shipment = buscar_shipment_por_codigo(db, codigo)
    if shipment is None and qr.get("shipment_id"):
        shipment = buscar_shipment_por_codigo(db, str(qr["shipment_id"]))

    if shipment is not None:
        if shipment.distribution_status == "distributed" and shipment.owner_sub_base:
            if shipment.owner_sub_base != sub:
                return _bloquear(db, sub, codigo, "owner_diferente")
            return None
        if shipment.distribution_status in ("pending_coverage", "pending_cep", "conflict"):
            links = links_ativos_da_conta(db, int(shipment.account_id))
            if len(links) > 1:
                return _bloquear(db, sub, codigo, "ainda_nao_distribuido")
            if len(links) == 1 and links[0].sub_base != sub:
                return _bloquear(db, sub, codigo, "owner_diferente")
            return None

    sender_id = qr.get("sender_id")
    if sender_id:
        account = conta_ml_por_sender(db, sender_id)
        if account is not None:
            links = links_ativos_da_conta(db, int(account.id))
            associados = {l.sub_base for l in links}
            if len(associados) > 1 and shipment is None:
                return _bloquear(db, sub, codigo, "multi_owner_sem_sync")
            if len(associados) == 1 and sub not in associados:
                return _bloquear(db, sub, codigo, "conta_de_outro_owner")
            if associados and sub not in associados:
                return _bloquear(db, sub, codigo, "conta_de_outro_owner")
    return None


def saida_e_integrada(saida: Optional[Saida]) -> bool:
    if saida is None:
        return False
    if getattr(saida, "hub_shipment_id", None):
        return True
    if getattr(saida, "ml_shipment_id", None):
        return True
    if getattr(saida, "shopee_order_sn", None):
        return True
    return False

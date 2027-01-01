"""Repositório canônico, distribuição exclusiva e materialização no Owner atribuído."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from cobertura_cep_service import cep_coberto, list_prefixos_ativos
from hub_accounts_service import PROVIDER_ML, links_ativos_da_conta
from hub_coverage import cep_oito_digitos, owners_que_cobrem
from hub_coverage_service import listar_faixas_conta
from hub_flags import hub_distribution_enabled, hub_sync_enabled
from hub_models import HubShipment, IntegrationAccount, IntegrationCommercialLink
from ml_int_envios_pure import data_venda_local, destinatario_to_saida_detail_fields
from models import BasePreco, Saida, SaidaDetail, SaidaHistorico

logger = logging.getLogger("hub_distribution")


def _utcnow() -> datetime:
    return datetime.utcnow()


def upsert_hub_shipment(
    db: Session,
    *,
    provider: str,
    account_id: int,
    external_shipment_id: str,
    tracking_code: Optional[str],
    dest_cep: Optional[str],
    dest_endereco: Optional[str] = None,
    external_order_id: Optional[str] = None,
    status_externo: Optional[str] = None,
) -> HubShipment:
    row = db.scalar(
        select(HubShipment)
        .where(
            HubShipment.provider == provider,
            HubShipment.account_id == account_id,
            HubShipment.external_shipment_id == str(external_shipment_id),
        )
        .with_for_update()
    )
    if row is None:
        row = HubShipment(
            provider=provider,
            account_id=account_id,
            external_shipment_id=str(external_shipment_id),
            tracking_code=tracking_code,
            dest_cep=cep_oito_digitos(dest_cep) or (dest_cep or None),
            dest_endereco=dest_endereco,
            external_order_id=external_order_id,
            status_externo=status_externo,
            distribution_status="pending_coverage",
        )
        db.add(row)
        db.flush()
        return row
    if tracking_code and not row.tracking_code:
        row.tracking_code = tracking_code
    novo_cep = cep_oito_digitos(dest_cep)
    if novo_cep:
        if row.owner_sub_base and row.dest_cep and row.dest_cep != novo_cep and row.id_saida:
            saida = db.get(Saida, row.id_saida)
            movimentado = saida is not None and (saida.status or "").strip().lower() not in ("aguardando_coleta", "")
            if movimentado or row.distribution_status == "distributed":
                row.distribution_status = row.distribution_status or "distributed"
            else:
                row.dest_cep = novo_cep
        elif not row.dest_cep:
            row.dest_cep = novo_cep
    row.updated_at = _utcnow()
    return row


def _faixas_por_owner(db: Session, account_id: int) -> list[tuple[str, str, str]]:
    links = {int(l.id): l for l in links_ativos_da_conta(db, account_id)}
    out: list[tuple[str, str, str]] = []
    for faixa in listar_faixas_conta(db, account_id, somente_ativas=True):
        link = links.get(int(faixa.link_id))
        if link is None:
            continue
        out.append((link.sub_base, faixa.cep_inicio, faixa.cep_fim))
    return out


def decidir_owner(
    db: Session,
    *,
    account_id: int,
    dest_cep: Optional[str],
) -> tuple[Optional[str], str]:
    links = links_ativos_da_conta(db, account_id)
    if not links:
        return None, "pending_coverage"
    digits = cep_oito_digitos(dest_cep)
    if dest_cep and not digits:
        return None, "pending_cep"
    if not dest_cep or not digits:
        if len(links) == 1:
            return links[0].sub_base, "distributed"
        return None, "pending_cep"

    if len(links) == 1:
        link = links[0]
        faixas = _faixas_por_owner(db, account_id)
        if faixas:
            owners = owners_que_cobrem(digits, faixas)
            if len(owners) == 1:
                return owners[0], "distributed"
            if len(owners) > 1:
                return None, "conflict"
            return None, "pending_coverage"
        prefixos = list_prefixos_ativos(db, link.sub_base)
        if not prefixos or cep_coberto(digits, prefixos):
            return link.sub_base, "distributed"
        return None, "pending_coverage"

    faixas = _faixas_por_owner(db, account_id)
    owners_com_faixa = {sub for sub, _, _ in faixas}
    if len(owners_com_faixa) < len(links):
        return None, "pending_coverage"
    owners = owners_que_cobrem(digits, faixas)
    if len(owners) == 1:
        return owners[0], "distributed"
    if len(owners) > 1:
        return None, "conflict"
    return None, "pending_coverage"


def _nome_base(db: Session, sub_base: str, id_base: Optional[int]) -> Optional[str]:
    if id_base is None:
        return None
    row = db.scalar(select(BasePreco).where(BasePreco.id_base == id_base, BasePreco.sub_base == sub_base))
    if row is None or not (row.base or "").strip():
        return None
    return row.base.strip()


def materializar_saida_ml(
    db: Session,
    *,
    shipment: HubShipment,
    envio: dict[str, Any],
    user_id: Optional[int] = None,
) -> Optional[Saida]:
    if not shipment.owner_sub_base:
        return None
    if shipment.id_saida:
        existente = db.get(Saida, shipment.id_saida)
        if existente is not None:
            return existente
    link = db.scalar(
        select(IntegrationCommercialLink).where(
            IntegrationCommercialLink.account_id == shipment.account_id,
            IntegrationCommercialLink.sub_base == shipment.owner_sub_base,
            IntegrationCommercialLink.status == "ativo",
        )
    )
    base_nome = _nome_base(db, shipment.owner_sub_base, getattr(link, "id_base", None) if link else None)
    if not base_nome:
        shipment.distribution_status = "pending_coverage"
        shipment.owner_sub_base = None
        return None
    sid = int(shipment.external_shipment_id)
    existente = db.scalar(
        select(Saida).where(
            Saida.sub_base == shipment.owner_sub_base,
            Saida.ml_shipment_id == sid,
        )
    )
    if existente is None:
        codigo = (envio.get("codigo") or shipment.tracking_code or "").strip()
        if codigo:
            candidata = db.scalar(
                select(Saida)
                .where(
                    Saida.sub_base == shipment.owner_sub_base,
                    Saida.codigo == codigo,
                )
                .order_by(Saida.id_saida.desc())
            )
            if candidata is not None and candidata.ml_shipment_id in (None, sid):
                existente = candidata
    if existente is not None:
        shipment.id_saida = existente.id_saida
        existente.hub_shipment_id = shipment.id
        if existente.ml_shipment_id is None:
            existente.ml_shipment_id = sid
        return existente
    detail_fields = destinatario_to_saida_detail_fields(envio.get("destinatario") or {})
    order_ids = envio.get("order_ids") or []
    nova = Saida(
        sub_base=shipment.owner_sub_base,
        codigo=envio.get("codigo") or shipment.tracking_code,
        servico="Mercado Livre",
        status="aguardando_coleta",
        ml_shipment_id=int(shipment.external_shipment_id),
        ml_order_id=order_ids[0] if order_ids else None,
        ml_pack_id=envio.get("pack_id"),
        data_venda=data_venda_local(envio.get("data_venda")),
        base=base_nome,
        hub_shipment_id=shipment.id,
    )
    db.add(nova)
    db.flush()
    db.add(
        SaidaDetail(
            id_saida=nova.id_saida,
            id_entregador=None,
            status="Aguardando coleta",
            **detail_fields,
        )
    )
    db.add(
        SaidaHistorico(
            id_saida=nova.id_saida,
            evento="ml_int_sync",
            status_novo="aguardando_coleta",
            user_id=user_id,
        )
    )
    shipment.id_saida = nova.id_saida
    shipment.distribution_status = "distributed"
    return nova


def distribuir_shipment(db: Session, shipment: HubShipment, envio: Optional[dict[str, Any]] = None, user_id: Optional[int] = None) -> HubShipment:
    if shipment.owner_sub_base and shipment.distribution_status == "distributed":
        if envio and not shipment.id_saida:
            materializar_saida_ml(db, shipment=shipment, envio=envio, user_id=user_id)
        return shipment
    owner, status = decidir_owner(db, account_id=int(shipment.account_id), dest_cep=shipment.dest_cep)
    shipment.distribution_status = status
    shipment.owner_sub_base = owner
    shipment.updated_at = _utcnow()
    if owner and envio is not None:
        materializar_saida_ml(db, shipment=shipment, envio=envio, user_id=user_id)
    return shipment


def registrar_envio_ml_no_hub(
    db: Session,
    *,
    user_id_ml: int,
    envio: dict[str, Any],
    user_id: Optional[int] = None,
) -> Optional[HubShipment]:
    if not hub_sync_enabled():
        return None
    account = db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == PROVIDER_ML,
            IntegrationAccount.external_account_id == str(user_id_ml),
        )
    )
    if account is None:
        return None
    dest = envio.get("destinatario") or {}
    shipment = upsert_hub_shipment(
        db,
        provider=PROVIDER_ML,
        account_id=int(account.id),
        external_shipment_id=str(envio["shipment_id"]),
        tracking_code=envio.get("codigo"),
        dest_cep=(dest or {}).get("cep"),
        dest_endereco=(dest or {}).get("endereco") or (dest or {}).get("address_line"),
        external_order_id=str((envio.get("order_ids") or [None])[0]) if envio.get("order_ids") else None,
    )
    if hub_distribution_enabled():
        distribuir_shipment(db, shipment, envio=envio, user_id=user_id)
    account.last_sync_at = _utcnow()
    return shipment


def reprocessar_pendentes(db: Session, account_id: Optional[int] = None) -> dict[str, int]:
    if not hub_distribution_enabled():
        return {"reprocessados": 0, "distribuidos": 0}
    q = select(HubShipment).where(HubShipment.distribution_status.in_(("pending_coverage", "pending_cep", "conflict")))
    if account_id is not None:
        q = q.where(HubShipment.account_id == account_id)
    rows = list(db.scalars(q.with_for_update()).all())
    ok = 0
    for row in rows:
        if row.id_saida:
            continue
        # Sem payload completo, só define o Owner. A materialização fica para o próximo sync.
        distribuir_shipment(db, row, envio=None)
        if row.distribution_status == "distributed":
            ok += 1
    return {"reprocessados": len(rows), "distribuidos": ok}


def buscar_shipment_por_codigo(db: Session, codigo: str) -> Optional[HubShipment]:
    codigo = (codigo or "").strip()
    if not codigo:
        return None
    row = db.scalar(select(HubShipment).where(HubShipment.tracking_code == codigo).order_by(HubShipment.id.desc()))
    if row:
        return row
    if codigo.isdigit():
        return db.scalar(
            select(HubShipment).where(HubShipment.external_shipment_id == codigo).order_by(HubShipment.id.desc())
        )
    return None

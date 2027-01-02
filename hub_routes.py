"""APIs do Hub: Central ROOT e cobertura/associação do ADMIN no próprio tenant."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from auth import _coerce_role_int, get_current_user
from db import get_db
from hub_accounts_service import backfill_ml, backfill_shopee, links_ativos_da_conta, upsert_commercial_link
from hub_transfer_service import transferir_origem_conta
from hub_coverage_service import backfill_cobertura_owner, listar_faixas_link, substituir_faixas_link
from hub_distribution import reprocessar_pendentes
from hub_flags import hub_accounts_enabled, hub_distribution_enabled
from hub_copia import owners_do_pacote
from hub_models import (
    HubShipment,
    IntegrationAccount,
    IntegrationCommercialLink,
    IntegrationCoverageRange,
)
from models import Owner, User

router = APIRouter(prefix="/hub", tags=["Hub Integrações"])


class FaixaIn(BaseModel):
    cep_inicio: str
    cep_fim: Optional[str] = None


class CoberturaIn(BaseModel):
    faixas: list[FaixaIn] = Field(default_factory=list)


class AssociacaoRootIn(BaseModel):
    account_id: int
    sub_base: str
    id_base: Optional[int] = None


class TransferenciaRootIn(BaseModel):
    dest_sub_base: str


def _require_root(user: User) -> None:
    role = _coerce_role_int(getattr(user, "role", None))
    if role != 0:
        raise HTTPException(403, "Acesso restrito ao root.")


def _require_admin_base(db: Session, user: User) -> str:
    role = _coerce_role_int(getattr(user, "role", None))
    if role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a root e admin.")
    sub = (getattr(user, "sub_base", None) or "").strip()
    if role == 1:
        owner = db.scalar(select(Owner).where(Owner.sub_base == sub))
        if owner is None or (getattr(owner, "tipo_owner", "") or "").strip().lower() != "base":
            raise HTTPException(403, "Acesso restrito a admin com owner tipo base.")
    if not sub and role != 0:
        raise HTTPException(403, "Sub-base não definida.")
    return sub


def _conta_publica(account: IntegrationAccount) -> dict[str, Any]:
    return {
        "id": int(account.id),
        "provider": account.provider,
        "external_account_id": account.external_account_id,
        "nickname": account.nickname,
        "status": account.status,
        "origem_sub_base": account.origem_sub_base,
        "last_sync_at": account.last_sync_at.isoformat() if account.last_sync_at else None,
        "last_error": account.last_error,
    }


@router.get("/admin/associacoes")
def admin_associacoes(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = _require_admin_base(db, user)
    if int(user.role) == 0 and not sub:
        raise HTTPException(422, "Informe a operação.")
    links = list(
        db.scalars(
            select(IntegrationCommercialLink).where(
                IntegrationCommercialLink.sub_base == sub,
                IntegrationCommercialLink.status == "ativo",
            )
        ).all()
    )
    itens = []
    for link in links:
        account = db.get(IntegrationAccount, link.account_id)
        faixas = listar_faixas_link(db, int(link.id))
        itens.append(
            {
                "link_id": int(link.id),
                "id_base": link.id_base,
                "conta": _conta_publica(account) if account else None,
                "faixas": [
                    {"id": int(f.id), "cep_inicio": f.cep_inicio, "cep_fim": f.cep_fim, "ativo": bool(f.ativo)}
                    for f in faixas
                ],
            }
        )
    return {"sub_base": sub, "associacoes": itens, "hub_ativo": hub_accounts_enabled()}


@router.put("/admin/associacoes/{link_id}/cobertura")
def admin_salvar_cobertura(
    link_id: int,
    payload: CoberturaIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sub = _require_admin_base(db, user)
    link = db.get(IntegrationCommercialLink, link_id)
    if link is None or link.sub_base != sub:
        raise HTTPException(404, "Associação não encontrada.")
    faixas = substituir_faixas_link(
        db,
        link=link,
        faixas=[f.model_dump() for f in payload.faixas],
        user_id=getattr(user, "id", None),
    )
    db.commit()
    if hub_distribution_enabled():
        reprocessar_pendentes(db, int(link.account_id))
        db.commit()
    return {
        "link_id": int(link.id),
        "faixas": [{"cep_inicio": f.cep_inicio, "cep_fim": f.cep_fim} for f in faixas],
    }


@router.get("/root/contas")
def root_listar_contas(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_root(user)
    contas = list(db.scalars(select(IntegrationAccount).order_by(IntegrationAccount.id.desc())).all())
    pendentes = db.scalar(
        select(func.count()).select_from(HubShipment).where(
            HubShipment.distribution_status.in_(("pending_coverage", "pending_cep", "conflict"))
        )
    )
    return {
        "contas": [_conta_publica(c) for c in contas],
        "indicadores": {
            "contas": len(contas),
            "pendentes": int(pendentes or 0),
        },
    }


@router.get("/root/contas/{account_id}")
def root_detalhe_conta(account_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_root(user)
    account = db.get(IntegrationAccount, account_id)
    if account is None:
        raise HTTPException(404, "Conta não encontrada.")
    links = list(
        db.scalars(select(IntegrationCommercialLink).where(IntegrationCommercialLink.account_id == account_id)).all()
    )
    associacoes = []
    for link in links:
        faixas = listar_faixas_link(db, int(link.id), somente_ativas=False)
        qtd = db.scalar(
            select(func.count()).select_from(HubShipment).where(
                HubShipment.account_id == account_id,
                HubShipment.owner_sub_base == link.sub_base,
            )
        )
        associacoes.append(
            {
                "link_id": int(link.id),
                "sub_base": link.sub_base,
                "id_base": link.id_base,
                "status": link.status,
                "pacotes": int(qtd or 0),
                "faixas": [{"cep_inicio": f.cep_inicio, "cep_fim": f.cep_fim, "ativo": bool(f.ativo)} for f in faixas],
            }
        )
    pendentes = list(
        db.scalars(
            select(HubShipment).where(
                HubShipment.account_id == account_id,
                HubShipment.distribution_status.in_(("pending_coverage", "pending_cep", "conflict")),
            )
        ).all()
    )
    return {
        "conta": _conta_publica(account),
        "associacoes": associacoes,
        "pendentes": [
            {
                "id": int(p.id),
                "tracking_code": p.tracking_code,
                "distribution_status": p.distribution_status,
                "dest_cep": p.dest_cep,
            }
            for p in pendentes
        ],
    }


@router.post("/root/backfill-ml")
def root_backfill(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_root(user)
    stats_ml = backfill_ml(db)
    stats_shopee = backfill_shopee(db)
    links = list(db.scalars(select(IntegrationCommercialLink)).all())
    faixas = 0
    for link in links:
        faixas += backfill_cobertura_owner(db, link)
    db.commit()
    return {
        "contas": int(stats_ml.get("contas") or 0) + int(stats_shopee.get("contas") or 0),
        "associacoes": int(stats_ml.get("associacoes") or 0) + int(stats_shopee.get("associacoes") or 0),
        "ml": stats_ml,
        "shopee": stats_shopee,
        "faixas": faixas,
    }


@router.post("/root/contas/{account_id}/transferir")
def root_transferir_origem(
    account_id: int,
    payload: TransferenciaRootIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_root(user)
    return transferir_origem_conta(
        db,
        account_id=account_id,
        dest_sub_base=payload.dest_sub_base,
        user_id=getattr(user, "id", None),
    )


@router.post("/root/associar")
def root_associar(payload: AssociacaoRootIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_root(user)
    account = db.get(IntegrationAccount, payload.account_id)
    if account is None:
        raise HTTPException(404, "Conta não encontrada.")
    link = upsert_commercial_link(
        db,
        account_id=int(account.id),
        sub_base=payload.sub_base.strip(),
        id_base=payload.id_base,
        origem="root",
    )
    db.commit()
    return {"link_id": int(link.id), "sub_base": link.sub_base}


@router.post("/root/reprocessar")
def root_reprocessar(account_id: Optional[int] = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_root(user)
    stats = reprocessar_pendentes(db, account_id)
    db.commit()
    return stats


@router.get("/root/pacotes")
def root_consultar_pacote(codigo: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """ROOT vê o Owner do sync e quais outros Owners leram o código. ADMIN não acessa."""
    _require_root(user)
    bruto = (codigo or "").strip()
    if not bruto:
        raise HTTPException(422, "Informe o código completo do pacote.")
    return owners_do_pacote(db, bruto)

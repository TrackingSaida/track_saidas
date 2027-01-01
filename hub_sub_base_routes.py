"""Cadastro e aceite do vínculo SUB_BASE entre Owners ROTEVO."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from auth import _coerce_role_int, get_current_user
from db import get_db
from hub_copia import gerar_token_vinculo
from hub_coverage import faixa_valida
from hub_flags import hub_dois_owners_enabled
from hub_models import HubSubBaseVinculo
from models import BasePreco, Owner, User

admin_router = APIRouter(prefix="/hub/sub-base", tags=["Hub Sub-base"])
public_router = APIRouter(prefix="/public/hub-sub-base", tags=["Hub Sub-base"])


class VinculoIn(BaseModel):
    nome: str = Field(min_length=1, max_length=120)
    cep_inicio: Optional[str] = None
    cep_fim: Optional[str] = None
    id_base: Optional[int] = None


class VinculoPatch(BaseModel):
    nome: Optional[str] = Field(default=None, max_length=120)
    cep_inicio: Optional[str] = None
    cep_fim: Optional[str] = None
    status: Optional[str] = None


class AceiteIn(BaseModel):
    token: str = Field(min_length=8)


def _require_admin_tenant(user: User) -> str:
    role = _coerce_role_int(getattr(user, "role", None))
    if role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a root e admin.")
    sub = (getattr(user, "sub_base", None) or "").strip()
    if not sub:
        raise HTTPException(403, "Sub-base não definida.")
    return sub


def _faixas(cep_inicio: Optional[str], cep_fim: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    inicio = (cep_inicio or "").strip() or None
    fim = (cep_fim or "").strip() or None
    if not inicio and not fim:
        return None, None
    faixa = faixa_valida(inicio or fim, fim or inicio)
    if faixa is None:
        raise HTTPException(422, "Informe um CEP ou faixa de cobertura válida.")
    return faixa


def _require_staff_tenant(user: User) -> str:
    role = _coerce_role_int(getattr(user, "role", None))
    if role not in (0, 1, 2, 3):
        raise HTTPException(403, "Acesso restrito à operação.")
    sub = (getattr(user, "sub_base", None) or "").strip()
    if not sub:
        raise HTTPException(403, "Sub-base não definida.")
    return sub


def _out(row: HubSubBaseVinculo, *, incluir_token: bool) -> dict:
    data = {
        "id": int(row.id),
        "nome": row.nome,
        "status": row.status,
        "cep_inicio": row.cep_inicio,
        "cep_fim": row.cep_fim,
        "id_base": row.id_base,
        "accepted_at": row.accepted_at.isoformat() if row.accepted_at else None,
        "regra_ativa": hub_dois_owners_enabled(),
    }
    if incluir_token:
        data["token"] = row.token
        data["dest_sub_base"] = row.dest_sub_base
    return data


@admin_router.get("/vinculos")
def listar_vinculos(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = _require_staff_tenant(user)
    role = _coerce_role_int(getattr(user, "role", None))
    admin = role in (0, 1)
    rows = list(
        db.scalars(
            select(HubSubBaseVinculo)
            .where(HubSubBaseVinculo.origem_sub_base == sub)
            .order_by(HubSubBaseVinculo.id.desc())
        ).all()
    )
    if not admin:
        rows = [r for r in rows if (r.status or "") == "ativo" and (r.dest_sub_base or "").strip()]
    return {
        "vinculos": [_out(r, incluir_token=admin) for r in rows],
        "regra_ativa": hub_dois_owners_enabled(),
    }


@admin_router.get("/vinculos-recebidos")
def listar_vinculos_recebidos(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = _require_admin_tenant(user)
    rows = list(
        db.scalars(
            select(HubSubBaseVinculo).where(
                HubSubBaseVinculo.dest_sub_base == sub,
                HubSubBaseVinculo.status == "ativo",
            )
        ).all()
    )
    return {
        "vinculos": [
            {
                "id": int(r.id),
                "nome": r.nome,
                "status": r.status,
            }
            for r in rows
        ]
    }


@admin_router.post("/vinculos")
def criar_vinculo(payload: VinculoIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = _require_admin_tenant(user)
    inicio, fim = _faixas(payload.cep_inicio, payload.cep_fim)
    if payload.id_base is not None:
        base = db.get(BasePreco, int(payload.id_base))
        if base is None or (base.sub_base or "").strip() != sub:
            raise HTTPException(422, "A base informada não pertence a esta operação.")
    row = HubSubBaseVinculo(
        origem_sub_base=sub,
        id_base=payload.id_base,
        nome=payload.nome.strip(),
        token=gerar_token_vinculo(),
        status="pendente",
        cep_inicio=inicio,
        cep_fim=fim,
        created_by_user_id=getattr(user, "id", None),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _out(row, incluir_token=True)


@admin_router.patch("/vinculos/{vinculo_id}")
def atualizar_vinculo(
    vinculo_id: int,
    payload: VinculoPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sub = _require_admin_tenant(user)
    row = db.get(HubSubBaseVinculo, vinculo_id)
    if row is None or row.origem_sub_base != sub:
        raise HTTPException(404, "Vínculo não encontrado.")
    if payload.nome is not None:
        nome = payload.nome.strip()
        if not nome:
            raise HTTPException(422, "Informe o nome da sub-base.")
        row.nome = nome
    if payload.cep_inicio is not None or payload.cep_fim is not None:
        inicio, fim = _faixas(
            payload.cep_inicio if payload.cep_inicio is not None else row.cep_inicio,
            payload.cep_fim if payload.cep_fim is not None else row.cep_fim,
        )
        row.cep_inicio = inicio
        row.cep_fim = fim
    if payload.status is not None:
        st = payload.status.strip().lower()
        if st not in ("pendente", "ativo", "revogado"):
            raise HTTPException(422, "Situação inválida.")
        if st == "ativo" and not (row.dest_sub_base or "").strip():
            raise HTTPException(422, "O vínculo só fica ativo depois do aceite da coletora.")
        row.status = st
    db.commit()
    db.refresh(row)
    return _out(row, incluir_token=True)


@public_router.get("/{token}")
def consultar_token(token: str, db: Session = Depends(get_db)):
    row = db.scalar(select(HubSubBaseVinculo).where(HubSubBaseVinculo.token == token.strip()))
    if row is None or row.status == "revogado":
        raise HTTPException(404, "Link de vínculo inválido ou revogado.")
    origem = db.scalar(select(Owner).where(Owner.sub_base == row.origem_sub_base))
    nome_origem = None
    if origem is not None:
        nome_origem = (origem.nome_fantasia or origem.username or "").strip() or None
    return {
        "nome": row.nome,
        "status": row.status,
        "origem_nome": nome_origem or "Transportadora",
        "ja_vinculado": bool(row.dest_sub_base),
    }


@admin_router.post("/vinculos/aceitar")
def aceitar_vinculo(payload: AceiteIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = _require_admin_tenant(user)
    row = db.scalar(select(HubSubBaseVinculo).where(HubSubBaseVinculo.token == payload.token.strip()))
    if row is None or row.status == "revogado":
        raise HTTPException(404, "Link de vínculo inválido ou revogado.")
    if row.origem_sub_base == sub:
        raise HTTPException(422, "A própria operação não pode aceitar o vínculo.")
    if row.dest_sub_base and row.dest_sub_base != sub:
        raise HTTPException(409, "Este link já foi aceito por outra operação.")
    conflito = db.scalar(
        select(HubSubBaseVinculo).where(
            HubSubBaseVinculo.origem_sub_base == row.origem_sub_base,
            HubSubBaseVinculo.dest_sub_base == sub,
            HubSubBaseVinculo.status == "ativo",
            HubSubBaseVinculo.id != row.id,
        )
    )
    if conflito is not None:
        raise HTTPException(409, "Já existe um vínculo ativo com esta transportadora.")
    row.dest_sub_base = sub
    row.status = "ativo"
    row.accepted_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return {"ok": True, "nome": row.nome, "status": row.status}

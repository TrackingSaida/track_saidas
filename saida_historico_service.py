"""Consulta compartilhada de histórico de saída (saida_historico)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from baixa_plataforma_pure import rotulo_evento_payload
from models import SaidaHistorico, User
from saida_operacional_pure import (
    FALLBACK_ACAO_HISTORICO_ANTERIOR,
    evento_tecnico_nao_substitui_acao,
    rotulo_acao_evento,
    rotulo_leitura_removida,
    rotulo_situacao,
)


class SaidaHistoricoItemOut(BaseModel):
    """Item completo do histórico (endpoint operacional/admin)."""

    id: int
    id_saida: int
    evento: str
    timestamp: datetime
    status_anterior: Optional[str] = None
    status_novo: Optional[str] = None
    user_id: Optional[int] = None
    usuario_nome: Optional[str] = None
    motoboy_id_anterior: Optional[int] = None
    motoboy_id_novo: Optional[int] = None
    acao_label: Optional[str] = None
    situacao: Optional[str] = None
    situacao_label: Optional[str] = None
    motivo_ocorrencia: Optional[str] = None
    observacao_ocorrencia: Optional[str] = None
    tentativa: Optional[int] = None
    plataforma: Optional[str] = None
    recebido_por: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class EntregaHistoricoItemOut(BaseModel):
    """Subset do histórico para timeline mobile."""

    id: int
    evento: str
    timestamp: datetime
    usuario_nome: Optional[str] = None
    acao_label: Optional[str] = None
    motivo_ocorrencia: Optional[str] = None
    observacao_ocorrencia: Optional[str] = None
    tentativa: Optional[int] = None
    recebido_por: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


def parse_historico_payload(raw: Optional[str]) -> Dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def build_ausencia_historico_payload(
    *,
    motivo: Optional[str] = None,
    observacao: Optional[str] = None,
    tentativa: Optional[int] = None,
) -> Optional[str]:
    """Serializa motivo/observação/tentativa no payload do histórico de ausência."""
    data: Dict[str, Any] = {}
    motivo_norm = (motivo or "").strip()
    obs_norm = (observacao or "").strip()
    if motivo_norm:
        data["motivo_ocorrencia"] = motivo_norm
    if obs_norm:
        data["observacao_ocorrencia"] = obs_norm
    if tentativa is not None:
        try:
            data["tentativa"] = max(1, int(tentativa))
        except (TypeError, ValueError):
            pass
    if not data:
        return None
    return json.dumps(data, ensure_ascii=False)


def _campos_from_payload(raw: Optional[str]) -> Dict[str, Any]:
    data = parse_historico_payload(raw)
    motivo = str(data.get("motivo_ocorrencia") or "").strip() or None
    obs = str(data.get("observacao_ocorrencia") or "").strip() or None
    recebido_por = str(data.get("recebido_por") or "").strip() or None
    tentativa = None
    if data.get("tentativa") is not None:
        try:
            tentativa = max(1, int(data.get("tentativa")))
        except (TypeError, ValueError):
            tentativa = None
    return {
        "motivo_ocorrencia": motivo,
        "observacao_ocorrencia": obs,
        "tentativa": tentativa,
        "recebido_por": recebido_por,
    }


def listar_historico_saida(db: Session, id_saida: int) -> List[SaidaHistoricoItemOut]:
    """Lista eventos da saída ordenados por timestamp (asc)."""
    from name_normalizer import format_person_full_name

    rows = db.execute(
        select(SaidaHistorico, User.nome, User.sobrenome, User.username)
        .outerjoin(User, SaidaHistorico.user_id == User.id)
        .where(SaidaHistorico.id_saida == id_saida)
        .order_by(SaidaHistorico.timestamp.asc())
    ).all()
    out: List[SaidaHistoricoItemOut] = []
    for row in rows:
        h, nome, sobrenome, username = row[0], row[1], row[2], row[3]
        evento_norm = (h.evento or "").strip().lower()
        extra = _campos_from_payload(getattr(h, "payload", None))
        acao_label = rotulo_acao_evento(evento_norm)
        data = parse_historico_payload(getattr(h, "payload", None))
        plataforma = str(data.get("plataforma") or "").strip() or None
        if evento_norm == "devolucao":
            base_nome = (
                str(data.get("base_coletada") or "").strip()
                or str(data.get("sub_base_nome") or "").strip()
            )
            acao_label = f"Devolvido à {base_nome}" if base_nome else "Devolvido à base"
        if evento_norm == "leitura_removida":
            acao_label = rotulo_leitura_removida(str(data.get("fluxo") or "").strip() or None)
        acao_label = rotulo_evento_payload(evento_norm, data) or acao_label
        if evento_tecnico_nao_substitui_acao(evento_norm):
            acao_label = acao_label or "Sincronização registrada"
        elif not acao_label:
            acao_label = FALLBACK_ACAO_HISTORICO_ANTERIOR
        situacao = h.status_novo or None
        situacao_label = rotulo_situacao(situacao) if situacao else None
        usuario_nome = format_person_full_name(
            nome, sobrenome, username=username, fallback=username or ""
        ) or None
        out.append(
            SaidaHistoricoItemOut(
                id=h.id,
                id_saida=h.id_saida,
                evento=h.evento,
                timestamp=h.timestamp,
                status_anterior=h.status_anterior,
                status_novo=h.status_novo,
                user_id=h.user_id,
                usuario_nome=usuario_nome,
                motoboy_id_anterior=h.motoboy_id_anterior,
                motoboy_id_novo=h.motoboy_id_novo,
                acao_label=acao_label,
                situacao=situacao,
                situacao_label=situacao_label,
                motivo_ocorrencia=extra["motivo_ocorrencia"],
                observacao_ocorrencia=extra["observacao_ocorrencia"],
                tentativa=extra["tentativa"],
                plataforma=plataforma,
                recebido_por=extra["recebido_por"],
            )
        )
    return out


def projetar_historico_mobile(items: List[SaidaHistoricoItemOut]) -> List[EntregaHistoricoItemOut]:
    """Projeta histórico completo para payload enxuto da timeline mobile."""
    return [
        EntregaHistoricoItemOut(
            id=item.id,
            evento=item.evento,
            timestamp=item.timestamp,
            usuario_nome=item.usuario_nome,
            acao_label=item.acao_label,
            motivo_ocorrencia=item.motivo_ocorrencia,
            observacao_ocorrencia=item.observacao_ocorrencia,
            tentativa=item.tentativa,
            recebido_por=item.recebido_por,
        )
        for item in items
    ]

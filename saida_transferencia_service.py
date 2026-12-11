"""PRD-013 — transferência pendente de aceite quando o pacote já está em entrega.

Gate: rota ativa no mapa, ou confirmação real ligada após "começar a entregar".
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from active_route_sync import encerrar_item_da_operacao_anterior, pacote_em_rota_ativa
from models import Motoboy, Saida, SaidaDetail, SaidaHistorico, SaidaTransferenciaPendente, User

logger = logging.getLogger(__name__)

CODE_AGUARDANDO = "TRANSFERENCIA_AGUARDANDO_ACEITE"
CODE_JA_RESOLVIDA = "TRANSFERENCIA_JA_RESOLVIDA"
CODE_OBSOLETA = "TRANSFERENCIA_OBSOLETA"
MSG_AGUARDANDO = (
    "Este pedido já está em entrega com o entregador atual. "
    "A transferência aguarda o aceite dele."
)


def _nome_motoboy(db: Session, motoboy_id: Optional[int]) -> Optional[str]:
    if motoboy_id is None:
        return None
    try:
        from motoboy_nome_utils import get_motoboy_display_name

        nome = (get_motoboy_display_name(db, motoboy_id=int(motoboy_id)) or "").strip()
        return nome or None
    except Exception:
        logger.exception("nome_motoboy_failed motoboy_id=%s", motoboy_id)
        return None


def _label_destino(
    db: Session,
    *,
    motoboy_destino_id: Optional[int],
    repasse_base_id: Optional[int] = None,
) -> str:
    nome = _nome_motoboy(db, motoboy_destino_id)
    if nome:
        return nome
    if repasse_base_id is not None:
        return "outra base"
    return "outro entregador"

STATUS_PENDENTE = "pendente"
STATUS_ACEITA = "aceita"
STATUS_RECUSADA = "recusada"
STATUS_CANCELADA = "cancelada"
STATUS_OBSOLETA = "obsoleta"

STATUS_SAIU = "SAIU_PARA_ENTREGA"
STATUS_EM_ROTA = "EM_ROTA"
STATUS_AGUARDANDO = "AGUARDANDO_CONFIRMACAO_SAIDA"
STATUS_ENTREGUE = "ENTREGUE"
STATUS_AUSENTE = "AUSENTE"
STATUS_ENVIADO_PARA_BASE = "ENVIADO_PARA_BASE"


def _now() -> datetime:
    return datetime.utcnow()


def _raise_aguardando(
    transferencia_id: int,
    *,
    motoboy_origem_nome: Optional[str] = None,
    motoboy_destino_nome: Optional[str] = None,
) -> None:
    origem = (motoboy_origem_nome or "").strip()
    if origem:
        message = (
            f"Este pedido já está em entrega com {origem}. "
            "A transferência aguarda o aceite dele."
        )
    else:
        message = MSG_AGUARDANDO
    raise HTTPException(
        status_code=409,
        detail={
            "code": CODE_AGUARDANDO,
            "transferencia_id": int(transferencia_id),
            "message": message,
            "motoboy_origem_nome": motoboy_origem_nome,
            "motoboy_destino_nome": motoboy_destino_nome,
        },
    )


def _raise_ja_resolvida(status: str) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "code": CODE_JA_RESOLVIDA,
            "status": status,
            "message": "Esta solicitação de transferência já foi resolvida.",
        },
    )


def _raise_obsoleta(message: str = "A solicitação de transferência não é mais válida.") -> None:
    raise HTTPException(
        status_code=409,
        detail={"code": CODE_OBSOLETA, "message": message},
    )


def pendencia_ativa_da_saida(db: Session, id_saida: int) -> Optional[SaidaTransferenciaPendente]:
    return db.scalar(
        select(SaidaTransferenciaPendente)
        .where(
            SaidaTransferenciaPendente.id_saida == int(id_saida),
            SaidaTransferenciaPendente.status == STATUS_PENDENTE,
        )
        .limit(1)
    )


def listar_pendentes_origem(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
) -> List[SaidaTransferenciaPendente]:
    return list(
        db.scalars(
            select(SaidaTransferenciaPendente)
            .where(
                SaidaTransferenciaPendente.motoboy_origem_id == int(motoboy_id),
                SaidaTransferenciaPendente.sub_base == sub_base,
                SaidaTransferenciaPendente.status == STATUS_PENDENTE,
            )
            .order_by(SaidaTransferenciaPendente.criada_em.asc())
        ).all()
    )


def pendentes_resumo_origem(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
) -> List[Dict[str, Any]]:
    rows = listar_pendentes_origem(db, motoboy_id=motoboy_id, sub_base=sub_base)
    out: List[Dict[str, Any]] = []
    for row in rows:
        saida = db.get(Saida, int(row.id_saida))
        destino_id = (
            int(row.motoboy_destino_id) if row.motoboy_destino_id is not None else None
        )
        origem_id = int(row.motoboy_origem_id)
        destino_nome = _nome_motoboy(db, destino_id)
        if not destino_nome and row.repasse_base_id is not None:
            destino_nome = "outra base"
        out.append(
            {
                "transferencia_id": int(row.id),
                "id_saida": int(row.id_saida),
                "codigo": getattr(saida, "codigo", None),
                "rota_id": str(row.rota_id) if row.rota_id is not None else None,
                "motoboy_destino_id": destino_id,
                "motoboy_destino_nome": destino_nome,
                "motoboy_origem_id": origem_id,
                "motoboy_origem_nome": _nome_motoboy(db, origem_id),
                "criada_em": row.criada_em.isoformat() if row.criada_em else None,
            }
        )
    return out


def _push_origem(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    transferencia_id: int,
    id_saida: int,
    codigo: Optional[str],
    motoboy_destino_id: Optional[int] = None,
    repasse_base_id: Optional[int] = None,
) -> None:
    try:
        from push_notification_service import send_to_motoboy

        destino_label = _label_destino(
            db,
            motoboy_destino_id=motoboy_destino_id,
            repasse_base_id=repasse_base_id,
        )
        codigo_label = codigo or str(id_saida)
        send_to_motoboy(
            db,
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            tipo="transferencia_pendente",
            title="Transferência de pedido",
            body=(
                f"{destino_label} quer assumir o pedido {codigo_label}. "
                "Pode sair da sua rota se você aceitar."
            ),
            data={
                "tipo": "transferencia_pendente",
                "transferencia_id": int(transferencia_id),
                "id_saida": int(id_saida),
                "codigo": codigo_label,
                "motoboy_destino_nome": destino_label,
            },
            chave_dedupe=f"transferencia_pendente:{transferencia_id}",
        )
    except Exception:
        logger.exception(
            "push_transferencia_pendente_failed transferencia_id=%s", transferencia_id
        )


def _push_resolucao(
    db: Session,
    *,
    motoboy_id: Optional[int],
    sub_base: str,
    transferencia_id: int,
    tipo: str,
    title: str,
    body: str,
    resolvida_por_nome: Optional[str] = None,
) -> None:
    if motoboy_id is None:
        return
    try:
        from push_notification_service import send_to_motoboy

        send_to_motoboy(
            db,
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            tipo=tipo,
            title=title,
            body=body,
            data={
                "tipo": tipo,
                "transferencia_id": int(transferencia_id),
                "resolvida_por_nome": resolvida_por_nome,
            },
            chave_dedupe=f"{tipo}:{transferencia_id}",
        )
    except Exception:
        logger.exception("push_transferencia_resolucao_failed tipo=%s id=%s", tipo, transferencia_id)


def solicitar_reatribuicao(
    db: Session,
    *,
    saida: Saida,
    sub_base: str,
    motoboy_destino_id: Optional[int],
    repasse_base_id: Optional[int] = None,
    solicitante_user_id: Optional[int] = None,
    solicitante_motoboy_id: Optional[int] = None,
    raise_conflict: bool = True,
) -> SaidaTransferenciaPendente:
    """Cria/atualiza pendência quando a transferência exige aceite do titular.

    Gate: pacote em rota ativa no mapa, OU confirmação real ligada com
    status já em entrega (após "começar a entregar"). rota_id pode ser null.
    """
    from rota_carga_aviso_service import exige_aceite_transferencia

    origem_id = getattr(saida, "motoboy_id", None)
    if origem_id is None:
        raise HTTPException(status_code=422, detail="Pedido sem entregador atual.")

    rota = pacote_em_rota_ativa(
        db,
        motoboy_id=int(origem_id),
        id_saida=int(saida.id_saida),
        sub_base=sub_base,
    )
    if rota is None and not exige_aceite_transferencia(
        db, saida=saida, sub_base=sub_base
    ):
        raise HTTPException(
            status_code=422,
            detail="Pedido não está em entrega iniciada; use a reatribuição imediata.",
        )

    if motoboy_destino_id is not None and int(motoboy_destino_id) == int(origem_id):
        raise HTTPException(status_code=422, detail="Destino igual ao entregador atual.")

    existing = pendencia_ativa_da_saida(db, int(saida.id_saida))
    now = _now()
    rota_id = int(rota.id) if rota is not None else None
    route_rev = int(getattr(rota, "route_revision", 0) or 0) if rota is not None else None
    if existing:
        existing.motoboy_destino_id = (
            int(motoboy_destino_id) if motoboy_destino_id is not None else None
        )
        existing.repasse_base_id = (
            int(repasse_base_id) if repasse_base_id is not None else None
        )
        existing.solicitante_user_id = solicitante_user_id
        existing.solicitante_motoboy_id = (
            int(solicitante_motoboy_id) if solicitante_motoboy_id is not None else None
        )
        existing.rota_id = rota_id
        existing.route_revision_ref = route_rev
        existing.criada_em = now
        row = existing
    else:
        row = SaidaTransferenciaPendente(
            id_saida=int(saida.id_saida),
            sub_base=sub_base,
            motoboy_origem_id=int(origem_id),
            motoboy_destino_id=(
                int(motoboy_destino_id) if motoboy_destino_id is not None else None
            ),
            repasse_base_id=int(repasse_base_id) if repasse_base_id is not None else None,
            solicitante_user_id=solicitante_user_id,
            solicitante_motoboy_id=(
                int(solicitante_motoboy_id) if solicitante_motoboy_id is not None else None
            ),
            rota_id=rota_id,
            route_revision_ref=route_rev,
            status=STATUS_PENDENTE,
            criada_em=now,
        )
        db.add(row)

    db.add(
        SaidaHistorico(
            id_saida=int(saida.id_saida),
            evento="transferencia_solicitada",
            status_anterior=saida.status,
            status_novo=saida.status,
            motoboy_id_anterior=int(origem_id),
            motoboy_id_novo=(
                int(motoboy_destino_id) if motoboy_destino_id is not None else None
            ),
            user_id=solicitante_user_id,
            payload=json.dumps(
                {
                    "rota_id": rota_id,
                    "repasse_base_id": int(repasse_base_id)
                    if repasse_base_id is not None
                    else None,
                },
                ensure_ascii=False,
            ),
        )
    )
    db.flush()
    origem_nome = _nome_motoboy(db, int(origem_id))
    destino_nome = _nome_motoboy(db, motoboy_destino_id)
    if not destino_nome and repasse_base_id is not None:
        destino_nome = "outra base"
    _push_origem(
        db,
        motoboy_id=int(origem_id),
        sub_base=sub_base,
        transferencia_id=int(row.id),
        id_saida=int(saida.id_saida),
        codigo=getattr(saida, "codigo", None),
        motoboy_destino_id=motoboy_destino_id,
        repasse_base_id=repasse_base_id,
    )
    db.commit()
    db.refresh(row)
    if raise_conflict:
        _raise_aguardando(
            int(row.id),
            motoboy_origem_nome=origem_nome,
            motoboy_destino_nome=destino_nome,
        )
    return row


def tentar_gate_reatribuicao(
    db: Session,
    *,
    saida: Saida,
    sub_base: str,
    motoboy_destino_id: Optional[int],
    repasse_base_id: Optional[int] = None,
    solicitante_user_id: Optional[int] = None,
    solicitante_motoboy_id: Optional[int] = None,
) -> bool:
    """Se exige aceite (rota ativa ou pós-começar a entregar), pendência + 409."""
    from rota_carga_aviso_service import exige_aceite_transferencia

    origem_id = getattr(saida, "motoboy_id", None)
    if origem_id is None:
        return False
    if not exige_aceite_transferencia(db, saida=saida, sub_base=sub_base):
        return False
    solicitar_reatribuicao(
        db,
        saida=saida,
        sub_base=sub_base,
        motoboy_destino_id=motoboy_destino_id,
        repasse_base_id=repasse_base_id,
        solicitante_user_id=solicitante_user_id,
        solicitante_motoboy_id=solicitante_motoboy_id,
        raise_conflict=True,
    )
    return True  # unreachable when raise_conflict


def _motoboy_nome(db: Session, motoboy: Motoboy) -> str:
    from saidas_routes import _get_motoboy_nome

    return _get_motoboy_nome(db, motoboy)


def aplicar_reatribuicao_apos_aceite(
    db: Session,
    *,
    saida: Saida,
    transferencia: SaidaTransferenciaPendente,
    resolvida_por_user_id: Optional[int],
) -> Dict[str, Any]:
    """Aplica troca de titular + remove da rota do origem."""
    from saida_sessao_service import fluxo_confirmacao_ativo, incluir_saida_na_sessao
    from saidas_routes import (
        STATUS_AGUARDANDO_CONFIRMACAO_SAIDA,
        STATUS_EM_ROTA,
        STATUS_SAIU_PARA_ENTREGA,
        _aplicar_detail_reatribuicao_entregue,
        normalizar_status_saida,
    )

    sub_base = transferencia.sub_base
    origem_id = int(transferencia.motoboy_origem_id)
    status_norm = normalizar_status_saida(saida.status)
    status_anterior = saida.status

    encerrar_item_da_operacao_anterior(
        db,
        sub_base=sub_base,
        motoboy_id=origem_id,
        id_saida=int(saida.id_saida),
        motivo="REATRIBUIDO",
        user_id=resolvida_por_user_id,
    )

    if transferencia.repasse_base_id is not None and transferencia.motoboy_destino_id is None:
        if not hasattr(saida, "repasse_base_id"):
            _raise_obsoleta("Repasse para base não disponível neste ambiente.")
        saida.motoboy_id = None
        saida.entregador_id = None
        saida.entregador = None
        saida.repasse_base_id = int(transferencia.repasse_base_id)
        saida.status = STATUS_ENVIADO_PARA_BASE
        status_novo = STATUS_ENVIADO_PARA_BASE
        evento = "enviado_para_base"
        motoboy_novo = None
    else:
        dest_id = transferencia.motoboy_destino_id
        if dest_id is None:
            _raise_obsoleta("Destino da transferência inválido.")
        motoboy = db.get(Motoboy, int(dest_id))
        if not motoboy:
            _raise_obsoleta("Motoboy destino não encontrado.")
        saida.motoboy_id = int(motoboy.id_motoboy)
        if hasattr(saida, "repasse_base_id"):
            saida.repasse_base_id = None
        saida.entregador = _motoboy_nome(db, motoboy)
        saida.entregador_id = None
        fluxo = fluxo_confirmacao_ativo(db, sub_base)
        if status_norm == STATUS_ENTREGUE:
            saida.data_hora_entrega = None
            if fluxo:
                saida.status = STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
            else:
                saida.status = STATUS_EM_ROTA
            _aplicar_detail_reatribuicao_entregue(
                db, int(saida.id_saida), int(motoboy.id_motoboy), saida.status
            )
        elif fluxo:
            saida.status = STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
        else:
            saida.status = STATUS_SAIU_PARA_ENTREGA
        status_novo = saida.status
        if fluxo:
            incluir_saida_na_sessao(
                db,
                saida=saida,
                sub_base=sub_base,
                motoboy_id=int(motoboy.id_motoboy),
                user_id=resolvida_por_user_id,
                flag_ja_validada=True,
            )
        evento = "reatribuido"
        motoboy_novo = int(motoboy.id_motoboy)

    transferencia.status = STATUS_ACEITA
    transferencia.resolvida_em = _now()
    transferencia.resolvida_por_user_id = resolvida_por_user_id

    db.add(
        SaidaHistorico(
            id_saida=int(saida.id_saida),
            evento=evento,
            status_anterior=status_anterior,
            status_novo=status_novo,
            motoboy_id_anterior=origem_id,
            motoboy_id_novo=motoboy_novo,
            user_id=resolvida_por_user_id,
            payload=json.dumps(
                {"transferencia_id": int(transferencia.id)}, ensure_ascii=False
            ),
        )
    )

    destino_foi_solicitante = (
        motoboy_novo is not None
        and transferencia.solicitante_motoboy_id is not None
        and int(motoboy_novo) == int(transferencia.solicitante_motoboy_id)
    )
    try:
        from rota_carga_aviso_service import avisar_mudanca_carga_rota

        # Origem aceitou: não notificar a si na saída. Se o destino pediu a
        # transferência, ele já recebe o push de resolução — evita duplicar.
        if not destino_foi_solicitante:
            avisar_mudanca_carga_rota(
                db,
                sub_base=sub_base,
                id_saida=int(saida.id_saida),
                codigo=(getattr(saida, "codigo", None) or "").strip()
                or str(saida.id_saida),
                motoboy_anterior_id=origem_id,
                motoboy_novo_id=motoboy_novo,
                ator_user_id=resolvida_por_user_id,
                ator_motoboy_id=origem_id,
                status_anterior=status_anterior,
            )
    except Exception:
        logger.exception("aviso_carga_rota_apos_aceite_failed id_saida=%s", saida.id_saida)

    if motoboy_novo is not None and not destino_foi_solicitante:
        try:
            from rota_carga_aviso_service import motoboy_em_entrega
            from push_notification_service import enqueue_pacotes_atribuidos

            # Evita push duplicado: se já em entrega, o digest de entrada cobre.
            if not motoboy_em_entrega(db, motoboy_id=motoboy_novo, sub_base=sub_base):
                enqueue_pacotes_atribuidos(
                    db,
                    motoboy_id=motoboy_novo,
                    sub_base=sub_base,
                    codigo=(getattr(saida, "codigo", None) or "").strip()
                    or str(saida.id_saida),
                )
        except Exception:
            logger.exception("enqueue_pacotes_apos_aceite_failed id_saida=%s", saida.id_saida)

    origem_nome = _nome_motoboy(db, origem_id) or "O entregador"
    codigo_label = getattr(saida, "codigo", None) or saida.id_saida
    _push_resolucao(
        db,
        motoboy_id=transferencia.solicitante_motoboy_id,
        sub_base=sub_base,
        transferencia_id=int(transferencia.id),
        tipo="transferencia_resolvida",
        title="Transferência aceita",
        body=f"{origem_nome} aceitou a transferência do pedido {codigo_label}.",
        resolvida_por_nome=origem_nome,
    )
    return {
        "ok": True,
        "transferencia_id": int(transferencia.id),
        "id_saida": int(saida.id_saida),
        "status": STATUS_ACEITA,
        "motoboy_id": motoboy_novo,
        "resolvida_por_nome": origem_nome,
    }


def aceitar_transferencia(
    db: Session,
    *,
    transferencia_id: int,
    motoboy_id: int,
    sub_base: str,
    user_id: Optional[int],
) -> Dict[str, Any]:
    row = db.get(SaidaTransferenciaPendente, int(transferencia_id))
    if not row or row.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Transferência não encontrada.")
    if row.status != STATUS_PENDENTE:
        _raise_ja_resolvida(row.status)
    if int(row.motoboy_origem_id) != int(motoboy_id):
        raise HTTPException(status_code=403, detail="Somente o entregador atual pode aceitar.")

    saida = db.get(Saida, int(row.id_saida))
    if not saida or saida.sub_base != sub_base:
        row.status = STATUS_OBSOLETA
        row.resolvida_em = _now()
        row.resolvida_por_user_id = user_id
        db.commit()
        _raise_obsoleta("Pedido não encontrado.")

    if saida.motoboy_id is None or int(saida.motoboy_id) != int(motoboy_id):
        row.status = STATUS_OBSOLETA
        row.resolvida_em = _now()
        row.resolvida_por_user_id = user_id
        db.commit()
        _raise_obsoleta("Você não é mais o titular deste pedido.")

    status_u = (saida.status or "").strip().upper()
    if status_u in (STATUS_ENTREGUE, STATUS_AUSENTE, "CANCELADO", "CANCELADA"):
        row.status = STATUS_OBSOLETA
        row.resolvida_em = _now()
        row.resolvida_por_user_id = user_id
        db.commit()
        _raise_obsoleta("O pedido já foi finalizado.")

    result = aplicar_reatribuicao_apos_aceite(
        db,
        saida=saida,
        transferencia=row,
        resolvida_por_user_id=user_id,
    )
    db.commit()
    return result


def recusar_transferencia(
    db: Session,
    *,
    transferencia_id: int,
    motoboy_id: int,
    sub_base: str,
    user_id: Optional[int],
) -> Dict[str, Any]:
    row = db.get(SaidaTransferenciaPendente, int(transferencia_id))
    if not row or row.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Transferência não encontrada.")
    if row.status != STATUS_PENDENTE:
        _raise_ja_resolvida(row.status)
    if int(row.motoboy_origem_id) != int(motoboy_id):
        raise HTTPException(status_code=403, detail="Somente o entregador atual pode recusar.")

    saida = db.get(Saida, int(row.id_saida))
    row.status = STATUS_RECUSADA
    row.resolvida_em = _now()
    row.resolvida_por_user_id = user_id
    db.add(
        SaidaHistorico(
            id_saida=int(row.id_saida),
            evento="transferencia_recusada",
            status_anterior=getattr(saida, "status", None),
            status_novo=getattr(saida, "status", None),
            motoboy_id_anterior=int(row.motoboy_origem_id),
            motoboy_id_novo=int(row.motoboy_destino_id)
            if row.motoboy_destino_id is not None
            else None,
            user_id=user_id,
            payload=json.dumps({"transferencia_id": int(row.id)}, ensure_ascii=False),
        )
    )
    origem_nome = _nome_motoboy(db, int(row.motoboy_origem_id)) or "O entregador"
    codigo_label = getattr(saida, "codigo", None) if saida else None
    codigo_label = codigo_label or row.id_saida
    _push_resolucao(
        db,
        motoboy_id=row.solicitante_motoboy_id,
        sub_base=sub_base,
        transferencia_id=int(row.id),
        tipo="transferencia_recusada",
        title="Transferência recusada",
        body=f"{origem_nome} recusou a transferência do pedido {codigo_label}.",
        resolvida_por_nome=origem_nome,
    )
    db.commit()
    return {
        "ok": True,
        "transferencia_id": int(row.id),
        "id_saida": int(row.id_saida),
        "status": STATUS_RECUSADA,
        "resolvida_por_nome": origem_nome,
    }


def cancelar_transferencia(
    db: Session,
    *,
    transferencia_id: int,
    sub_base: str,
    user: User,
    is_staff: bool,
) -> Dict[str, Any]:
    row = db.get(SaidaTransferenciaPendente, int(transferencia_id))
    if not row or row.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Transferência não encontrada.")
    if row.status != STATUS_PENDENTE:
        _raise_ja_resolvida(row.status)

    uid = getattr(user, "id", None)
    mid = getattr(user, "motoboy_id", None)
    is_solicitante = False
    if uid is not None and row.solicitante_user_id is not None and int(uid) == int(row.solicitante_user_id):
        is_solicitante = True
    if mid is not None and row.solicitante_motoboy_id is not None and int(mid) == int(row.solicitante_motoboy_id):
        is_solicitante = True
    if not is_staff and not is_solicitante:
        raise HTTPException(status_code=403, detail="Sem permissão para cancelar esta transferência.")

    saida = db.get(Saida, int(row.id_saida))
    row.status = STATUS_CANCELADA
    row.resolvida_em = _now()
    row.resolvida_por_user_id = uid
    db.add(
        SaidaHistorico(
            id_saida=int(row.id_saida),
            evento="transferencia_cancelada",
            status_anterior=getattr(saida, "status", None),
            status_novo=getattr(saida, "status", None),
            motoboy_id_anterior=int(row.motoboy_origem_id),
            motoboy_id_novo=int(row.motoboy_destino_id)
            if row.motoboy_destino_id is not None
            else None,
            user_id=uid,
            payload=json.dumps({"transferencia_id": int(row.id)}, ensure_ascii=False),
        )
    )
    _push_resolucao(
        db,
        motoboy_id=int(row.motoboy_origem_id),
        sub_base=sub_base,
        transferencia_id=int(row.id),
        tipo="transferencia_resolvida",
        title="Transferência cancelada",
        body="A solicitação de transferência foi cancelada.",
    )
    db.commit()
    return {
        "ok": True,
        "transferencia_id": int(row.id),
        "id_saida": int(row.id_saida),
        "status": STATUS_CANCELADA,
    }


def obsolecer_pendencias_da_saida(
    db: Session,
    *,
    id_saida: int,
    user_id: Optional[int] = None,
) -> int:
    rows = list(
        db.scalars(
            select(SaidaTransferenciaPendente).where(
                SaidaTransferenciaPendente.id_saida == int(id_saida),
                SaidaTransferenciaPendente.status == STATUS_PENDENTE,
            )
        ).all()
    )
    now = _now()
    for row in rows:
        row.status = STATUS_OBSOLETA
        row.resolvida_em = now
        row.resolvida_por_user_id = user_id
    return len(rows)

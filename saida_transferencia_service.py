"""PRD-013 — transferência pendente de aceite.

Gate: staff (0/1/2) nunca cria pendência (atribuição imediata, inclusive com rota ativa).
Motoboy↔motoboy: pendência em rota ativa ou SAIU/EM_ROTA somente quando a base liga
`transferencia_aceite_origem_habilitada`. Com a opção desligada (padrão), a troca é imediata.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from active_route_sync import encerrar_item_da_operacao_anterior, pacote_em_rota_ativa
from models import (
    Motoboy,
    Owner,
    Saida,
    SaidaDetail,
    SaidaHistorico,
    SaidaTransferenciaPendente,
    User,
)

logger = logging.getLogger(__name__)

CODE_AGUARDANDO = "TRANSFERENCIA_AGUARDANDO_ACEITE"
CODE_JA_RESOLVIDA = "TRANSFERENCIA_JA_RESOLVIDA"
CODE_OBSOLETA = "TRANSFERENCIA_OBSOLETA"
MSG_AGUARDANDO = (
    "Este pedido já está em entrega com o entregador atual. "
    "A transferência aguarda o aceite dele."
)
MSG_AGUARDANDO_SAIU = (
    "Este pedido já saiu para entrega com o entregador atual. "
    "A transferência aguarda o aceite dele."
)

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

# Motoboy↔motoboy: aceite também sem rota se já confirmou saída / em rota.
STATUS_ACEITE_MOTOBOY_SEM_ROTA = frozenset({STATUS_SAIU, "saiu", STATUS_EM_ROTA})
ROLES_STAFF = frozenset({0, 1, 2})


def eh_staff_role(role: Any) -> bool:
    try:
        return int(role) in ROLES_STAFF
    except (TypeError, ValueError):
        return False


def aceite_transferencia_origem_habilitado(db: Session, sub_base: str) -> bool:
    """Política da base. Sem owner ou com a flag desligada, a transferência é imediata."""
    sub = (sub_base or "").strip()
    if not sub:
        return False
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub))
    return bool(owner and getattr(owner, "transferencia_aceite_origem_habilitada", False))


def status_exige_aceite_motoboy(status: Optional[str]) -> bool:
    key = (status or "").strip()
    if key in STATUS_ACEITE_MOTOBOY_SEM_ROTA:
        return True
    return key.upper() in {STATUS_SAIU, STATUS_EM_ROTA}


def _now() -> datetime:
    return datetime.utcnow()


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


def _nome_usuario(db: Session, user_id: Optional[int]) -> Optional[str]:
    if user_id is None:
        return None
    user = db.get(User, int(user_id))
    if user is None:
        return None
    nome = " ".join(
        p for p in [(user.nome or "").strip(), (user.sobrenome or "").strip()] if p
    ).strip()
    return nome or (user.username or None)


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


def codigo_label_saida(db: Session, saida: Optional[Saida]) -> str:
    """Código ou label amigável (avulso) para push e histórico."""
    if saida is None:
        return ""
    codigo = (getattr(saida, "codigo", None) or "").strip()
    servico = (getattr(saida, "servico", None) or "").strip().lower()
    sub_base = (getattr(saida, "sub_base", None) or "").strip()
    is_avulso = codigo.upper().startswith("AVULSO-") or "avulso" in servico
    if is_avulso and sub_base and getattr(saida, "id_saida", None) is not None:
        try:
            from avulso_campos_service import labels_exibicao_por_saidas

            labels = labels_exibicao_por_saidas(db, sub_base=sub_base, rows=[saida])
            label = (labels.get(int(saida.id_saida)) or "").strip()
            if label:
                return label
        except Exception:
            logger.exception("codigo_label_saida_failed id_saida=%s", getattr(saida, "id_saida", None))
    return codigo or str(getattr(saida, "id_saida", "") or "")


def _params_indicam_staff(
    db: Session,
    *,
    solicitante_motoboy_id: Optional[int],
    solicitante_user_id: Optional[int] = None,
    solicitante_role: Any = None,
) -> bool:
    """Staff com evidência de role 0/1/2 (explícita ou User no banco).

    Role staff prevalece sobre `solicitante_motoboy_id` residual em User staff.
    Sem metadados ou user_id inválido → False (gate motoboy, mais restritivo).
    """
    if solicitante_role is not None:
        if eh_staff_role(solicitante_role):
            return True
        try:
            if int(solicitante_role) == 4:
                return False
        except (TypeError, ValueError):
            pass
    if solicitante_motoboy_id is not None:
        return False
    if solicitante_user_id is not None:
        user = db.get(User, int(solicitante_user_id))
        if user is None:
            return False
        try:
            if int(getattr(user, "role", -1)) == 4:
                return False
        except (TypeError, ValueError):
            pass
        return eh_staff_role(getattr(user, "role", None))
    return False


def _solicitante_eh_staff(db: Session, transferencia: SaidaTransferenciaPendente) -> bool:
    """Pós-aceite: pendência sem motoboy solicitante = operação/staff."""
    if transferencia.solicitante_motoboy_id is not None:
        return False
    uid = transferencia.solicitante_user_id
    if uid is not None:
        user = db.get(User, int(uid))
        if user is not None:
            try:
                if int(getattr(user, "role", -1)) == 4:
                    return False
            except (TypeError, ValueError):
                pass
            if eh_staff_role(getattr(user, "role", None)):
                return True
    # Criada pela operação web (sem motoboy no solicitante).
    return transferencia.solicitante_motoboy_id is None


def _label_solicitante(
    db: Session,
    *,
    solicitante_user_id: Optional[int],
    solicitante_motoboy_id: Optional[int],
) -> str:
    if solicitante_motoboy_id is not None:
        return _nome_motoboy(db, solicitante_motoboy_id) or "Entregador"
    return _nome_usuario(db, solicitante_user_id) or "Operação"


def status_apos_atribuicao_staff() -> str:
    """Staff nunca entra em confirmação de saída / sessão."""
    return STATUS_SAIU


def _raise_aguardando(
    transferencia_id: int,
    *,
    motoboy_origem_nome: Optional[str] = None,
    motoboy_destino_nome: Optional[str] = None,
    em_rota_ativa: bool = True,
) -> None:
    origem = (motoboy_origem_nome or "").strip()
    if origem and em_rota_ativa:
        message = (
            f"Este pedido já está em entrega com {origem}. "
            "A transferência aguarda o aceite dele."
        )
    elif origem:
        message = (
            f"Este pedido já saiu para entrega com {origem}. "
            "A transferência aguarda o aceite dele."
        )
    else:
        message = MSG_AGUARDANDO if em_rota_ativa else MSG_AGUARDANDO_SAIU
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
    codigo_label: str,
    solicitante_label: str,
) -> None:
    try:
        from push_notification_service import send_to_motoboy

        label = (codigo_label or str(id_saida)).strip()
        quem = (solicitante_label or "Alguém").strip()
        send_to_motoboy(
            db,
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            tipo="transferencia_pendente",
            title="Transferência de pedido",
            body=f"{label} — {quem} pediu a transferência",
            data={
                "tipo": "transferencia_pendente",
                "transferencia_id": int(transferencia_id),
                "id_saida": int(id_saida),
                "codigo": label,
                "acao": "pediu_transferencia",
                "autor": quem,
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
    codigo_label: Optional[str] = None,
    id_saida: Optional[int] = None,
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
                "codigo": codigo_label,
                "id_saida": id_saida,
                "autor": resolvida_por_nome,
            },
            chave_dedupe=f"{tipo}:{transferencia_id}",
        )
    except Exception:
        logger.exception("push_transferencia_resolucao_failed tipo=%s id=%s", tipo, transferencia_id)


def notificar_atribuicao_pacote(
    db: Session,
    *,
    sub_base: str,
    saida: Saida,
    autor: str,
    motoboy_destino_id: Optional[int],
    motoboy_origem_id: Optional[int] = None,
    dedupe_suffix: Optional[str] = None,
) -> None:
    """Push padronizado: código/label + ação + autor (origem e/ou destino)."""
    try:
        from push_notification_service import send_to_motoboy
        from motoboy_inbox_service import (
            KIND_PACOTE_REMOVIDO,
            KIND_PACOTES_ATRIBUIDOS,
            REF_SAIDA,
            registrar_item,
        )

        label = codigo_label_saida(db, saida)
        quem = (autor or "Operação").strip() or "Operação"
        sid = int(saida.id_saida)
        sufixo = dedupe_suffix or quem
        # Timestamp na chave: novo ciclo (reatribuir/remover de novo) pode reenviar push.
        ciclo_ts = int(datetime.utcnow().timestamp())
        if motoboy_origem_id is not None and (
            motoboy_destino_id is None or int(motoboy_origem_id) != int(motoboy_destino_id)
        ):
            body_rem = f"{label} removido da sua carga por {quem}"
            send_to_motoboy(
                db,
                motoboy_id=int(motoboy_origem_id),
                sub_base=sub_base,
                tipo="pacote_removido_carga",
                title="Pacote removido da sua carga",
                body=body_rem,
                data={
                    "tipo": "pacote_removido_carga",
                    "id_saida": sid,
                    "codigo": label,
                    "acao": "removido_da_carga",
                    "autor": quem,
                },
                chave_dedupe=f"pacote_removido_carga:{sid}:{motoboy_origem_id}:{sufixo}:{ciclo_ts}",
            )
            registrar_item(
                db,
                motoboy_id=int(motoboy_origem_id),
                sub_base=sub_base,
                kind=KIND_PACOTE_REMOVIDO,
                titulo="Pacote removido da sua carga",
                mensagem=body_rem,
                ref_tipo=REF_SAIDA,
                ref_id=sid,
                codigo=label,
                id_saida=sid,
                peer_nome=quem,
            )
        if motoboy_destino_id is not None:
            body_atr = f"{label} atribuído por {quem}"
            send_to_motoboy(
                db,
                motoboy_id=int(motoboy_destino_id),
                sub_base=sub_base,
                tipo="pacotes_atribuidos",
                title="Pacote atribuído",
                body=body_atr,
                data={
                    "tipo": "pacotes_atribuidos",
                    "id_saida": sid,
                    "codigo": label,
                    "acao": "atribuido",
                    "autor": quem,
                },
                chave_dedupe=f"pacotes_atribuidos:{sid}:{motoboy_destino_id}:{sufixo}:{ciclo_ts}",
            )
            registrar_item(
                db,
                motoboy_id=int(motoboy_destino_id),
                sub_base=sub_base,
                kind=KIND_PACOTES_ATRIBUIDOS,
                titulo="Pacote atribuído",
                mensagem=body_atr,
                ref_tipo=REF_SAIDA,
                ref_id=sid,
                codigo=label,
                id_saida=sid,
                peer_nome=quem,
            )
    except Exception:
        logger.exception(
            "notificar_atribuicao_pacote_failed id_saida=%s", getattr(saida, "id_saida", None)
        )


def notificar_atribuicao_staff(
    db: Session,
    *,
    sub_base: str,
    saida: Saida,
    autor_user_id: Optional[int],
    motoboy_destino_id: Optional[int],
    motoboy_origem_id: Optional[int] = None,
) -> None:
    """Push imediato staff: código/label + ação + autor."""
    notificar_atribuicao_pacote(
        db,
        sub_base=sub_base,
        saida=saida,
        autor=_nome_usuario(db, autor_user_id) or "Operação",
        motoboy_destino_id=motoboy_destino_id,
        motoboy_origem_id=motoboy_origem_id,
        dedupe_suffix=str(autor_user_id) if autor_user_id is not None else "staff",
    )


def solicitar_reatribuicao(
    db: Session,
    *,
    saida: Saida,
    sub_base: str,
    motoboy_destino_id: Optional[int],
    repasse_base_id: Optional[int] = None,
    solicitante_user_id: Optional[int] = None,
    solicitante_motoboy_id: Optional[int] = None,
    solicitante_role: Any = None,
    raise_conflict: bool = True,
    exigir_rota_ativa: bool = False,
) -> SaidaTransferenciaPendente:
    """Cria/atualiza pendência de aceite (rota ativa e/ou status SAIU entre motoboys).

    Não altera posse. Se raise_conflict, dispara HTTP 409 após commit da pendência.
    rota_id pode ser nulo quando o aceite é só por status (motoboy↔motoboy).
    """
    _ = solicitante_role
    origem_id = getattr(saida, "motoboy_id", None)
    if origem_id is None:
        raise HTTPException(status_code=422, detail="Pedido sem entregador atual.")

    rota = pacote_em_rota_ativa(
        db,
        motoboy_id=int(origem_id),
        id_saida=int(saida.id_saida),
        sub_base=sub_base,
    )
    if exigir_rota_ativa and rota is None:
        raise HTTPException(
            status_code=422,
            detail="Pedido não está em entrega iniciada; use a reatribuição imediata.",
        )

    if motoboy_destino_id is not None and int(motoboy_destino_id) == int(origem_id):
        raise HTTPException(status_code=422, detail="Destino igual ao entregador atual.")

    existing = pendencia_ativa_da_saida(db, int(saida.id_saida))
    now = _now()
    rota_id = int(rota.id) if rota is not None else None
    route_revision_ref = (
        int(getattr(rota, "route_revision", 0) or 0) if rota is not None else None
    )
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
        existing.route_revision_ref = route_revision_ref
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
            route_revision_ref=route_revision_ref,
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
        codigo_label=codigo_label_saida(db, saida),
        solicitante_label=_label_solicitante(
            db,
            solicitante_user_id=solicitante_user_id,
            solicitante_motoboy_id=solicitante_motoboy_id,
        ),
    )
    db.commit()
    db.refresh(row)
    if raise_conflict:
        _raise_aguardando(
            int(row.id),
            motoboy_origem_nome=origem_nome,
            motoboy_destino_nome=destino_nome,
            em_rota_ativa=rota is not None,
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
    solicitante_role: Any = None,
) -> bool:
    """Gate: staff nunca pendência. Motoboy só aguarda aceite se a política da base estiver ligada."""
    origem_id = getattr(saida, "motoboy_id", None)
    if origem_id is None:
        return False
    if motoboy_destino_id is not None and int(motoboy_destino_id) == int(origem_id):
        return False

    is_staff = _params_indicam_staff(
        db,
        solicitante_motoboy_id=solicitante_motoboy_id,
        solicitante_user_id=solicitante_user_id,
        solicitante_role=solicitante_role,
    )
    # Staff (root/admin/operador): atribuição/assume sempre imediata, inclusive com rota ativa.
    if is_staff:
        return False

    if not aceite_transferencia_origem_habilitado(db, sub_base):
        return False

    rota = pacote_em_rota_ativa(
        db,
        motoboy_id=int(origem_id),
        id_saida=int(saida.id_saida),
        sub_base=sub_base,
    )
    if rota is None and not status_exige_aceite_motoboy(getattr(saida, "status", None)):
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
        exigir_rota_ativa=False,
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
    """Aplica troca de titular + remove da rota do origem.

    Pós-aceite staff: sempre SAIU_PARA_ENTREGA sem sessão.
    Pós-aceite motoboy: regra atual da flag de confirmação.
    """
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
    solicitante_staff = _solicitante_eh_staff(db, transferencia)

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
        fluxo = False if solicitante_staff else fluxo_confirmacao_ativo(db, sub_base)
        if solicitante_staff:
            if status_norm == STATUS_ENTREGUE:
                saida.data_hora_entrega = None
                _aplicar_detail_reatribuicao_entregue(
                    db, int(saida.id_saida), int(motoboy.id_motoboy), STATUS_SAIU_PARA_ENTREGA
                )
            saida.status = STATUS_SAIU_PARA_ENTREGA
        elif status_norm == STATUS_ENTREGUE:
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

    label = codigo_label_saida(db, saida)
    destino_foi_solicitante = (
        motoboy_novo is not None
        and transferencia.solicitante_motoboy_id is not None
        and int(motoboy_novo) == int(transferencia.solicitante_motoboy_id)
    )
    origem_nome = _nome_motoboy(db, origem_id) or "O entregador"
    destino_nome = _nome_motoboy(db, motoboy_novo) if motoboy_novo is not None else None

    # Inbox: sempre registra aceite (mesmo se destino solicitou).
    try:
        from motoboy_inbox_service import (
            KIND_TRANSFERENCIA_ACEITA,
            REF_TRANSFERENCIA,
            registrar_item,
        )

        tid = int(transferencia.id)
        sid = int(saida.id_saida)
        registrar_item(
            db,
            motoboy_id=origem_id,
            sub_base=sub_base,
            kind=KIND_TRANSFERENCIA_ACEITA,
            titulo="Transferência aceita",
            mensagem=(
                f"{label} — você aceitou a transferência"
                + (f" para {destino_nome}" if destino_nome else "")
            ),
            ref_tipo=REF_TRANSFERENCIA,
            ref_id=tid,
            codigo=label,
            id_saida=sid,
            peer_nome=destino_nome,
        )
        if motoboy_novo is not None:
            registrar_item(
                db,
                motoboy_id=int(motoboy_novo),
                sub_base=sub_base,
                kind=KIND_TRANSFERENCIA_ACEITA,
                titulo="Transferência aceita",
                mensagem=f"{label} — {origem_nome} aceitou a transferência para você",
                ref_tipo=REF_TRANSFERENCIA,
                ref_id=tid,
                codigo=label,
                id_saida=sid,
                peer_nome=origem_nome,
            )
    except Exception:
        logger.exception("inbox_transferencia_aceita_failed id_saida=%s", saida.id_saida)

    try:
        from rota_carga_aviso_service import avisar_mudanca_carga_rota

        # Push/digest de carga: evita duplicar se destino já recebe transferencia_resolvida.
        if not destino_foi_solicitante:
            avisar_mudanca_carga_rota(
                db,
                sub_base=sub_base,
                id_saida=int(saida.id_saida),
                codigo=label or str(saida.id_saida),
                motoboy_anterior_id=origem_id,
                motoboy_novo_id=motoboy_novo,
                ator_user_id=resolvida_por_user_id,
                ator_motoboy_id=origem_id,
                status_anterior=status_anterior,
            )
    except Exception:
        logger.exception("aviso_carga_rota_apos_aceite_failed id_saida=%s", saida.id_saida)

    if motoboy_novo is not None:
        if solicitante_staff:
            notificar_atribuicao_staff(
                db,
                sub_base=sub_base,
                saida=saida,
                autor_user_id=transferencia.solicitante_user_id,
                motoboy_destino_id=motoboy_novo,
                motoboy_origem_id=None,
            )
        elif not destino_foi_solicitante:
            autor_moto = (
                _nome_motoboy(db, transferencia.solicitante_motoboy_id)
                or _nome_usuario(db, transferencia.solicitante_user_id)
                or "Entregador"
            )
            notificar_atribuicao_pacote(
                db,
                sub_base=sub_base,
                saida=saida,
                autor=autor_moto,
                motoboy_destino_id=motoboy_novo,
                motoboy_origem_id=None,
                dedupe_suffix=f"aceite:{transferencia.id}",
            )

    _push_resolucao(
        db,
        motoboy_id=transferencia.solicitante_motoboy_id,
        sub_base=sub_base,
        transferencia_id=int(transferencia.id),
        tipo="transferencia_resolvida",
        title="Transferência aceita",
        body=f"{label} — {origem_nome} aceitou a transferência",
        resolvida_por_nome=origem_nome,
        codigo_label=label,
        id_saida=int(saida.id_saida),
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
    label = codigo_label_saida(db, saida) if saida else str(row.id_saida)
    try:
        from motoboy_inbox_service import (
            KIND_TRANSFERENCIA_RECUSADA,
            REF_TRANSFERENCIA,
            registrar_item,
        )

        if row.solicitante_motoboy_id is not None:
            registrar_item(
                db,
                motoboy_id=int(row.solicitante_motoboy_id),
                sub_base=sub_base,
                kind=KIND_TRANSFERENCIA_RECUSADA,
                titulo="Transferência recusada",
                mensagem=f"{label} — {origem_nome} recusou a transferência",
                ref_tipo=REF_TRANSFERENCIA,
                ref_id=int(row.id),
                codigo=label,
                id_saida=int(row.id_saida),
                peer_nome=origem_nome,
            )
    except Exception:
        logger.exception("inbox_transferencia_recusada_failed id=%s", row.id)
    _push_resolucao(
        db,
        motoboy_id=row.solicitante_motoboy_id,
        sub_base=sub_base,
        transferencia_id=int(row.id),
        tipo="transferencia_recusada",
        title="Transferência recusada",
        body=f"{label} — {origem_nome} recusou a transferência",
        resolvida_por_nome=origem_nome,
        codigo_label=label,
        id_saida=int(row.id_saida),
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
    saida_cancel = db.get(Saida, int(row.id_saida))
    label_cancel = codigo_label_saida(db, saida_cancel) if saida_cancel else str(row.id_saida)
    autor_cancel = _nome_usuario(db, uid) or _nome_motoboy(db, mid) or "Operação"
    try:
        from motoboy_inbox_service import (
            KIND_TRANSFERENCIA_CANCELADA,
            REF_TRANSFERENCIA,
            registrar_item,
        )

        registrar_item(
            db,
            motoboy_id=int(row.motoboy_origem_id),
            sub_base=sub_base,
            kind=KIND_TRANSFERENCIA_CANCELADA,
            titulo="Transferência cancelada",
            mensagem=f"{label_cancel} — {autor_cancel} cancelou a transferência",
            ref_tipo=REF_TRANSFERENCIA,
            ref_id=int(row.id),
            codigo=label_cancel,
            id_saida=int(row.id_saida),
            peer_nome=autor_cancel,
        )
    except Exception:
        logger.exception("inbox_transferencia_cancelada_failed id=%s", row.id)
    _push_resolucao(
        db,
        motoboy_id=int(row.motoboy_origem_id),
        sub_base=sub_base,
        transferencia_id=int(row.id),
        tipo="transferencia_resolvida",
        title="Transferência cancelada",
        body=f"{label_cancel} — {autor_cancel} cancelou a transferência",
        resolvida_por_nome=autor_cancel,
        codigo_label=label_cancel,
        id_saida=int(row.id_saida),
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
    saida = db.get(Saida, int(id_saida))
    for row in rows:
        row.status = STATUS_OBSOLETA
        row.resolvida_em = now
        row.resolvida_por_user_id = user_id
        db.add(
            SaidaHistorico(
                id_saida=int(id_saida),
                evento="transferencia_obsoleta",
                status_anterior=getattr(saida, "status", None),
                status_novo=getattr(saida, "status", None),
                motoboy_id_anterior=int(row.motoboy_origem_id),
                motoboy_id_novo=int(row.motoboy_destino_id)
                if row.motoboy_destino_id is not None
                else None,
                user_id=user_id,
                payload=json.dumps(
                    {
                        "transferencia_id": int(row.id),
                        "motivo": "reatribuicao_imediata_ou_baixa",
                    },
                    ensure_ascii=False,
                ),
            )
        )
    return len(rows)


def _avisar_pendencia_encerrada_pela_politica(
    db: Session,
    row: SaidaTransferenciaPendente,
    *,
    user_id: Optional[int],
) -> None:
    """Avisa origem e destino: a pendência caiu e o pedido continua com o origem."""
    sub_base = (row.sub_base or "").strip()
    saida = db.get(Saida, int(row.id_saida))
    label = codigo_label_saida(db, saida) if saida is not None else str(row.id_saida)
    autor = "Operação"
    if user_id is not None:
        try:
            autor = _nome_usuario(db, user_id) or autor
        except Exception:
            logger.exception("nome_autor_politica_transferencia_failed user_id=%s", user_id)
    origem_id = int(row.motoboy_origem_id)
    destino_id = (
        int(row.motoboy_destino_id)
        if row.motoboy_destino_id is not None
        else (
            int(row.solicitante_motoboy_id)
            if row.solicitante_motoboy_id is not None
            else None
        )
    )
    texto_origem = (
        f"{label} — a base desligou o aceite de transferência. O pedido continua com você."
    )
    texto_destino = (
        f"{label} — a transferência foi cancelada. O pedido continua com o entregador atual."
    )
    try:
        from motoboy_inbox_service import (
            KIND_TRANSFERENCIA_CANCELADA,
            REF_TRANSFERENCIA,
            registrar_item,
        )

        registrar_item(
            db,
            motoboy_id=origem_id,
            sub_base=sub_base,
            kind=KIND_TRANSFERENCIA_CANCELADA,
            titulo="Transferência cancelada",
            mensagem=texto_origem,
            ref_tipo=REF_TRANSFERENCIA,
            ref_id=int(row.id),
            codigo=label,
            id_saida=int(row.id_saida),
            peer_nome=autor,
        )
        if destino_id is not None and destino_id != origem_id:
            registrar_item(
                db,
                motoboy_id=destino_id,
                sub_base=sub_base,
                kind=KIND_TRANSFERENCIA_CANCELADA,
                titulo="Transferência cancelada",
                mensagem=texto_destino,
                ref_tipo=REF_TRANSFERENCIA,
                ref_id=int(row.id),
                codigo=label,
                id_saida=int(row.id_saida),
                peer_nome=autor,
            )
    except Exception:
        logger.exception("inbox_transferencia_politica_failed id=%s", row.id)
    _push_resolucao(
        db,
        motoboy_id=origem_id,
        sub_base=sub_base,
        transferencia_id=int(row.id),
        tipo="transferencia_resolvida",
        title="Transferência cancelada",
        body=texto_origem,
        resolvida_por_nome=autor,
        codigo_label=label,
        id_saida=int(row.id_saida),
    )
    if destino_id is not None and destino_id != origem_id:
        _push_resolucao(
            db,
            motoboy_id=destino_id,
            sub_base=sub_base,
            transferencia_id=int(row.id),
            tipo="transferencia_recusada",
            title="Transferência cancelada",
            body=texto_destino,
            resolvida_por_nome=autor,
            codigo_label=label,
            id_saida=int(row.id_saida),
        )


def obsolecer_pendencias_da_sub_base(
    db: Session,
    *,
    sub_base: str,
    user_id: Optional[int] = None,
) -> int:
    """Invalida pendências abertas da base. Usado ao desligar o aceite em Políticas gerais."""
    sub = (sub_base or "").strip()
    if not sub:
        return 0
    pendentes = list(
        db.scalars(
            select(SaidaTransferenciaPendente).where(
                SaidaTransferenciaPendente.sub_base == sub,
                SaidaTransferenciaPendente.status == STATUS_PENDENTE,
            )
        ).all()
    )
    ids = []
    vistos = set()
    for row in pendentes:
        id_saida = int(row.id_saida)
        if id_saida in vistos:
            continue
        vistos.add(id_saida)
        ids.append(id_saida)
    total = 0
    for id_saida in ids:
        total += obsolecer_pendencias_da_saida(db, id_saida=int(id_saida), user_id=user_id)
    for row in pendentes:
        _avisar_pendencia_encerrada_pela_politica(db, row, user_id=user_id)
    return total

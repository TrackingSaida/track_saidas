"""
Avisos e histórico de pedidos que entram/saem da carga em entrega.

Não depende de Preparar rota. Marco:
- pedido/motoboy já em SAIU_PARA_ENTREGA ou EM_ROTA, ou
- rota ativa no mapa (quando existir).

Com confirmação real ligada, isso equivale a depois de "começar a entregar".
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from zoneinfo import ZoneInfo

from models import MotoboyRotaCargaEvento, RotasMotoboy, Saida, User

logger = logging.getLogger(__name__)

TIPO_ENTROU = "rota_pedido_entrou"
TIPO_SAIU = "rota_pedido_saiu"
OPERACAO_TZ = ZoneInfo("America/Sao_Paulo")
STATUS_EM_ENTREGA = frozenset({"SAIU_PARA_ENTREGA", "EM_ROTA", "SAIU"})


def _now() -> datetime:
    return datetime.utcnow()


def _hoje_operacional() -> date:
    return datetime.now(OPERACAO_TZ).date()


def _janela_dia_utc(dia: date) -> tuple[datetime, datetime]:
    """Início/fim do dia operacional SP convertidos para UTC naive."""
    inicio_sp = datetime.combine(dia, time.min, tzinfo=OPERACAO_TZ)
    fim_sp = inicio_sp + timedelta(days=1)
    return (
        inicio_sp.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
        fim_sp.astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
    )


def _fmt_sp(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        aware = dt.replace(tzinfo=ZoneInfo("UTC"))
    else:
        aware = dt
    local = aware.astimezone(OPERACAO_TZ)
    return local.strftime("%Y-%m-%d %H:%M:%S")


def _status_em_entrega(status: Optional[str]) -> bool:
    key = (status or "").strip().upper().replace(" ", "_")
    return key in STATUS_EM_ENTREGA


def motoboy_tem_rota_ativa(
    db: Session,
    *,
    motoboy_id: Optional[int],
    sub_base: Optional[str],
    hoje: Optional[date] = None,
) -> bool:
    """Mantido para compatibilidade: só mapa com rota ativa."""
    if motoboy_id is None or not sub_base:
        return False
    ref = hoje or _hoje_operacional()
    row = db.scalar(
        select(RotasMotoboy.id)
        .where(
            RotasMotoboy.motoboy_id == int(motoboy_id),
            RotasMotoboy.sub_base == sub_base,
            RotasMotoboy.status == "ativa",
            RotasMotoboy.data == ref,
            RotasMotoboy.finalizado_em.is_(None),
        )
        .limit(1)
    )
    return row is not None


def motoboy_em_entrega(
    db: Session,
    *,
    motoboy_id: Optional[int],
    sub_base: Optional[str],
    hoje: Optional[date] = None,
) -> bool:
    """True se o motoboy já começou a entregar (status em saída/em rota) ou tem rota ativa."""
    if motoboy_id is None or not sub_base:
        return False
    if motoboy_tem_rota_ativa(db, motoboy_id=motoboy_id, sub_base=sub_base, hoje=hoje):
        return True
    ref = hoje or _hoje_operacional()
    inicio, fim = _janela_dia_utc(ref)
    row = db.scalar(
        select(Saida.id_saida)
        .where(
            Saida.motoboy_id == int(motoboy_id),
            Saida.sub_base == sub_base,
            Saida.timestamp >= inicio,
            Saida.timestamp < fim,
            func.upper(func.replace(Saida.status, " ", "_")).in_(
                list(STATUS_EM_ENTREGA)
            ),
        )
        .limit(1)
    )
    return row is not None


def pedido_em_entrega(saida: Optional[Saida]) -> bool:
    if saida is None:
        return False
    return _status_em_entrega(getattr(saida, "status", None))


def exige_aceite_transferencia(
    db: Session,
    *,
    saida: Saida,
    sub_base: str,
) -> bool:
    """Gate de transferência: rota ativa OU (confirmação real + já começou a entregar)."""
    from active_route_sync import pacote_em_rota_ativa
    from saida_sessao_service import fluxo_confirmacao_ativo

    origem_id = getattr(saida, "motoboy_id", None)
    if origem_id is None:
        return False
    if pacote_em_rota_ativa(
        db,
        motoboy_id=int(origem_id),
        id_saida=int(saida.id_saida),
        sub_base=sub_base,
    ):
        return True
    if fluxo_confirmacao_ativo(db, sub_base) and pedido_em_entrega(saida):
        return True
    return False


def _nome_user(db: Session, user_id: Optional[int]) -> Optional[str]:
    if user_id is None:
        return None
    u = db.get(User, int(user_id))
    if not u:
        return None
    parts = [((u.nome or "").strip()), ((u.sobrenome or "").strip())]
    nome = " ".join(p for p in parts if p).strip()
    return nome or (u.username or "").strip() or None


def _nome_motoboy(db: Session, motoboy_id: Optional[int]) -> Optional[str]:
    if motoboy_id is None:
        return None
    from motoboy_nome_utils import get_motoboy_display_name

    nome = (get_motoboy_display_name(db, motoboy_id=int(motoboy_id)) or "").strip()
    if not nome or nome.lower().startswith("motoboy "):
        return None
    return nome


def _gravar_evento(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    id_saida: Optional[int],
    codigo: Optional[str],
    sentido: str,
    peer_nome: Optional[str],
    peer_motoboy_id: Optional[int],
    ator_user_id: Optional[int],
    ator_nome: Optional[str],
) -> MotoboyRotaCargaEvento:
    row = MotoboyRotaCargaEvento(
        motoboy_id=int(motoboy_id),
        sub_base=sub_base,
        id_saida=int(id_saida) if id_saida is not None else None,
        codigo=(codigo or "").strip() or None,
        tipo=TIPO_ENTROU if sentido == "entrou" else TIPO_SAIU,
        sentido=sentido,
        peer_nome=(peer_nome or "").strip() or None,
        peer_motoboy_id=int(peer_motoboy_id) if peer_motoboy_id is not None else None,
        ator_user_id=int(ator_user_id) if ator_user_id is not None else None,
        ator_nome=(ator_nome or "").strip() or None,
        criado_em=_now(),
    )
    db.add(row)
    db.flush()
    return row


def _best_effort(db: Session, fn) -> bool:
    """Roda o aviso em savepoint para não abortar a operação principal."""
    try:
        with db.begin_nested():
            return bool(fn())
    except Exception:
        logger.exception("aviso_carga_best_effort_failed")
        return False


def avisar_pedido_saiu_da_rota(
    db: Session,
    *,
    motoboy_origem_id: Optional[int],
    sub_base: Optional[str],
    id_saida: Optional[int],
    codigo: Optional[str],
    motoboy_destino_id: Optional[int] = None,
    ator_user_id: Optional[int] = None,
    ator_motoboy_id: Optional[int] = None,
    saida: Optional[Saida] = None,
    status_anterior: Optional[str] = None,
) -> bool:
    """Notifica o motoboy anterior se a carga já estava em entrega.

    Preferir `status_anterior` (antes da mutação). Após reatribuir o último
    pacote, `motoboy_em_entrega(origem)` fica falso e o aviso sumiria.
    """

    def _run() -> bool:
        if not motoboy_origem_id or not sub_base:
            return False
        if ator_motoboy_id is not None and int(ator_motoboy_id) == int(motoboy_origem_id):
            return False

        if status_anterior is not None:
            elegivel = _status_em_entrega(status_anterior) or motoboy_tem_rota_ativa(
                db, motoboy_id=motoboy_origem_id, sub_base=sub_base
            )
        elif saida is not None:
            elegivel = pedido_em_entrega(saida) or motoboy_tem_rota_ativa(
                db, motoboy_id=motoboy_origem_id, sub_base=sub_base
            )
        else:
            elegivel = motoboy_em_entrega(
                db, motoboy_id=motoboy_origem_id, sub_base=sub_base
            )
        if not elegivel:
            return False

        destino_nome = _nome_motoboy(db, motoboy_destino_id)
        ator_nome = _nome_user(db, ator_user_id) or _nome_motoboy(db, ator_motoboy_id)
        quem = (ator_nome or "").strip() or "A operação"
        # Digest/inbox agrupam pelo autor (texto só com quem removeu).
        if ator_user_id is not None:
            peer_key = f"u:{int(ator_user_id)}"
        elif ator_motoboy_id is not None:
            peer_key = f"m:{int(ator_motoboy_id)}"
        else:
            peer_key = f"a:{quem}"
        peer_label = quem
        codigo_limpo = (codigo or "").strip() or (
            str(id_saida) if id_saida is not None else None
        )

        _gravar_evento(
            db,
            motoboy_id=int(motoboy_origem_id),
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo_limpo,
            peer_nome=destino_nome,
            peer_motoboy_id=motoboy_destino_id,
            ator_user_id=ator_user_id,
            ator_nome=ator_nome or quem,
            sentido="saiu",
        )
        from push_notification_service import enqueue_rota_carga_digest
        from motoboy_inbox_service import (
            KIND_ROTA_SAIU,
            REF_SAIDA,
            registrar_item,
        )

        enqueue_rota_carga_digest(
            db,
            motoboy_id=int(motoboy_origem_id),
            sub_base=sub_base,
            tipo=TIPO_SAIU,
            codigo=codigo_limpo,
            peer_key=peer_key,
            peer_label=peer_label,
        )
        label = codigo_limpo or "pedido"
        body = f"{quem} removeu o pedido {label} da sua carga"
        registrar_item(
            db,
            motoboy_id=int(motoboy_origem_id),
            sub_base=sub_base,
            kind=KIND_ROTA_SAIU,
            titulo="Pedido saiu da carga",
            mensagem=body,
            ref_tipo=REF_SAIDA,
            ref_id=int(id_saida) if id_saida is not None else None,
            codigo=codigo_limpo,
            id_saida=id_saida,
            peer_nome=quem,
        )
        return True

    return _best_effort(db, _run)


def avisar_pedido_entrou_na_rota(
    db: Session,
    *,
    motoboy_destino_id: Optional[int],
    sub_base: Optional[str],
    id_saida: Optional[int],
    codigo: Optional[str],
    ator_user_id: Optional[int] = None,
    ator_motoboy_id: Optional[int] = None,
    motoboy_origem_id: Optional[int] = None,
) -> bool:
    """Notifica o motoboy novo se ele já está em entrega."""

    def _run() -> bool:
        if not motoboy_destino_id or not sub_base:
            return False
        if ator_motoboy_id is not None and int(ator_motoboy_id) == int(motoboy_destino_id):
            return False
        if motoboy_origem_id is not None and int(motoboy_origem_id) == int(motoboy_destino_id):
            return False
        if not motoboy_em_entrega(db, motoboy_id=motoboy_destino_id, sub_base=sub_base):
            return False

        ator_nome = _nome_user(db, ator_user_id) or _nome_motoboy(db, ator_motoboy_id)
        if not ator_nome and motoboy_origem_id is not None:
            ator_nome = _nome_motoboy(db, motoboy_origem_id)
        peer_key = (
            f"u:{int(ator_user_id)}"
            if ator_user_id is not None
            else (
                f"m:{int(ator_motoboy_id)}"
                if ator_motoboy_id is not None
                else (
                    f"m:{int(motoboy_origem_id)}"
                    if motoboy_origem_id is not None
                    else "ops"
                )
            )
        )
        peer_label = ator_nome or "A operação"
        codigo_limpo = (codigo or "").strip() or (
            str(id_saida) if id_saida is not None else None
        )

        _gravar_evento(
            db,
            motoboy_id=int(motoboy_destino_id),
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo_limpo,
            sentido="entrou",
            peer_nome=peer_label,
            peer_motoboy_id=ator_motoboy_id or motoboy_origem_id,
            ator_user_id=ator_user_id,
            ator_nome=peer_label,
        )
        from push_notification_service import enqueue_rota_carga_digest
        from motoboy_inbox_service import (
            KIND_ROTA_ENTROU,
            REF_SAIDA,
            registrar_item,
        )

        enqueue_rota_carga_digest(
            db,
            motoboy_id=int(motoboy_destino_id),
            sub_base=sub_base,
            tipo=TIPO_ENTROU,
            codigo=codigo_limpo,
            peer_key=peer_key,
            peer_label=peer_label,
        )
        label = codigo_limpo or "pedido"
        registrar_item(
            db,
            motoboy_id=int(motoboy_destino_id),
            sub_base=sub_base,
            kind=KIND_ROTA_ENTROU,
            titulo="Pedido entrou na carga",
            mensagem=f"{peer_label} adicionou o pedido {label} na sua carga",
            ref_tipo=REF_SAIDA,
            ref_id=int(id_saida) if id_saida is not None else None,
            codigo=codigo_limpo,
            id_saida=id_saida,
            peer_nome=peer_label,
        )
        return True

    return _best_effort(db, _run)


def avisar_mudanca_carga_rota(
    db: Session,
    *,
    sub_base: Optional[str],
    id_saida: Optional[int],
    codigo: Optional[str],
    motoboy_anterior_id: Optional[int],
    motoboy_novo_id: Optional[int],
    ator_user_id: Optional[int] = None,
    ator_motoboy_id: Optional[int] = None,
    saida: Optional[Saida] = None,
    status_anterior: Optional[str] = None,
) -> Dict[str, bool]:
    saiu = False
    entrou = False
    anterior = int(motoboy_anterior_id) if motoboy_anterior_id is not None else None
    novo = int(motoboy_novo_id) if motoboy_novo_id is not None else None
    if anterior is not None and anterior != novo:
        saiu = avisar_pedido_saiu_da_rota(
            db,
            motoboy_origem_id=anterior,
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo,
            motoboy_destino_id=novo,
            ator_user_id=ator_user_id,
            ator_motoboy_id=ator_motoboy_id,
            saida=saida,
            status_anterior=status_anterior,
        )
    if novo is not None and novo != anterior:
        entrou = avisar_pedido_entrou_na_rota(
            db,
            motoboy_destino_id=novo,
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo,
            ator_user_id=ator_user_id,
            ator_motoboy_id=ator_motoboy_id,
            motoboy_origem_id=anterior,
        )
    return {"saiu": saiu, "entrou": entrou}


def listar_eventos_dia(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    dia: Optional[date] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    ref = dia or _hoje_operacional()
    inicio, fim = _janela_dia_utc(ref)
    rows = list(
        db.scalars(
            select(MotoboyRotaCargaEvento)
            .where(
                MotoboyRotaCargaEvento.motoboy_id == int(motoboy_id),
                MotoboyRotaCargaEvento.sub_base == sub_base,
                MotoboyRotaCargaEvento.criado_em >= inicio,
                MotoboyRotaCargaEvento.criado_em < fim,
            )
            .order_by(MotoboyRotaCargaEvento.criado_em.desc(), MotoboyRotaCargaEvento.id.desc())
            .limit(max(1, min(int(limit or 100), 200)))
        ).all()
    )
    out: List[Dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "id": int(r.id),
                "id_saida": int(r.id_saida) if r.id_saida is not None else None,
                "codigo": r.codigo,
                "sentido": r.sentido,
                "peer_nome": r.peer_nome,
                "ator_nome": r.ator_nome,
                "criado_em": _fmt_sp(r.criado_em),
            }
        )
    return out

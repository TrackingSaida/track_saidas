"""Avaliação e remoção unificada de leitura (coleta, entrada e saída)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from codigo_normalizer import normalize_codigo
from models import (
    LeituraRemocao,
    OwnerCobrancaItem,
    Saida,
    SaidaDetail,
    SaidaHistorico,
    User,
)
from saida_operacional_pure import rotulo_situacao

STATUS_NA_BASE = "NA_BASE"
STATUS_SAIU_PARA_ENTREGA = "SAIU_PARA_ENTREGA"
STATUS_AGUARDANDO_CONFIRMACAO_SAIDA = "AGUARDANDO_CONFIRMACAO_SAIDA"
STATUS_ENVIADO_PARA_BASE = "ENVIADO_PARA_BASE"
STATUS_SAIDA_REMOVIVEL = (
    STATUS_SAIU_PARA_ENTREGA,
    STATUS_AGUARDANDO_CONFIRMACAO_SAIDA,
    STATUS_ENVIADO_PARA_BASE,
    "saiu",
)
STATUS_EM_ROTA = "EM_ROTA"
STATUS_ENTREGUE = "ENTREGUE"
STATUS_AUSENTE = "AUSENTE"
STATUS_CANCELADO = "CANCELADO"
STATUS_ENCERRADO_SISTEMA = "ENCERRADO_SISTEMA"


def normalizar_status_saida(raw: Optional[str]) -> str:
    """Normalização local (espelha saidas_routes) para testes sem carregar auth."""
    s = (raw or "").strip()
    if not s:
        return "saiu"
    lower = s.lower()
    if lower in ("saiu", "saiu para entrega", "saiu pra entrega"):
        return "saiu"
    if lower in ("cancelado", "cancelada"):
        return STATUS_CANCELADO
    if lower in ("coletado", "coletada"):
        return "coletado"
    if lower == "aguardando_coleta":
        return "aguardando_coleta"
    if lower in ("enviado_sub_base", "enviado à sub-base", "enviado a sub-base"):
        return "ENVIADO_SUB_BASE"
    if lower in ("enviado_para_base", "enviado para a base", "enviado para base"):
        return "ENVIADO_PARA_BASE"
    if lower in ("recebido_transportadora", "recebido da transportadora"):
        return "RECEBIDO_TRANSPORTADORA"
    if lower in ("não coletado", "nao coletado", "não coletada", "nao coletada"):
        return "não coletado"
    if lower in ("na_base", "na base"):
        return STATUS_NA_BASE
    if lower == "etiquetado":
        return "ETIQUETADO"
    if lower in ("saiu_para_entrega", "saiu para entrega"):
        return STATUS_SAIU_PARA_ENTREGA
    if lower in ("aguardando_confirmacao_saida", "aguardando confirmação de saída"):
        return STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
    if lower == "em_rota":
        return STATUS_EM_ROTA
    if lower == "entregue":
        return STATUS_ENTREGUE
    if lower == "ausente":
        return STATUS_AUSENTE
    if lower in ("encerrado", "encerrado_sistema", "encerrado pelo sistema", "encerrado_pelo_sistema"):
        return STATUS_ENCERRADO_SISTEMA
    if s == STATUS_NA_BASE:
        return STATUS_NA_BASE
    if s == STATUS_SAIU_PARA_ENTREGA:
        return STATUS_SAIU_PARA_ENTREGA
    if s == STATUS_AGUARDANDO_CONFIRMACAO_SAIDA:
        return STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
    if s == STATUS_EM_ROTA:
        return STATUS_EM_ROTA
    return s

ROOT_ADMIN_ROLES = {0, 1}

FLUXO_COLETA = "coleta"
FLUXO_ENTRADA = "entrada"
FLUXO_SAIDA = "saida"

EVENTOS_LEITURA_ENTRADA = {"entrada_base"}
EVENTOS_LEITURA_SAIDA = {
    "lido",
    "leitura_saida",
    "scan",
    "lancar_avulso",
    "nova_saida_mesmo_entregador",
    "enviado_para_base",
}
EVENTOS_CRIACAO_PACOTE = {
    "entrada_base",
    "lido",
    "leitura_saida",
    "scan",
    "lancar_avulso",
    "enviado_para_base",
    "criado_coleta",
    "etiqueta_gerada",
    "ml_int_sync",
    "shopee_int_sync",
}


def _root_admin(user: User) -> bool:
    try:
        return int(user.role) in ROOT_ADMIN_ROLES
    except (TypeError, ValueError):
        return False


def _detectar_fluxo(saida: Saida) -> Optional[str]:
    status = normalizar_status_saida(saida.status)
    if status == "coletado" and saida.id_coleta:
        return FLUXO_COLETA
    if status == STATUS_NA_BASE or status == "NA_BASE":
        return FLUXO_ENTRADA
    if status in STATUS_SAIDA_REMOVIVEL:
        return FLUXO_SAIDA
    return None


def _ultimo_evento_leitura(
    db: Session,
    *,
    id_saida: int,
    eventos: set[str],
) -> Optional[SaidaHistorico]:
    return db.scalar(
        select(SaidaHistorico)
        .where(
            SaidaHistorico.id_saida == id_saida,
            SaidaHistorico.evento.in_(sorted(eventos)),
        )
        .order_by(SaidaHistorico.id.desc())
        .limit(1)
    )


def _dono_da_leitura(
    db: Session,
    *,
    saida: Saida,
    fluxo: str,
) -> tuple[Optional[int], Optional[str]]:
    eventos = EVENTOS_LEITURA_ENTRADA if fluxo == FLUXO_ENTRADA else EVENTOS_LEITURA_SAIDA
    if fluxo == FLUXO_COLETA:
        from coleta_leituras_service import _dono_user_id, _dono_username

        dono_id = _dono_user_id(db, saida)
        return dono_id, _dono_username(db, saida, dono_id)  # noqa: SLF001

    hist = _ultimo_evento_leitura(db, id_saida=saida.id_saida, eventos=eventos)
    if hist and hist.user_id:
        user = db.get(User, int(hist.user_id))
        nome = (user.username if user else None) or (saida.username or None)
        return int(hist.user_id), nome
    uname = (saida.username or "").strip() or None
    return None, uname


def _pode_por_permissao(
    *,
    current_user: User,
    dono_id: Optional[int],
    dono_username: Optional[str],
) -> tuple[bool, Optional[str]]:
    if _root_admin(current_user):
        return True, None
    if dono_id is not None and dono_id == getattr(current_user, "id", None):
        return True, None
    if dono_id is None:
        uname = (dono_username or "").strip().lower()
        if uname and uname == (current_user.username or "").strip().lower():
            return True, None
    return False, "Somente o operador da leitura ou admin pode remover."


def _tem_eventos_posteriores(
    db: Session,
    *,
    id_saida: int,
    apos_evento_id: Optional[int],
    eventos_leitura: set[str],
) -> bool:
    stmt = select(func.count()).select_from(SaidaHistorico).where(
        SaidaHistorico.id_saida == id_saida,
        SaidaHistorico.evento.notin_(sorted(eventos_leitura | {"leitura_removida"})),
    )
    if apos_evento_id is not None:
        stmt = select(func.count()).select_from(SaidaHistorico).where(
            SaidaHistorico.id_saida == id_saida,
            SaidaHistorico.id > apos_evento_id,
            SaidaHistorico.evento != "leitura_removida",
        )
    count = db.scalar(stmt)
    return bool(count and int(count) > 0)


def _fechamento_bloqueia_remocao(db: Session, *, saida: Saida) -> Optional[str]:
    """Bloqueia remoção de entrada/saída em período com fechamento recebido/pago."""
    from base_fechamento_status_pure import status_base_bloqueia_edicao_coleta
    from entregador_fechamento_status_pure import STATUS_PAGO, normalizar_status_fechamento
    from models import BaseFechamento, EntregadorFechamento

    sub_base = (saida.sub_base or "").strip()
    base_nome = (saida.base or "").strip()
    data_op = saida.data or (saida.timestamp.date() if saida.timestamp else date.today())
    if not sub_base:
        return None

    if base_nome:
        status_base = db.scalars(
            select(BaseFechamento.status).where(
                BaseFechamento.sub_base == sub_base,
                func.upper(BaseFechamento.base) == base_nome.upper(),
                BaseFechamento.periodo_inicio <= data_op,
                BaseFechamento.periodo_fim >= data_op,
            )
        ).all()
        if any(status_base_bloqueia_edicao_coleta(st) for st in status_base):
            return "Pacote pertence a um período com fechamento já recebido e não pode mais ser alterado."

    if saida.motoboy_id:
        status_motoboy = db.scalars(
            select(EntregadorFechamento.status).where(
                EntregadorFechamento.sub_base == sub_base,
                EntregadorFechamento.id_motoboy == saida.motoboy_id,
                EntregadorFechamento.periodo_inicio <= data_op,
                EntregadorFechamento.periodo_fim >= data_op,
            )
        ).all()
        if any(normalizar_status_fechamento(st) == STATUS_PAGO for st in status_motoboy):
            return "Pacote pertence a um período com fechamento do entregador já pago e não pode mais ser alterado."
    rid = getattr(saida, "repasse_base_id", None)
    if rid is not None:
        from models import BaseRepasseFechamento

        status_repasse = db.scalars(
            select(BaseRepasseFechamento.status).where(
                BaseRepasseFechamento.sub_base == sub_base,
                BaseRepasseFechamento.id_base == int(rid),
                BaseRepasseFechamento.periodo_inicio <= data_op,
                BaseRepasseFechamento.periodo_fim >= data_op,
            )
        ).all()
        if any((st or "").strip().upper() == "PAGO" for st in status_repasse):
            return "Pacote pertence a um período com repasse da base já pago e não pode mais ser alterado."
    return None


def _pacote_criado_pela_leitura(db: Session, *, id_saida: int, evento_leitura: Optional[SaidaHistorico]) -> bool:
    if evento_leitura is None:
        return False
    if evento_leitura.status_anterior:
        return False
    primeiro = db.scalar(
        select(SaidaHistorico)
        .where(SaidaHistorico.id_saida == id_saida)
        .order_by(SaidaHistorico.id.asc())
        .limit(1)
    )
    if primeiro is None:
        return True
    return int(primeiro.id) == int(evento_leitura.id) and (primeiro.evento or "") in EVENTOS_CRIACAO_PACOTE


def _efeito_previsto(fluxo: str, *, apagar: bool, status_anterior: Optional[str]) -> str:
    if apagar:
        return "apagar_registro"
    if fluxo == FLUXO_ENTRADA:
        return f"reverter_para_{status_anterior or 'coletado'}"
    if fluxo == FLUXO_SAIDA:
        return f"desatribuir_reverter_para_{status_anterior or 'coletado'}"
    return "remover_coleta"


def avaliar_remocao_leitura(
    db: Session,
    *,
    saida: Saida,
    current_user: User,
    fluxo_esperado: Optional[str] = None,
) -> dict[str, Any]:
    fluxo = _detectar_fluxo(saida)
    if fluxo is None:
        return {
            "pode_remover": False,
            "motivo_bloqueio": f"Pacote já está em fluxo posterior ({rotulo_situacao(saida.status)}).",
            "fluxo": None,
            "efeito": None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
        }

    if fluxo_esperado and fluxo != fluxo_esperado:
        return {
            "pode_remover": False,
            "motivo_bloqueio": "Este código não está na leitura deste fluxo.",
            "fluxo": fluxo,
            "efeito": None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
        }

    if fluxo == FLUXO_COLETA:
        from coleta_leituras_service import avaliar_remocao as avaliar_remocao_coleta

        pode, motivo, dono_id = avaliar_remocao_coleta(
            db, saida=saida, current_user=current_user
        )
        return {
            "pode_remover": pode,
            "motivo_bloqueio": motivo,
            "fluxo": FLUXO_COLETA,
            "efeito": "remover_coleta" if pode else None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
            "operador_user_id": dono_id,
        }

    dono_id, dono_username = _dono_da_leitura(db, saida=saida, fluxo=fluxo)
    ok_perm, motivo_perm = _pode_por_permissao(
        current_user=current_user, dono_id=dono_id, dono_username=dono_username
    )
    if not ok_perm:
        return {
            "pode_remover": False,
            "motivo_bloqueio": motivo_perm,
            "fluxo": fluxo,
            "efeito": None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
            "operador_user_id": dono_id,
        }

    if fluxo == FLUXO_ENTRADA:
        evento = _ultimo_evento_leitura(
            db, id_saida=saida.id_saida, eventos=EVENTOS_LEITURA_ENTRADA
        )
        if evento is None:
            return {
                "pode_remover": False,
                "motivo_bloqueio": "Não há leitura de entrada para remover.",
                "fluxo": fluxo,
                "efeito": None,
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            }
        if saida.motoboy_id:
            return {
                "pode_remover": False,
                "motivo_bloqueio": "Pacote já foi atribuído a um entregador.",
                "fluxo": fluxo,
                "efeito": None,
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            }
        if _tem_eventos_posteriores(
            db,
            id_saida=saida.id_saida,
            apos_evento_id=evento.id,
            eventos_leitura=EVENTOS_LEITURA_ENTRADA,
        ):
            return {
                "pode_remover": False,
                "motivo_bloqueio": "Pacote já possui eventos posteriores à entrada.",
                "fluxo": fluxo,
                "efeito": None,
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            }
        motivo_fech = _fechamento_bloqueia_remocao(db, saida=saida)
        if motivo_fech:
            return {
                "pode_remover": False,
                "motivo_bloqueio": motivo_fech,
                "fluxo": fluxo,
                "efeito": None,
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            }
        apagar = _pacote_criado_pela_leitura(db, id_saida=saida.id_saida, evento_leitura=evento)
        status_anterior = (evento.status_anterior or "").strip() or None
        if not apagar and not status_anterior:
            status_anterior = "coletado" if saida.id_coleta else "ETIQUETADO"
        return {
            "pode_remover": True,
            "motivo_bloqueio": None,
            "fluxo": fluxo,
            "efeito": _efeito_previsto(fluxo, apagar=apagar, status_anterior=status_anterior),
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
            "operador_user_id": dono_id,
            "status_anterior": status_anterior,
            "apagar": apagar,
        }

    # Saída
    evento = _ultimo_evento_leitura(
        db, id_saida=saida.id_saida, eventos=EVENTOS_LEITURA_SAIDA
    )
    status_norm = normalizar_status_saida(saida.status)
    if status_norm not in STATUS_SAIDA_REMOVIVEL:
        return {
            "pode_remover": False,
            "motivo_bloqueio": f"Pacote já está em fluxo posterior ({rotulo_situacao(saida.status)}).",
            "fluxo": fluxo,
            "efeito": None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
        }
    # Sessão finalizada/confirmada NÃO bloqueia remoção: operador pode corrigir bip
    # enquanto o pacote ainda está em status de saída (não entregue/ocorrência/rota).
    if evento is not None and _tem_eventos_posteriores(
        db,
        id_saida=saida.id_saida,
        apos_evento_id=evento.id,
        eventos_leitura=EVENTOS_LEITURA_SAIDA,
    ):
        # Ciclo de sessão/conferência é permitido; progresso real (rota/entrega) bloqueia.
        posteriores = db.scalars(
            select(SaidaHistorico).where(
                SaidaHistorico.id_saida == saida.id_saida,
                SaidaHistorico.id > evento.id,
            )
        ).all()
        bloqueantes = {
            "em_rota",
            "rota_iniciada",
            "rota_preparada",
            "entregue",
            "ausente",
            "cancelado",
        }
        if any((h.evento or "") in bloqueantes for h in posteriores):
            return {
                "pode_remover": False,
                "motivo_bloqueio": "Pacote já possui eventos posteriores à saída.",
                "fluxo": fluxo,
                "efeito": None,
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            }

    motivo_fech = _fechamento_bloqueia_remocao(db, saida=saida)
    if motivo_fech:
        return {
            "pode_remover": False,
            "motivo_bloqueio": motivo_fech,
            "fluxo": fluxo,
            "efeito": None,
            "id_saida": saida.id_saida,
            "codigo": saida.codigo,
        }

    apagar = _pacote_criado_pela_leitura(db, id_saida=saida.id_saida, evento_leitura=evento)
    status_anterior = None
    if evento and evento.status_anterior:
        status_anterior = evento.status_anterior
    elif saida.id_coleta:
        status_anterior = "coletado"
    else:
        # Pacote que passou por entrada
        teve_entrada = db.scalar(
            select(SaidaHistorico.id)
            .where(
                SaidaHistorico.id_saida == saida.id_saida,
                SaidaHistorico.evento == "entrada_base",
            )
            .limit(1)
        )
        status_anterior = STATUS_NA_BASE if teve_entrada else "coletado"

    return {
        "pode_remover": True,
        "motivo_bloqueio": None,
        "fluxo": fluxo,
        "efeito": _efeito_previsto(fluxo, apagar=apagar, status_anterior=status_anterior),
        "id_saida": saida.id_saida,
        "codigo": saida.codigo,
        "operador_user_id": dono_id,
        "status_anterior": status_anterior,
        "apagar": apagar,
    }


def _audit_idempotente(
    db: Session,
    *,
    sub_base: str,
    id_saida: int,
) -> Optional[dict[str, Any]]:
    audit = db.scalar(
        select(LeituraRemocao)
        .where(
            LeituraRemocao.sub_base == sub_base,
            LeituraRemocao.id_saida == id_saida,
        )
        .order_by(LeituraRemocao.id.desc())
        .limit(1)
    )
    if not audit:
        return None
    return {
        "removido": True,
        "id_saida": id_saida,
        "codigo": audit.codigo,
        "fluxo": audit.fluxo,
        "efeito": audit.efeito,
        "idempotente": True,
    }


def _cancelar_cobranca(db: Session, *, id_saida: int) -> None:
    for item in db.scalars(
        select(OwnerCobrancaItem).where(OwnerCobrancaItem.id_saida == id_saida)
    ).all():
        item.cancelado = True


def _apagar_saida(db: Session, *, saida: Saida) -> None:
    from saida_sessao_service import invalidar_vinculo_operacional

    id_saida = saida.id_saida
    invalidar_vinculo_operacional(
        db, id_saida=id_saida, motivo="LEITURA_REMOVIDA", user_id=None
    )
    # Mantém SaidaHistorico como trilha (id_saida sem FK); só remove o detalhe operacional.
    db.execute(delete(SaidaDetail).where(SaidaDetail.id_saida == id_saida))
    db.delete(saida)


def _payload_historico_remocao(fluxo: str) -> str:
    return json.dumps({"fluxo": (fluxo or "").strip().lower()}, ensure_ascii=False)


def _gravar_historico_remocao(
    db: Session,
    *,
    saida: Saida,
    current_user: User,
    fluxo: str,
    status_novo: Optional[str],
) -> None:
    """Registra evento explícito de remoção no histórico operacional."""
    db.add(
        SaidaHistorico(
            id_saida=saida.id_saida,
            evento="leitura_removida",
            status_anterior=saida.status,
            status_novo=status_novo,
            motoboy_id_anterior=saida.motoboy_id,
            motoboy_id_novo=None,
            user_id=getattr(current_user, "id", None),
            payload=_payload_historico_remocao(fluxo),
        )
    )


def _gravar_audit_delete(
    db: Session,
    *,
    sub_base: str,
    current_user: User,
    saida: Saida,
    fluxo: str,
    efeito: str,
    dono_id: Optional[int],
    dono_username: Optional[str],
    motivo: Optional[str],
) -> None:
    db.add(
        LeituraRemocao(
            sub_base=sub_base,
            fluxo=fluxo,
            id_saida=saida.id_saida,
            codigo=saida.codigo or "",
            servico=saida.servico,
            base=saida.base,
            data_operacao=saida.data,
            motoboy_id=saida.motoboy_id,
            operador_user_id=dono_id,
            operador_username=dono_username,
            removido_por_user_id=current_user.id,
            removido_por_username=current_user.username or "-",
            efeito=efeito,
            motivo=(motivo or "Remoção operacional de leitura").strip()[:500],
        )
    )


def remover_leitura_por_id(
    db: Session,
    *,
    sub_base: str,
    current_user: User,
    id_saida: int,
    motivo: Optional[str] = None,
    fluxo_esperado: Optional[str] = None,
) -> dict[str, Any]:
    idem = _audit_idempotente(db, sub_base=sub_base, id_saida=id_saida)
    saida = db.scalar(
        select(Saida)
        .where(Saida.id_saida == id_saida, Saida.sub_base == sub_base)
        .with_for_update()
    )
    if not saida:
        if idem:
            return idem
        # Coleta pode ter auditoria própria
        from models import ColetaLeituraRemocao

        audit_coleta = db.scalar(
            select(ColetaLeituraRemocao)
            .where(
                ColetaLeituraRemocao.sub_base == sub_base,
                ColetaLeituraRemocao.id_saida == id_saida,
            )
            .order_by(ColetaLeituraRemocao.id.desc())
            .limit(1)
        )
        if audit_coleta:
            return {
                "removido": True,
                "id_saida": id_saida,
                "codigo": audit_coleta.codigo,
                "fluxo": FLUXO_COLETA,
                "efeito": "remover_coleta",
                "idempotente": True,
            }
        raise HTTPException(404, "Leitura não encontrada nesta sub_base.")

    avaliacao = avaliar_remocao_leitura(
        db, saida=saida, current_user=current_user, fluxo_esperado=fluxo_esperado
    )
    if not avaliacao.get("pode_remover"):
        raise HTTPException(
            409,
            {
                "code": "REMOCAO_BLOQUEADA",
                "message": avaliacao.get("motivo_bloqueio") or "Leitura não pode ser removida.",
                **{k: avaliacao.get(k) for k in ("fluxo", "id_saida", "codigo")},
            },
        )

    from active_route_sync import encerrar_item_da_operacao_anterior
    from saida_sessao_service import invalidar_vinculo_operacional
    from saidas_listar_service import invalidate_listar_cache

    def _notificar_removido_da_carga(motoboy_id: Optional[int]) -> None:
        """Avisa o titular antes de zerar/apagar — kind pacote_removido_carga com autor."""
        if not motoboy_id:
            return
        try:
            from saida_transferencia_service import notificar_atribuicao_pacote

            nome = (getattr(current_user, "nome", None) or "").strip()
            sobrenome = (getattr(current_user, "sobrenome", None) or "").strip()
            composto = f"{nome} {sobrenome}".strip()
            autor = composto or (getattr(current_user, "username", None) or "Operação")
            notificar_atribuicao_pacote(
                db,
                sub_base=sub_base,
                saida=saida,
                autor=str(autor).strip() or "Operação",
                motoboy_destino_id=None,
                motoboy_origem_id=int(motoboy_id),
                dedupe_suffix=f"remocao_leitura:{getattr(current_user, 'id', '')}",
            )
        except Exception:
            # Remoção já é a fonte da verdade; falha de push não bloqueia.
            pass

    fluxo = avaliacao["fluxo"]
    if fluxo == FLUXO_COLETA:
        from coleta_leituras_service import remover_leitura as remover_leitura_coleta

        out = remover_leitura_coleta(
            db,
            sub_base=sub_base,
            current_user=current_user,
            id_saida=id_saida,
            motivo=motivo,
        )
        out["fluxo"] = FLUXO_COLETA
        out["efeito"] = "remover_coleta"
        # Defesa: coleta_leituras_service já invalida; garante Pedidos sem fantasma.
        invalidate_listar_cache(sub_base)
        return out

    dono_id, dono_username = _dono_da_leitura(db, saida=saida, fluxo=fluxo)
    apagar = bool(avaliacao.get("apagar"))
    status_anterior = avaliacao.get("status_anterior")
    efeito = avaliacao.get("efeito") or _efeito_previsto(
        fluxo, apagar=apagar, status_anterior=status_anterior
    )
    codigo = saida.codigo or ""

    if apagar:
        # Histórico órfão preservado após apagar o registro (trilha auditável).
        _gravar_historico_remocao(
            db,
            saida=saida,
            current_user=current_user,
            fluxo=fluxo,
            status_novo=None,
        )
        _gravar_audit_delete(
            db,
            sub_base=sub_base,
            current_user=current_user,
            saida=saida,
            fluxo=fluxo,
            efeito=efeito,
            dono_id=dono_id,
            dono_username=dono_username,
            motivo=motivo,
        )
        _cancelar_cobranca(db, id_saida=id_saida)
        if saida.motoboy_id:
            _notificar_removido_da_carga(saida.motoboy_id)
            encerrar_item_da_operacao_anterior(
                db,
                sub_base=sub_base,
                motoboy_id=saida.motoboy_id,
                id_saida=id_saida,
                motivo="DESATRIBUIDO",
                user_id=getattr(current_user, "id", None),
            )
        _apagar_saida(db, saida=saida)
        db.commit()
        invalidate_listar_cache(sub_base)
        return {
            "removido": True,
            "id_saida": id_saida,
            "codigo": codigo,
            "fluxo": fluxo,
            "efeito": efeito,
            "idempotente": False,
        }

    if status_anterior:
        status_ant = status_anterior
    elif saida.id_coleta:
        status_ant = "coletado"
    elif fluxo == FLUXO_ENTRADA:
        status_ant = "ETIQUETADO"
    else:
        status_ant = STATUS_NA_BASE
    motoboy_ant = saida.motoboy_id
    _gravar_historico_remocao(
        db,
        saida=saida,
        current_user=current_user,
        fluxo=fluxo,
        status_novo=status_ant,
    )
    if motoboy_ant:
        _notificar_removido_da_carga(motoboy_ant)
        encerrar_item_da_operacao_anterior(
            db,
            sub_base=sub_base,
            motoboy_id=motoboy_ant,
            id_saida=id_saida,
            motivo="DESATRIBUIDO",
            user_id=getattr(current_user, "id", None),
        )
        invalidar_vinculo_operacional(
            db,
            id_saida=id_saida,
            motivo="LEITURA_REMOVIDA",
            user_id=getattr(current_user, "id", None),
        )
    saida.status = status_ant
    saida.motoboy_id = None
    saida.entregador_id = None
    saida.entregador = None
    if hasattr(saida, "repasse_base_id"):
        saida.repasse_base_id = None
    db.commit()
    invalidate_listar_cache(sub_base)
    return {
        "removido": True,
        "id_saida": id_saida,
        "codigo": codigo,
        "fluxo": fluxo,
        "efeito": efeito,
        "status": status_ant,
        "idempotente": False,
    }


def localizar_saida_para_remocao(
    db: Session,
    *,
    sub_base: str,
    codigo: str,
    fluxo: str,
    base_id: Optional[int] = None,
    base_nome: Optional[str] = None,
    data_operacao: Optional[date] = None,
    motoboy_id: Optional[int] = None,
    repasse_base_id: Optional[int] = None,
) -> Optional[Saida]:
    codigo_norm, _, _ = normalize_codigo(codigo.strip(), strict_qr=False)
    if not codigo_norm:
        codigo_norm = codigo.strip().upper()

    stmt = select(Saida).where(
        Saida.sub_base == sub_base,
        func.upper(Saida.codigo) == codigo_norm.upper(),
    )

    if fluxo == FLUXO_COLETA:
        from coleta_operacional_service import resolver_base

        stmt = stmt.where(Saida.id_coleta.is_not(None))
        dia = data_operacao or date.today()
        stmt = stmt.where(Saida.data == dia)
        if base_id is not None:
            try:
                base = resolver_base(db, sub_base, base_id=base_id)
                stmt = stmt.where(func.upper(Saida.base) == (base.base or "").strip().upper())
            except HTTPException:
                return None
        elif base_nome:
            stmt = stmt.where(func.upper(Saida.base) == base_nome.strip().upper())
    elif fluxo == FLUXO_ENTRADA:
        stmt = stmt.where(
            or_(
                func.upper(Saida.status) == STATUS_NA_BASE,
                func.lower(Saida.status) == "na_base",
                func.lower(Saida.status) == "na base",
            )
        )
    elif fluxo == FLUXO_SAIDA:
        if motoboy_id is None:
            if repasse_base_id is None:
                raise HTTPException(
                    422,
                    {
                        "code": "DESTINO_OBRIGATORIO",
                        "message": "Selecione o motoboy ou a base que entrega para remover a leitura de saída.",
                    },
                )
            stmt = stmt.where(Saida.repasse_base_id == int(repasse_base_id))
        else:
            stmt = stmt.where(Saida.motoboy_id == int(motoboy_id))
    else:
        raise HTTPException(422, {"code": "FLUXO_INVALIDO", "message": "Fluxo inválido."})

    return db.scalar(stmt.order_by(Saida.id_saida.desc()).limit(1))


def remover_leitura_por_codigo(
    db: Session,
    *,
    sub_base: str,
    current_user: User,
    codigo: str,
    fluxo: str,
    base_id: Optional[int] = None,
    base_nome: Optional[str] = None,
    data_operacao: Optional[date] = None,
    motoboy_id: Optional[int] = None,
    repasse_base_id: Optional[int] = None,
    motivo: Optional[str] = None,
) -> dict[str, Any]:
    fluxo_norm = (fluxo or "").strip().lower()
    if fluxo_norm not in (FLUXO_COLETA, FLUXO_ENTRADA, FLUXO_SAIDA):
        raise HTTPException(422, {"code": "FLUXO_INVALIDO", "message": "Informe o fluxo: coleta, entrada ou saida."})

    saida = localizar_saida_para_remocao(
        db,
        sub_base=sub_base,
        codigo=codigo,
        fluxo=fluxo_norm,
        base_id=base_id,
        base_nome=base_nome,
        data_operacao=data_operacao,
        motoboy_id=motoboy_id,
        repasse_base_id=repasse_base_id,
    )
    if saida is None:
        raise HTTPException(
            404,
            {
                "code": "CODIGO_NAO_ENCONTRADO",
                "message": "Este código não está na leitura.",
            },
        )

    # Refinar status esperado por fluxo
    status = normalizar_status_saida(saida.status)
    if fluxo_norm == FLUXO_COLETA and status != "coletado":
        raise HTTPException(
            409,
            {
                "code": "REMOCAO_BLOQUEADA",
                "message": f"Pacote já está em fluxo posterior ({rotulo_situacao(saida.status)}).",
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            },
        )
    if fluxo_norm == FLUXO_ENTRADA and status != STATUS_NA_BASE:
        raise HTTPException(
            409,
            {
                "code": "REMOCAO_BLOQUEADA",
                "message": f"Pacote já está em fluxo posterior ({rotulo_situacao(saida.status)}).",
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            },
        )
    if fluxo_norm == FLUXO_SAIDA and status not in STATUS_SAIDA_REMOVIVEL:
        raise HTTPException(
            409,
            {
                "code": "REMOCAO_BLOQUEADA",
                "message": f"Pacote já está em fluxo posterior ({rotulo_situacao(saida.status)}).",
                "id_saida": saida.id_saida,
                "codigo": saida.codigo,
            },
        )

    return remover_leitura_por_id(
        db,
        sub_base=sub_base,
        current_user=current_user,
        id_saida=int(saida.id_saida),
        motivo=motivo,
        fluxo_esperado=fluxo_norm,
    )


def obter_avaliacao_por_id(
    db: Session,
    *,
    sub_base: str,
    current_user: User,
    id_saida: int,
) -> dict[str, Any]:
    saida = db.scalar(
        select(Saida).where(Saida.id_saida == id_saida, Saida.sub_base == sub_base)
    )
    if not saida:
        raise HTTPException(404, "Leitura não encontrada nesta sub_base.")
    out = avaliar_remocao_leitura(db, saida=saida, current_user=current_user)
    out["situacao"] = rotulo_situacao(saida.status)
    out["status"] = saida.status
    return out

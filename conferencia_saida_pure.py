"""Regras puras da conferência de saída (sem SQLAlchemy)."""
from __future__ import annotations

from typing import Iterable, List, Optional, TypeVar

# Pacotes que deixaram de ser saída válida do motoboy.
# Usado no acompanhamento (modo saídas) e em leituras do dia: entregue conta.
STATUS_EXCLUIDOS_CONFERENCIA = {
    "cancelado",
    "cancelada",
    "cancelados",
    "encerrado",
    "encerrado_sistema",
    "encerrado_pelo_sistema",
}

# Quantidade operacional da tela de conferência: o que ainda está com o motoboy.
# Entregue sai da conta; cancelado/encerrado já estavam fora.
STATUS_EXCLUIDOS_QUANTIDADE_OPERACIONAL = STATUS_EXCLUIDOS_CONFERENCIA | {
    "entregue",
}

T = TypeVar("T")


def _status_key(status: Optional[str]) -> str:
    return (status or "").strip().lower().replace(" ", "_")


def status_conta_na_conferencia(status: Optional[str]) -> bool:
    """True se o pacote entra nos totais de leitura/acompanhamento do dia."""
    return _status_key(status) not in STATUS_EXCLUIDOS_CONFERENCIA


def status_conta_na_quantidade_operacional(status: Optional[str]) -> bool:
    """True se o pacote entra na quantidade operacional da conferência."""
    return _status_key(status) not in STATUS_EXCLUIDOS_QUANTIDADE_OPERACIONAL


def filtrar_status_conferencia(rows: Iterable[T]) -> List[T]:
    return [s for s in rows if status_conta_na_conferencia(getattr(s, "status", None))]


def filtrar_status_quantidade_operacional(rows: Iterable[T]) -> List[T]:
    return [
        s
        for s in rows
        if status_conta_na_quantidade_operacional(getattr(s, "status", None))
    ]

STATUS_CONFERIDA = "conferida"
STATUS_RECONFERIR = "reconferir"
STATUS_PENDENTE = "pendente"

LABEL_CONFERENCIA_DIA = {
    STATUS_CONFERIDA: "Conferido",
    STATUS_PENDENTE: "Não conferido",
    STATUS_RECONFERIR: "Reconferir",
}


def status_conferencia_dia(status_registro: Optional[str]) -> str:
    """Status de um dia com entregas; sem registro de conferência conta como pendente."""
    s = (status_registro or "").strip().lower()
    if s in (STATUS_CONFERIDA, STATUS_RECONFERIR):
        return s
    return STATUS_PENDENTE


def status_agrupado_conferencia(statuses: Iterable[Optional[str]]) -> str:
    """Colapsa várias conferências do mesmo motoboy/dia em um status.

    Reconferir > Pendente > Conferida. Sem status, conta como pendente.
    """
    norms = [(s or "").strip().lower() for s in statuses]
    if not norms:
        return STATUS_PENDENTE
    if any(s == STATUS_RECONFERIR for s in norms):
        return STATUS_RECONFERIR
    if any(s != STATUS_CONFERIDA for s in norms):
        return STATUS_PENDENTE
    return STATUS_CONFERIDA


def montar_dias_conferencia_periodo(
    registros: Iterable[dict],
    datas_operacionais: Iterable[str],
) -> List[dict]:
    """Junta dias operacionais e registros de conferência.

    Dia com status conferida → Conferido.
    Qualquer outro (pendente, reconferir ou sem registro) → Não conferido.
    """
    by_date = {str(r.get("data") or ""): r for r in registros if r.get("data")}
    all_dates = sorted({str(d) for d in datas_operacionais if d} | {k for k in by_date if k})
    out: List[dict] = []
    for dia in all_dates:
        row = by_date.get(dia) or {}
        conferido = str(row.get("status") or "").strip().lower() == STATUS_CONFERIDA
        out.append(
            {
                "data": dia,
                "conferido": conferido,
                "label": "Conferido" if conferido else "Não conferido",
            }
        )
    return out

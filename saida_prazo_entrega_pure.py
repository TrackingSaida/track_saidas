"""Prazo de entrega relativo à data de saída: D+0, D+1, em aberto e fora."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

OPERACAO_TZ = ZoneInfo("America/Sao_Paulo")

FAIXA_D0 = "d0"
FAIXA_D1 = "d1"
FAIXA_FORA = "fora"
FAIXA_EM_ABERTO = "em_aberto"

ESTADO_D1_EM_ABERTO = "em_aberto"
ESTADO_D1_EM_ANDAMENTO = "em_andamento"
ESTADO_D1_FECHADO = "fechado"

ROTA_PRIORIDADE = ("ativa", "preparando", "finalizada", "cancelada")


def dia_civil_sp(valor: Optional[object]) -> Optional[date]:
    """Dia civil em America/Sao_Paulo. Datetime sem fuso vale como horário local."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            return valor.date()
        return valor.astimezone(OPERACAO_TZ).date()
    if isinstance(valor, date):
        return valor
    return None


def classificar_prazo(
    data_saida: Optional[date],
    data_entrega: Optional[date],
    hoje: date,
) -> str:
    """
    Classifica uma saída operacional:
    - d0: entregue no mesmo dia da saída
    - d1: entregue no dia seguinte
    - em_aberto: ainda sem entrega e o dia D+1 não terminou
    - fora: entregue em D+2+ ou sem entrega após o D+1 fechar
    """
    if data_saida is None:
        return FAIXA_FORA
    if data_entrega is not None:
        delta = (data_entrega - data_saida).days
        if delta <= 0:
            return FAIXA_D0
        if delta == 1:
            return FAIXA_D1
        return FAIXA_FORA
    limite_d1 = data_saida + timedelta(days=1)
    if hoje <= limite_d1:
        return FAIXA_EM_ABERTO
    return FAIXA_FORA


def estado_d1(hoje: date, data_referencia: date) -> str:
    """Estado da janela D+1 para a data de saída (ou fim do recorte de um dia)."""
    limite = data_referencia + timedelta(days=1)
    if hoje < data_referencia:
        return ESTADO_D1_EM_ABERTO
    if hoje == data_referencia:
        return ESTADO_D1_EM_ABERTO
    if hoje == limite:
        return ESTADO_D1_EM_ANDAMENTO
    return ESTADO_D1_FECHADO


@dataclass(frozen=True)
class PrazoResumo:
    total: int = 0
    entregues_d0: int = 0
    entregues_d1: int = 0
    em_aberto: int = 0
    fora: int = 0
    estado_d1: str = ESTADO_D1_FECHADO

    @property
    def pct_d0(self) -> float:
        return round(100.0 * self.entregues_d0 / self.total, 1) if self.total else 0.0

    @property
    def pct_d1(self) -> float:
        return round(100.0 * self.entregues_d1 / self.total, 1) if self.total else 0.0


def agregar_prazo(
    pares: Iterable[Tuple[Optional[date], Optional[date]]],
    hoje: date,
    data_referencia: Optional[date] = None,
) -> PrazoResumo:
    """Agrega (data_saida, data_entrega) em contagens de prazo."""
    total = 0
    d0 = 0
    d1 = 0
    em_aberto = 0
    fora = 0
    for data_saida, data_entrega in pares:
        if data_saida is None:
            continue
        total += 1
        faixa = classificar_prazo(data_saida, data_entrega, hoje)
        if faixa == FAIXA_D0:
            d0 += 1
        elif faixa == FAIXA_D1:
            d1 += 1
        elif faixa == FAIXA_EM_ABERTO:
            em_aberto += 1
        else:
            fora += 1
    ref = data_referencia
    if ref is None:
        datas = [p[0] for p in pares if p[0] is not None]
        ref = max(datas) if datas else hoje
    return PrazoResumo(
        total=total,
        entregues_d0=d0,
        entregues_d1=d1,
        em_aberto=em_aberto,
        fora=fora,
        estado_d1=estado_d1(hoje, ref),
    )


def escolher_rota_status(status_list: Sequence[Optional[str]]) -> str:
    """Prioriza ativa > preparando > finalizada > cancelada; sem rota → sem_rota."""
    normalizados = {(s or "").strip().lower() for s in status_list if (s or "").strip()}
    for status in ROTA_PRIORIDADE:
        if status in normalizados:
            return status
    return "sem_rota"

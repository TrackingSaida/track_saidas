"""Regras puras de data de faturamento e texto de parceria do owner."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

ESTADO_AGENDADO = "agendado"
ESTADO_HOJE = "faturar_hoje"
ESTADO_ATRASADO = "atrasado"
ESTADO_GERADO = "gerado"
ESTADO_SEM_PRAZO = "sem_prazo"

ESTADO_LABELS = {
    ESTADO_AGENDADO: "Agendado",
    ESTADO_HOJE: "Faturar hoje",
    ESTADO_ATRASADO: "Atrasado",
    ESTADO_GERADO: "Gerado",
    ESTADO_SEM_PRAZO: "Prazo não definido",
}

MESES = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


def normalizar_dias_faturamento(valor: Any) -> Optional[int]:
    """Inteiro >= 0. Vazio vira None (prazo não definido)."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, bool):
        raise ValueError("Dias para faturar deve ser um número inteiro maior ou igual a zero.")
    try:
        dias = int(str(valor).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Dias para faturar deve ser um número inteiro maior ou igual a zero.") from exc
    if dias < 0 or dias > 365:
        raise ValueError("Dias para faturar deve ser um número inteiro entre 0 e 365.")
    return dias


def calcular_data_faturamento(periodo_fim: date, dias: Optional[int]) -> Optional[date]:
    if dias is None:
        return None
    return periodo_fim + timedelta(days=int(dias))


def estado_faturamento(
    data_faturamento: Optional[date], hoje: date, *, gerada: bool
) -> str:
    if gerada:
        return ESTADO_GERADO
    if data_faturamento is None:
        return ESTADO_SEM_PRAZO
    if data_faturamento < hoje:
        return ESTADO_ATRASADO
    if data_faturamento == hoje:
        return ESTADO_HOJE
    return ESTADO_AGENDADO


def rotulo_faturar_em(data_faturamento: Optional[date], dias: Optional[int]) -> Optional[str]:
    if data_faturamento is None:
        return None
    base = data_faturamento.strftime("%d/%m")
    if dias is None:
        return base
    return f"{base} · {int(dias)} {'dia' if int(dias) == 1 else 'dias'}"


def texto_parceria(criado_em: Optional[date], hoje: date) -> str:
    if criado_em is None:
        return "Data de parceria não registrada"
    anos = hoje.year - criado_em.year
    if (hoje.month, hoje.day) < (criado_em.month, criado_em.day):
        anos -= 1
    if anos >= 1 and hoje.month == criado_em.month and hoje.day == criado_em.day:
        return "1 ano de parceria" if anos == 1 else f"{anos} anos de parceria"
    mes = MESES[criado_em.month - 1]
    return f"Parceiro desde {criado_em.day} de {mes} de {criado_em.year}"

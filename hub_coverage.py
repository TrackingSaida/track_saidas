"""Cobertura por associação: normalização de CEP, faixas e sobreposição."""
from __future__ import annotations

from typing import Iterable, Optional, Sequence, Tuple

import re

_DIGITS_RE = re.compile(r"\D+")


def normalize_cep_digits(cep):
    return _DIGITS_RE.sub("", cep or "")

Faixa = Tuple[int, int]


def cep_oito_digitos(cep: Optional[str]) -> Optional[str]:
    digits = normalize_cep_digits(cep)
    if not digits:
        return None
    if len(digits) > 8:
        digits = digits[:8]
    if len(digits) < 8:
        return None
    return digits


def prefixo_para_faixa(prefixo: Optional[str]) -> Optional[Tuple[str, str]]:
    digits = normalize_cep_digits(prefixo)
    if not digits:
        return None
    if len(digits) > 8:
        digits = digits[:8]
    inicio = digits.ljust(8, "0")
    fim = digits.ljust(8, "9")
    return inicio, fim


def faixa_valida(inicio: Optional[str], fim: Optional[str]) -> Optional[Tuple[str, str]]:
    a = cep_oito_digitos(inicio) or (prefixo_para_faixa(inicio) or (None, None))[0]
    b = cep_oito_digitos(fim) or (prefixo_para_faixa(fim) or (None, None))[1]
    if not a or not b:
        return None
    if int(a) > int(b):
        return None
    return a, b


def faixas_sobrepoem(a: Faixa, b: Faixa) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def cep_na_faixa(cep: Optional[str], inicio: str, fim: str) -> bool:
    digits = cep_oito_digitos(cep)
    if not digits:
        return False
    valor = int(digits)
    return int(inicio) <= valor <= int(fim)


def encontrar_sobreposicao(
    nova: Faixa,
    existentes: Sequence[Tuple[int, Faixa]],
    *,
    ignorar_link_id: Optional[int] = None,
) -> Optional[int]:
    """Retorna o link_id conflitante, se houver. Mesmo link pode ter várias faixas disjuntas."""
    for link_id, faixa in existentes:
        if ignorar_link_id is not None and int(link_id) == int(ignorar_link_id):
            if faixas_sobrepoem(nova, faixa):
                return int(link_id)
            continue
        if faixas_sobrepoem(nova, faixa):
            return int(link_id)
    return None


def owners_que_cobrem(
    cep: Optional[str],
    coberturas: Iterable[Tuple[str, str, str]],
) -> list[str]:
    """coberturas: (sub_base, cep_inicio, cep_fim)."""
    digits = cep_oito_digitos(cep)
    if not digits:
        return []
    encontrados: list[str] = []
    for sub_base, inicio, fim in coberturas:
        if cep_na_faixa(digits, inicio, fim) and sub_base not in encontrados:
            encontrados.append(sub_base)
    return encontrados

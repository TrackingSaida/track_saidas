"""Classificação de preço seller/base na cobrança do owner. Sem SQL."""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional, Sequence, Set

from cobranca_seller_pure import cliente_conta_como_seller
from owner_cobranca_engine import _norm_base, normalizar_codigo

ESCOPO_BASES = "bases"
ESCOPO_SELLERS = "sellers"


def codigo_preco_seller(
    *,
    codigo: Optional[str],
    base_nome: Optional[str],
    clientes_modo: Optional[str],
    sellers_por_nome: dict,
    autenticados_por_nome: dict,
    entrega_por_nome: dict,
    codigos_sync_seller: Set[str],
) -> str:
    chave = normalizar_codigo(codigo or "")
    if chave and chave in codigos_sync_seller:
        return ESCOPO_SELLERS
    nome = _norm_base(base_nome)
    if cliente_conta_como_seller(
        clientes_modo=clientes_modo,
        cobranca_seller=bool(sellers_por_nome.get(nome)),
        entrega_pedidos=bool(entrega_por_nome.get(nome)),
        tem_autenticacao=bool(autenticados_por_nome.get(nome)),
    ):
        return ESCOPO_SELLERS
    return ESCOPO_BASES


def conjunto_codigos(valores: Iterable[str]) -> Set[str]:
    out: Set[str] = set()
    for v in valores:
        chave = normalizar_codigo(v or "")
        if chave:
            out.add(chave)
    return out


def origem_apos_transferencias(
    base_atual: Optional[str],
    payloads_em_ordem: Sequence[Any],
) -> Optional[str]:
    """Cliente da origem da cobrança. A transferência reescreve saidas.base."""
    for bruto in payloads_em_ordem:
        payload = bruto
        if isinstance(bruto, str):
            try:
                payload = json.loads(bruto)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if not isinstance(payload, dict):
            continue
        origem = str(payload.get("base_origem") or "").strip()
        if origem:
            return origem
    return base_atual


def renomear_payload_transferencia(
    payload_bruto: Any,
    nome_antigo: str,
    nome_novo: str,
) -> Optional[str]:
    """Atualiza base_origem/base_destino no histórico da transferência. Sem mudança, devolve None."""
    antigo = _norm_base(nome_antigo)
    novo = (nome_novo or "").strip()
    if not antigo or not novo or antigo == _norm_base(novo):
        return None
    payload = payload_bruto
    if isinstance(payload_bruto, str):
        try:
            payload = json.loads(payload_bruto)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    if not isinstance(payload, dict):
        return None
    mudou = False
    atualizado = dict(payload)
    for campo in ("base_origem", "base_destino"):
        if _norm_base(atualizado.get(campo)) == antigo:
            atualizado[campo] = novo
            mudou = True
    if not mudou:
        return None
    return json.dumps(atualizado, ensure_ascii=False)

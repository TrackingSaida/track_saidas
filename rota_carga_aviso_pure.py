"""Textos de push/histórico de carga em entrega — sem dependência de banco."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


def _codigo_label(codigo: Optional[str]) -> str:
    return (codigo or "").strip() or "sem código"


def mensagem_digest_rota(
    *,
    tipo: str,
    count: int,
    codigo: Optional[str],
    peer_label: Optional[str],
) -> Tuple[str, str, Dict[str, Any]]:
    peer = (peer_label or "").strip()
    label = _codigo_label(codigo)
    if tipo == "rota_pedido_saiu":
        if count == 1 and peer:
            return (
                "Pedido saiu da carga",
                f"O pedido {label} foi para {peer}",
                {"count": count, "codigo": label, "peer_nome": peer, "sentido": "saiu"},
            )
        if count == 1:
            return (
                "Pedido saiu da carga",
                f"O pedido {label} saiu da sua carga",
                {"count": count, "codigo": label, "sentido": "saiu"},
            )
        if peer:
            return (
                "Pedidos saíram da carga",
                f"{count} pedidos foram para {peer}",
                {"count": count, "peer_nome": peer, "sentido": "saiu"},
            )
        return (
            "Pedidos saíram da carga",
            f"{count} pedidos saíram da sua carga",
            {"count": count, "sentido": "saiu"},
        )
    quem = peer or "A operação"
    if count == 1:
        return (
            "Pedido entrou na carga",
            f"{quem} adicionou o pedido {label} na sua carga",
            {"count": count, "codigo": label, "peer_nome": quem, "sentido": "entrou"},
        )
    return (
        "Pedidos entraram na carga",
        f"{quem} adicionou {count} pedidos na sua carga",
        {"count": count, "peer_nome": quem, "sentido": "entrou"},
    )

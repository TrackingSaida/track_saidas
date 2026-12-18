"""Constantes e contrato mínimo da inbox unificada."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")

import motoboy_inbox_service as inbox


def test_kinds_v1_cobertos():
    expected = {
        inbox.KIND_AVISO_BASE,
        inbox.KIND_AVISO_URGENTE,
        inbox.KIND_TRANSFERENCIA_ACEITA,
        inbox.KIND_TRANSFERENCIA_RECUSADA,
        inbox.KIND_TRANSFERENCIA_CANCELADA,
        inbox.KIND_ROTA_ENTROU,
        inbox.KIND_ROTA_SAIU,
        inbox.KIND_PACOTES_ATRIBUIDOS,
        inbox.KIND_PACOTE_REMOVIDO,
    }
    assert expected == {
        "aviso_base",
        "aviso_urgente",
        "transferencia_aceita",
        "transferencia_recusada",
        "transferencia_cancelada",
        "rota_pedido_entrou",
        "rota_pedido_saiu",
        "pacotes_atribuidos",
        "pacote_removido_carga",
    }


def test_item_to_dict_source_inbox():
    class Row:
        id = 9
        kind = inbox.KIND_TRANSFERENCIA_ACEITA
        titulo = "Transferência aceita"
        mensagem = "ok"
        criado_em = None
        lido_em = None
        codigo = "ABC"
        id_saida = 1
        peer_nome = "João"
        ref_tipo = inbox.REF_TRANSFERENCIA
        ref_id = 3

    d = inbox.item_to_dict(Row())  # type: ignore[arg-type]
    assert d["source"] == "inbox"
    assert d["kind"] == "transferencia_aceita"
    assert d["lido"] is False

"""Sinal seller/base do cliente para a cobrança do owner."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi import HTTPException
import pytest

from cobranca_seller_pure import (
    MSG_SELLER_COM_ENTREGA,
    MSG_SELLER_MODO_BASES,
    cliente_conta_como_seller,
    pode_marcar_cobranca_seller,
)
from cobranca_seller_service import (
    aplicar_cobranca_seller,
    marcar_cobranca_seller,
    padrao_cobranca_seller_ao_criar,
)
from base_parceira_service import aplicar_entrega_pedidos, desmarcar_se_autenticou


def test_modo_sellers_conta_todo_cliente_como_seller():
    assert cliente_conta_como_seller(
        clientes_modo="sellers", cobranca_seller=False, entrega_pedidos=False
    )


def test_modo_bases_nao_usa_marca_do_cadastro():
    assert not cliente_conta_como_seller(
        clientes_modo="bases", cobranca_seller=True, tem_autenticacao=True
    )


def test_modo_ambos_usa_marca_ou_autenticacao():
    assert cliente_conta_como_seller(
        clientes_modo="ambos", cobranca_seller=True, tem_autenticacao=False
    )
    assert cliente_conta_como_seller(
        clientes_modo="ambos", cobranca_seller=False, tem_autenticacao=True
    )
    assert not cliente_conta_como_seller(
        clientes_modo="ambos", cobranca_seller=False, tem_autenticacao=False
    )


def test_entrega_pedidos_nunca_e_seller():
    assert not cliente_conta_como_seller(
        clientes_modo="ambos",
        cobranca_seller=True,
        entrega_pedidos=True,
        tem_autenticacao=False,
    )
    assert not cliente_conta_como_seller(
        clientes_modo="sellers", cobranca_seller=True, entrega_pedidos=True
    )


def test_marcar_seller_recusa_base_que_entrega():
    assert (
        pode_marcar_cobranca_seller(
            clientes_modo="ambos", entrega_pedidos=True, marcar=True
        )
        == MSG_SELLER_COM_ENTREGA
    )


def test_marcar_seller_recusado_no_modo_bases():
    assert (
        pode_marcar_cobranca_seller(
            clientes_modo="bases", entrega_pedidos=False, marcar=True
        )
        == MSG_SELLER_MODO_BASES
    )


def test_autenticar_marca_seller_e_tira_entrega():
    db = MagicMock()
    base = SimpleNamespace(entrega_pedidos=True, cobranca_seller=False)
    desmarcar_se_autenticou(db, base)
    assert base.entrega_pedidos is False
    assert base.cobranca_seller is True


def test_desconectar_nao_apaga_marca():
    base = SimpleNamespace(entrega_pedidos=False, cobranca_seller=True)
    marcar_cobranca_seller(base)
    assert base.cobranca_seller is True


def test_ligar_entrega_desmarca_seller():
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(id_base=10, sub_base="SB1", entrega_pedidos=False, cobranca_seller=True)

    def _sem_auth(*_a, **_k):
        return set()

    import base_parceira_service as svc

    original = svc.ids_base_autenticados
    svc.ids_base_autenticados = _sem_auth
    try:
        aplicar_entrega_pedidos(db, owner=owner, base=base, entrega_pedidos=True)
    finally:
        svc.ids_base_autenticados = original
    assert base.entrega_pedidos is True
    assert base.cobranca_seller is False


def test_aplicar_seller_no_ambos():
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(entrega_pedidos=False, cobranca_seller=False)
    aplicar_cobranca_seller(db, owner=owner, base=base, cobranca_seller=True)
    assert base.cobranca_seller is True
    aplicar_cobranca_seller(db, owner=owner, base=base, cobranca_seller=False)
    assert base.cobranca_seller is False


def test_aplicar_seller_recusa_entrega():
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(entrega_pedidos=True, cobranca_seller=False)
    with pytest.raises(HTTPException) as exc:
        aplicar_cobranca_seller(db, owner=owner, base=base, cobranca_seller=True)
    assert exc.value.status_code == 422


def test_criar_seller_por_padrao_so_no_modo_sellers():
    assert padrao_cobranca_seller_ao_criar(SimpleNamespace(tipo_owner="base", clientes_modo="bases"))
    assert not padrao_cobranca_seller_ao_criar(
        SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    )
    assert not padrao_cobranca_seller_ao_criar(
        SimpleNamespace(tipo_owner="subbase", clientes_modo="bases")
    )

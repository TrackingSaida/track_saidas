"""Avisos de pedidos que entram/saem da carga em entrega."""
from __future__ import annotations

from rota_carga_aviso_pure import mensagem_digest_rota


def test_mensagem_saiu_um_com_destino():
    title, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="AVULSO-1",
        peer_label="João Silva",
    )
    assert title == "Pedido saiu da carga"
    assert body == "O pedido AVULSO-1 foi para João Silva"
    assert data["sentido"] == "saiu"


def test_mensagem_saiu_sem_destino():
    _, body, _ = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="BR123",
        peer_label=None,
    )
    assert body == "O pedido BR123 saiu da sua carga"


def test_mensagem_saiu_codigo_vazio():
    _, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="  ",
        peer_label=None,
    )
    assert body == "O pedido sem código saiu da sua carga"
    assert data["codigo"] == "sem código"


def test_mensagem_saiu_varios_mesmo_destino():
    title, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=3,
        codigo="X",
        peer_label="Maria",
    )
    assert title == "Pedidos saíram da carga"
    assert body == "3 pedidos foram para Maria"
    assert data["count"] == 3


def test_mensagem_entrou_com_autor():
    title, body, data = mensagem_digest_rota(
        tipo="rota_pedido_entrou",
        count=1,
        codigo="RTE1",
        peer_label="Operação Base",
    )
    assert title == "Pedido entrou na carga"
    assert body == "Operação Base adicionou o pedido RTE1 na sua carga"
    assert data["sentido"] == "entrou"

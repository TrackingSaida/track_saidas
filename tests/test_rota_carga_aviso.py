"""Avisos de pedidos que entram/saem da carga em entrega."""
from __future__ import annotations

from rota_carga_aviso_pure import mensagem_digest_rota


def test_mensagem_saiu_um_com_autor():
    title, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="AVULSO-1",
        peer_label="João Silva",
    )
    assert title == "Pedido saiu da carga"
    assert body == "João Silva removeu o pedido AVULSO-1 da sua carga"
    assert data["sentido"] == "saiu"
    assert data["peer_nome"] == "João Silva"


def test_mensagem_saiu_sem_autor_usa_operacao():
    _, body, _ = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="BR123",
        peer_label=None,
    )
    assert body == "A operação removeu o pedido BR123 da sua carga"


def test_mensagem_saiu_codigo_vazio():
    _, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=1,
        codigo="  ",
        peer_label=None,
    )
    assert body == "A operação removeu o pedido sem código da sua carga"
    assert data["codigo"] == "sem código"


def test_mensagem_saiu_varios_mesmo_autor():
    title, body, data = mensagem_digest_rota(
        tipo="rota_pedido_saiu",
        count=3,
        codigo="X",
        peer_label="Maria",
    )
    assert title == "Pedidos saíram da carga"
    assert body == "Maria removeu 3 pedidos da sua carga"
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

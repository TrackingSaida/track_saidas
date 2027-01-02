"""Cobrança dual do owner: preço seller/base, uma unidade por código."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from cobranca_dual_pure import (
    codigo_preco_seller,
    origem_apos_transferencias,
    renomear_payload_transferencia,
)
from owner_cobranca_engine import EventoCodigo, LancamentoManual, apurar
from owner_cobranca_faturamento_pure import (
    calcular_data_faturamento,
    estado_faturamento,
    normalizar_dias_faturamento,
    rotulo_faturar_em,
    texto_parceria,
)

INI = date(2026, 10, 1)
FIM = date(2026, 10, 15)
D5 = date(2026, 10, 5)
PRECO_BASE = Decimal("0.50")
PRECO_SELLER = Decimal("0.80")


def ev(id_saida, codigo, **kw):
    kw.setdefault("servico", "Shopee")
    kw.setdefault("status", "coletado")
    kw.setdefault("base", "LOJA")
    kw.setdefault("data_coleta", D5)
    kw.setdefault("id_coleta", 1)
    return EventoCodigo(id_saida=id_saida, codigo=codigo, **kw)


def test_sync_seller_vence_cliente_base():
    assert (
        codigo_preco_seller(
            codigo="ABC",
            base_nome="BASE PARCEIRA",
            clientes_modo="ambos",
            sellers_por_nome={"BASE PARCEIRA": False},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller={"ABC"},
        )
        == "sellers"
    )


def test_cliente_marcado_seller_sem_sync():
    assert (
        codigo_preco_seller(
            codigo="XYZ",
            base_nome="LOJA",
            clientes_modo="ambos",
            sellers_por_nome={"LOJA": True},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller=set(),
        )
        == "sellers"
    )


def test_cliente_base_sem_sync_usa_preco_bases():
    assert (
        codigo_preco_seller(
            codigo="XYZ",
            base_nome="LOJA",
            clientes_modo="ambos",
            sellers_por_nome={"LOJA": False},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller=set(),
        )
        == "bases"
    )


def test_modo_bases_codigo_sync_ainda_e_seller():
    assert (
        codigo_preco_seller(
            codigo="ABC",
            base_nome="LOJA",
            clientes_modo="bases",
            sellers_por_nome={"LOJA": False},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller={"ABC"},
        )
        == "sellers"
    )


def test_dois_precos_somam_lados_sem_segunda_cobranca():
    ap = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=PRECO_SELLER,
        eventos=[
            ev(1, "S1", base="SELLER A"),
            ev(2, "B1", base="BASE PARCEIRA"),
        ],
        classificar_escopo=lambda it: "sellers" if (it.base or "") == "SELLER A" else "bases",
    )
    assert ap.qtd_sellers == 1
    assert ap.qtd_bases == 1
    assert ap.valor_sellers == PRECO_SELLER
    assert ap.valor_bases == PRECO_BASE
    assert ap.valor_pacotes == (PRECO_SELLER + PRECO_BASE).quantize(Decimal("0.01"))


def test_coleta_seller_depois_saida_cobra_uma_vez_preco_seller():
    eventos = [
        ev(1, "P1", base="SELLER A", data_coleta=D5, data_saida=date(2026, 10, 8), status="entregue"),
        ev(1, "P1", base="SELLER A", data_coleta=D5, data_saida=date(2026, 10, 8), status="entregue"),
    ]
    # segundo evento com mesmo id não entra; saída do mesmo código é o mesmo id_saida no fluxo real.
    ap = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=PRECO_SELLER,
        eventos=[
            ev(1, "P1", base="SELLER A", data_coleta=D5),
            EventoCodigo(
                id_saida=1,
                codigo="P1",
                servico="Shopee",
                status="entregue",
                base="SELLER A",
                data_coleta=D5,
                id_coleta=1,
                data_saida=date(2026, 10, 8),
            ),
        ],
        classificar_escopo=lambda it: "sellers" if (it.base or "") == "SELLER A" else "bases",
    )
    cobrados = [it for it in ap.itens if it.faturavel]
    assert len(cobrados) == 1
    assert cobrados[0].escopo_preco == "sellers"
    assert cobrados[0].preco_unitario == PRECO_SELLER
    assert ap.qtd_sellers == 1
    assert ap.qtd_bases == 0
    assert ap.valor_pacotes == PRECO_SELLER
    assert ap.dual is True


def test_manual_segue_cliente():
    ap = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=PRECO_SELLER,
        eventos=[],
        manuais=[
            LancamentoManual(id_coleta=9, servico="shopee", base="SELLER A", data=D5, quantidade=3)
        ],
        classificar_escopo=lambda it: "sellers" if (it.base or "") == "SELLER A" else "bases",
    )
    assert ap.qtd_sellers == 3
    assert ap.valor_pacotes == (PRECO_SELLER * 3).quantize(Decimal("0.01"))


def test_sem_preco_sellers_mantem_hash_e_um_preco():
    eventos = [ev(1, "P1")]
    unico = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        eventos=eventos,
    )
    assert unico.dual is False
    assert unico.valor_pacotes == PRECO_BASE
    outro = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        eventos=eventos,
    )
    assert unico.hash == outro.hash


def test_hash_dual_muda_com_preco_sellers():
    eventos = [ev(1, "P1")]
    a = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=PRECO_SELLER,
        eventos=eventos,
        classificar_escopo=lambda it: "sellers",
    )
    b = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=Decimal("0.90"),
        eventos=eventos,
        classificar_escopo=lambda it: "sellers",
    )
    assert a.hash != b.hash


def test_transferencia_mantem_cliente_da_origem():
    origem = origem_apos_transferencias(
        "BASE PARCEIRA",
        [
            '{"base_origem": "SELLER A", "base_destino": "BASE PARCEIRA"}',
            '{"base_origem": "BASE PARCEIRA", "base_destino": "OUTRA"}',
        ],
    )
    assert origem == "SELLER A"
    assert (
        codigo_preco_seller(
            codigo="P1",
            base_nome=origem,
            clientes_modo="ambos",
            sellers_por_nome={"SELLER A": True, "BASE PARCEIRA": False},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller=set(),
        )
        == "sellers"
    )


def test_renome_atualiza_origem_da_transferencia():
    atualizado = renomear_payload_transferencia(
        '{"base_origem": "SELLER A", "base_destino": "BASE PARCEIRA", "data_operacao": "2026-10-05"}',
        "seller a",
        "SELLER NOVO",
    )
    assert atualizado is not None
    origem = origem_apos_transferencias("BASE PARCEIRA", [atualizado])
    assert origem == "SELLER NOVO"
    assert (
        codigo_preco_seller(
            codigo="P1",
            base_nome=origem,
            clientes_modo="ambos",
            sellers_por_nome={"SELLER NOVO": True, "BASE PARCEIRA": False},
            autenticados_por_nome={},
            entrega_por_nome={},
            codigos_sync_seller=set(),
        )
        == "sellers"
    )
    assert (
        renomear_payload_transferencia(
            '{"base_origem": "OUTRO", "base_destino": "BASE PARCEIRA"}',
            "SELLER A",
            "SELLER NOVO",
        )
        is None
    )


def test_transferencia_nao_desfaz_ambiguidade_manual_no_destino():
    eventos = [
        EventoCodigo(
            id_saida=1,
            codigo="P1",
            servico="Shopee",
            status="coletado",
            base="BASE PARCEIRA",
            base_cobranca="SELLER A",
            data_coleta=D5,
            id_coleta=1,
        )
    ]
    manual = LancamentoManual(id_coleta=50, servico="shopee", base="BASE PARCEIRA", data=D5, quantidade=4)
    ap = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        preco_sellers=PRECO_SELLER,
        eventos=eventos,
        manuais=[manual],
        classificar_escopo=lambda it: (
            "sellers" if (it.base_cobranca or it.base) == "SELLER A" else "bases"
        ),
    )
    assert [d.codigo for d in ap.divergencias if d.nivel == "bloqueante"] == ["ambiguidade_manual"]
    cobrados = [it for it in ap.itens if it.tipo == "codigo" and it.faturavel]
    assert cobrados[0].base == "BASE PARCEIRA"
    assert cobrados[0].escopo_preco == "sellers"
    assert cobrados[0].preco_unitario == PRECO_SELLER


def test_hash_sem_dual_reproduz_payload_antigo():
    import hashlib
    import json

    eventos = [ev(1, "P1")]
    ap = apurar(
        modelo="coleta_saida",
        periodo_inicio=INI,
        periodo_fim=FIM,
        preco=PRECO_BASE,
        eventos=eventos,
    )
    linhas = sorted(
        (
            it.tipo,
            it.codigo or "",
            it.id_coleta or 0,
            it.servico,
            it.origem,
            it.status_financeiro,
            it.motivo or "",
            it.quantidade,
            it.data_competencia.isoformat() if it.data_competencia else "",
            it.id_saida or 0,
        )
        for it in ap.itens
    )
    payload = {
        "modelo": "coleta_saida",
        "inicio": INI.isoformat(),
        "fim": FIM.isoformat(),
        "preco": str(PRECO_BASE.normalize()),
        "itens": linhas,
        "ajustes": [],
    }
    esperado = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    assert ap.hash == esperado
    assert ap.dual is False
    assert ap.itens[0].preco_unitario == PRECO_BASE
    assert ap.itens[0].escopo_preco == "bases"


def test_prazo_e_parceria():
    assert calcular_data_faturamento(date(2026, 11, 15), 15) == date(2026, 11, 30)
    assert calcular_data_faturamento(date(2026, 2, 15), 15) == date(2026, 3, 2)
    assert calcular_data_faturamento(date(2026, 11, 15), 0) == date(2026, 11, 15)
    assert calcular_data_faturamento(date(2026, 11, 15), None) is None
    assert normalizar_dias_faturamento("") is None
    assert estado_faturamento(date(2026, 11, 30), date(2026, 11, 30), gerada=False) == "faturar_hoje"
    assert estado_faturamento(date(2026, 11, 29), date(2026, 11, 30), gerada=False) == "atrasado"
    assert estado_faturamento(None, date(2026, 11, 30), gerada=False) == "sem_prazo"
    assert rotulo_faturar_em(date(2026, 11, 30), 15) == "30/11 · 15 dias"
    assert texto_parceria(None, date(2027, 1, 2)) == "Data de parceria não registrada"
    assert texto_parceria(date(2024, 3, 12), date(2027, 1, 2)) == "Parceiro desde 12 de março de 2024"
    assert texto_parceria(date(2024, 1, 2), date(2027, 1, 2)) == "3 anos de parceria"

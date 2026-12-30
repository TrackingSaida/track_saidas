"""Matriz de equivalência — listagem de Registros (data operacional, ordem, totais)."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

from saidas_listar_service import (
    CRITERIO_DATA_ENTRADA,
    CRITERIO_DATA_LEITURA,
    CRITERIO_DATA_OPERACIONAL,
    MAX_LISTAR_LIMIT,
    SaidaListRow,
    build_operacional_ctx_from_historico_rows,
    clamp_listar_limit,
    filtrar_ordenar_agregar_listagem,
    normalizar_criterio_data,
    _status_group_aliases,
)


def _hist(id_, id_saida, evento, ts, user_id=None, motoboy_id_anterior=None, motoboy_id_novo=None, payload=None):
    return SimpleNamespace(
        id=id_,
        id_saida=id_saida,
        evento=evento,
        timestamp=ts,
        user_id=user_id,
        motoboy_id_anterior=motoboy_id_anterior,
        motoboy_id_novo=motoboy_id_novo,
        payload=payload,
    )


def test_ultima_acao_de_baixa_da_plataforma_mostra_origem():
    historicos = [
        _hist(1, 30, "cancelado", datetime(2026, 10, 14, 11, 0), payload='{"plataforma": "Mercado Livre", "status_plataforma": "entregue"}'),
        _hist(2, 31, "cancelado", datetime(2026, 10, 14, 11, 0)),
    ]
    ctx = build_operacional_ctx_from_historico_rows([30, 31], historicos, {})
    assert ctx[30].acao_label == "Entregue pelo Mercado Livre sem coleta: cancelado aqui"
    assert ctx[30].executado_por == "Mercado Livre"
    assert ctx[31].acao_label == "Registrou cancelamento"
    assert ctx[31].executado_por == "Sistema"


def _row(id_saida, ts, servico="Shopee", entregador="Joao", **kwargs):
    return SaidaListRow(
        id_saida=id_saida,
        timestamp=ts,
        sub_base=kwargs.get("sub_base", "BASE_A"),
        username=kwargs.get("username", "op1"),
        entregador=entregador,
        entregador_id=kwargs.get("entregador_id"),
        motoboy_id=kwargs.get("motoboy_id"),
        codigo=kwargs.get("codigo", f"BR{id_saida:013d}"),
        servico=servico,
        status=kwargs.get("status", "saiu"),
        base=kwargs.get("base", "DRK"),
        is_grande=kwargs.get("is_grande", False),
        data=kwargs.get("data"),
    )


def test_clamp_listar_limit():
    assert clamp_listar_limit(None) is None
    assert clamp_listar_limit(50) == 50
    assert clamp_listar_limit(9999) == MAX_LISTAR_LIMIT
    assert clamp_listar_limit(-1) == 0


def test_normalizar_criterio_data_padrao_e_valores():
    assert normalizar_criterio_data(None) == CRITERIO_DATA_OPERACIONAL
    assert normalizar_criterio_data("") == CRITERIO_DATA_OPERACIONAL
    assert normalizar_criterio_data("OPERACIONAL") == CRITERIO_DATA_OPERACIONAL
    assert normalizar_criterio_data("entrada") == CRITERIO_DATA_ENTRADA
    assert normalizar_criterio_data("LEITURA") == CRITERIO_DATA_LEITURA
    try:
        normalizar_criterio_data("outro")
        assert False, "deveria rejeitar criterio inválido"
    except ValueError:
        pass


def test_matriz_data_criacao_versus_evento_operacional():
    """Saída antiga com leitura no período D-15 entra pela data operacional."""
    ts_criacao = datetime(2026, 6, 1, 10, 0, 0)
    ts_lido = datetime(2026, 7, 5, 12, 0, 0)
    rows = [_row(1, ts_criacao)]
    historicos = [_hist(10, 1, "lido", ts_lido, user_id=7)]
    ctx = build_operacional_ctx_from_historico_rows([1], historicos, {7: "motoboy1"})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=date(2026, 7, 1),
        ate=date(2026, 7, 11),
        limit=50,
        offset=0,
    )
    assert totals["total"] == 1
    assert [r.id_saida for r in page] == [1]
    assert ctx[1].operacional_ts == ts_lido
    assert ctx[1].acao_label == "Leu pedido"
    assert ctx[1].executado_por == "motoboy1"


def test_criterio_data_entrada_versus_operacional():
    """Pedido com saidas.data em D e última ação em D+1 conta em cada critério."""
    d = date(2026, 8, 1)
    d1 = date(2026, 8, 2)
    ts_criacao = datetime(2026, 8, 1, 9, 0, 0)
    ts_acao = datetime(2026, 8, 2, 14, 30, 0)
    rows = [_row(50, ts_criacao, servico="Shopee", data=d)]
    historicos = [_hist(1, 50, "lido", ts_acao, user_id=3)]
    ctx = build_operacional_ctx_from_historico_rows([50], historicos, {3: "motoboy"})

    page_op, totals_op, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=d1, ate=d1, limit=50, offset=0
    )
    assert totals_op["total"] == 1
    assert totals_op["sumShopee"] == 1
    assert [r.id_saida for r in page_op] == [50]

    page_op_d, totals_op_d, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=d, ate=d, limit=50, offset=0
    )
    assert totals_op_d["total"] == 0

    page_ent, totals_ent, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=d,
        ate=d,
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_ENTRADA,
    )
    assert totals_ent["total"] == 1
    assert totals_ent["sumShopee"] == 1
    assert [r.id_saida for r in page_ent] == [50]

    page_ent_d1, totals_ent_d1, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=d1,
        ate=d1,
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_ENTRADA,
    )
    assert totals_ent_d1["total"] == 0

    # Sem parâmetro explícito permanece operacional.
    page_default, totals_default, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=d1, ate=d1, limit=50, offset=0, criterio_data=None
    )
    assert totals_default["total"] == 1
    assert [r.id_saida for r in page_default] == [50]


def test_criterio_data_leitura_segue_fechamento():
    """Leitura usa o dia da atribuição e exige o timestamp da saída no período."""
    d_entrada = date(2026, 12, 1)
    d_leitura = date(2026, 12, 2)
    ts_saida = datetime(2026, 12, 1, 19, 0, 0)
    ts_scan = datetime(2026, 12, 2, 9, 0, 0)
    ts_entrega = datetime(2026, 12, 3, 0, 1, 0)
    rows = [_row(60, ts_saida, data=d_entrada)]
    historicos = [
        _hist(1, 60, "scan", ts_scan, user_id=3),
        _hist(2, 60, "entregue", ts_entrega, user_id=3),
    ]
    ctx = build_operacional_ctx_from_historico_rows([60], historicos, {3: "motoboy"})

    _, no_dia_leitura, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=d_leitura, ate=d_leitura, limit=50, offset=0, criterio_data=CRITERIO_DATA_LEITURA
    )
    assert no_dia_leitura["total"] == 0

    _, quinzena, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=date(2026, 12, 1),
        ate=date(2026, 12, 15),
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_LEITURA,
    )
    assert quinzena["total"] == 1

    _, no_dia_entrega, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=date(2026, 12, 3),
        ate=date(2026, 12, 3),
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_LEITURA,
    )
    assert no_dia_entrega["total"] == 0

    _, operacional_entrega, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 12, 3), ate=date(2026, 12, 3), limit=50, offset=0
    )
    assert operacional_entrega["total"] == 1

    ts_antigo = datetime(2026, 11, 30, 18, 0, 0)
    rows_antigo = [_row(61, ts_antigo, data=date(2026, 11, 30))]
    ctx_antigo = build_operacional_ctx_from_historico_rows(
        [61],
        [_hist(3, 61, "scan", datetime(2026, 12, 1, 9, 0, 0), user_id=3)],
        {3: "motoboy"},
    )
    _, leitura_dia, _ = filtrar_ordenar_agregar_listagem(
        rows_antigo,
        ctx_antigo,
        de=d_entrada,
        ate=d_entrada,
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_LEITURA,
    )
    assert leitura_dia["total"] == 0

    rows_mesmo_dia = [_row(62, datetime(2026, 12, 1, 8, 0, 0), data=d_entrada)]
    ctx_mesmo = build_operacional_ctx_from_historico_rows(
        [62],
        [_hist(4, 62, "scan", datetime(2026, 12, 1, 8, 5, 0), user_id=3)],
        {3: "motoboy"},
    )
    _, mesmo_dia, _ = filtrar_ordenar_agregar_listagem(
        rows_mesmo_dia,
        ctx_mesmo,
        de=d_entrada,
        ate=d_entrada,
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_LEITURA,
    )
    assert mesmo_dia["total"] == 1

    ctx_removido = build_operacional_ctx_from_historico_rows(
        [62],
        [
            _hist(5, 62, "scan", datetime(2026, 12, 1, 8, 5, 0), user_id=3),
            _hist(6, 62, "removido_sem_inicio", datetime(2026, 12, 1, 8, 20, 0), user_id=3),
        ],
        {3: "motoboy"},
    )
    _, removido, _ = filtrar_ordenar_agregar_listagem(
        rows_mesmo_dia,
        ctx_removido,
        de=d_entrada,
        ate=d_entrada,
        limit=50,
        offset=0,
        criterio_data=CRITERIO_DATA_LEITURA,
    )
    assert removido["total"] == 0


def test_matriz_removido_sem_inicio_exclui():
    ts = datetime(2026, 7, 5, 10, 0, 0)
    rows = [_row(2, ts)]
    historicos = [
        _hist(1, 2, "lido", datetime(2026, 7, 5, 9, 0, 0)),
        _hist(2, 2, "removido_sem_inicio", datetime(2026, 7, 5, 11, 0, 0)),
    ]
    ctx = build_operacional_ctx_from_historico_rows([2], historicos, {})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=50, offset=0
    )
    assert totals["total"] == 0
    assert page == []
    assert ctx[2].removido_sem_inicio_ativo is True


def test_matriz_reatribuicao_apos_remocao_reinclui():
    ts = datetime(2026, 7, 5, 8, 0, 0)
    rows = [_row(3, ts)]
    historicos = [
        _hist(1, 3, "lido", datetime(2026, 7, 5, 9, 0, 0)),
        _hist(2, 3, "removido_sem_inicio", datetime(2026, 7, 5, 10, 0, 0)),
        _hist(3, 3, "lido", datetime(2026, 7, 5, 11, 0, 0), user_id=1),
    ]
    ctx = build_operacional_ctx_from_historico_rows([3], historicos, {1: "ops"})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=50, offset=0
    )
    assert totals["total"] == 1
    assert page[0].id_saida == 3
    assert ctx[3].removido_sem_inicio_ativo is False
    assert ctx[3].operacional_ts == datetime(2026, 7, 5, 11, 0, 0)


def test_matriz_empate_timestamp_desempate_por_id_historico():
    """Dois eventos no mesmo timestamp: o de maior id vence como último."""
    ts = datetime(2026, 7, 5, 12, 0, 0)
    historicos = [
        _hist(1, 4, "lido", ts, user_id=1),
        _hist(2, 4, "em_rota", ts, user_id=2),
    ]
    ctx = build_operacional_ctx_from_historico_rows([4], historicos, {1: "a", 2: "b"})
    assert ctx[4].ultimo_evento == "em_rota"
    assert ctx[4].executado_por == "b"
    assert ctx[4].operacional_ts == ts  # lido permanece atribuição


def test_matriz_ordenacao_deterministica_por_id_saida():
    """Mesmo horário operacional: id_saida maior vem primeiro (DESC)."""
    ts = datetime(2026, 7, 5, 12, 0, 0)
    rows = [_row(10, ts, servico="Shopee"), _row(20, ts, servico="Mercado Livre")]
    ctx = build_operacional_ctx_from_historico_rows([10, 20], [], {})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=50, offset=0
    )
    assert totals["total"] == 2
    assert [r.id_saida for r in page] == [20, 10]


def test_matriz_paginacao_e_totalizadores_mesmo_conjunto():
    rows = [
        _row(1, datetime(2026, 7, 10, 10, 0, 0), servico="Shopee"),
        _row(2, datetime(2026, 7, 10, 11, 0, 0), servico="Mercado Livre"),
        _row(3, datetime(2026, 7, 10, 12, 0, 0), servico="Avulso"),
        _row(4, datetime(2026, 7, 10, 13, 0, 0), servico="Shopee"),
    ]
    ctx = build_operacional_ctx_from_historico_rows([1, 2, 3, 4], [], {})
    page1, totals1, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=2, offset=0
    )
    page2, totals2, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=2, offset=2
    )
    assert totals1 == totals2
    assert totals1["total"] == 4
    assert totals1["sumShopee"] == 2
    assert totals1["sumMercado"] == 1
    assert totals1["sumAvulso"] == 1
    assert [r.id_saida for r in page1] == [4, 3]
    assert [r.id_saida for r in page2] == [2, 1]


def test_matriz_filtro_entregador_e_sub_base_isolada():
    rows = [
        _row(1, datetime(2026, 7, 10, 10, 0, 0), entregador="Ana", sub_base="A"),
        _row(2, datetime(2026, 7, 10, 11, 0, 0), entregador="Bruno", sub_base="A"),
    ]
    ctx = build_operacional_ctx_from_historico_rows([1, 2], [], {})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=date(2026, 7, 1),
        ate=date(2026, 7, 11),
        entregador_filter_norm="ana",
        executor_nome_map={1: "Ana", 2: "Bruno"},
        limit=50,
        offset=0,
    )
    assert totals["total"] == 1
    assert page[0].id_saida == 1


def test_matriz_ausencia_historico_usa_timestamp_saida():
    rows = [_row(9, datetime(2026, 7, 8, 15, 0, 0), servico="Shopee")]
    ctx = build_operacional_ctx_from_historico_rows([9], [], {})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=10, offset=0
    )
    assert totals["total"] == 1
    assert page[0].id_saida == 9


def test_entrega_meia_noite_entra_no_dia_da_acao():
    """Leitura no dia anterior e entrega à 00:01 entram só no dia da entrega."""
    from saida_operacional_pure import timestamp_dia_consulta_listagem

    ts_leitura = datetime(2026, 11, 12, 18, 30, 0)
    ts_entrega = datetime(2026, 11, 13, 0, 1, 0)
    rows = [_row(21, ts_leitura, status="ENTREGUE")]
    historicos = [
        _hist(1, 21, "lido", ts_leitura, user_id=1),
        _hist(2, 21, "entregue", ts_entrega, user_id=1),
    ]
    ctx = build_operacional_ctx_from_historico_rows([21], historicos, {1: "u"})
    _, no_dia, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 11, 13), ate=date(2026, 11, 13), limit=50, offset=0
    )
    _, dia_leitura, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 11, 12), ate=date(2026, 11, 12), limit=50, offset=0
    )
    assert no_dia["total"] == 1
    assert dia_leitura["total"] == 0

    # Paridade com busca por código: mesma regra de dia (última ação primeiro).
    dia_consulta = timestamp_dia_consulta_listagem(ctx[21], ts_leitura)
    assert dia_consulta is not None
    assert dia_consulta.date() == date(2026, 11, 13)
    assert ctx[21].operacional_ts == ts_leitura
    assert ctx[21].ultimo_evento_ts == ts_entrega


def test_sql_listagem_inclui_acao_no_dia_consultado():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("saidas_listar_service.py").read_text(encoding="utf-8")
    assert "COALESCE(ops.ult_ts, ops.operacional_ts, ops.timestamp)" in src
    assert "ops.operacional_ts::date" in src
    assert "s.timestamp >= :dt_inicio AND s.timestamp < :dt_fim_exclusivo" in src
    assert "h_ui.evento IN :eventos_ui" in src
    assert "s.data_hora_entrega" in src


def test_matriz_fora_do_periodo_excluida():
    rows = [_row(11, datetime(2026, 6, 1, 10, 0, 0))]
    ctx = build_operacional_ctx_from_historico_rows([11], [], {})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows, ctx, de=date(2026, 7, 1), ate=date(2026, 7, 11), limit=10, offset=0
    )
    assert totals["total"] == 0
    assert page == []


def test_matriz_filtro_acao_leu_pedido():
    ts = datetime(2026, 7, 5, 12, 0, 0)
    rows = [_row(12, ts), _row(13, ts)]
    historicos = [
        _hist(1, 12, "lido", ts, user_id=1),
        _hist(2, 13, "entregue", ts, user_id=1),
    ]
    ctx = build_operacional_ctx_from_historico_rows([12, 13], historicos, {1: "u"})
    page, totals, _ = filtrar_ordenar_agregar_listagem(
        rows,
        ctx,
        de=date(2026, 7, 1),
        ate=date(2026, 7, 11),
        acao_tokens=["leu pedido"],
        limit=50,
        offset=0,
    )
    assert totals["total"] == 1
    assert page[0].id_saida == 12


def test_matriz_reatribuicao_com_titular_anterior_mostra_reatribuiu():
    """Reatribuição real (com motoboy anterior) deve aparecer como 'Reatribuiu pedido'."""
    ts = datetime(2026, 7, 5, 12, 0, 0)
    historicos = [
        _hist(1, 20, "scan", datetime(2026, 7, 5, 10, 0, 0), user_id=1),
        _hist(
            2,
            20,
            "reatribuido",
            ts,
            user_id=2,
            motoboy_id_anterior=10,
            motoboy_id_novo=100,
        ),
    ]
    ctx = build_operacional_ctx_from_historico_rows([20], historicos, {1: "op", 2: "Max"})
    assert ctx[20].acao_label == "Reatribuiu pedido"
    assert ctx[20].ultimo_evento == "reatribuido"
    assert ctx[20].executado_por == "Max"


def test_matriz_reatribuicao_sem_titular_anterior_equivale_scan():
    """Primeira atribuição marcada como reatribuido sem titular anterior → Escaneou."""
    ts = datetime(2026, 7, 5, 12, 0, 0)
    historicos = [
        _hist(1, 21, "reatribuido", ts, user_id=2, motoboy_id_anterior=None, motoboy_id_novo=100),
    ]
    ctx = build_operacional_ctx_from_historico_rows([21], historicos, {2: "Max"})
    assert ctx[21].acao_label == "Escaneou pedido"
    assert ctx[21].ultimo_evento == "scan"


def test_status_group_alias_ainda_na_base_inclui_coletado():
    """Alias do card Ainda na base = NA_BASE + coletado; na_base isolado não inclui coletado."""
    unificado = _status_group_aliases("ainda_na_base")
    so_entrada = _status_group_aliases("na_base")
    assert "coletado" in unificado
    assert "na_base" in unificado or "na base" in unificado
    assert "coletado" not in so_entrada
    assert _status_group_aliases("ainda na base") == unificado


def test_status_group_alias_saiu_para_entrega_inclui_em_rota():
    """Consulta unificada: Situação Saiu para entrega inclui EM_ROTA."""
    saiu = _status_group_aliases("saiu para entrega")
    assert "em_rota" in saiu or "em rota" in saiu
    assert "saiu" in saiu or "saiu_para_entrega" in saiu
    legado = _status_group_aliases("em_rota")
    assert set(legado) == set(saiu)
    assert set(_status_group_aliases("saiu")) == set(saiu)


def test_localizar_avulso_variants_cep_parcial_e_completo():
    from saidas_listar_service import _localizar_avulso_variants

    parcial = _localizar_avulso_variants("06007")
    assert "06007" in parcial

    completo = _localizar_avulso_variants("06007-290")
    assert "06007-290" in completo
    assert "06007290" in completo


def test_localizar_avulso_variants_nome_preserva_termo():
    from saidas_listar_service import _localizar_avulso_variants

    vs = _localizar_avulso_variants("Leticia")
    assert "Leticia" in vs
    vs2 = _localizar_avulso_variants("Prudente")
    assert "Prudente" in vs2


def test_sql_localizar_avulso_exists_usa_unaccent_e_contem():
    from saidas_listar_service import _sql_localizar_avulso_exists

    params = {}
    sql = _sql_localizar_avulso_exists(["Leticia", "06007"], params)
    assert "unaccent(lower(coalesce(acv.valor_texto, '')))" in sql
    assert "ILIKE unaccent(lower(:localizar_avulso_0))" in sql
    assert "acc.sub_base = :sub_base" in sql
    assert params["localizar_avulso_0"] == "%Leticia%"
    assert params["localizar_avulso_1"] == "%06007%"


def test_listar_codigo_parcial_localizar_inclui_avulso_exists():
    """Regressão: localizar no caminho leve deve buscar identificação do avulso."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("saidas_routes.py").read_text(encoding="utf-8")
    # Trecho do handler de localizar em _listar_saidas_codigo_parcial
    assert "_orm_localizar_avulso_exists" in src
    assert "_localizar_avulso_variants" in src
    assert "Consulta mobile filtra por código no cliente; busca só em codigo." not in src
    assert "_orm_localizar_detail_exists" in src
    assert "_orm_localizar_ml_id(localizar)" in src


def test_localizar_ml_id_aceita_pack_id_com_mascara():
    from saidas_listar_service import _localizar_ml_id

    assert _localizar_ml_id("2000018897040202") == 2000018897040202
    assert _localizar_ml_id(" 2000 0188 9704 0202 ") == 2000018897040202
    assert _localizar_ml_id("2000-0188.9704-0202") == 2000018897040202


def test_localizar_ml_id_ignora_texto_e_numero_curto_ou_longo():
    from saidas_listar_service import _localizar_ml_id

    assert _localizar_ml_id("") is None
    assert _localizar_ml_id("Miguel") is None
    assert _localizar_ml_id("05041-001") is None
    assert _localizar_ml_id("MLB2000018897040202") is None
    assert _localizar_ml_id("1" * 19) is None


def test_sql_localizar_ml_id_compara_pack_e_order():
    from saidas_listar_service import _sql_localizar_ml_id

    params = {}
    sql = _sql_localizar_ml_id("2000018897040202", params)
    assert "s.ml_pack_id = :localizar_ml_id" in sql
    assert "s.ml_order_id = :localizar_ml_id" in sql
    assert params["localizar_ml_id"] == 2000018897040202

    params = {}
    assert _sql_localizar_ml_id("Miguel", params) == ""
    assert "localizar_ml_id" not in params


def test_orm_localizar_ml_id_compara_pack_e_order():
    from saidas_listar_service import _orm_localizar_ml_id

    cond = _orm_localizar_ml_id("2000018897040202")
    sql = str(cond)
    assert "ml_pack_id" in sql and "ml_order_id" in sql
    assert _orm_localizar_ml_id("Miguel") is None


def test_listar_paginado_e_candidatos_incluem_ml_id():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("saidas_listar_service.py").read_text(encoding="utf-8")
    assert "ml_id_sql = _sql_localizar_ml_id(localizar, params)" in src
    assert "ml_id_cond = _orm_localizar_ml_id(localizar)" in src


def test_sql_localizar_detail_exists_busca_destinatario():
    from saidas_listar_service import _sql_localizar_detail_exists

    params = {}
    sql = _sql_localizar_detail_exists("Miguel", ["Miguel"], params)
    assert "FROM saidas_detail sd" in sql
    assert "sd.id_saida = s.id_saida" in sql
    assert "unaccent(lower(coalesce(sd.dest_nome, '')))" in sql
    assert "sd.endereco_formatado" in sql
    assert params["localizar_detail_q"] == "%Miguel%"
    # Nome não gera busca numérica em CEP/telefone.
    assert not any(k.startswith("localizar_detail_num_") for k in params)


def test_sql_localizar_detail_exists_cep_com_e_sem_mascara():
    from saidas_listar_service import _sql_localizar_detail_exists

    params = {}
    sql = _sql_localizar_detail_exists("05041-001", ["05041-001", "05041001"], params)
    assert "sd.dest_cep" in sql and "sd.dest_contato" in sql
    numericos = {v for k, v in params.items() if k.startswith("localizar_detail_num_")}
    assert "%05041001%" in numericos
    assert "%05041-001%" in numericos


def test_localizar_detail_numero_curto_nao_varre_cep():
    from saidas_listar_service import _localizar_detail_termos

    raw, numericas = _localizar_detail_termos("Faustolo 1450", ["Faustolo 1450", "1450"])
    assert raw == "Faustolo 1450"
    assert numericas == []


def test_status_group_alias_etiqueta_gerada():
    from saidas_listar_service import _status_group_aliases
    aliases = _status_group_aliases("etiqueta gerada")
    assert "etiquetado" in aliases

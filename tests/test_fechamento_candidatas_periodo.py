"""Fechamento inclui pacote com timestamp anterior e atribuição no período."""
from __future__ import annotations

import os
import re
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "pytest-secret")

from models import EntregadorPrecoGlobal, PacoteGCategoria, Saida, SaidaHistorico
from saida_operacional_utils import (
    _conds_saidas_fechamento,
    agregar_saidas_fechamento_resumo,
    carregar_saidas_fechamento_leve,
    condicao_candidata_periodo_fechamento,
    stmt_agregar_saidas_fechamento_resumo,
)

SUB = "JCM"
MOTOBOY = 77
DIA = date(2026, 12, 1)
QUINZENA_FIM = date(2026, 12, 15)
STATUS = [
    "saiu",
    "saiu_para_entrega",
    "em_rota",
    "entregue",
    "ausente",
    "cancelado",
]
TABELAS = (
    Saida.__table__,
    SaidaHistorico.__table__,
    PacoteGCategoria.__table__,
    EntregadorPrecoGlobal.__table__,
)


def _ddl_sem_fk(table, dialect) -> str:
    ddl = str(CreateTable(table).compile(dialect=dialect))
    linhas = [
        linha
        for linha in ddl.splitlines()
        if "FOREIGN KEY" not in linha.upper() and "REFERENCES" not in linha.upper()
    ]
    ddl = "\n".join(linhas)
    return re.sub(r",(\s*)\)", r"\1)", ddl)


def _postgres():
    engine = create_engine("postgresql+psycopg2://pytest:pytest@localhost/pytest")
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL de teste indisponível: {exc}")
    with engine.begin() as conn:
        for table in TABELAS:
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {table.name} CASCADE")
        for table in TABELAS:
            conn.exec_driver_sql(_ddl_sem_fk(table, engine.dialect))
    return sessionmaker(bind=engine)()


def _saida(db, *, id_saida, codigo, timestamp, status="entregue", is_grande=False):
    row = Saida(
        id_saida=id_saida,
        sub_base=SUB,
        motoboy_id=MOTOBOY,
        entregador="Jeferson",
        codigo=codigo,
        servico="Shopee",
        status=status,
        timestamp=timestamp,
        data=timestamp.date(),
        is_grande=is_grande,
    )
    db.add(row)
    db.flush()
    return row


def _hist(db, *, id_saida, evento, timestamp):
    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento=evento,
            timestamp=timestamp,
        )
    )
    db.flush()


def _cenario(db):
    # Criado em 30/11 e atribuído em 01/12: precisa entrar no fechamento de 01/12.
    _saida(db, id_saida=1, codigo="ANTIGO", timestamp=datetime(2026, 11, 30, 18, 0, 0), is_grande=True)
    _hist(db, id_saida=1, evento="scan", timestamp=datetime(2026, 12, 1, 9, 0, 0))

    # Timestamp no próprio dia continua entrando.
    _saida(db, id_saida=2, codigo="MESMO-DIA", timestamp=datetime(2026, 12, 1, 8, 0, 0))
    _hist(db, id_saida=2, evento="scan", timestamp=datetime(2026, 12, 1, 8, 5, 0))

    # Removido sem início não conta, mesmo com atribuição no período.
    _saida(db, id_saida=3, codigo="REMOVIDO", timestamp=datetime(2026, 11, 30, 16, 0, 0))
    _hist(db, id_saida=3, evento="scan", timestamp=datetime(2026, 12, 1, 10, 0, 0))
    _hist(db, id_saida=3, evento="removido_sem_inicio", timestamp=datetime(2026, 12, 1, 11, 0, 0))

    # Atribuição depois do período não entra em 01/12.
    _saida(db, id_saida=4, codigo="DEPOIS", timestamp=datetime(2026, 11, 29, 12, 0, 0))
    _hist(db, id_saida=4, evento="scan", timestamp=datetime(2026, 12, 2, 9, 0, 0))
    db.commit()


def _codigos_leve(db, inicio, fim):
    rows, _ = carregar_saidas_fechamento_leve(
        db,
        sub_base=SUB,
        status_validos=STATUS,
        periodo_inicio=inicio,
        periodo_fim=fim,
        motoboy_ids=[MOTOBOY],
        exigir_executor=True,
    )
    return sorted(r.codigo for r in rows)


def test_sql_da_candidata_inclui_atribuicao_no_periodo():
    conds = _conds_saidas_fechamento(
        sub_base=SUB,
        status_validos=STATUS,
        periodo_inicio=DIA,
        periodo_fim=DIA,
        motoboy_ids=[MOTOBOY],
        entregador_ids=None,
        exigir_executor=True,
        base_prefiltro=None,
    )
    sql = str(select(Saida.id_saida).where(*conds).compile(compile_kwargs={"literal_binds": True}))
    assert "saida_historico" in sql.lower()
    assert "exists" in sql.lower()
    assert condicao_candidata_periodo_fechamento(None, None) is None

    sql_resumo = str(
        stmt_agregar_saidas_fechamento_resumo(conds, DIA, DIA).compile(dialect=postgresql.dialect())
    )
    assert "EXISTS" in sql_resumo.upper()
    assert "saida_historico" in sql_resumo.lower()


def test_resumo_valor_pdf_e_g_incluem_atribuicao_de_01_12(monkeypatch):
    db = _postgres()
    _cenario(db)

    assert _codigos_leve(db, DIA, DIA) == ["ANTIGO", "MESMO-DIA"]

    quinzena = set(_codigos_leve(db, DIA, QUINZENA_FIM))
    assert "ANTIGO" in quinzena
    assert "MESMO-DIA" in quinzena
    assert "DEPOIS" in quinzena
    assert "REMOVIDO" not in quinzena

    agregados = agregar_saidas_fechamento_resumo(
        db,
        sub_base=SUB,
        status_validos=STATUS,
        periodo_inicio=DIA,
        periodo_fim=DIA,
        motoboy_ids=[MOTOBOY],
        exigir_executor=True,
    )
    assert sum(a.qtd for a in agregados if a.data == DIA) == 2

    from entregador_routes import _calcular_valor_base_motoboy_periodo

    monkeypatch.setattr(
        "entregador_routes.resolver_precos_motoboy",
        lambda *args, **kwargs: {
            "shopee_valor": Decimal("4.00"),
            "ml_valor": Decimal("4.00"),
            "avulso_valor": Decimal("4.00"),
        },
    )
    valor = _calcular_valor_base_motoboy_periodo(db, SUB, MOTOBOY, DIA, DIA)
    assert valor == Decimal("8.00")

    from entregador_fechamento_routes import _contar_g_periodo

    g = _contar_g_periodo(db, Saida.motoboy_id == MOTOBOY, SUB, DIA, DIA)
    assert g["total"] == 1
    assert g["shopee"] == 1

    from fechamento_pdf_service import _collect_itens_diarios

    itens = _collect_itens_diarios(
        db,
        SimpleNamespace(
            sub_base=SUB,
            periodo_inicio=DIA,
            periodo_fim=DIA,
            id_entregador=None,
            id_motoboy=MOTOBOY,
        ),
    )
    dia = next(item for item in itens if item["data"] == DIA.isoformat())
    assert dia["total_feitos"] == 2
    assert dia["shopee"] == 2
    assert dia["g_total"] == 1

"""Listagem SQL com criterio_data=leitura usa o mesmo recorte do fechamento."""
from __future__ import annotations

import os
import re
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "pytest-secret")

from models import Saida, SaidaHistorico
from saidas_listar_service import (
    CRITERIO_DATA_ENTRADA,
    CRITERIO_DATA_LEITURA,
    CRITERIO_DATA_OPERACIONAL,
    listar_saidas_paginado,
)

SUB = "JCM"
TABELAS = (Saida.__table__, SaidaHistorico.__table__)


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


def _saida(db, *, id_saida, codigo, timestamp, data=None, status="entregue"):
    db.add(
        Saida(
            id_saida=id_saida,
            sub_base=SUB,
            entregador="Jeferson",
            codigo=codigo,
            servico="Shopee",
            status=status,
            timestamp=timestamp,
            data=data or timestamp.date(),
            is_grande=False,
        )
    )
    db.flush()


def _hist(db, *, id_saida, evento, timestamp):
    db.add(SaidaHistorico(id_saida=id_saida, evento=evento, timestamp=timestamp))
    db.flush()


def _codigos(resultado) -> set:
    return {item["codigo"] for item in resultado.get("items") or []}


def _listar(db, *, de, ate, criterio):
    return listar_saidas_paginado(
        db,
        sub_base=SUB,
        de=de,
        ate=ate,
        limit=50,
        offset=0,
        montar_item=lambda row, ctx, nome: {"codigo": row.codigo},
        use_cache=False,
        criterio_data=criterio,
    )


def test_sql_leitura_repete_recorte_do_fechamento():
    db = _postgres()
    try:
        _saida(db, id_saida=1, codigo="MESMO-DIA", timestamp=datetime(2026, 12, 1, 8, 0, 0))
        _hist(db, id_saida=1, evento="scan", timestamp=datetime(2026, 12, 1, 8, 5, 0))

        _saida(
            db,
            id_saida=2,
            codigo="ANTIGO",
            timestamp=datetime(2026, 11, 30, 18, 0, 0),
            data=date(2026, 12, 1),
        )
        _hist(db, id_saida=2, evento="scan", timestamp=datetime(2026, 12, 1, 9, 0, 0))

        _saida(db, id_saida=3, codigo="LENDO-DEPOIS", timestamp=datetime(2026, 12, 1, 19, 0, 0))
        _hist(db, id_saida=3, evento="scan", timestamp=datetime(2026, 12, 2, 9, 0, 0))

        _saida(db, id_saida=4, codigo="ENTREGUE-DEPOIS", timestamp=datetime(2026, 12, 1, 10, 0, 0))
        _hist(db, id_saida=4, evento="scan", timestamp=datetime(2026, 12, 1, 10, 5, 0))
        _hist(db, id_saida=4, evento="entregue", timestamp=datetime(2026, 12, 3, 0, 1, 0))

        _saida(db, id_saida=5, codigo="REMOVIDO", timestamp=datetime(2026, 12, 1, 7, 0, 0))
        _hist(db, id_saida=5, evento="scan", timestamp=datetime(2026, 12, 1, 7, 10, 0))
        _hist(db, id_saida=5, evento="removido_sem_inicio", timestamp=datetime(2026, 12, 1, 7, 20, 0))
        db.commit()

        dia = date(2026, 12, 1)
        leitura = _listar(db, de=dia, ate=dia, criterio=CRITERIO_DATA_LEITURA)
        assert _codigos(leitura) == {"MESMO-DIA", "ENTREGUE-DEPOIS"}
        assert leitura["total"] == 2

        entrada = _listar(db, de=dia, ate=dia, criterio=CRITERIO_DATA_ENTRADA)
        assert "ANTIGO" in _codigos(entrada)
        assert "MESMO-DIA" in _codigos(entrada)

        operacional = _listar(db, de=dia, ate=dia, criterio=CRITERIO_DATA_OPERACIONAL)
        assert "ANTIGO" in _codigos(operacional)
        assert "ENTREGUE-DEPOIS" not in _codigos(operacional)

        entrega = _listar(db, de=date(2026, 12, 3), ate=date(2026, 12, 3), criterio=CRITERIO_DATA_OPERACIONAL)
        assert "ENTREGUE-DEPOIS" in _codigos(entrega)

        quinzena = _listar(
            db,
            de=date(2026, 12, 1),
            ate=date(2026, 12, 15),
            criterio=CRITERIO_DATA_LEITURA,
        )
        assert _codigos(quinzena) == {"MESMO-DIA", "LENDO-DEPOIS", "ENTREGUE-DEPOIS"}
    finally:
        db.close()

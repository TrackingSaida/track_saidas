"""Minhas Entregas usa o mesmo recorte de timestamp do fechamento."""
from __future__ import annotations

import os
import re
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "pytest-secret")

from models import EntregadorFechamento, Saida, SaidaHistorico

SUB = "JCM"
MOTOBOY = 77
TABELAS = (Saida.__table__, SaidaHistorico.__table__, EntregadorFechamento.__table__)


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


def _saida(db, *, id_saida, codigo, timestamp, status="entregue"):
    db.add(
        Saida(
            id_saida=id_saida,
            sub_base=SUB,
            motoboy_id=MOTOBOY,
            entregador="Jeferson",
            codigo=codigo,
            servico="Shopee",
            status=status,
            timestamp=timestamp,
            data=timestamp.date(),
            is_grande=False,
        )
    )
    db.flush()


def _hist(db, *, id_saida, evento, timestamp):
    db.add(SaidaHistorico(id_saida=id_saida, evento=evento, timestamp=timestamp))
    db.flush()


def _cenario(db):
    # Timestamp em 30/11 e leitura em 01/12: o fechamento não conta, o extrato também não.
    _saida(db, id_saida=1, codigo="ANTIGO", timestamp=datetime(2026, 11, 30, 18, 0, 0))
    _hist(db, id_saida=1, evento="scan", timestamp=datetime(2026, 12, 1, 9, 0, 0))

    # Timestamp e leitura em 01/12 continuam no dia.
    _saida(db, id_saida=2, codigo="MESMO-DIA", timestamp=datetime(2026, 12, 1, 8, 0, 0))
    _hist(db, id_saida=2, evento="scan", timestamp=datetime(2026, 12, 1, 8, 5, 0))

    # Removido sem início continua fora.
    _saida(db, id_saida=3, codigo="REMOVIDO", timestamp=datetime(2026, 12, 1, 7, 0, 0))
    _hist(db, id_saida=3, evento="scan", timestamp=datetime(2026, 12, 1, 7, 10, 0))
    _hist(db, id_saida=3, evento="removido_sem_inicio", timestamp=datetime(2026, 12, 1, 7, 20, 0))

    # Timestamp em 01/12, mas leitura em 02/12: o dia operacional tira de 01/12.
    _saida(db, id_saida=4, codigo="LENDO-DEPOIS", timestamp=datetime(2026, 12, 1, 19, 0, 0))
    _hist(db, id_saida=4, evento="scan", timestamp=datetime(2026, 12, 2, 9, 0, 0))
    db.commit()


def _extrato(db, monkeypatch, inicio, fim):
    from mobile_entregas_routes import extrato_financeiro_motoboy

    monkeypatch.setattr(
        "mobile_entregas_routes.resolver_precos_motoboy",
        lambda *args, **kwargs: {
            "shopee_valor": Decimal("4.00"),
            "ml_valor": Decimal("4.00"),
            "avulso_valor": Decimal("4.00"),
        },
    )
    return extrato_financeiro_motoboy(
        data_inicio=inicio,
        data_fim=fim,
        status_filtro="grupo_entregue",
        db=db,
        user=SimpleNamespace(motoboy_id=MOTOBOY, sub_base=SUB),
    )


def test_extrato_nao_inclui_pacote_com_timestamp_anterior(monkeypatch):
    db = _postgres()
    try:
        _assert_extrato_timestamp(db, monkeypatch)
    finally:
        db.close()


def _assert_extrato_timestamp(db, monkeypatch):
    _cenario(db)

    dia = _extrato(db, monkeypatch, "2026-12-01", "2026-12-01")
    codigos = [item.codigo for bloco in dia.dias for item in bloco.itens]
    assert codigos == ["MESMO-DIA"]
    assert dia.total_pacotes_filtrados == 1
    assert dia.valor_a_receber == Decimal("4.00")

    quinzena = _extrato(db, monkeypatch, "2026-12-01", "2026-12-15")
    codigos_quinzena = {item.codigo for bloco in quinzena.dias for item in bloco.itens}
    assert "ANTIGO" not in codigos_quinzena
    assert "MESMO-DIA" in codigos_quinzena
    assert "LENDO-DEPOIS" in codigos_quinzena
    assert "REMOVIDO" not in codigos_quinzena


def test_extrato_padrao_inclui_status_de_pagamento_e_exclui_cancelado(monkeypatch):
    db = _postgres()
    try:
        _assert_extrato_status_pagamento(db, monkeypatch)
    finally:
        db.close()


def _assert_extrato_status_pagamento(db, monkeypatch):
    _saida(db, id_saida=10, codigo="AUSENTE", timestamp=datetime(2026, 12, 1, 8, 0, 0), status="ausente")
    _hist(db, id_saida=10, evento="scan", timestamp=datetime(2026, 12, 1, 8, 5, 0))
    _saida(db, id_saida=11, codigo="EM-ROTA", timestamp=datetime(2026, 12, 1, 8, 10, 0), status="em_rota")
    _hist(db, id_saida=11, evento="scan", timestamp=datetime(2026, 12, 1, 8, 15, 0))
    _saida(db, id_saida=12, codigo="CANCELADO", timestamp=datetime(2026, 12, 1, 8, 20, 0), status="cancelado")
    _hist(db, id_saida=12, evento="scan", timestamp=datetime(2026, 12, 1, 8, 25, 0))
    _saida(
        db,
        id_saida=13,
        codigo="ENCERRADO",
        timestamp=datetime(2026, 12, 1, 8, 30, 0),
        status="encerrado_sistema",
    )
    _hist(db, id_saida=13, evento="scan", timestamp=datetime(2026, 12, 1, 8, 35, 0))
    db.commit()

    dia = _extrato(db, monkeypatch, "2026-12-01", "2026-12-01")
    codigos = {item.codigo for bloco in dia.dias for item in bloco.itens}
    assert codigos == {"AUSENTE", "EM-ROTA", "ENCERRADO"}
    assert dia.total_pacotes_filtrados == 3
    assert dia.total_cancelados == 1
    # Encerrado entra na contagem e mantém o valor zero já usado no extrato.
    assert dia.valor_a_receber == Decimal("8.00")

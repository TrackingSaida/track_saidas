"""Reativação de ciclo operacional e TTL da inbox."""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")

from sqlalchemy import create_engine, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from models import AvisoBase, AvisoDestinatario, MotoboyInboxItem
import motoboy_inbox_service as inbox


def _create_table(conn, table):
    dialect = sqlite.dialect()
    ddl = str(CreateTable(table).compile(dialect=dialect))
    ddl = ddl.replace("::text", "").replace("::integer", "").replace("::boolean", "")
    ddl = "\n".join(linha for linha in ddl.splitlines() if "FOREIGN KEY" not in linha.upper())
    ddl = re.sub(
        r"(\w+)\s+BIGINT NOT NULL",
        r"\1 INTEGER PRIMARY KEY",
        ddl,
        count=1,
    )
    ddl = re.sub(r",\s*PRIMARY KEY \([^)]+\)", "", ddl)
    ddl = re.sub(r",(\s*)\)", r"\1)", ddl)
    conn.exec_driver_sql(ddl)


def _sqlite():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        for table in (
            MotoboyInboxItem.__table__,
            AvisoBase.__table__,
            AvisoDestinatario.__table__,
        ):
            _create_table(conn, table)
    return sessionmaker(bind=engine)()


def test_inbox_dias_e_dois():
    assert inbox.INBOX_DIAS == 2


def test_registrar_item_reativa_ciclo_saida():
    db = _sqlite()
    first = inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_PACOTES_ATRIBUIDOS,
        titulo="Pacote atribuído",
        mensagem="Pacote X atribuído por Op",
        ref_tipo=inbox.REF_SAIDA,
        ref_id=55,
        codigo="X",
        id_saida=55,
        peer_nome="Op",
    )
    assert first is not None
    first.lido_em = datetime.utcnow() - timedelta(hours=1)
    db.commit()
    first_id = int(first.id)
    criado_antes = first.criado_em

    second = inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_PACOTES_ATRIBUIDOS,
        titulo="Pacote atribuído",
        mensagem="Pacote X atribuído por Staff",
        ref_tipo=inbox.REF_SAIDA,
        ref_id=55,
        codigo="X",
        id_saida=55,
        peer_nome="Staff",
    )
    db.commit()
    assert second is not None
    assert int(second.id) == first_id
    assert second.lido_em is None
    assert second.mensagem == "Pacote X atribuído por Staff"
    assert second.peer_nome == "Staff"
    assert second.criado_em >= criado_antes

    rows = list(db.scalars(select(MotoboyInboxItem)).all())
    assert len(rows) == 1


def test_registrar_item_transferencia_one_shot():
    db = _sqlite()
    first = inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_TRANSFERENCIA_ACEITA,
        titulo="Transferência aceita",
        mensagem="ok",
        ref_tipo=inbox.REF_TRANSFERENCIA,
        ref_id=99,
        codigo="Y",
        id_saida=1,
    )
    assert first is not None
    first.lido_em = datetime.utcnow()
    db.commit()

    second = inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_TRANSFERENCIA_ACEITA,
        titulo="Transferência aceita",
        mensagem="outra",
        ref_tipo=inbox.REF_TRANSFERENCIA,
        ref_id=99,
        codigo="Y",
        id_saida=1,
    )
    assert second is not None
    assert int(second.id) == int(first.id)
    assert second.lido_em is not None
    assert second.mensagem == "ok"


def test_marcar_todos_e_limpar_inbox():
    db = _sqlite()
    inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_ROTA_ENTROU,
        titulo="Pedido entrou na carga",
        mensagem="Entrou A",
        ref_tipo=inbox.REF_SAIDA,
        ref_id=1,
        id_saida=1,
    )
    inbox.registrar_item(
        db,
        motoboy_id=10,
        sub_base="base-a",
        kind=inbox.KIND_ROTA_SAIU,
        titulo="Pedido saiu da carga",
        mensagem="Saiu B",
        ref_tipo=inbox.REF_SAIDA,
        ref_id=2,
        id_saida=2,
    )
    db.commit()

    marked = inbox.marcar_todos_lidos(db, motoboy_id=10, sub_base="base-a")
    assert marked == 2
    assert inbox.contar_nao_lidos(db, motoboy_id=10, sub_base="base-a") == 0

    removed = inbox.limpar_inbox(db, motoboy_id=10, sub_base="base-a")
    assert removed == 2
    assert list(db.scalars(select(MotoboyInboxItem)).all()) == []

"""Falha do push após commit da saída não deve derrubar a resposta da leitura."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from models import Motoboy, Owner, Saida, User
from saidas_routes import _enqueue_atribuicao_push_externa


def _sqlite():
    engine = create_engine("sqlite://")
    dialect = sqlite.dialect()
    tabelas = [User.__table__, Owner.__table__, Motoboy.__table__, Saida.__table__]
    with engine.begin() as conn:
        for table in tabelas:
            ddl = str(CreateTable(table).compile(dialect=dialect))
            ddl = ddl.replace("::text", "").replace("::integer", "").replace("::boolean", "")
            ddl = "\n".join(
                linha for linha in ddl.splitlines() if "FOREIGN KEY" not in linha.upper()
            )
            ddl = re.sub(
                r"(\w+)\s+BIGINT NOT NULL",
                r"\1 INTEGER PRIMARY KEY",
                ddl,
                count=1,
            )
            ddl = re.sub(r",\s*PRIMARY KEY \([^)]+\)", "", ddl)
            ddl = re.sub(r",(\s*)\)", r"\1)", ddl)
            conn.exec_driver_sql(ddl)
    return sessionmaker(bind=engine)()


def test_enqueue_atribuicao_push_falha_nao_relanca_e_session_continua_usavel(caplog):
    db = _sqlite()
    db.add(
        User(
            id=1,
            password_hash="x",
            username="op",
            contato="11999999999",
            status=True,
            must_change_password=False,
        )
    )
    db.add(
        Owner(
            id_owner=1,
            email="a@b.c",
            username="base",
            valor=0,
            sub_base="base-a",
            ativo=True,
        )
    )
    db.add(
        Motoboy(
            id_motoboy=10,
            user_id=1,
            sub_base="base-a",
            rua="Rua",
            numero="1",
            bairro="Centro",
            cidade="Sao Paulo",
            cep="01001000",
            pode_ler_coleta=False,
            pode_realizar_coleta=False,
            pode_ler_saida=True,
            pode_digitar_codigo_manual=True,
            pode_lancar_avulso=True,
            pode_criar_avulso_coleta=True,
            pode_criar_avulso_saida=False,
            avulso_exige_foto=False,
            claims_version=1,
        )
    )
    saida = Saida(
        sub_base="base-a",
        username="op",
        entregador="Ana",
        motoboy_id=10,
        codigo="BR264243487081S",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=datetime.utcnow().date(),
        timestamp=datetime.utcnow(),
    )
    db.add(saida)
    db.commit()
    db.refresh(saida)

    staff = type("Staff", (), {"id": 1, "role": 1, "sub_base": "base-a", "motoboy_id": None})()

    with caplog.at_level(logging.ERROR):
        with patch(
            "push_notification_service.enqueue_pacotes_atribuidos",
            side_effect=RuntimeError(
                'constraint "uq_push_digest_motoboy_sub_tipo" for table "push_digest" does not exist'
            ),
        ):
            _enqueue_atribuicao_push_externa(
                db,
                current_user=staff,
                sub_base="base-a",
                motoboy_id=10,
                codigo=saida.codigo,
            )

    assert "enqueue_atribuicao_push_failed" in caplog.text
    # Session usable after push rollback — response builder can still query.
    row = db.scalar(select(Saida).where(Saida.codigo == "BR264243487081S"))
    assert row is not None
    assert row.status == "SAIU_PARA_ENTREGA"

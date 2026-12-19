"""Inbox staff: isolamento, marcar lido e limpar."""
from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")

from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from models import DevicePushToken, StaffInboxItem, User
import staff_inbox_service as inbox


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
        for table in (User.__table__, DevicePushToken.__table__, StaffInboxItem.__table__):
            _create_table(conn, table)
    return sessionmaker(bind=engine)()


def _add_user(db, *, uid: int, sub_base: str, role: int, status: bool = True):
    db.execute(
        text(
            "INSERT INTO users (id, password_hash, username, contato, status, sub_base, coletador, role, must_change_password) "
            "VALUES (:id, 'x', :u, '1199', :st, :sb, 0, :role, 0)"
        ),
        {
            "id": uid,
            "u": f"u{uid}",
            "st": 1 if status else 0,
            "sb": sub_base,
            "role": role,
        },
    )
    db.commit()


def test_registrar_listar_isolado_por_usuario_e_base():
    db = _sqlite()
    inbox.registrar_item(
        db,
        user_id=1,
        sub_base="base-a",
        kind="reconferir_saida",
        titulo="Reconferência necessária",
        mensagem="Reconferir do João",
    )
    inbox.registrar_item(
        db,
        user_id=2,
        sub_base="base-a",
        kind="reconferir_saida",
        titulo="Reconferência necessária",
        mensagem="Reconferir do João",
    )
    inbox.registrar_item(
        db,
        user_id=1,
        sub_base="base-b",
        kind="reconferir_saida",
        titulo="Reconferência necessária",
        mensagem="Outra base",
    )
    db.commit()

    rows = inbox.listar_inbox(db, user_id=1, sub_base="base-a")
    assert len(rows) == 1
    assert rows[0]["mensagem"] == "Reconferir do João"
    assert rows[0]["source"] == "inbox"
    assert inbox.contar_nao_lidos(db, user_id=1, sub_base="base-a") == 1


def test_marcar_todos_e_limpar_nao_afeta_outro_staff():
    db = _sqlite()
    inbox.registrar_item(
        db,
        user_id=10,
        sub_base="base-a",
        kind="pedido_recusado",
        titulo="1 pedido recusado",
        mensagem="Abra para ver.",
    )
    inbox.registrar_item(
        db,
        user_id=11,
        sub_base="base-a",
        kind="pedido_recusado",
        titulo="1 pedido recusado",
        mensagem="Abra para ver.",
    )
    db.commit()

    marked = inbox.marcar_todos_lidos(db, user_id=10, sub_base="base-a")
    assert marked == 1
    assert inbox.contar_nao_lidos(db, user_id=10, sub_base="base-a") == 0
    assert inbox.contar_nao_lidos(db, user_id=11, sub_base="base-a") == 1

    removed = inbox.limpar_inbox(db, user_id=10, sub_base="base-a")
    assert removed == 1
    restante = list(db.scalars(select(StaffInboxItem)).all())
    assert len(restante) == 1
    assert int(restante[0].user_id) == 11


def test_chave_dedupe_nao_duplica():
    db = _sqlite()
    first = inbox.registrar_item(
        db,
        user_id=3,
        sub_base="base-a",
        kind="entrada_sem_saida",
        titulo="Ainda na base",
        mensagem="Restam 2 pacote(s)",
        chave_dedupe="2026-12-18:10:00",
    )
    second = inbox.registrar_item(
        db,
        user_id=3,
        sub_base="base-a",
        kind="entrada_sem_saida",
        titulo="Ainda na base",
        mensagem="Restam 4 pacote(s)",
        chave_dedupe="2026-12-18:10:00",
    )
    db.commit()
    assert first is not None and second is not None
    assert int(first.id) == int(second.id)
    assert len(inbox.listar_inbox(db, user_id=3, sub_base="base-a")) == 1


def test_registrar_para_staff_respeita_roles_base_e_status():
    db = _sqlite()
    _add_user(db, uid=1, sub_base="base-a", role=1)
    _add_user(db, uid=2, sub_base="base-a", role=2)
    _add_user(db, uid=3, sub_base="base-a", role=4)
    _add_user(db, uid=4, sub_base="base-a", role=1, status=False)
    _add_user(db, uid=5, sub_base="base-b", role=1)

    n = inbox.registrar_para_staff_sub_base(
        db,
        sub_base="base-a",
        kind="pedido_recusado",
        titulo="1 pedido recusado",
        mensagem="Abra para ver.",
        roles=(0, 1),
    )
    db.commit()
    assert n == 1
    assert len(inbox.listar_inbox(db, user_id=1, sub_base="base-a")) == 1
    assert inbox.listar_inbox(db, user_id=2, sub_base="base-a") == []
    assert inbox.listar_inbox(db, user_id=3, sub_base="base-a") == []
    assert inbox.listar_inbox(db, user_id=4, sub_base="base-a") == []
    assert inbox.listar_inbox(db, user_id=5, sub_base="base-b") == []


def test_root_com_token_na_base_entra_mesmo_com_cadastro_em_outra():
    db = _sqlite()
    _add_user(db, uid=9, sub_base="base-b", role=0)
    db.execute(
        text(
            "INSERT INTO device_push_tokens "
            "(id, user_id, motoboy_id, role, sub_base, expo_push_token, ativo) "
            "VALUES (1, 9, NULL, 0, 'base-a', 'ExponentPushToken[x]', 1)"
        )
    )
    db.commit()

    n = inbox.registrar_para_staff_sub_base(
        db,
        sub_base="base-a",
        kind="reconferir_saida",
        titulo="Reconferência necessária",
        mensagem="Reconferir do João",
    )
    db.commit()
    assert n == 1
    rows = inbox.listar_inbox(db, user_id=9, sub_base="base-a")
    assert len(rows) == 1
    assert inbox.listar_inbox(db, user_id=9, sub_base="base-b") == []


def test_dedupe_nao_mistura_bases():
    db = _sqlite()
    first = inbox.registrar_item(
        db,
        user_id=9,
        sub_base="base-a",
        kind="entrada_sem_saida",
        titulo="Ainda na base",
        mensagem="Restam 2",
        chave_dedupe="2026-12-18:10:00",
    )
    second = inbox.registrar_item(
        db,
        user_id=9,
        sub_base="base-b",
        kind="entrada_sem_saida",
        titulo="Ainda na base",
        mensagem="Restam 5",
        chave_dedupe="2026-12-18:10:00",
    )
    db.commit()
    assert first is not None and second is not None
    assert int(first.id) != int(second.id)


def test_push_staff_grava_inbox_no_fonte():
    root = Path(__file__).resolve().parents[1]
    src = (root / "push_notification_service.py").read_text(encoding="utf-8")
    assert "registrar_para_staff_sub_base" in src
    routes = (root / "avisos_routes.py").read_text(encoding="utf-8")
    assert "get_current_inbox_user" in routes
    assert "staff_inbox_service" in routes

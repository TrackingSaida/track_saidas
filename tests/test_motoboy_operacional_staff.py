"""Motoboy operacional: staff assume com crédito e lista pendentes."""
from __future__ import annotations

import os
import re
import sys
import types
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret-operacional")

try:
    import boto3  # noqa: F401
except ImportError:
    _boto3 = types.ModuleType("boto3")
    _botocore = types.ModuleType("botocore")
    _client = types.ModuleType("botocore.client")

    class _Config:
        def __init__(self, *args, **kwargs):
            pass

    _client.Config = _Config
    sys.modules["boto3"] = _boto3
    sys.modules["botocore"] = _botocore
    sys.modules["botocore.client"] = _client

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from mobile_entregas_routes import (
    _hoje_operacional,
    assumir_entrega,
    ensure_staff_motoboy_operacional,
    listar_entregas,
)
from models import Motoboy, MotoboySubBase, Owner, Saida, SaidaDetail, SaidaHistorico, User
from motoboy_operacional_service import (
    ensure_motoboy_operacional,
    ensure_motoboy_operacional_with_meta,
    resolve_motoboy_operacional,
)


def _sqlite():
    engine = create_engine("sqlite://")
    dialect = sqlite.dialect()
    tabelas = [
        User.__table__,
        Owner.__table__,
        Motoboy.__table__,
        MotoboySubBase.__table__,
        Saida.__table__,
        SaidaDetail.__table__,
        SaidaHistorico.__table__,
    ]
    with engine.begin() as conn:
        for table in tabelas:
            ddl = str(CreateTable(table).compile(dialect=dialect))
            ddl = ddl.replace("::text", "").replace("::integer", "").replace("::boolean", "")
            ddl = "\n".join(linha for linha in ddl.splitlines() if "FOREIGN KEY" not in linha.upper())
            ddl = re.sub(r"(\w+)\s+BIGINT NOT NULL", r"\1 INTEGER PRIMARY KEY", ddl, count=1)
            ddl = re.sub(r",\s*PRIMARY KEY \([^)]+\)", "", ddl)
            ddl = re.sub(r",(\s*)\)", r"\1)", ddl)
            conn.exec_driver_sql(ddl)
    return sessionmaker(bind=engine)()


def _seed(db):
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
        User(
            id=10,
            password_hash="x",
            username="moto",
            contato="11999999999",
            status=True,
            role=4,
            sub_base="base-a",
            must_change_password=False,
        )
    )
    db.add(
        Motoboy(
            id_motoboy=10,
            user_id=10,
            sub_base="base-a",
            rua="Rua",
            numero="1",
            bairro="Centro",
            cidade="SP",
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
    db.add(
        User(
            id=99,
            password_hash="x",
            username="admin",
            contato="11988888888",
            status=True,
            role=1,
            sub_base="base-a",
            must_change_password=False,
        )
    )
    db.commit()


def _staff_user(motoboy_id=None):
    return type(
        "Staff",
        (),
        {
            "id": 99,
            "role": 1,
            "sub_base": "base-a",
            "motoboy_id": motoboy_id,
            "username": "admin",
        },
    )()


def test_ensure_cria_motoboy_operacional():
    db = _sqlite()
    _seed(db)
    user = db.get(User, 99)
    assert resolve_motoboy_operacional(db, user) is None
    out = ensure_staff_motoboy_operacional(db, user)
    assert out["ok"] is True
    assert out["created"] is True
    assert out["motoboy_id"] > 0
    mb = resolve_motoboy_operacional(db, user)
    assert mb is not None
    assert int(mb.id_motoboy) == int(out["motoboy_id"])


@patch("mobile_entregas_routes.registrar_log_leitura_critico")
@patch("mobile_entregas_routes._garantir_cobranca_owner_saida")
def test_assumir_staff_credita_operacional(mock_cob, mock_log):
    db = _sqlite()
    _seed(db)
    user_db = db.get(User, 99)
    mb = ensure_motoboy_operacional(db, user=user_db, sub_base="base-a")
    db.commit()

    saida = Saida(
        sub_base="base-a",
        username="moto",
        entregador="Ana",
        motoboy_id=10,
        codigo="OP1",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(saida)
    db.flush()
    db.add(SaidaDetail(id_saida=int(saida.id_saida), status=saida.status, id_entregador=10, tentativa=1))
    db.commit()

    staff = _staff_user(motoboy_id=int(mb.id_motoboy))
    with patch("rota_carga_aviso_service.avisar_mudanca_carga_rota"):
        with patch("saida_transferencia_service.notificar_atribuicao_pacote"):
            with patch("saida_transferencia_service.obsolecer_pendencias_da_saida"):
                with patch("mobile_entregas_routes.encerrar_item_da_operacao_anterior"):
                    out = assumir_entrega(int(saida.id_saida), db, staff)

    assert out.get("staff") is True
    assert int(out.get("motoboy_id")) == int(mb.id_motoboy)
    db.refresh(saida)
    assert int(saida.motoboy_id) == int(mb.id_motoboy)
    detail = db.scalar(
        select(SaidaDetail).where(SaidaDetail.id_saida == int(saida.id_saida)).limit(1)
    )
    assert detail is not None
    assert int(detail.id_entregador) == int(mb.id_motoboy)


@patch("mobile_entregas_routes.build_campos_cache_for_sub_base", return_value={})
def test_listar_pendentes_staff_operacional(mock_campos):
    db = _sqlite()
    _seed(db)
    user_db = db.get(User, 99)
    mb = ensure_motoboy_operacional(db, user=user_db, sub_base="base-a")
    db.commit()
    saida = Saida(
        sub_base="base-a",
        username="admin",
        entregador="admin",
        motoboy_id=int(mb.id_motoboy),
        codigo="OP2",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(saida)
    db.commit()

    staff = _staff_user(motoboy_id=int(mb.id_motoboy))
    items = listar_entregas(status="pendente", dia=None, data=None, subtipo=None, db=db, user=staff)
    assert any((i.get("codigo") if isinstance(i, dict) else i.codigo) == "OP2" for i in items)


def test_ensure_motoboy_operacional_with_meta_idempotente():
    db = _sqlite()
    _seed(db)
    user_db = db.get(User, 99)
    out = ensure_motoboy_operacional_with_meta(db, user=user_db, sub_base="base-a")
    assert out["ok"] is True
    assert out["created"] is True
    assert out["motoboy_id"] > 0
    assert resolve_motoboy_operacional(db, user_db) is not None

    out2 = ensure_motoboy_operacional_with_meta(db, user=user_db, sub_base="base-a")
    assert out2["created"] is False
    assert out2["motoboy_id"] == out["motoboy_id"]


def test_assumir_sem_operacional_falha():
    db = _sqlite()
    _seed(db)
    saida = Saida(
        sub_base="base-a",
        username="moto",
        entregador="Ana",
        motoboy_id=10,
        codigo="OP3",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(saida)
    db.commit()
    staff = _staff_user(motoboy_id=None)
    with pytest.raises(HTTPException) as err:
        assumir_entrega(int(saida.id_saida), db, staff)
    assert err.value.status_code == 422
    assert err.value.detail["code"] == "SEM_MOTOBOY_OPERACIONAL"


def test_scan_staff_sem_operacional_falha():
    from mobile_entregas_routes import ScanBody, scan_codigo

    db = _sqlite()
    _seed(db)
    staff = _staff_user(motoboy_id=None)
    with pytest.raises(HTTPException) as err:
        scan_codigo(ScanBody(codigo="ABC123XYZ", origem="manual"), db, staff)
    assert err.value.status_code == 422
    assert err.value.detail["code"] == "SEM_MOTOBOY_OPERACIONAL"


@patch("mobile_entregas_routes.registrar_log_leitura_critico")
@patch("mobile_entregas_routes._garantir_cobranca_owner_saida")
@patch("mobile_entregas_routes.ensure_manual_code_entry_allowed", return_value="manual")
@patch("mobile_entregas_routes.normalize_codigo", return_value=("OP4", "Shopee", None))
def test_scan_staff_conflito_mantem_assume_imediato(mock_norm, mock_origem, mock_cob, mock_log):
    from mobile_entregas_routes import ScanBody, scan_codigo
    from fastapi.responses import JSONResponse

    db = _sqlite()
    _seed(db)
    user_db = db.get(User, 99)
    mb = ensure_motoboy_operacional(db, user=user_db, sub_base="base-a")
    db.commit()
    saida = Saida(
        sub_base="base-a",
        username="moto",
        entregador="Ana",
        motoboy_id=10,
        codigo="OP4",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(saida)
    db.commit()

    staff = _staff_user(motoboy_id=int(mb.id_motoboy))
    out = scan_codigo(ScanBody(codigo="OP4", origem="manual"), db, staff)
    assert isinstance(out, JSONResponse)
    assert out.status_code == 409
    body = out.body
    import json

    payload = json.loads(body.decode() if isinstance(body, (bytes, bytearray)) else body)
    assert payload.get("conflito") is True
    assert payload.get("staff_assume_imediato") is True
    assert int(payload.get("id_saida")) == int(saida.id_saida)

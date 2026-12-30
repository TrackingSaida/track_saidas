"""PRD-013: transferência pendente quando pacote está em rota ativa."""
from __future__ import annotations

import os
import re
import sys
import types
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-prd013")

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

from active_route_sync import pacote_em_rota_ativa
from mobile_entregas_routes import (
    RotasIniciarBody,
    _hoje_operacional,
    _upsert_rota_preparando,
    assumir_entrega,
    rotas_iniciar,
)
from models import (
    ConferenciaSaida,
    Motoboy,
    Owner,
    RotasMotoboy,
    Saida,
    SaidaConfirmacaoIdempotencia,
    SaidaHistorico,
    SaidaSessao,
    SaidaSessaoItem,
    SaidaTransferenciaPendente,
    User,
)
from saida_transferencia_service import (
    CODE_AGUARDANDO,
    CODE_JA_RESOLVIDA,
    STATUS_ACEITA,
    STATUS_CANCELADA,
    STATUS_OBSOLETA,
    STATUS_PENDENTE,
    STATUS_RECUSADA,
    STATUS_SAIU,
    aceitar_transferencia,
    cancelar_transferencia,
    obsolecer_pendencias_da_saida,
    pendencia_ativa_da_saida,
    recusar_transferencia,
    solicitar_reatribuicao,
    status_apos_atribuicao_staff,
    tentar_gate_reatribuicao,
)


def _sqlite():
    engine = create_engine("sqlite://")
    dialect = sqlite.dialect()
    tabelas = [
        User.__table__,
        Owner.__table__,
        Motoboy.__table__,
        Saida.__table__,
        SaidaHistorico.__table__,
        SaidaSessao.__table__,
        SaidaSessaoItem.__table__,
        ConferenciaSaida.__table__,
        RotasMotoboy.__table__,
        SaidaConfirmacaoIdempotencia.__table__,
        SaidaTransferenciaPendente.__table__,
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


def _pessoa(db, user_id, username, motoboy_id, sub_base):
    db.add(
        User(
            id=user_id,
            password_hash="x",
            username=username,
            contato=f"1199999999{user_id}",
            status=True,
            must_change_password=False,
        )
    )
    if db.get(Owner, 1) is None and sub_base == "base-a":
        db.add(
            Owner(
                id_owner=1,
                email="a@b.c",
                username="base",
                valor=0,
                sub_base="base-a",
                ativo=True,
                confirmacao_saida_sessoes_habilitada=False,
                # Testes deste arquivo descrevem o fluxo com aceite ligado.
                transferencia_aceite_origem_habilitada=True,
            )
        )
    db.add(
        Motoboy(
            id_motoboy=motoboy_id,
            user_id=user_id,
            sub_base=sub_base,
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
    db.flush()


def _base(db):
    _pessoa(db, 1, "op", 10, "base-a")
    if db.get(Motoboy, 11) is None:
        _pessoa(db, 2, "op2", 11, "base-a")


def _saida(db, codigo, status="SAIU_PARA_ENTREGA", motoboy_id=10):
    row = Saida(
        sub_base="base-a",
        username="op",
        entregador="Ana",
        motoboy_id=motoboy_id,
        codigo=codigo,
        servico="Shopee",
        status=status,
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(row)
    db.flush()
    return row


def _motoboy_user(motoboy_id=10, user_id=1):
    return type(
        "MotoboyUser",
        (),
        {
            "id": user_id,
            "role": 4,
            "sub_base": "base-a",
            "motoboy_id": motoboy_id,
            "conferencia_saida_habilitada": True,
        },
    )()


def _staff_user(user_id=99, motoboy_id=None):
    return type(
        "StaffUser",
        (),
        {
            "id": user_id,
            "role": 1,
            "sub_base": "base-a",
            "motoboy_id": motoboy_id,
            "username": "admin",
        },
    )()


def _rota_ativa(db, motoboy_id, ordem, *, parada=0):
    rota = _upsert_rota_preparando(
        db,
        motoboy_id=motoboy_id,
        sub_base="base-a",
        ref_date=_hoje_operacional(),
        ordem=ordem,
        polyline_encoded="abc",
        geometry_provider="osrm",
    )
    rotas_iniciar(RotasIniciarBody(ordem=ordem), db, _motoboy_user(motoboy_id))
    db.refresh(rota)
    rota.parada_atual = parada
    db.commit()
    db.refresh(rota)
    return rota


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_gate_cria_pendencia_sem_trocar_posse(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T1")
    b = _saida(db, "T2")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])

    assert pacote_em_rota_ativa(db, motoboy_id=10, id_saida=int(a.id_saida), sub_base="base-a")

    with pytest.raises(HTTPException) as err:
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    assert err.value.status_code == 409
    assert err.value.detail["code"] == CODE_AGUARDANDO
    assert "motoboy_origem_nome" in err.value.detail
    assert "motoboy_destino_nome" in err.value.detail
    assert err.value.detail["motoboy_origem_nome"]
    assert err.value.detail["motoboy_destino_nome"]
    msg = str(err.value.detail["message"]).lower()
    assert ("está com" in msg) or ("em entrega com" in msg)
    db.refresh(a)
    assert a.motoboy_id == 10
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    assert pend is not None
    assert pend.status == STATUS_PENDENTE
    assert int(pend.motoboy_destino_id) == 11


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
@patch("saida_transferencia_service.notificar_atribuicao_pacote")
def test_aceitar_remove_da_rota_e_troca_titular(mock_notif, mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T3")
    b = _saida(db, "T4")
    rota = _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])

    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=99,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    assert pend is not None

    result = aceitar_transferencia(
        db,
        transferencia_id=int(pend.id),
        motoboy_id=10,
        sub_base="base-a",
        user_id=1,
    )
    assert result["status"] == STATUS_ACEITA
    db.refresh(a)
    db.refresh(rota)
    assert a.motoboy_id == 11
    ordem = (
        __import__("json").loads(rota.ordem_json)
        if isinstance(rota.ordem_json, str)
        else rota.ordem_json
    )
    assert int(a.id_saida) not in [int(x) for x in ordem]
    assert int(b.id_saida) in [int(x) for x in ordem]


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_recusar_mantem_posse_e_rota(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T5")
    b = _saida(db, "T6")
    rota = _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=99, solicitante_role=1
        )
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    recusar_transferencia(
        db,
        transferencia_id=int(pend.id),
        motoboy_id=10,
        sub_base="base-a",
        user_id=1,
    )
    db.refresh(a)
    db.refresh(rota)
    assert a.motoboy_id == 10
    ordem = (
        __import__("json").loads(rota.ordem_json)
        if isinstance(rota.ordem_json, str)
        else rota.ordem_json
    )
    assert int(a.id_saida) in [int(x) for x in ordem]
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None
    db.refresh(pend)
    assert pend.status == STATUS_RECUSADA


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_cancelar_por_staff(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T7")
    b = _saida(db, "T8")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=99, solicitante_role=1
        )
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    cancelar_transferencia(
        db,
        transferencia_id=int(pend.id),
        sub_base="base-a",
        user=_staff_user(),
        is_staff=True,
    )
    db.refresh(pend)
    assert pend.status == STATUS_CANCELADA
    assert a.motoboy_id == 10


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_substituir_pendencia(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T9")
    b = _saida(db, "T10")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=2, solicitante_role=1
        )
    pend1 = pendencia_ativa_da_saida(db, int(a.id_saida))
    tid = int(pend1.id)
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=99, solicitante_role=1
        )
    pend2 = pendencia_ativa_da_saida(db, int(a.id_saida))
    assert int(pend2.id) == tid
    assert int(pend2.solicitante_user_id) == 99


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_obsolecer_na_baixa(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T11")
    b = _saida(db, "T12")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=99, solicitante_role=1
        )
    n = obsolecer_pendencias_da_saida(db, id_saida=int(a.id_saida), user_id=1)
    db.commit()
    assert n == 1
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_preparando_sem_gate(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T13")
    b = _saida(db, "T14")
    _upsert_rota_preparando(
        db,
        motoboy_id=10,
        sub_base="base-a",
        ref_date=_hoje_operacional(),
        ordem=[int(a.id_saida), int(b.id_saida)],
    )
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_role=1,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_assumir_com_rota_ativa_aguarda(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T15")
    b = _saida(db, "T16")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException) as err:
        assumir_entrega(int(a.id_saida), db, _motoboy_user(11, user_id=2))
    assert err.value.status_code == 409
    assert err.value.detail["code"] == CODE_AGUARDANDO
    db.refresh(a)
    assert a.motoboy_id == 10


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_segundo_aceite_ja_resolvida(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T17")
    b = _saida(db, "T18")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db, saida=a, sub_base="base-a", motoboy_destino_id=11, solicitante_user_id=99, solicitante_role=1
        )
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    recusar_transferencia(
        db, transferencia_id=int(pend.id), motoboy_id=10, sub_base="base-a", user_id=1
    )
    with pytest.raises(HTTPException) as err:
        aceitar_transferencia(
            db,
            transferencia_id=int(pend.id),
            motoboy_id=10,
            sub_base="base-a",
            user_id=1,
        )
    assert err.value.detail["code"] == CODE_JA_RESOLVIDA


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_otimizar_persiste_sufixo_rota_ativa(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "T19")
    b = _saida(db, "T20")
    c = _saida(db, "T21")
    ordem = [int(a.id_saida), int(b.id_saida), int(c.id_saida)]
    rota = _rota_ativa(db, 10, ordem, parada=1)
    nova = [int(a.id_saida), int(c.id_saida), int(b.id_saida)]
    updated = _upsert_rota_preparando(
        db,
        motoboy_id=10,
        sub_base="base-a",
        ref_date=_hoje_operacional(),
        ordem=nova,
        polyline_encoded="xyz",
        geometry_provider="google",
    )
    db.refresh(updated)
    assert updated.status == "ativa"
    got = (
        __import__("json").loads(updated.ordem_json)
        if isinstance(updated.ordem_json, str)
        else updated.ordem_json
    )
    assert [int(x) for x in got] == nova
    assert updated.geometry_status == "valid"


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_staff_sem_rota_ativa_sem_gate(mock_res, mock_orig):
    """Staff sem rota ativa: sem aceite; atribuição imediata SAIU_PARA_ENTREGA."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "S1", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_role=1,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None
    assert status_apos_atribuicao_staff() == STATUS_SAIU


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_staff_rota_ativa_sem_gate_imediato(mock_res, mock_orig):
    """Staff + rota ativa: sem pendência (atribuição imediata no caller)."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "S2")
    b = _saida(db, "S3")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])

    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_role=1,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_staff_com_motoboy_id_residual_sem_gate(mock_res, mock_orig):
    """Role staff prevalece sobre solicitante_motoboy_id residual."""
    from saida_transferencia_service import _params_indicam_staff

    db = _sqlite()
    _base(db)
    assert (
        _params_indicam_staff(
            db,
            solicitante_motoboy_id=99,
            solicitante_user_id=99,
            solicitante_role=1,
        )
        is True
    )
    a = _saida(db, "SR1")
    b = _saida(db, "SR2")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_motoboy_id=99,
        solicitante_role=1,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service.notificar_atribuicao_pacote")
@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_assumir_staff_credita_operacional_e_sai_rota(mock_res, mock_orig, mock_notif):
    """Staff assume: reatribui ao Motoboy operacional e remove da rota do origem."""
    from models import MotoboySubBase, SaidaDetail
    from motoboy_operacional_service import ensure_motoboy_operacional

    db = _sqlite()
    _base(db)
    dialect = sqlite.dialect()
    engine = db.get_bind()
    with engine.begin() as conn:
        for table in (SaidaDetail.__table__, MotoboySubBase.__table__):
            ddl = str(CreateTable(table).compile(dialect=dialect))
            ddl = ddl.replace("::text", "").replace("::integer", "").replace("::boolean", "")
            ddl = "\n".join(linha for linha in ddl.splitlines() if "FOREIGN KEY" not in linha.upper())
            ddl = re.sub(r"(\w+)\s+BIGINT NOT NULL", r"\1 INTEGER PRIMARY KEY", ddl, count=1)
            ddl = re.sub(r",\s*PRIMARY KEY \([^)]+\)", "", ddl)
            ddl = re.sub(r",(\s*)\)", r"\1)", ddl)
            try:
                conn.exec_driver_sql(ddl)
            except Exception:
                pass

    staff_user_row = User(
        id=99,
        password_hash="x",
        username="admin",
        contato="11988888888",
        status=True,
        role=1,
        sub_base="base-a",
        must_change_password=False,
    )
    db.add(staff_user_row)
    db.flush()
    mb_op = ensure_motoboy_operacional(db, user=staff_user_row, sub_base="base-a")
    db.commit()
    operacional_id = int(mb_op.id_motoboy)

    a = _saida(db, "AS1")
    b = _saida(db, "AS2")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    db.add(
        SaidaDetail(
            id_saida=int(a.id_saida),
            status=a.status,
            id_entregador=10,
            tentativa=1,
        )
    )
    db.commit()

    with patch("mobile_entregas_routes.registrar_log_leitura_critico"):
        with patch("mobile_entregas_routes._garantir_cobranca_owner_saida"):
            with patch("rota_carga_aviso_service.avisar_mudanca_carga_rota"):
                with patch("saida_transferencia_service.notificar_atribuicao_pacote"):
                    with patch("saida_transferencia_service.obsolecer_pendencias_da_saida"):
                        out = assumir_entrega(
                            int(a.id_saida),
                            db,
                            _staff_user(99, motoboy_id=operacional_id),
                        )

    assert out.get("staff") is True
    assert int(out.get("motoboy_id")) == operacional_id
    db.refresh(a)
    assert int(a.motoboy_id) == operacional_id
    assert pacote_em_rota_ativa(db, motoboy_id=10, id_saida=int(a.id_saida), sub_base="base-a") is None
    detail = db.scalar(
        select(SaidaDetail)
        .where(SaidaDetail.id_saida == int(a.id_saida))
        .order_by(SaidaDetail.id_detail.desc())
        .limit(1)
    )
    assert detail is not None
    assert int(detail.id_entregador or 0) == operacional_id


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_motoboy_saiu_sem_rota_exige_aceite(mock_res, mock_orig):
    """Motoboy↔motoboy com SAIU_PARA_ENTREGA sem rota ativa → 409."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "M1", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    with pytest.raises(HTTPException) as err:
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    assert err.value.status_code == 409
    assert err.value.detail["code"] == CODE_AGUARDANDO
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    assert pend is not None
    assert pend.rota_id is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_motoboy_aguardando_sem_rota_sem_gate(mock_res, mock_orig):
    """Motoboy + só AGUARDANDO sem rota ativa: sem aceite (como hoje)."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "M2", status="AGUARDANDO_CONFIRMACAO_SAIDA", motoboy_id=10)
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=2,
        solicitante_motoboy_id=11,
        solicitante_role=4,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_staff_imediato_obsolece_pendencia_motoboy(mock_res, mock_orig):
    """Staff imediato deve invalidar pendência motoboy↔motoboy prévia."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "S4", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    with pytest.raises(HTTPException):
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is not None
    # Staff sem rota: gate False; caller obsolece antes da troca.
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_role=1,
    )
    assert gated is False
    n = obsolecer_pendencias_da_saida(db, id_saida=int(a.id_saida), user_id=99)
    db.commit()
    assert n == 1
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
@patch("saida_transferencia_service.notificar_atribuicao_pacote")
def test_motoboy_aceite_saiu_sem_rota_segue_flag(mock_notif, mock_res, mock_orig):
    """Após aceite motoboy sem rota, aplica regra da flag (AGUARDANDO + sessão)."""
    db = _sqlite()
    _base(db)
    owner = db.get(Owner, 1)
    owner.confirmacao_saida_sessoes_habilitada = True
    db.commit()
    a = _saida(db, "M3", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    with pytest.raises(HTTPException):
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    pend = pendencia_ativa_da_saida(db, int(a.id_saida))
    result = aceitar_transferencia(
        db,
        transferencia_id=int(pend.id),
        motoboy_id=10,
        sub_base="base-a",
        user_id=1,
    )
    assert result["status"] == STATUS_ACEITA
    db.refresh(a)
    assert a.motoboy_id == 11
    assert a.status == "AGUARDANDO_CONFIRMACAO_SAIDA"
    itens = list(
        db.scalars(
            select(SaidaSessaoItem).where(
                SaidaSessaoItem.id_saida == int(a.id_saida),
                SaidaSessaoItem.ativo_operacional.is_(True),
            )
        ).all()
    )
    assert len(itens) == 1
    # Destino é o solicitante: push de pacote atribuído é omitido (evita duplicar
    # com transferencia_resolvida / aviso de carga). Mantém AGUARDANDO+sessão.
    assert mock_notif.call_count == 0


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_motoboy_em_rota_sem_rota_ativa_exige_aceite(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "M4", status="EM_ROTA", motoboy_id=10)
    with pytest.raises(HTTPException) as err:
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    assert err.value.detail["code"] == CODE_AGUARDANDO
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is not None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_user_id_invalido_nao_assume_staff(mock_res, mock_orig):
    """user_id inexistente sem role → não assume staff (gate motoboy em SAIU)."""
    from saida_transferencia_service import _params_indicam_staff

    db = _sqlite()
    _base(db)
    assert (
        _params_indicam_staff(
            db,
            solicitante_motoboy_id=None,
            solicitante_user_id=99999,
        )
        is False
    )
    a = _saida(db, "X1", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    with pytest.raises(HTTPException) as err:
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=99999,
        )
    assert err.value.detail["code"] == CODE_AGUARDANDO


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_obsolecer_grava_historico(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    a = _saida(db, "H1")
    b = _saida(db, "H2")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException):
        solicitar_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=99,
            solicitante_role=1,
        )
    n = obsolecer_pendencias_da_saida(db, id_saida=int(a.id_saida), user_id=99)
    db.commit()
    assert n == 1
    hist = list(
        db.scalars(
            select(SaidaHistorico).where(
                SaidaHistorico.id_saida == int(a.id_saida),
                SaidaHistorico.evento == "transferencia_obsoleta",
            )
        ).all()
    )
    assert len(hist) == 1


def test_push_pedido_transferencia_formato():
    """Pedido de transferência: '{label} — {autor} pediu a transferência'."""
    db = _sqlite()
    _base(db)
    a = _saida(db, "P1")
    b = _saida(db, "P2")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])

    with patch("push_notification_service.send_to_motoboy") as mock_send:
        with pytest.raises(HTTPException):
            solicitar_reatribuicao(
                db,
                saida=a,
                sub_base="base-a",
                motoboy_destino_id=11,
                solicitante_user_id=2,
                solicitante_motoboy_id=11,
                solicitante_role=4,
            )
    assert mock_send.called
    body = mock_send.call_args.kwargs.get("body") or ""
    assert "pediu a transferência" in body
    assert "P1" in body
    data = mock_send.call_args.kwargs.get("data") or {}
    assert data.get("acao") == "pediu_transferencia"
    assert data.get("autor")


def _desligar_aceite(db):
    owner = db.get(Owner, 1)
    owner.transferencia_aceite_origem_habilitada = False
    db.commit()


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_padrao_desligado_motoboy_saiu_sem_pendencia(mock_res, mock_orig):
    """Padrão da base: motoboy assume na hora, mesmo com SAIU e rota ativa."""
    db = _sqlite()
    _base(db)
    _desligar_aceite(db)
    a = _saida(db, "D1", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    b = _saida(db, "D2", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])

    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=2,
        solicitante_motoboy_id=11,
        solicitante_role=4,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None
    mock_orig.assert_not_called()


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_padrao_desligado_staff_continua_imediato(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    _desligar_aceite(db)
    a = _saida(db, "D3", status="EM_ROTA", motoboy_id=10)
    gated = tentar_gate_reatribuicao(
        db,
        saida=a,
        sub_base="base-a",
        motoboy_destino_id=11,
        solicitante_user_id=99,
        solicitante_role=1,
    )
    assert gated is False
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_flag_ligada_mantem_aceite_em_rota(mock_res, mock_orig):
    db = _sqlite()
    _base(db)
    owner = db.get(Owner, 1)
    assert bool(owner.transferencia_aceite_origem_habilitada) is True
    a = _saida(db, "D4")
    b = _saida(db, "D5")
    _rota_ativa(db, 10, [int(a.id_saida), int(b.id_saida)])
    with pytest.raises(HTTPException) as err:
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    assert err.value.status_code == 409
    assert err.value.detail["code"] == CODE_AGUARDANDO
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is not None


@patch("saida_transferencia_service._push_origem")
@patch("saida_transferencia_service._push_resolucao")
def test_obsolecer_sub_base_nao_mexe_outra_base(mock_res, mock_orig):
    from saida_transferencia_service import obsolecer_pendencias_da_sub_base

    db = _sqlite()
    _base(db)
    a = _saida(db, "D6", status="SAIU_PARA_ENTREGA", motoboy_id=10)
    with pytest.raises(HTTPException):
        tentar_gate_reatribuicao(
            db,
            saida=a,
            sub_base="base-a",
            motoboy_destino_id=11,
            solicitante_user_id=2,
            solicitante_motoboy_id=11,
            solicitante_role=4,
        )
    pend_a = pendencia_ativa_da_saida(db, int(a.id_saida))
    assert pend_a is not None

    db.add(
        Owner(
            id_owner=2,
            email="b@b.c",
            username="base-b",
            valor=0,
            sub_base="base-b",
            ativo=True,
            transferencia_aceite_origem_habilitada=True,
        )
    )
    _pessoa(db, 3, "opb", 20, "base-b")
    _pessoa(db, 4, "opb2", 21, "base-b")
    outra = Saida(
        sub_base="base-b",
        username="opb",
        entregador="Bia",
        motoboy_id=20,
        codigo="D7",
        servico="Shopee",
        status="SAIU_PARA_ENTREGA",
        data=_hoje_operacional(),
        timestamp=datetime.utcnow(),
    )
    db.add(outra)
    db.flush()
    with pytest.raises(HTTPException):
        tentar_gate_reatribuicao(
            db,
            saida=outra,
            sub_base="base-b",
            motoboy_destino_id=21,
            solicitante_user_id=4,
            solicitante_motoboy_id=21,
            solicitante_role=4,
        )
    pend_b = pendencia_ativa_da_saida(db, int(outra.id_saida))
    assert pend_b is not None

    n = obsolecer_pendencias_da_sub_base(db, sub_base="base-a", user_id=1)
    db.commit()
    assert n == 1
    assert pendencia_ativa_da_saida(db, int(a.id_saida)) is None
    ainda = pendencia_ativa_da_saida(db, int(outra.id_saida))
    assert ainda is not None
    assert ainda.status == STATUS_PENDENTE
    assert ainda.sub_base == "base-b"

    avisados = {
        (call.kwargs.get("motoboy_id"), call.kwargs.get("tipo"), call.kwargs.get("transferencia_id"))
        for call in mock_res.call_args_list
    }
    assert (10, "transferencia_resolvida", int(pend_a.id)) in avisados
    assert (11, "transferencia_recusada", int(pend_a.id)) in avisados
    assert all(item[2] != int(pend_b.id) for item in avisados)

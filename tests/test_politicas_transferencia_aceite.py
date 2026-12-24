"""Políticas gerais: aceite de transferência entre motoboys, padrão desligado."""
from __future__ import annotations

import os
import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from sqlalchemy import create_engine
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from models import Owner, Saida, SaidaHistorico, SaidaTransferenciaPendente, User
from politicas_routes import OperacaoPoliticasPatch, PoliticasPatch, _owner_to_out, get_politicas, patch_politicas
from saida_transferencia_service import STATUS_PENDENTE, pendencia_ativa_da_saida


def _sqlite():
    engine = create_engine("sqlite://")
    dialect = sqlite.dialect()
    tabelas = [
        User.__table__,
        Owner.__table__,
        Saida.__table__,
        SaidaHistorico.__table__,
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


def _owner(db, *, sub_base="base-a", aceite=False, id_owner=1):
    row = Owner(
        id_owner=id_owner,
        email=f"{sub_base}@b.c",
        username=sub_base,
        valor=0,
        sub_base=sub_base,
        ativo=True,
        ignorar_coleta=False,
        modo_operacao="codigo",
        transferencia_aceite_origem_habilitada=aceite,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_owner_to_out_padrao_desligado():
    owner = SimpleNamespace(
        ignorar_coleta=False,
        modo_operacao="codigo",
        sub_base="base-a",
    )
    out = _owner_to_out(owner)
    assert out.operacao.transferencia_aceite_origem_habilitada is False

    owner.transferencia_aceite_origem_habilitada = True
    out2 = _owner_to_out(owner)
    assert out2.operacao.transferencia_aceite_origem_habilitada is True


@patch("politicas_routes.bump_motoboys_claims_version_for_sub_base")
@patch("politicas_routes.list_prefixos_ativos", return_value=[])
@patch(
    "politicas_routes.listar_cobertura_estruturada",
    return_value={"regioes": [], "modo": "ilimitado", "prefixos_sem_regiao": []},
)
def test_get_e_patch_ligam_e_desligam_aceite(mock_cob, mock_pref, mock_bump):
    db = _sqlite()
    _owner(db, aceite=False)
    admin = SimpleNamespace(id=9, role=1, sub_base="base-a")

    got = get_politicas(db, admin)
    assert got.operacao.transferencia_aceite_origem_habilitada is False

    ligado = patch_politicas(
        PoliticasPatch(operacao=OperacaoPoliticasPatch(transferencia_aceite_origem_habilitada=True)),
        db,
        admin,
    )
    assert ligado.operacao.transferencia_aceite_origem_habilitada is True
    assert get_politicas(db, admin).operacao.transferencia_aceite_origem_habilitada is True

    desligado = patch_politicas(
        PoliticasPatch(operacao=OperacaoPoliticasPatch(transferencia_aceite_origem_habilitada=False)),
        db,
        admin,
    )
    assert desligado.operacao.transferencia_aceite_origem_habilitada is False


@patch("politicas_routes.bump_motoboys_claims_version_for_sub_base")
@patch("politicas_routes.list_prefixos_ativos", return_value=[])
@patch(
    "politicas_routes.listar_cobertura_estruturada",
    return_value={"regioes": [], "modo": "ilimitado", "prefixos_sem_regiao": []},
)
def test_desligar_obsoleta_pendencias_so_da_sub_base(mock_cob, mock_pref, mock_bump):
    db = _sqlite()
    _owner(db, sub_base="base-a", aceite=True, id_owner=1)
    _owner(db, sub_base="base-b", aceite=True, id_owner=2)

    saida_a = Saida(
        sub_base="base-a",
        username="op",
        codigo="PA",
        status="SAIU_PARA_ENTREGA",
        motoboy_id=10,
        timestamp=datetime.utcnow(),
    )
    saida_b = Saida(
        sub_base="base-b",
        username="opb",
        codigo="PB",
        status="SAIU_PARA_ENTREGA",
        motoboy_id=20,
        timestamp=datetime.utcnow(),
    )
    db.add_all([saida_a, saida_b])
    db.flush()
    db.add(
        SaidaTransferenciaPendente(
            id_saida=int(saida_a.id_saida),
            sub_base="base-a",
            motoboy_origem_id=10,
            motoboy_destino_id=11,
            status=STATUS_PENDENTE,
            criada_em=datetime.utcnow(),
        )
    )
    db.add(
        SaidaTransferenciaPendente(
            id_saida=int(saida_b.id_saida),
            sub_base="base-b",
            motoboy_origem_id=20,
            motoboy_destino_id=21,
            status=STATUS_PENDENTE,
            criada_em=datetime.utcnow(),
        )
    )
    db.commit()

    admin = SimpleNamespace(id=9, role=1, sub_base="base-a")
    patch_politicas(
        PoliticasPatch(operacao=OperacaoPoliticasPatch(transferencia_aceite_origem_habilitada=False)),
        db,
        admin,
    )

    assert pendencia_ativa_da_saida(db, int(saida_a.id_saida)) is None
    outra = pendencia_ativa_da_saida(db, int(saida_b.id_saida))
    assert outra is not None
    assert outra.sub_base == "base-b"
    owner_b = db.get(Owner, 2)
    assert bool(owner_b.transferencia_aceite_origem_habilitada) is True

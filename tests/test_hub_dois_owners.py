import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from db import Base
from hub_copia import (
    STATUS_RECEBIDO_TRANSPORTADORA,
    comprovante_entrega_presente,
    copiar_envio_para_tenant,
    localizar_envio_unico,
    regra_dois_owners_ativa,
    transferir_para_sub_base,
)
from hub_flags import hub_dois_owners_enabled
from hub_models import HubScanAudit, HubShipment, HubSubBaseVinculo, IntegrationAccount
from hub_ownership import checar_propriedade_bipagem
from hub_routes import _require_root
from models import Owner, Saida, SaidaDetail, SaidaHistorico
from pedido_sincronizado import sql_sincronizado_nao_coletado
from saida_operacional_pure import rotulo_situacao
from saida_prerequisito import avaliar_prerequisito_saida
from leitura_remocao_service import normalizar_status_saida


class _User:
    def __init__(self, role):
        self.role = role
        self.sub_base = "base-a"


def _db_shipments(rows):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[IntegrationAccount.__table__, HubShipment.__table__])
    db = Session(engine)
    db.add(
        IntegrationAccount(
            id=1,
            provider="mercado_livre",
            external_account_id="seller-1",
        )
    )
    db.flush()
    for item in rows:
        db.add(
            HubShipment(
                id=item["id"],
                provider="mercado_livre",
                account_id=1,
                external_shipment_id=item["ext"],
                tracking_code=item["codigo"],
            )
        )
    db.commit()
    return db


def test_flags_dois_owners_nascem_desligadas(monkeypatch):
    monkeypatch.delenv("HUB_SYNC_ENABLED", raising=False)
    monkeypatch.delenv("HUB_DISTRIBUTION_ENABLED", raising=False)
    assert hub_dois_owners_enabled() is False
    assert regra_dois_owners_ativa() is False


def test_copia_so_com_sync_e_distribuicao(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "false")
    assert hub_dois_owners_enabled() is False
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    assert hub_dois_owners_enabled() is True


def test_codigo_unico_localiza(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    db = _db_shipments([{"id": 9, "codigo": "BR123COMPLETO", "ext": "99"}])
    ship = localizar_envio_unico(db, "BR123COMPLETO")
    assert ship is not None
    assert int(ship.id) == 9


def test_codigo_ambiguo_nao_copia(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    db = _db_shipments(
        [
            {"id": 1, "codigo": "BRDUP", "ext": "1"},
            {"id": 2, "codigo": "BRDUP", "ext": "2"},
        ]
    )
    assert localizar_envio_unico(db, "BRDUP") is None


def test_codigo_incompleto_nao_copia(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    db = _db_shipments([{"id": 9, "codigo": "BR123COMPLETO", "ext": "99"}])
    assert localizar_envio_unico(db, "BR123") is None


def test_flags_off_nao_localiza(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "false")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "false")
    db = _db_shipments([{"id": 9, "codigo": "BR123COMPLETO", "ext": "99"}])
    assert localizar_envio_unico(db, "BR123COMPLETO") is None


def test_dois_owners_nao_bloqueia_envio_unico(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    monkeypatch.setenv("HUB_ACCOUNTS_ENABLED", "true")
    db = _db_shipments([{"id": 9, "codigo": "BR123COMPLETO", "ext": "99"}])
    assert (
        checar_propriedade_bipagem(db, sub_base="coletora", codigo="BR123COMPLETO", saida_local=None)
        is None
    )


def test_prerequisito_recebido_libera_saida():
    assert (
        avaliar_prerequisito_saida(
            coleta_habilitada=True,
            entrada_habilitada=True,
            saida_existe=True,
            status_norm=STATUS_RECEBIDO_TRANSPORTADORA,
        )
        is None
    )


def test_labels_status_novos():
    assert rotulo_situacao("ENVIADO_SUB_BASE") == "Enviado à sub-base"
    assert rotulo_situacao("RECEBIDO_TRANSPORTADORA") == "Recebido da transportadora"
    assert normalizar_status_saida("enviado_sub_base") == "ENVIADO_SUB_BASE"
    assert normalizar_status_saida("recebido da transportadora") == "RECEBIDO_TRANSPORTADORA"


def test_root_pacote_admin_bloqueado():
    try:
        _require_root(_User(1))
        assert False
    except HTTPException as exc:
        assert exc.status_code == 403


def test_cobranca_copia_exige_movimento():
    sql = sql_sincronizado_nao_coletado()
    assert "hub_copia_envio" in sql
    assert "hub_transferencia_recebida" in sql
    assert "leitura_saida" in sql


def _criar_tabela(conn, model):
    cols = ", ".join(
        f"{c.name} INTEGER PRIMARY KEY" if c.primary_key else c.name for c in model.__table__.columns
    )
    conn.execute(text(f"CREATE TABLE {model.__table__.name} ({cols})"))


def _db_operacao(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        for model in (
            IntegrationAccount,
            HubShipment,
            HubScanAudit,
            HubSubBaseVinculo,
            Owner,
            Saida,
            SaidaDetail,
            SaidaHistorico,
        ):
            _criar_tabela(conn, model)
        conn.execute(text(
            "INSERT INTO integration_accounts (id, provider, external_account_id) "
            "VALUES (1, 'mercado_livre', 'seller-1')"
        ))
        conn.execute(text(
            "INSERT INTO hub_shipments (id, provider, account_id, external_shipment_id, tracking_code, dest_cep, owner_sub_base, id_saida) "
            "VALUES (9, 'mercado_livre', 1, '99', 'BR123COMPLETO', '01311000', 'transp', 1)"
        ))
        conn.execute(text(
            "INSERT INTO saidas (id_saida, timestamp, data, sub_base, codigo, servico, status, is_grande, avulso_criado_excepcional, hub_shipment_id) "
            "VALUES (1, '2026-12-30 10:00:00', '2026-12-30', 'transp', 'BR123COMPLETO', 'Mercado Livre', 'coletado', 0, 0, 9)"
        ))
        conn.execute(text(
            "INSERT INTO saidas_detail (id_saida, status, tentativa, dest_cep, dest_rua) "
            "VALUES (1, 'Coletado', 1, '01311000', 'Rua A')"
        ))
        conn.execute(text(
            "INSERT INTO hub_sub_base_vinculos (id, origem_sub_base, nome, dest_sub_base, token, status, cep_inicio, cep_fim) "
            "VALUES (1, 'transp', 'Coletora', 'coletora', 'tok-1', 'ativo', '01000000', '01999999')"
        ))
        conn.execute(text(
            "INSERT INTO owner (id_owner, email, username, valor, sub_base, ativo, ignorar_coleta, teste, tipo_owner, "
            "devolucao_sub_base_habilitada, entrada_obrigatoria_habilitada, conferencia_saida_habilitada, "
            "confirmacao_saida_sessoes_habilitada, bloquear_saida_sem_coleta, exigir_coleta_antes_da_entrada, "
            "default_pode_realizar_coleta, default_pode_realizar_entrada, default_pode_ler_saida, "
            "default_pode_digitar_codigo_manual, default_pode_lancar_avulso, default_pode_criar_avulso_coleta, "
            "default_pode_criar_avulso_saida, default_avulso_exige_foto, etiqueta_limite_diario_default, "
            "etiqueta_expiracao_dias, coleta_participantes_modo, ver_prova_entrega_coletora) "
            "VALUES (1, '', 'transp', 0, 'transp', 1, 0, 0, 'subbase', 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 1, 0, 1, 50, 30, 'n', 0)"
        ))
    return Session(engine)


def test_copia_uma_vez_e_segunda_leitura_reusa(monkeypatch):
    db = _db_operacao(monkeypatch)
    primeira = copiar_envio_para_tenant(
        db, sub_base="coletora", codigo="BR123COMPLETO", status_inicial=STATUS_RECEBIDO_TRANSPORTADORA
    )
    segunda = copiar_envio_para_tenant(
        db, sub_base="coletora", codigo="BR123COMPLETO", status_inicial=STATUS_RECEBIDO_TRANSPORTADORA
    )
    db.commit()
    assert primeira is not None
    assert segunda is not None
    assert primeira.id_saida == segunda.id_saida
    assert primeira.status == STATUS_RECEBIDO_TRANSPORTADORA
    linhas = list(db.scalars(select(Saida).where(Saida.sub_base == "coletora")).all())
    assert len(linhas) == 1
    origem = db.get(Saida, 1)
    assert origem is not None
    assert origem.sub_base == "transp"
    assert origem.status == "coletado"


def test_transferencia_cria_saida_da_coletora_uma_vez(monkeypatch):
    db = _db_operacao(monkeypatch)
    origem = db.get(Saida, 1)
    vinculo = db.get(HubSubBaseVinculo, 1)
    primeira = transferir_para_sub_base(db, saida_origem=origem, vinculo=vinculo)
    segunda = transferir_para_sub_base(db, saida_origem=origem, vinculo=vinculo)
    db.commit()
    assert primeira is not None
    assert segunda is not None
    assert primeira.id_saida == segunda.id_saida
    assert primeira.sub_base == "coletora"
    assert primeira.status == STATUS_RECEBIDO_TRANSPORTADORA
    assert db.get(Saida, 1).status == "coletado"
    assert db.get(Saida, 1).sub_base == "transp"


def test_transferencia_fora_da_cobertura_nao_cria(monkeypatch):
    db = _db_operacao(monkeypatch)
    vinculo = db.get(HubSubBaseVinculo, 1)
    vinculo.cep_inicio = "20000000"
    vinculo.cep_fim = "20999999"
    origem = db.get(Saida, 1)
    assert transferir_para_sub_base(db, saida_origem=origem, vinculo=vinculo) is None
    assert db.scalar(select(Saida).where(Saida.sub_base == "coletora")) is None


def test_flags_off_nao_copia_nem_transfere(monkeypatch):
    db = _db_operacao(monkeypatch)
    monkeypatch.setenv("HUB_SYNC_ENABLED", "false")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "false")
    assert copiar_envio_para_tenant(
        db, sub_base="coletora", codigo="BR123COMPLETO", status_inicial=STATUS_RECEBIDO_TRANSPORTADORA
    ) is None
    origem = db.get(Saida, 1)
    vinculo = db.get(HubSubBaseVinculo, 1)
    assert transferir_para_sub_base(db, saida_origem=origem, vinculo=vinculo) is None
    assert db.scalar(select(Saida).where(Saida.sub_base == "coletora")) is None


def test_foto_de_ocorrencia_nao_e_comprovante(monkeypatch):
    db = _db_operacao(monkeypatch)
    saida = db.get(Saida, 1)
    detail = db.scalar(select(SaidaDetail).where(SaidaDetail.id_saida == 1))
    detail.foto_url = "foto/ocorrencia.jpg"
    saida.status = "ausente"
    assert comprovante_entrega_presente(db, saida) is False
    saida.status = "entregue"
    assert comprovante_entrega_presente(db, saida) is True

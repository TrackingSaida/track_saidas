import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from hub_distribution import materializar_saida_ml, registrar_envio_ml_no_hub
from hub_flags import hub_distribution_enabled, hub_sync_enabled
from hub_models import HubShipment
from models import Saida


def _engine():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE integration_accounts ("
            "id INTEGER PRIMARY KEY, provider TEXT, external_account_id TEXT, "
            "nickname TEXT, status TEXT, origem_sub_base TEXT, last_sync_at TEXT, "
            "last_error TEXT, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_commercial_links ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, sub_base TEXT, id_base INTEGER, "
            "status TEXT, origem TEXT, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_coverage_ranges ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, link_id INTEGER, "
            "cep_inicio TEXT, cep_fim TEXT, ativo INTEGER, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE hub_shipments ("
            "id INTEGER PRIMARY KEY, provider TEXT, account_id INTEGER, "
            "external_shipment_id TEXT, external_order_id TEXT, tracking_code TEXT, "
            "dest_cep TEXT, dest_endereco TEXT, status_externo TEXT, "
            "distribution_status TEXT, owner_sub_base TEXT, id_saida INTEGER, "
            "payload_minimo TEXT, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE base ("
            "id_base INTEGER PRIMARY KEY, timestamp TEXT, base TEXT, sub_base TEXT, "
            "username TEXT, shopee NUMERIC, ml NUMERIC, avulso NUMERIC, ativo INTEGER, "
            "dias_coleta TEXT, agenda_coleta_confirmada INTEGER, periodo_fechamento TEXT, "
            "etiqueta_limite_diario INTEGER)"
        ))
        conn.execute(text(
            "CREATE TABLE saidas ("
            "id_saida INTEGER PRIMARY KEY, timestamp TEXT, data TEXT, sub_base TEXT, "
            "base TEXT, username TEXT, entregador_id INTEGER, entregador TEXT, "
            "motoboy_id INTEGER, data_hora_entrega TEXT, codigo TEXT, servico TEXT, "
            "status TEXT, id_coleta INTEGER, qr_payload_raw TEXT, ml_shipment_id INTEGER, "
            "hub_shipment_id INTEGER, ml_order_id INTEGER, ml_pack_id INTEGER, "
            "shopee_order_sn TEXT, data_venda TEXT, plataforma_cancelado_em TEXT, "
            "is_grande INTEGER, categoria_g_id INTEGER, categoria_g_atualizado_em TEXT, "
            "categoria_g_atualizado_por INTEGER, avulso_lote_id INTEGER, "
            "avulso_criado_excepcional INTEGER)"
        ))
        conn.execute(text(
            "CREATE TABLE saidas_detail ("
            "id_detail INTEGER PRIMARY KEY, id_saida INTEGER, id_entregador INTEGER, "
            "status TEXT, tentativa INTEGER, motivo_ocorrencia TEXT, "
            "observacao_ocorrencia TEXT, tipo_recebedor TEXT, nome_recebedor TEXT, "
            "tipo_documento TEXT, numero_documento TEXT, observacao_entrega TEXT, "
            "foto_url TEXT, dest_nome TEXT, dest_rua TEXT, dest_numero TEXT, "
            "dest_complemento TEXT, dest_bairro TEXT, dest_cidade TEXT, dest_estado TEXT, "
            "dest_cep TEXT, dest_contato TEXT, latitude NUMERIC, longitude NUMERIC, "
            "endereco_formatado TEXT, endereco_origem TEXT, coord_precision TEXT, "
            "geocode_source TEXT, geocode_score NUMERIC, geocoded_at TEXT, timestamp TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE saida_historico ("
            "id INTEGER PRIMARY KEY, id_saida INTEGER, evento TEXT, status_anterior TEXT, "
            "status_novo TEXT, motoboy_id_anterior INTEGER, motoboy_id_novo INTEGER, "
            "user_id INTEGER, timestamp TEXT, payload TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE cobertura_cep_prefixo ("
            "id INTEGER PRIMARY KEY, sub_base TEXT, prefixo TEXT, ativo INTEGER, "
            "id_regiao INTEGER, created_at TEXT)"
        ))
        conn.execute(text(
            "INSERT INTO integration_accounts "
            "(id, provider, external_account_id, status) "
            "VALUES (1, 'mercado_livre', '99', 'conectado')"
        ))
        conn.execute(text(
            "INSERT INTO integration_commercial_links "
            "(id, account_id, sub_base, id_base, status, origem) "
            "VALUES (1, 1, 'op-a', 10, 'ativo', 'oauth')"
        ))
        conn.execute(text(
            "INSERT INTO base (id_base, base, sub_base, ativo) "
            "VALUES (10, 'Seller A', 'op-a', 1)"
        ))
        conn.execute(text(
            "INSERT INTO saidas (id_saida, sub_base, codigo, servico, status, ml_shipment_id) "
            "VALUES (100, 'op-a', 'BR123', 'Mercado Livre', 'saiu', NULL)"
        ))
        conn.execute(text(
            "INSERT INTO saidas (id_saida, sub_base, codigo, servico, status, ml_shipment_id) "
            "VALUES (200, 'op-b', 'BR123', 'Mercado Livre', 'saiu', NULL)"
        ))
        conn.execute(text(
            "INSERT INTO hub_shipments ("
            "id, provider, account_id, external_shipment_id, tracking_code, dest_cep, "
            "distribution_status, owner_sub_base) "
            "VALUES (7, 'mercado_livre', 1, '555', 'BR123', '05000000', "
            "'pending_coverage', NULL)"
        ))
    return engine


def _session(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)()


def _envio():
    return {
        "shipment_id": 555,
        "codigo": "BR123",
        "order_ids": [1],
        "destinatario": {"cep": "05000000", "nome": "Cliente"},
    }


def test_flags_hub_nascem_desligadas(monkeypatch):
    monkeypatch.delenv("HUB_SYNC_ENABLED", raising=False)
    monkeypatch.delenv("HUB_DISTRIBUTION_ENABLED", raising=False)
    assert hub_sync_enabled() is False
    assert hub_distribution_enabled() is False


def test_materializar_reusa_saida_so_pelo_codigo(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    engine = _engine()
    db = _session(engine)
    try:
        shipment = db.get(HubShipment, 7)
        shipment.owner_sub_base = "op-a"
        shipment.distribution_status = "distributed"
        saida = db.get(Saida, 100)
        saida.ml_shipment_id = 555
        reused = materializar_saida_ml(db, shipment=shipment, envio=_envio())
        db.flush()
        ids = list(db.scalars(select(Saida.id_saida).where(Saida.sub_base == "op-a")).all())
        outra = db.get(Saida, 200)
        assert reused is not None
        assert reused.id_saida == 100
        assert ids == [100]
        assert saida.hub_shipment_id == 7
        assert shipment.id_saida == 100
        assert outra.hub_shipment_id is None
        assert outra.ml_shipment_id is None
    finally:
        db.close()


def test_sync_hub_saida_existente_nao_duplica(monkeypatch):
    monkeypatch.setenv("HUB_SYNC_ENABLED", "true")
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "true")
    engine = _engine()
    db = _session(engine)
    try:
        saida = db.get(Saida, 100)
        saida.ml_shipment_id = 555
        hub_row = registrar_envio_ml_no_hub(
            db, user_id_ml=99, envio=_envio(), user_id=1,
        )
        db.flush()
        ids = list(db.scalars(select(Saida.id_saida).where(Saida.codigo == "BR123")).all())
        assert hub_row is not None
        assert hub_row.owner_sub_base == "op-a"
        assert hub_row.id_saida == 100
        assert saida.hub_shipment_id == hub_row.id
        assert sorted(ids) == [100, 200]
        assert db.get(Saida, 200).hub_shipment_id is None
    finally:
        db.close()

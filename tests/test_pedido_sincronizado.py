import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("HUB_FLEX_STAGES_ENABLED", "false")

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from models import Saida
from pedido_sincronizado import (
    SQL_SINCRONIZADO_NAO_COLETADO,
    aguardando_coleta,
    sql_sincronizado_nao_coletado,
    sincronizado_nao_coletado,
)


def _db():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE saidas (id_saida INTEGER PRIMARY KEY, id_coleta INTEGER)"))
        conn.execute(text("CREATE TABLE saida_historico (id INTEGER PRIMARY KEY, id_saida INTEGER, evento TEXT)"))
        # 1: ML sincronizado nunca coletado; 2: Shopee sincronizado coletado;
        # 3: Shopee sincronizado nunca coletado; 4: pacote lido no scanner, sem coleta.
        conn.execute(text("INSERT INTO saidas VALUES (1, NULL), (2, 50), (3, NULL), (4, NULL)"))
        conn.execute(text(
            "INSERT INTO saida_historico (id_saida, evento) VALUES "
            "(1, 'ml_int_sync'), (2, 'shopee_int_sync'), (2, 'criado_coleta'), "
            "(3, 'shopee_int_sync'), (4, 'lido')"
        ))
        conn.execute(text("INSERT INTO saidas VALUES (5, NULL)"))
        conn.execute(text(
            "INSERT INTO saida_historico (id_saida, evento) VALUES "
            "(5, 'ml_int_sync'), (5, 'coleta_considerada_saida'), (5, 'lido')"
        ))
    return engine


def test_filtro_orm_flags_off_exige_coleta(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "false")
    with Session(_db()) as db:
        ids = db.scalars(select(Saida.id_saida).where(sincronizado_nao_coletado())).all()
        fora = db.scalars(select(Saida.id_saida).where(~sincronizado_nao_coletado())).all()
    assert sorted(ids) == [1, 3, 5]
    assert sorted(fora) == [2, 4]


def test_filtro_orm_flex_considera_movimento(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "true")
    with Session(_db()) as db:
        ids = db.scalars(select(Saida.id_saida).where(sincronizado_nao_coletado())).all()
        fora = db.scalars(select(Saida.id_saida).where(~sincronizado_nao_coletado())).all()
    assert sorted(ids) == [1, 3]
    assert sorted(fora) == [2, 4, 5]


def test_fragmento_sql_flags_off(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "false")
    sql = sql_sincronizado_nao_coletado()
    assert "ml_int_sync" in sql
    assert "hub_copia_envio" in sql
    with _db().connect() as conn:
        ids = conn.execute(text(f"SELECT s.id_saida FROM saidas s WHERE {sql}")).scalars().all()
    assert sorted(ids) == [1, 3, 5]


def test_fragmento_sql_flex(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "true")
    sql = sql_sincronizado_nao_coletado()
    with _db().connect() as conn:
        ids = conn.execute(text(f"SELECT s.id_saida FROM saidas s WHERE {sql}")).scalars().all()
    assert sorted(ids) == [1, 3]


def test_aguardando_coleta():
    assert aguardando_coleta(" Aguardando_Coleta ")
    assert not aguardando_coleta("coletado")
    assert not aguardando_coleta(None)


def test_apuracao_owner_exclui_sincronizado_nao_coletado(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "false")
    import owner_cobranca_service

    sql = str(owner_cobranca_service.sql_eventos_owner())
    assert "AND NOT " in sql
    assert "ml_int_sync" in sql
    assert "hub_copia_envio" in sql
    assert "coleta_considerada_saida" in sql

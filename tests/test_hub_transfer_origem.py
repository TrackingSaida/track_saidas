"""Transferência root do owner de origem de uma loja autenticada."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("HUB_CREDENTIALS_KEY", "chave-de-teste-hub")

from hub_accounts_service import PROVIDER_ML, PROVIDER_SHOPEE, backfill_shopee
from hub_models import (
    IntegrationAccount,
    IntegrationAuthEvent,
    IntegrationCommercialLink,
    IntegrationCoverageRange,
    IntegrationCredential,
)
from hub_routes import _require_root
from hub_transfer_service import transferir_origem_conta
from models import BasePreco, MLConexao, Owner, ShopeeToken

ROOT = Path(__file__).resolve().parents[1]


def _html_src() -> Path:
    aqui = Path(__file__).resolve()
    candidatos = []
    for parent in aqui.parents:
        candidatos.append(parent / "track_saidas_html" / "Master" / "src")
        candidatos.append(parent / ".worktrees" / "track_saidas_html-transferir-origem" / "Master" / "src")
        candidatos.append(parent.parent / "track_saidas_html-transferir-origem" / "Master" / "src")
    for candidate in candidatos:
        js = candidate / "assets" / "js" / "pages" / "tracking-central-integracoes.js"
        if js.is_file() and "Transferir owner de origem" in js.read_text(encoding="utf-8"):
            return candidate
    raise FileNotFoundError("tracking-central-integracoes.html")


class _User:
    def __init__(self, role):
        self.role = role
        self.id = 1


def _db() -> Session:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE owner ("
            "id_owner INTEGER PRIMARY KEY, email TEXT, username TEXT, valor NUMERIC, "
            "sub_base TEXT, contato TEXT, ativo INTEGER, ignorar_coleta INTEGER, "
            "modo_operacao TEXT, teste INTEGER, tipo_owner TEXT, clientes_modo TEXT, "
            "nome_fantasia TEXT, criado_em TEXT, devolucao_sub_base_habilitada INTEGER, "
            "entrada_obrigatoria_habilitada INTEGER, conferencia_saida_habilitada INTEGER, "
            "confirmacao_saida_sessoes_habilitada INTEGER, transferencia_aceite_origem_habilitada INTEGER, "
            "bloquear_saida_sem_coleta INTEGER, exigir_coleta_antes_da_entrada INTEGER, "
            "default_pode_realizar_coleta INTEGER, default_pode_realizar_entrada INTEGER, "
            "default_pode_ler_saida INTEGER, default_pode_digitar_codigo_manual INTEGER, "
            "default_pode_lancar_avulso INTEGER, default_pode_criar_avulso_coleta INTEGER, "
            "default_pode_criar_avulso_saida INTEGER, default_avulso_exige_foto INTEGER, "
            "logo_object_key TEXT, logo_filename TEXT, logo_content_type TEXT, logo_updated_at TEXT, "
            "slogan TEXT, etiqueta_limite_diario_default INTEGER, etiqueta_expiracao_dias INTEGER, "
            "pix_receber TEXT, pix_receber_tipo TEXT, coleta_participantes_modo TEXT, "
            "ver_prova_entrega_coletora INTEGER)"
        ))
        conn.execute(text(
            "CREATE TABLE base ("
            "id_base INTEGER PRIMARY KEY, timestamp TEXT, base TEXT, sub_base TEXT, username TEXT, "
            "shopee NUMERIC, ml NUMERIC, avulso NUMERIC, ativo INTEGER, dias_coleta TEXT, "
            "agenda_coleta_confirmada INTEGER, periodo_fechamento TEXT, etiqueta_limite_diario INTEGER, "
            "entrega_pedidos INTEGER, cobranca_seller INTEGER)"
        ))
        conn.execute(text(
            "CREATE TABLE ml_conexoes ("
            "id INTEGER PRIMARY KEY, sub_base TEXT, user_id_ml INTEGER, user_nickname_ml TEXT, "
            "id_base INTEGER, access_token TEXT, refresh_token TEXT, expires_at TEXT, "
            "criado_em TEXT, atualizado_em TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE shopee_tokens ("
            "id INTEGER PRIMARY KEY, shop_id INTEGER, main_account_id INTEGER, sub_base TEXT, "
            "shop_name TEXT, id_base INTEGER, access_token TEXT, refresh_token TEXT, "
            "expires_at TEXT, criado_em TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE seller_convite_uso ("
            "id INTEGER PRIMARY KEY, convite_id INTEGER, sub_base TEXT, id_base INTEGER, "
            "uso_token TEXT, oauth_state TEXT, retorno_origem TEXT, ip_origem TEXT, "
            "aceite_privacidade_em TEXT, cobertura_confirmada_em TEXT, ml_autorizado INTEGER, "
            "shopee_autorizado INTEGER, portal_criado INTEGER, cadastro_em TEXT, "
            "dados_pulado INTEGER, portal_pulado INTEGER, cep_informado TEXT, created_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE cobertura_cep_prefixo ("
            "id INTEGER PRIMARY KEY, sub_base TEXT, prefixo TEXT, ativo INTEGER, "
            "id_regiao INTEGER, created_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_accounts ("
            "id INTEGER PRIMARY KEY, provider TEXT, external_account_id TEXT, nickname TEXT, "
            "status TEXT, origem_sub_base TEXT, last_sync_at TEXT, last_error TEXT, "
            "created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_credentials ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, auth_type TEXT, access_token_enc TEXT, "
            "refresh_token_enc TEXT, expires_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_commercial_links ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, sub_base TEXT, id_base INTEGER, "
            "status TEXT, origem TEXT, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_coverage_ranges ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, link_id INTEGER, cep_inicio TEXT, "
            "cep_fim TEXT, ativo INTEGER, created_at TEXT, updated_at TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE integration_auth_events ("
            "id INTEGER PRIMARY KEY, account_id INTEGER, sub_base TEXT, evento TEXT, "
            "detalhe TEXT, user_id INTEGER, created_at TEXT)"
        ))
    return Session(engine)


_OWNER_IDS = {"TESTE": 1, "REAL": 2, "BASES": 3, "OUTRA": 4}


def _owner(db: Session, *, sub_base: str, sellers: bool = True, ativo: bool = True, teste: bool = False) -> Owner:
    owner = Owner(
        id_owner=_OWNER_IDS[sub_base],
        email=f"{sub_base.lower()}@ex.com",
        username=sub_base.lower(),
        sub_base=sub_base,
        ativo=ativo,
        teste=teste,
        tipo_owner="subbase",
        clientes_modo="sellers" if sellers else "bases",
    )
    db.add(owner)
    db.flush()
    return owner


def _conta_ml(db: Session, *, origem: str, nickname: str = "LOJAML") -> IntegrationAccount:
    account = IntegrationAccount(
        provider=PROVIDER_ML,
        external_account_id="1939",
        nickname=nickname,
        origem_sub_base=origem,
        status="conectado",
    )
    db.add(account)
    db.flush()
    agora = datetime.utcnow()
    db.add(
        MLConexao(
            sub_base=origem,
            user_id_ml=1939,
            user_nickname_ml=nickname,
            id_base=None,
            access_token="tok-ml",
            refresh_token="ref-ml",
            expires_at=agora + timedelta(hours=2),
        )
    )
    db.add(
        IntegrationCommercialLink(
            account_id=int(account.id),
            sub_base=origem,
            status="ativo",
            origem="oauth",
        )
    )
    db.flush()
    link = db.scalar(select(IntegrationCommercialLink).where(IntegrationCommercialLink.account_id == account.id))
    db.add(
        IntegrationCoverageRange(
            account_id=int(account.id),
            link_id=int(link.id),
            cep_inicio="01000000",
            cep_fim="01000999",
            ativo=True,
        )
    )
    db.commit()
    return account


@pytest.fixture(autouse=True)
def _sem_lock(monkeypatch):
    monkeypatch.setattr("hub_transfer_service.lock_conta", lambda db, account_id: None)
    monkeypatch.setattr("hub_coverage_service.lock_conta", lambda db, account_id: None)
    monkeypatch.setenv("HUB_DISTRIBUTION_ENABLED", "false")
    monkeypatch.setenv("HUB_CREDENTIALS_KEY", "chave-de-teste-hub")


def test_admin_nao_transfere():
    with pytest.raises(HTTPException) as exc:
        _require_root(_User(1))
    assert exc.value.status_code == 403


def test_transfere_ml_cria_cliente_com_nickname_e_tira_origem():
    db = _db()
    _owner(db, sub_base="TESTE", teste=True)
    _owner(db, sub_base="REAL")
    account = _conta_ml(db, origem="TESTE")
    origem_base = BasePreco(base="LOJAML", sub_base="TESTE", ativo=True)
    db.add(origem_base)
    db.flush()
    conexao = db.scalar(select(MLConexao).where(MLConexao.sub_base == "TESTE"))
    conexao.id_base = int(origem_base.id_base)
    db.commit()

    out = transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="REAL", user_id=1)
    assert out["ok"] is True
    assert out["origem_sub_base"] == "REAL"
    db.refresh(account)
    assert account.origem_sub_base == "REAL"
    assert db.scalar(select(MLConexao).where(MLConexao.sub_base == "TESTE", MLConexao.user_id_ml == 1939)) is None
    dest = db.scalar(select(MLConexao).where(MLConexao.sub_base == "REAL", MLConexao.user_id_ml == 1939))
    assert dest is not None
    assert dest.access_token == "tok-ml"
    assert dest.refresh_token == "ref-ml"
    cliente = db.scalar(select(BasePreco).where(BasePreco.sub_base == "REAL", BasePreco.id_base == dest.id_base))
    assert cliente is not None
    assert cliente.base == "LOJAML"
    origem_ainda = db.scalar(select(BasePreco).where(BasePreco.sub_base == "TESTE"))
    assert origem_ainda is not None
    link_origem = db.scalar(
        select(IntegrationCommercialLink).where(
            IntegrationCommercialLink.account_id == account.id,
            IntegrationCommercialLink.sub_base == "TESTE",
        )
    )
    assert link_origem.status == "inativo"
    faixas_origem = list(
        db.scalars(select(IntegrationCoverageRange).where(IntegrationCoverageRange.link_id == link_origem.id)).all()
    )
    assert faixas_origem and all(not f.ativo for f in faixas_origem)
    evento = db.scalar(select(IntegrationAuthEvent).where(IntegrationAuthEvent.evento == "origem_transferida"))
    assert evento is not None


def test_recusa_destino_sem_sellers_e_origem_igual():
    db = _db()
    _owner(db, sub_base="TESTE", teste=True)
    _owner(db, sub_base="BASES", sellers=False)
    account = _conta_ml(db, origem="TESTE")
    with pytest.raises(HTTPException) as igual:
        transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="TESTE")
    assert igual.value.status_code == 422
    with pytest.raises(HTTPException) as modo:
        transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="BASES")
    assert modo.value.status_code == 422
    assert db.scalar(select(MLConexao).where(MLConexao.sub_base == "TESTE")) is not None


def test_recusa_destino_inativo():
    db = _db()
    _owner(db, sub_base="TESTE", teste=True)
    _owner(db, sub_base="REAL", ativo=False)
    account = _conta_ml(db, origem="TESTE")
    with pytest.raises(HTTPException) as exc:
        transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="REAL")
    assert exc.value.status_code == 422
    assert db.scalar(select(MLConexao).where(MLConexao.sub_base == "TESTE")) is not None


def test_recusa_conflito_com_terceira_operacao():
    db = _db()
    _owner(db, sub_base="TESTE", teste=True)
    _owner(db, sub_base="REAL")
    _owner(db, sub_base="OUTRA")
    account = _conta_ml(db, origem="TESTE")
    agora = datetime.utcnow()
    db.add(
        MLConexao(
            sub_base="OUTRA",
            user_id_ml=1939,
            user_nickname_ml="LOJAML",
            access_token="tok-ml",
            refresh_token="ref-ml",
            expires_at=agora + timedelta(hours=2),
        )
    )
    db.commit()
    with pytest.raises(HTTPException) as exc:
        transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="REAL")
    assert exc.value.status_code == 409
    db.rollback()
    assert db.scalar(select(MLConexao).where(MLConexao.sub_base == "TESTE", MLConexao.user_id_ml == 1939)) is not None
    assert db.scalar(select(MLConexao).where(MLConexao.sub_base == "REAL", MLConexao.user_id_ml == 1939)) is None


def test_transfere_shopee_e_backfill():
    db = _db()
    _owner(db, sub_base="TESTE", teste=True)
    _owner(db, sub_base="REAL")
    db.add(
        ShopeeToken(
            shop_id=88,
            sub_base="TESTE",
            shop_name="LOJASHOP",
            access_token="tok-sh",
            refresh_token="ref-sh",
        )
    )
    db.commit()
    stats = backfill_shopee(db)
    assert stats["contas"] == 1
    account = db.scalar(
        select(IntegrationAccount).where(
            IntegrationAccount.provider == PROVIDER_SHOPEE,
            IntegrationAccount.external_account_id == "88",
        )
    )
    assert account is not None
    out = transferir_origem_conta(db, account_id=int(account.id), dest_sub_base="REAL")
    assert out["canal"] == "shopee"
    assert db.scalar(select(ShopeeToken).where(ShopeeToken.sub_base == "TESTE", ShopeeToken.shop_id == 88)) is None
    dest = db.scalar(select(ShopeeToken).where(ShopeeToken.sub_base == "REAL", ShopeeToken.shop_id == 88))
    assert dest is not None
    cliente = db.scalar(select(BasePreco).where(BasePreco.id_base == dest.id_base, BasePreco.sub_base == "REAL"))
    assert cliente.base == "LOJASHOP"


def test_central_e_clientes_expoem_transferencia_e_canais():
    html = (_html_src() / "tracking-central-integracoes.html").read_text(encoding="utf-8")
    js = (_html_src() / "assets" / "js" / "pages" / "tracking-central-integracoes.js").read_text(encoding="utf-8")
    base_html = (_html_src() / "tracking-base.html").read_text(encoding="utf-8")
    base_js = (_html_src() / "assets" / "js" / "pages" / "tracking-base.init.js").read_text(encoding="utf-8")
    onboard_html = (_html_src() / "onboarding-seller.html").read_text(encoding="utf-8")
    onboard_js = (_html_src() / "assets" / "js" / "pages" / "onboarding-seller.js").read_text(encoding="utf-8")
    rotas = (ROOT / "hub_routes.py").read_text(encoding="utf-8")
    base = (ROOT / "base.py").read_text(encoding="utf-8")
    assert "transferir" in rotas
    assert "backfill_shopee" in rotas
    assert "shopee_contas" in base
    assert "Transferir owner de origem" in js
    assert "/hub/root/contas/" in js and "/transferir" in js
    assert "tracking-central-integracoes.js?v=2" in html
    assert "assets/images/canais/mercado-livre.png" in base_js
    assert "assets/images/canais/shopee.png" in base_js
    assert "conviteSellerCanais" in base_html
    assert "tracking-base.init.js?v=19" in base_html
    assert "onboarding-seller.js?v=17" in onboard_html
    assert "assets/images/canais/mercado-livre.png" in onboard_html
    assert "canais_autenticados" in onboard_js
    assert "Ainda falta autenticar" in onboard_js
    assert "canal-logo-pendente" in onboard_js

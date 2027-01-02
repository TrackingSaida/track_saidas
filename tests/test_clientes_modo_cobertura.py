"""Modo de clientes, cadastro mínimo e cobertura entre owners."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from clientes_modo import (
    MSG_SOMENTE_SELLERS,
    clientes_modo_do_owner,
    exigir_owner_trabalha_sellers,
    exigir_staff_trabalha_sellers,
    normalizar_clientes_modo,
    owner_trabalha_com_sellers,
    require_owner_trabalha_sellers,
)
from fastapi import HTTPException
import pytest
from seller_minimo_service import coberturas_sobrepoem, nome_exibicao_seller


def test_tipo_base_trava_modo_sellers():
    assert normalizar_clientes_modo("bases", tipo_owner="base") == "sellers"
    owner = SimpleNamespace(tipo_owner="base", clientes_modo="bases")
    assert clientes_modo_do_owner(owner) == "sellers"
    assert owner_trabalha_com_sellers(owner)


def test_subbase_escolhe_modo_sem_mudar_tipo():
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    assert clientes_modo_do_owner(owner) == "ambos"
    assert owner_trabalha_com_sellers(owner)


def test_portal_segue_modo_clientes_e_nao_tipo_base():
    owner_ambos = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos", sub_base="SB1")
    owner_bases = SimpleNamespace(tipo_owner="subbase", clientes_modo="bases", sub_base="SB1")
    exigir_owner_trabalha_sellers(owner_ambos)
    with pytest.raises(HTTPException) as exc:
        exigir_owner_trabalha_sellers(owner_bases)
    assert exc.value.status_code == 403
    assert exc.value.detail == MSG_SOMENTE_SELLERS

    user = SimpleNamespace(role=1, sub_base="SB1")

    class _Db:
        def __init__(self, owner):
            self.owner = owner

        def scalar(self, _stmt):
            return self.owner

    assert require_owner_trabalha_sellers(_Db(owner_ambos), user) is owner_ambos
    with pytest.raises(HTTPException) as staff_exc:
        require_owner_trabalha_sellers(_Db(owner_bases), user)
    assert staff_exc.value.status_code == 403

    from pathlib import Path

    envio = (Path(__file__).resolve().parents[1] / "envio_proprio_service.py").read_text(encoding="utf-8")
    criar = envio.split("def criar_envio_proprio", 1)[1].split("def pdf_from_envio", 1)[0]
    depois_staff = criar.split('if origem_emissao == "staff":', 1)[1]
    bloco_staff, bloco_portal = depois_staff.split("else:", 1)
    assert "require_owner_tipo_base" in bloco_staff
    assert "exigir_owner_pode_emitir_portal(owner)" in bloco_portal
    assert 'tipo != "base"' not in bloco_portal


def test_staff_modo_bases_nao_usa_autenticacao():
    user = SimpleNamespace(role=1, sub_base="SB1")
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="bases", sub_base="SB1")

    class _Db:
        def scalar(self, _stmt):
            return owner

    with pytest.raises(HTTPException) as exc:
        exigir_staff_trabalha_sellers(_Db(), user)
    assert exc.value.status_code == 403
    assert exc.value.detail == MSG_SOMENTE_SELLERS


def test_root_passa_gate_sellers():
    user = SimpleNamespace(role=0, sub_base=None)
    exigir_staff_trabalha_sellers(SimpleNamespace(), user)


def test_nome_exibicao_usa_nickname_ou_id_do_canal():
    assert nome_exibicao_seller(SimpleNamespace(base=""), nickname="loja-ml") == "loja-ml"
    assert nome_exibicao_seller(None, canal="ml", canal_id=123) == "Mercado Livre 123"
    assert nome_exibicao_seller(None, canal="shopee", canal_id=99) == "Shopee 99"


def test_nome_operacional_minimo_usa_nickname_ou_id_do_canal():
    from seller_minimo_service import _nome_operacional_minimo

    assert _nome_operacional_minimo(nickname="loja-ml") == "loja-ml"
    assert _nome_operacional_minimo(canal="ml", canal_id=123) == "Mercado Livre 123"
    assert _nome_operacional_minimo(canal="shopee", canal_id=99) == "Shopee 99"


def test_callback_e_portal_recusam_cobertura_e_exigem_loja():
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    ml = (raiz / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (raiz / "shopee_routes.py").read_text(encoding="utf-8")
    convite = (raiz / "seller_convite_routes.py").read_text(encoding="utf-8")
    assert "cobertura_conflita_ml" in ml
    assert "onboarding_ctx is not None and sub_base_value and cobertura_conflita_ml" in ml
    assert "tracking-autenticacao.html?ml=erro&motivo=cobertura" not in ml
    assert "cobertura_conflita_shopee" in shopee
    assert "onboarding_ctx is not None and (sub_base_val or \"\") and cobertura_conflita_shopee" in shopee
    assert "tracking-autenticacao.html?shopee=erro&motivo=cobertura" not in shopee
    assert 'if not (sub_base_value or "").strip()' in ml
    assert 'if not (sub_base_val or "").strip()' in shopee
    assert "Confirme a área de cobertura desta operação para continuar." in convite
    assert "Autentique a loja antes de criar a senha do portal." in convite
    assert "_propagar_nome_base" in convite
    assert "return _uso_atual(db, convite)" not in convite
    politicas = (raiz / "politicas_routes.py").read_text(encoding="utf-8")
    assert "cobertura_atual_conflita_com_outras" in politicas
    ml_svc = (raiz / "ml_int_service.py").read_text(encoding="utf-8")
    bloco = ml_svc.split("def _resolve_conexao", 1)[1].split("def exchange_code_for_token", 1)[0]
    assert "Token de outro owner nunca entra." in bloco
    assert "MLConexao.sub_base == normalized_sub_base" in bloco
    assert ".filter(MLConexao.user_id_ml == user_id_ml)\n        .order_by" not in bloco


def test_uso_do_fluxo_nao_retoma_convite_sem_token():
    from seller_convite_routes import _uso_do_fluxo

    convite = type("C", (), {"tipo": "seller", "id": 1, "sub_base": "op-a"})()
    assert _uso_do_fluxo(None, convite, None) is None
    assert _uso_do_fluxo(None, convite, "") is None


def test_progresso_cadastro_nao_usa_apelido_do_canal():
    from seller_convite_routes import _progresso

    class _Db:
        def scalar(self, _stmt):
            return None

    convite = SimpleNamespace(tipo="autocadastro", id_base=None, sub_base="SB1")
    uso = SimpleNamespace(
        id_base=9,
        aceite_privacidade_em=True,
        cobertura_confirmada_em=True,
        ml_autorizado=True,
        shopee_autorizado=False,
        portal_criado=False,
    )
    base = SimpleNamespace(id_base=9, base="Mercado Livre 123")
    progresso = _progresso(_Db(), convite, uso, base=base, dados=None)
    assert progresso["cadastro"] is False
    assert progresso["ml"] is False


@patch("seller_minimo_service.list_prefixos_ativos")
def test_cobertura_ilimitada_sobrepoe_qualquer_area(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: [] if sub == "A" else ["010"]
    assert coberturas_sobrepoem(None, "A", "B") is True


@patch("seller_minimo_service.list_prefixos_ativos")
def test_cobertura_disjunta_nao_sobrepoe(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: ["010"] if sub == "A" else ["130"]
    assert coberturas_sobrepoem(None, "A", "B") is False


@patch("seller_minimo_service.list_prefixos_ativos")
def test_cobertura_cruzada_sobrepoe(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: ["010"] if sub == "A" else ["01"]
    assert coberturas_sobrepoem(None, "A", "B") is True


def test_bloqueadores_convite_mapa_portal_e_tokens():
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    convite = (raiz / "seller_convite_routes.py").read_text(encoding="utf-8")
    assert '"loja_ja_autenticada": bool(sessao and (locais["ml"] or locais["shopee"]))' in convite
    assert "Autentique a loja antes de completar o cadastro." in convite
    assert "owner_trabalha_com_sellers(owner)" in convite
    assert "exigir_owner_trabalha_sellers(owner)" in convite
    mapa = (raiz / "cobertura_mapa_routes.py").read_text(encoding="utf-8")
    assert mapa.count("cobertura_atual_conflita_com_outras") >= 2
    owner = (raiz / "owner_routes.py").read_text(encoding="utf-8")
    assert "Seller não encontrado nesta operação." in owner
    assert "BasePreco.sub_base == (owner.sub_base or \"\").strip()" in owner
    portal = (raiz / "seller_portal_routes.py").read_text(encoding="utf-8")
    assert portal.count("require_owner_trabalha_sellers") >= 4
    assert "require_owner_tipo_base" not in portal
    ml = (raiz / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (raiz / "shopee_routes.py").read_text(encoding="utf-8")
    oauth = (raiz / "seller_onboarding_oauth.py").read_text(encoding="utf-8")
    minimo = (raiz / "seller_minimo_service.py").read_text(encoding="utf-8")
    coletas = (raiz / "coletas.py").read_text(encoding="utf-8")
    sql = (raiz / "migrations" / "seller_clientes_modo.sql").read_text(encoding="utf-8")
    assert "replicar_tokens_ml" in ml
    assert "replicar_tokens_shopee" in shopee
    assert "def replicar_tokens_ml" in minimo
    assert oauth.count("db.rollback()") >= 2
    assert "payload.base = _nome_canonico_base" in coletas
    assert "ALTER TABLE base ALTER COLUMN base DROP NOT NULL" in sql
    assert "uq_shopee_tokens_shop_sub_base" in sql
    assert "DROP INDEX IF EXISTS" in sql
    portal_auth = (raiz / "seller_portal_auth.py").read_text(encoding="utf-8")
    assert "exigir_owner_trabalha_sellers" in portal_auth
    assert "tipo_owner" not in portal_auth


def test_nome_canonico_coleta_resolve_id():
    from coletas import _nome_canonico_base

    class _Db:
        def __init__(self, row):
            self.row = row

        def scalar(self, _stmt):
            return self.row

    row = SimpleNamespace(base="Loja X", id_base=12)
    assert _nome_canonico_base(_Db(row), "SB1", "Loja X") == "Loja X"
    assert _nome_canonico_base(_Db(SimpleNamespace(base="", id_base=12)), "SB1", "#12") == "Seller 12"

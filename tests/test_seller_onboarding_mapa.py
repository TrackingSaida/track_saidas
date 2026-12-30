"""Onboarding do seller e mapa de cobertura."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from cobertura_mapa_catalogo import catalogo_por_codigo, catalogo_regioes
from seller_convite_routes import (
    MENSAGEM_CONVITE_INVALIDO,
    CadastroSellerIn,
    senha_trivial,
    status_convite,
    validar_cadastro,
)
from seller_onboarding_oauth import OAUTH_STATE_PREFIX, eh_state_onboarding, novo_oauth_state
from fastapi import HTTPException
import pytest

CNPJ_OK = "11222333000181"


def test_catalogo_sp_grande_sp_prefixo_3_digitos():
    regioes = catalogo_regioes()
    assert regioes
    grupos = {r["grupo"] for r in regioes}
    assert grupos == {"capital", "grande_sp"}
    prefixos = []
    for r in regioes:
        assert r["salvavel"] is True
        assert r["prefixos"]
        for p in r["prefixos"]:
            assert len(p) == 3 and p.isdigit()
            prefixos.append(p)
    assert len(prefixos) == len(set(prefixos))
    assert catalogo_por_codigo("osasco")["nome"] == "Osasco"
    assert catalogo_por_codigo("inexistente") is None


def test_oauth_state_e_opaco_e_nao_parece_sub_base():
    state = novo_oauth_state()
    assert state.startswith(OAUTH_STATE_PREFIX)
    assert eh_state_onboarding(state)
    assert not eh_state_onboarding("minha-sub-base")
    assert " " not in state


def test_link_invalido_nao_expoe_tenant():
    owner = SimpleNamespace(ativo=True, tipo_owner="base")
    convite = SimpleNamespace(ativo=False, expira_em=datetime.utcnow() + timedelta(days=1), limite_usos=20)
    motivo = status_convite(convite, owner, 0)
    assert motivo == "invalido"
    assert "sub_base" not in MENSAGEM_CONVITE_INVALIDO[motivo]
    assert status_convite(None, owner, 0) == "invalido"


def test_owner_subbase_nao_usa_convite():
    owner = SimpleNamespace(ativo=True, tipo_owner="subbase", clientes_modo="bases")
    convite = SimpleNamespace(ativo=True, expira_em=datetime.utcnow() + timedelta(days=1), limite_usos=20)
    assert status_convite(convite, owner, 0) == "invalido"


def test_owner_subbase_modo_sellers_usa_convite():
    owner = SimpleNamespace(ativo=True, tipo_owner="subbase", clientes_modo="sellers")
    convite = SimpleNamespace(ativo=True, expira_em=datetime.utcnow() + timedelta(days=1), limite_usos=20)
    assert status_convite(convite, owner, 0) is None


def test_validar_cadastro_seller():
    body = CadastroSellerIn(
        nome="Loja Azul",
        cnpj=CNPJ_OK,
        cep="01310100",
        rua="Av Paulista",
        numero="1000",
        bairro="Bela Vista",
        cidade="São Paulo",
        estado="SP",
        aceite_privacidade=True,
    )
    dados = validar_cadastro(body)
    assert dados["cnpj"] == CNPJ_OK
    assert dados["cep"] == "01310100"


def test_validar_cadastro_minimo_sem_nome_cnpj_endereco():
    body = CadastroSellerIn()
    dados = validar_cadastro(body)
    assert dados["nome"] == ""
    assert dados["cnpj"] == ""
    assert dados["cep"] == ""


def test_validar_cadastro_recusa_cnpj_invalido():
    body = CadastroSellerIn(cnpj="00000000000000")
    with pytest.raises(HTTPException) as exc:
        validar_cadastro(body)
    assert exc.value.status_code == 422


def test_senha_portal_trivial():
    assert senha_trivial("12345678")
    assert not senha_trivial("PortalSeller9")


def test_politicas_recusa_cobertura_subbase():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "politicas_routes.py"
    texto = src.read_text(encoding="utf-8")
    assert "A cobertura só pode ser alterada quando a operação trabalha com sellers." in texto
    assert "owner_trabalha_com_sellers" in texto
    assert "altera_area" in texto


def test_uso_do_fluxo_autocadastro_nao_pega_ultimo_uso():
    from seller_convite_routes import _uso_do_fluxo

    convite = SimpleNamespace(tipo="autocadastro", id=1, sub_base="SB1")
    assert _uso_do_fluxo(SimpleNamespace(), convite, None) is None
    assert _uso_do_fluxo(SimpleNamespace(), convite, "") is None

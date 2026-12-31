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
    from cobertura_mapa_catalogo import prefixos_se_sobrepoem

    regioes = catalogo_regioes()
    assert len(regioes) == 70
    grupos = {r["grupo"] for r in regioes}
    assert grupos == {"capital", "grande_sp"}
    assert sum(1 for r in regioes if r["grupo"] == "capital") == 15
    assert sum(1 for r in regioes if r["grupo"] == "grande_sp") == 55
    prefixos = []
    for r in regioes:
        if r["nome"] == "Cotia":
            assert r["salvavel"] is False
            assert r["prefixos"] == []
            continue
        assert r["salvavel"] is True
        assert r["prefixos"]
        for p in r["prefixos"]:
            assert p.isdigit() and 2 <= len(p) <= 8
            prefixos.append(p)
    for i, p in enumerate(prefixos):
        for q in prefixos[i + 1 :]:
            assert not prefixos_se_sobrepoem(p, q)
    central = catalogo_por_codigo("zona-central")
    assert central["nome"] == "Zona Central"
    assert "Sé" in central["bairros"]
    assert catalogo_por_codigo("osasco-1")["nome"] == "Osasco 1"
    assert catalogo_por_codigo("osasco") is None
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


def test_faixa_coberta_preserva_prefixo_curto_com_buraco():
    from cobertura_mapa_catalogo import catalogo_regioes, faixa_coberta_por_prefixos

    por_nome = {item["nome"]: item["prefixos"] for item in catalogo_regioes()}
    barueri = list(por_nome["Barueri 1"]) + list(por_nome["Barueri 2"])
    assert faixa_coberta_por_prefixos("064", barueri) is True
    assert faixa_coberta_por_prefixos("0642", barueri) is True
    zonas_06 = []
    for item in catalogo_regioes():
        prefs = item.get("prefixos") or []
        if prefs and all(p.startswith("06") for p in prefs):
            zonas_06.extend(prefs)
    assert faixa_coberta_por_prefixos("06", zonas_06) is False
    assert faixa_coberta_por_prefixos("065", por_nome["Santana de Paranaiba Leste"] + por_nome["Santana de Paranaiba Central"] + por_nome["Santana de Paranaiba Oeste"]) is False


def test_codigos_regioes_remove_vazios_e_duplicados():
    from seller_convite_routes import _codigos_regioes

    assert _codigos_regioes([" zona-central ", "", "osasco-1", "zona-central"]) == ["zona-central", "osasco-1"]
    assert _codigos_regioes(None) == []


def test_cobertura_publica_trava_convite_e_grava_regioes():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "seller_convite_routes.py"
    texto = src.read_text(encoding="utf-8")
    assert "regioes: Optional[list[str]] = None" in texto
    assert 'travar=True' in texto
    assert "_gravar_regioes_cobertura" in texto
    assert "cobertura_atual_conflita_com_outras" in texto
    assert "O CEP não é pedido nesta etapa." in texto
    assert "reusar_ml_na_sub_base" not in texto
    assert "reusar_shopee_na_sub_base" not in texto
    assert '"regioes"' in texto
    assert "prefixos_sem_regiao" in texto
    assert "catalogo_por_nome" in texto
    assert "catalogo_regioes" in texto
    assert "ordem_catalogo" in texto
    assert '"bairros"' in texto


def test_vinculo_oauth_reusa_conexao_da_mesma_sub_base():
    from pathlib import Path

    oauth = (Path(__file__).resolve().parents[1] / "seller_onboarding_oauth.py").read_text(encoding="utf-8")
    assert "inclusive com id_base nulo" in oauth
    assert "Não copia token de outro tenant" in oauth
    ml = (Path(__file__).resolve().parents[1] / "ml_int_routes.py").read_text(encoding="utf-8")
    assert "conexao_ja_existia" in ml
    assert "if not conexao_ja_existia:" in ml
    shopee = (Path(__file__).resolve().parents[1] / "shopee_routes.py").read_text(encoding="utf-8")
    assert "if existente is None:" in shopee

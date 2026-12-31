"""Retorno do OAuth do onboarding, cobertura opcional e página de sucesso."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from seller_convite_routes import CadastroSellerIn, CoberturaConfirmIn, PortalSenhaIn, cadastro_progresso
from seller_minimo_service import nome_exibicao_seller, nome_placeholder_seller
from seller_onboarding_oauth import (
    OAUTH_STATE_PREFIX,
    eh_state_onboarding,
    nome_operacao_exibivel,
    url_onboarding,
    url_retorno_invalido,
    url_retorno_onboarding,
)
from seller_onboarding_oauth import OnboardingOAuth
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parents[2] / "track_saidas_html" / "Master" / "src"


def test_url_onboarding_inclui_uso_token():
    url = url_onboarding("tok123", uso_token="uso456", ml="ok")
    assert "c=tok123" in url
    assert "u=uso456" in url
    assert "ml=ok" in url
    assert "sc1." not in url


def test_url_retorno_usa_uso_token_do_contexto():
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(uso_token="uso-do-fluxo"),
        sub_base="MinhaBase",
        id_base=10,
        token="convite",
    )
    url = url_retorno_onboarding(ctx, ml="ok")
    assert "c=convite" in url
    assert "u=uso-do-fluxo" in url
    assert "ml=ok" in url


def test_state_onboarding_nao_e_nome_de_operacao():
    state = OAUTH_STATE_PREFIX + "nay5hUGI14P_pvTuFcZMbloU1lKyE"
    assert eh_state_onboarding(state)
    assert nome_operacao_exibivel(state) is None
    assert nome_operacao_exibivel("Rotevo Tecnologia") == "Rotevo Tecnologia"
    assert nome_operacao_exibivel("  ") is None


def test_callback_ml_valida_state_antes_de_trocar_code():
    texto = (ROOT / "ml_int_routes.py").read_text(encoding="utf-8")
    assert "url_retorno_onboarding" in texto
    assert "url_retorno_invalido" in texto
    assert "if eh_state_onboarding(state):" in texto
    assert "sub_base_value = onboarding_ctx.sub_base" in texto
    assert texto.find("if eh_state_onboarding(state):") < texto.find("exchange_code_for_token(code")


def test_callback_shopee_valida_state_antes_de_trocar_code():
    texto = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    assert "url_retorno_onboarding" in texto
    assert "url_retorno_invalido" in texto
    assert "if eh_state_onboarding(state):" in texto
    assert "sub_base_val = onboarding_ctx.sub_base" in texto
    assert texto.find("if eh_state_onboarding(state):") < texto.find('path = "/api/v2/auth/token/get"')


def test_retorno_invalido_preserva_convite_e_uso():
    uso = SimpleNamespace(convite_id=7, uso_token="uso-fluxo", sub_base="SB1")
    convite = SimpleNamespace(id=7, token="convite-fluxo", sub_base="SB1")

    class Db:
        def __init__(self):
            self.chamadas = 0

        def scalar(self, _stmt):
            self.chamadas += 1
            return uso if self.chamadas == 1 else None

        def get(self, _model, _pk):
            return convite

    url = url_retorno_invalido(Db(), OAUTH_STATE_PREFIX + "abc")
    assert "c=convite-fluxo" in url
    assert "u=uso-fluxo" in url
    assert "erro=link" in url
    assert "sc1." not in url


def test_cep_sozinho_nao_conclui_cadastro():
    uso = SimpleNamespace(cadastro_em=None, dados_pulado=False)
    so_cep = SimpleNamespace(
        cnpj="",
        cep="01310100",
        rua="",
        numero="",
        complemento="",
        bairro="",
        cidade="",
        estado="",
    )
    com_endereco = SimpleNamespace(
        cnpj="",
        cep="01310100",
        rua="Av Paulista",
        numero="",
        complemento="",
        bairro="",
        cidade="",
        estado="",
    )
    assert cadastro_progresso(uso, so_cep) is False
    assert cadastro_progresso(uso, com_endereco) is True
    assert cadastro_progresso(SimpleNamespace(cadastro_em="agora", dados_pulado=False), so_cep) is True
    assert cadastro_progresso(SimpleNamespace(cadastro_em=None, dados_pulado=True), None) is True


def test_pular_dados_e_portal_aceitam_flag():
    cadastro = CadastroSellerIn(pular=True, uso_token="abc")
    portal = PortalSenhaIn(pular=True, uso_token="abc")
    assert cadastro.pular is True
    assert portal.pular is True


def test_nome_placeholder_cede_ao_nickname():
    base = SimpleNamespace(base="Seller 42", id_base=42)
    assert nome_placeholder_seller(base) is True
    assert nome_exibicao_seller(base, nickname="loja-ml") == "loja-ml"


def test_cobertura_confirm_aceita_pular_e_cep():
    body = CoberturaConfirmIn(uso_token="abc", pular=True, cep="01310-100")
    assert body.pular is True
    assert body.cep == "01310-100"


def test_pagina_sucesso_nao_mostra_state_nem_decodifica_duas_vezes():
    html = (WEB / "autenticacao-sucesso.html").read_text(encoding="utf-8")
    assert 'nome.indexOf("sc1.") === 0' in html
    assert "decodeURIComponent(nomeFantasia" not in html
    assert "decodeURIComponent(subBase" not in html
    assert "decodeURIComponent(sellerName" not in html
    assert "nomeEl.textContent" in html


def test_wizard_tem_voltar_avancar_e_pular_cobertura():
    html = (WEB / "onboarding-seller.html").read_text(encoding="utf-8")
    js = (WEB / "assets" / "js" / "pages" / "onboarding-seller.js").read_text(encoding="utf-8")
    assert "Autentique pelo menos uma loja para a operação importar os pedidos." in html
    assert "Nome, CNPJ, endereço e preço podem ser preenchidos depois." not in html
    assert 'id="btnVoltarCobertura"' in html
    assert 'id="btnPularCobertura"' in html
    assert 'id="btnVoltarLoja"' in html
    assert 'id="btnIrDados"' in html
    assert "Avançar" in html
    assert 'id="btnVoltarDados"' in html
    assert 'id="btnVoltarPortal"' in html
    assert 'params.get("u")' in js
    assert "pular: !!pular" in js
    assert "limparUrlPublica" in js
    assert "pular: true" in js
    assert "ob-dados:" not in js
    assert "ob-portal:" not in js
    assert "Autentique pelo menos uma loja para continuar." in js
    assert "if (!token)" in js
    assert "Não foi possível concluir a autenticação da loja." in js
    assert 'onboarding-seller.js?v=7' in html

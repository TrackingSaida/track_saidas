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
    frontend_inicio_oauth,
    nome_operacao_exibivel,
    origem_inicio_oauth,
    origem_retorno_segura,
    url_onboarding,
    url_retorno_invalido,
    url_retorno_onboarding,
    url_sucesso_onboarding,
)
from seller_onboarding_oauth import OnboardingOAuth
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _web_src() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "track_saidas_html" / "Master" / "src"
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("track_saidas_html/Master/src")


WEB = _web_src()


def test_url_onboarding_inclui_uso_token():
    url = url_onboarding("tok123", uso_token="uso456", ml="ok")
    assert "c=tok123" in url
    assert "u=uso456" in url
    assert "ml=ok" in url
    assert "sc1." not in url


def test_url_retorno_usa_uso_token_do_contexto():
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(
            uso_token="uso-do-fluxo",
            retorno_origem="https://rotevo-web-homol.onrender.com",
        ),
        sub_base="MinhaBase",
        id_base=10,
        token="convite",
    )
    url = url_retorno_onboarding(ctx, ml="ok")
    assert url.startswith("https://rotevo-web-homol.onrender.com/onboarding-seller.html?")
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
    assert "url_sucesso_onboarding" in texto
    assert "url_retorno_onboarding" in texto
    assert "url_retorno_invalido" in texto
    assert "if eh_state_onboarding(state):" in texto
    assert "sub_base_value = onboarding_ctx.sub_base" in texto
    assert texto.find("if eh_state_onboarding(state):") < texto.find("exchange_code_for_token(code")


def test_callback_shopee_valida_state_antes_de_trocar_code():
    texto = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    assert "url_sucesso_onboarding" in texto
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


def test_origem_de_inicio_recusa_host_fora_da_lista(monkeypatch):
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://rotevo-web-homol.onrender.com/")
    assert frontend_inicio_oauth() == "https://rotevo-web-homol.onrender.com"
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://evil.example")
    assert frontend_inicio_oauth() is None
    assert origem_retorno_segura("https://rotevo-web-homol.onrender.com/onboarding-seller.html") is None


def test_url_onboarding_recusa_origem_fora_da_lista(monkeypatch):
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://evil.example")
    try:
        url_onboarding("tok123", origem="https://evil.example")
    except ValueError:
        pass
    else:
        raise AssertionError("origem fora da lista deveria ser recusada")
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://rotevo-web-homol.onrender.com")
    url = url_onboarding("tok123", origem="https://evil.example")
    assert url.startswith("https://rotevo-web-homol.onrender.com/onboarding-seller.html?")
    assert "evil.example" not in url


def test_inicio_oauth_grava_so_origem_segura():
    texto = (ROOT / "seller_convite_routes.py").read_text(encoding="utf-8")
    inicio = texto[texto.find("def iniciar_oauth") :]
    assert "origem_inicio_oauth(" in inicio
    assert "if not origem:" in inicio
    assert "uso.retorno_origem = origem" in inicio


def test_origem_do_pedido_prevalece_sobre_env_de_producao(monkeypatch):
    monkeypatch.setenv("ML_AFTER_CALLBACK", "https://tracking-saidas.com.br")
    assert (
        origem_inicio_oauth("https://rotevo-web-homol.onrender.com", None)
        == "https://rotevo-web-homol.onrender.com"
    )
    assert origem_inicio_oauth("https://evil.example", None) == "https://tracking-saidas.com.br"
    assert origem_inicio_oauth(None, "https://rotevo-web-homol.onrender.com/onboarding-seller.html?c=1") == (
        "https://rotevo-web-homol.onrender.com"
    )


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


def test_cobertura_confirm_aceita_pular_e_regioes():
    body = CoberturaConfirmIn(uso_token="abc", pular=True, regioes=["zona-central", "osasco-1"])
    assert body.pular is True
    assert body.regioes == ["zona-central", "osasco-1"]


def test_sucesso_onboarding_abre_pagina_com_continuar():
    ctx = OnboardingOAuth(
        convite=SimpleNamespace(token="convite"),
        uso=SimpleNamespace(
            uso_token="uso-fluxo",
            retorno_origem="https://rotevo-web-homol.onrender.com",
        ),
        sub_base="RUB_TEST1",
        id_base=10,
        token="convite",
    )
    url = url_sucesso_onboarding(
        ctx,
        "https://rotevo-app.com.br/autenticacao-sucesso.html",
        shopee="ok",
    )
    assert url.startswith("https://rotevo-app.com.br/autenticacao-sucesso.html?")
    assert "continuar=1" in url
    assert "retorno=https%3A%2F%2Frotevo-web-homol.onrender.com" in url
    assert "c=convite" in url
    assert "u=uso-fluxo" in url
    assert "shopee=ok" in url


def test_pagina_sucesso_nao_mostra_state_nem_decodifica_duas_vezes():
    html = (WEB / "autenticacao-sucesso.html").read_text(encoding="utf-8")
    assert 'nome.indexOf("sc1.") === 0' in html
    assert "decodeURIComponent(nomeFantasia" not in html
    assert "decodeURIComponent(subBase" not in html
    assert "decodeURIComponent(sellerName" not in html
    assert "nomeEl.textContent" in html
    assert 'id="authCtaContinuar"' in html
    assert "Continuar cadastro" in html
    assert "origemRetornoSegura" in html
    assert "https://evil.example" not in html
    assert 'params.get("continuar") !== "1"' in html
    assert "if (continuarUrl)" in html
    assert "window.location.href = continuarUrl" in html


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
    assert 'onboarding-seller.js?v=15' in html
    assert 'id="btnVerificarLoja"' in html
    assert "Já autorizei. Verificar autenticação" in html
    assert "btnVerificarLoja" in js
    assert "A autorização ainda não foi concluída." in js
    assert "visibilitychange" in js
    assert "if (lojaOk) return;" in js
    assert "primeiraCarga" in js
    assert 'id="obCoberturaMapaWrap"' in html
    assert 'id="obMapaRegioesLista"' in html
    assert 'id="obCoberturaCep"' not in html
    assert "Ver bairros" in js
    assert "ob-arvore-zona" in js
    assert "anexarBairros(zona" in js
    assert "if (grupo !== grupoAtual)" in js
    assert "Cidade de São Paulo" in js
    assert "Grande São Paulo" in js
    assert "regioes:" in js
    assert "cob.regioes" in js
    assert "prefixos_sem_regiao" in js
    assert "obCoberturaCep" not in js


def test_pagina_cobertura_e_resumo_em_politicas():
    politicas = (WEB / "tracking-politicas-gerais.html").read_text(encoding="utf-8")
    politicas_js = (WEB / "assets" / "js" / "pages" / "tracking-politicas-gerais.init.v2.js").read_text(encoding="utf-8")
    cobertura = (WEB / "tracking-cobertura.html").read_text(encoding="utf-8")
    cobertura_js = (WEB / "assets" / "js" / "pages" / "tracking-cobertura.init.js").read_text(encoding="utf-8")
    assert 'id="coberturaResumo"' in politicas
    assert "Configurar área de cobertura" in politicas
    assert 'id="mapaCoberturaLista"' not in politicas
    assert 'id="btnAddRegiao"' not in politicas
    assert "tracking-cobertura.html" in politicas
    assert "expiracao_dias" in politicas_js
    assert "regioes: getRegioesFromUi()" not in politicas_js
    assert "cobertura-mapa/marcar" not in politicas_js
    assert 'cobertura: {\n        expiracao_dias:' in politicas_js
    assert 'id="mapaCoberturaLista"' in cobertura
    assert "Ver bairros" in cobertura_js
    assert "Cidade de São Paulo" in cobertura_js
    assert "Grande São Paulo" in cobertura_js
    assert "Salvar cobertura" in cobertura
    assert "PATCH" in cobertura_js
    assert "cargaOk" in cobertura_js
    assert "faixaCobertaPorPrefixos" in cobertura_js
    assert "travarEdicao" in cobertura_js
    assert "faixaCobertaPorPrefixos" not in politicas_js
    assert 'li.textContent = "CEP " + p' not in politicas_js
    assert "Prefixos de fallback" in cobertura
    assert "Testar CEP" in cobertura
    assert "tracking-cobertura.init.js?v=3" in cobertura
    assert "tracking-politicas-gerais.init.v2.js?v=3.6" in politicas
    ajuda = (WEB / "assets" / "js" / "pages" / "page-help.js").read_text(encoding="utf-8")
    assert '"tracking-cobertura.html"' in ajuda


def test_clientes_separa_convite_portal_e_mostra_preco_pendente():
    html = (WEB / "tracking-base.html").read_text(encoding="utf-8")
    js = (WEB / "assets" / "js" / "pages" / "tracking-base.init.js").read_text(encoding="utf-8")
    assert 'id="grupoConviteSeller"' in html
    assert 'id="grupoPortalSeller"' in html
    assert 'id="cardConviteSellerAuto"' not in html
    assert 'id="portal-seller-block"' not in html
    assert "criar a senha do portal" not in html
    assert "Gerar link de autocadastro" in html
    assert "Liberar acesso ao portal" in html
    assert "tracking-base.init.js?v=16" in html
    assert 'id="cardSubBasesRotevo"' not in html
    assert "Sub-bases ROTEVO" not in html
    assert "listarSubBases" not in js
    assert "Preço pendente" in js
    assert "isOwnerTipoBase()" in js
    assert "ownerEhTipoBase" not in js
    assert "function limparSelecaoCliente()" in js
    listar = js.split("async function listarBases()", 1)[1].split("function openForm", 1)[0]
    assert "limparSelecaoCliente()" in listar
    render = js.split("function renderPage()", 1)[1].split("async function listarBases()", 1)[0]
    assert "limparSelecaoCliente()" in render
    assert 'if (!SELECTED_ID || !id || !isOwnerTipoBase()) return;' in js
    assert 'id="stPortal"' in (WEB / "onboarding-seller.html").read_text(encoding="utf-8")

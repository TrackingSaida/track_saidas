import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

from hub_coverage import (
    cep_na_faixa,
    encontrar_sobreposicao,
    faixa_valida,
    faixas_sobrepoem,
    owners_que_cobrem,
    prefixo_para_faixa,
)
from hub_qr import extrair_qr_ml
from hub_flex import flex_aplicavel
from hub_flags import hub_flex_stages_enabled
from saida_prerequisito import avaliar_prerequisito_saida
from pedido_sincronizado import sql_sincronizado_nao_coletado


def test_prefixo_vira_faixa():
    assert prefixo_para_faixa("05") == ("05000000", "05999999")
    assert prefixo_para_faixa("050") == ("05000000", "05099999")


def test_faixa_invalida():
    assert faixa_valida("05999999", "05000000") is None
    assert faixa_valida("", "") is None
    assert faixa_valida("123", "123") == ("12300000", "12399999")


def test_sobreposticao_total_parcial_e_limite():
    assert faixas_sobrepoem((5000000, 5999999), (5000000, 5999999))
    assert faixas_sobrepoem((5000000, 5999999), (5500000, 6500000))
    assert faixas_sobrepoem((5000000, 5999999), (5999999, 6999999))
    assert not faixas_sobrepoem((5000000, 5999999), (6000000, 6999999))


def test_cep_na_faixa_preserva_zero():
    assert cep_na_faixa("05000-000", "05000000", "05999999")
    assert not cep_na_faixa("06000000", "05000000", "05999999")


def test_owners_mesmo_cep_sellers_diferentes_nao_e_desta_funcao():
    owners = owners_que_cobrem(
        "05110000",
        [("GIRO", "05000000", "05999999"), ("ELAIA", "06000000", "06999999")],
    )
    assert owners == ["GIRO"]


def test_encontrar_sobreposição_outro_link():
    conflito = encontrar_sobreposicao(
        (5500000, 6500000),
        [(1, (5000000, 5999999))],
    )
    assert conflito == 1


def test_qr_ml_sender():
    dados = extrair_qr_ml('{"id":"123","sender_id":"9988"}')
    assert dados["sender_id"] == "9988"
    assert dados["shipment_id"] == "123"


def test_flex_desligado_por_padrao(monkeypatch):
    monkeypatch.delenv("HUB_FLEX_STAGES_ENABLED", raising=False)
    assert hub_flex_stages_enabled() is False
    assert flex_aplicavel(type("S", (), {"ml_shipment_id": 1, "hub_shipment_id": None, "shopee_order_sn": None})()) is False


def test_saida_integrada_flex_libera_aguardando_e_coletado():
    assert (
        avaliar_prerequisito_saida(
            coleta_habilitada=True,
            entrada_habilitada=True,
            saida_existe=True,
            status_norm="aguardando_coleta",
            exigir_coleta_antes_da_entrada=True,
            pacote_integrado_flex=True,
        )
        is None
    )
    assert (
        avaliar_prerequisito_saida(
            coleta_habilitada=True,
            entrada_habilitada=True,
            saida_existe=True,
            status_norm="coletado",
            exigir_coleta_antes_da_entrada=True,
            pacote_integrado_flex=True,
        )
        is None
    )


def test_avulso_continua_bloqueado_sem_flex():
    err = avaliar_prerequisito_saida(
        coleta_habilitada=True,
        entrada_habilitada=True,
        saida_existe=True,
        status_norm="aguardando_coleta",
        pacote_integrado_flex=False,
    )
    assert err and err["code"] == "PRE_REQUISITO_SAIDA"


def test_filtro_financeiro_flags_off_nao_usa_movimento(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "false")
    sql = sql_sincronizado_nao_coletado()
    assert "ml_int_sync" in sql
    assert "hub_copia_envio" in sql
    assert "id_coleta IS NULL" in sql


def test_filtro_financeiro_flex_considera_movimento(monkeypatch):
    monkeypatch.setenv("HUB_FLEX_STAGES_ENABLED", "true")
    sql = sql_sincronizado_nao_coletado()
    assert "coleta_considerada_saida" in sql
    assert "entrada_base" in sql

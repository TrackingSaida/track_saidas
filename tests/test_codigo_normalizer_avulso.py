"""Testes de classificação de códigos (Shopee, Avulso, rejeição)."""
from codigo_normalizer import (
    _is_codigo_avulso_gerado,
    _is_telefone_brasil,
    _normalize_shopee_codigo,
    is_qr_like_scan_payload,
    normalize_codigo,
)


def test_avulso_gerado_com_label():
    codigo = "AVULSO-9JULHO-000019"
    assert _is_codigo_avulso_gerado(codigo)
    assert is_qr_like_scan_payload(codigo)
    c, servico, qr_raw = normalize_codigo(codigo, strict_qr=True)
    assert c == codigo
    assert servico == "Avulso"
    assert qr_raw is None


def test_avulso_gerado_sem_label():
    codigo = "AVULSO-000019"
    assert _is_codigo_avulso_gerado(codigo)
    c, servico, _ = normalize_codigo(codigo, strict_qr=True)
    assert c == codigo
    assert servico == "Avulso"


def test_strict_qr_rejeita_lixo():
    c, servico, qr_raw = normalize_codigo("texto invalido xyz", strict_qr=True)
    assert c is None
    assert servico is None
    assert qr_raw is None


def test_shopee_com_prefixo_br():
    c, servico, _ = normalize_codigo("BR2656127018725", strict_qr=False)
    assert c == "BR2656127018725"
    assert servico == "Shopee"


def test_shopee_13_digitos_sem_prefixo():
    c, servico, _ = normalize_codigo("2656127018725", strict_qr=False)
    assert c == "BR2656127018725"
    assert servico == "Shopee"


def test_shopee_truncado_11_digitos_nao_vira_avulso():
    c, servico, _ = normalize_codigo("26561280188", strict_qr=False)
    assert c is None
    assert servico is None


def test_shopee_truncado_nao_vira_telefone():
    assert _is_telefone_brasil("26561280188") is None


def test_telefone_valido_celular():
    c, servico, _ = normalize_codigo("(11) 94848-9168", strict_qr=False)
    assert c == "11948489168"
    assert servico == "Avulso"


def test_telefone_com_ddd_invalido_rejeitado():
    c, servico, _ = normalize_codigo("26561280188", strict_qr=False)
    assert servico is None


def test_cep_nao_e_mais_avulso():
    c, servico, _ = normalize_codigo("06447380", strict_qr=False)
    assert c is None
    assert servico is None


def test_lm_nao_e_mais_avulso():
    c, servico, _ = normalize_codigo("LM12345", strict_qr=False)
    assert c is None
    assert servico is None


def test_alfanumerico_com_digitos_nao_vira_shopee():
    """Não raspar LM/LOG/Magalu para inventar BR + 13 dígitos."""
    for raw in (
        "LM213776AP1911357",
        "LOG213776AP1911357",
        "ABC1234567890123",
        "MGL0000123456789",
    ):
        c, servico, _ = normalize_codigo(raw, strict_qr=False)
        assert c is None, raw
        assert servico is None, raw
        assert _normalize_shopee_codigo(raw, "") is None, raw


def test_alfanumerico_nao_vira_ml_nem_telefone():
    for raw in (
        "LOG11987654321",
        "XX11987654321",
        "ABC45912345678",
        "LOG45912345678",
        "foo45912345678bar",
    ):
        c, servico, _ = normalize_codigo(raw, strict_qr=False)
        assert c is None, raw
        assert servico is None, raw


def test_grouper_magalu_so_com_ml():
    c, servico, _ = normalize_codigo(
        "external_grouper_code^Ç^1234567890^", strict_qr=False
    )
    assert c is None
    assert servico is None

    c, servico, qr = normalize_codigo(
        "external_grouper_code^Ç^459123456789^", strict_qr=False
    )
    assert c == "45912345678"
    assert servico == "Mercado Livre"
    assert qr is not None


def test_normalize_shopee_embedded():
    assert _normalize_shopee_codigo("XBR2656127018725Y", "2656127018725") == "BR2656127018725"


def test_is_qr_like_shopee_digits():
    assert is_qr_like_scan_payload("2656127018725") is True


def test_is_qr_like_rejeita_truncado():
    assert is_qr_like_scan_payload("26561280188") is False


def test_rte_envio_proprio_como_avulso():
    codigo = "RTE25082600001"
    assert is_qr_like_scan_payload(codigo) is True
    c, servico, qr_raw = normalize_codigo(codigo, strict_qr=True)
    assert c == codigo
    assert servico == "Avulso"
    assert qr_raw is None

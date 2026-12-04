"""Contrato do 409 estruturado de coleta já existente (mesma base vs outra base)."""

from http_error_public import public_error_body


def test_coletado_outra_base_detail_permanece_publico():
    detail = {
        "code": "COLETADO_OUTRA_BASE",
        "codigo": "BR123",
        "id_saida": 99,
        "base_origem": "Cliente A",
        "base_destino": "Cliente B",
        "message": "Já coletado para Cliente A. Deseja transferir para Cliente B?",
    }
    body = public_error_body(409, detail)
    assert body["detail"] == detail


def test_ja_coletado_detail_permanece_publico():
    detail = {
        "code": "JA_COLETADO",
        "codigo": "BR123",
        "id_saida": 99,
        "base_origem": "Cliente A",
        "base_destino": "Cliente A",
        "message": "Código 'BR123' já coletado.",
    }
    body = public_error_body(409, detail)
    assert body["detail"] == detail

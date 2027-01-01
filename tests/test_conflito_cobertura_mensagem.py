"""Mensagem de cobertura sobreposta com nickname e áreas desta operação."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from seller_minimo_service import (
    _frase_conflito,
    _nickname_ml_desta_sub,
    areas_em_conflito_cobertura,
)


@patch("seller_minimo_service.list_prefixos_ativos")
def test_areas_em_conflito_lista_somente_zonas_desta_operacao(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: {
        "GIRO": ["0640", "0641", "0642", "0643", "0644", "063"],
        "RUB": ["0640"],
    }[sub]
    areas = areas_em_conflito_cobertura(None, "GIRO", ["RUB"])
    assert areas == ["Barueri 1"]
    assert "Carapicuíba" not in areas
    assert "RUB" not in " ".join(areas)


@patch("seller_minimo_service.list_prefixos_ativos")
def test_cobertura_ilimitada_informa_qualquer_cep(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: [] if sub == "GIRO" else ["0640"]
    assert areas_em_conflito_cobertura(None, "GIRO", ["RUB"]) == ["qualquer CEP"]


@patch("seller_minimo_service.list_prefixos_ativos")
def test_prefixo_manual_sem_zona_aparece_na_mensagem(mock_prefixos):
    mock_prefixos.side_effect = lambda db, sub: ["069"] if sub == "GIRO" else ["069"]
    assert areas_em_conflito_cobertura(None, "GIRO", ["RUB"]) == ["prefixo 069"]


def test_nickname_ausente_usa_identificador_da_loja():
    class _Db:
        def scalar(self, _stmt):
            return SimpleNamespace(user_nickname_ml="")

    assert _nickname_ml_desta_sub(_Db(), "GIRO", 202) == "Mercado Livre 202"
    assert _nickname_ml_desta_sub(_Db(), "GIRO", 202, "ANDREEYCESAR") == "ANDREEYCESAR"


def test_frase_nao_cita_outra_operacao():
    texto = _frase_conflito("ANDREEYCESAR", ["Barueri 1", "Carapicuíba"])
    assert texto == (
        "A loja ANDREEYCESAR já está autenticada em outra operação. "
        "Áreas em conflito: Barueri 1, Carapicuíba."
    )
    assert "RUB" not in texto
    assert "GIRO" not in texto

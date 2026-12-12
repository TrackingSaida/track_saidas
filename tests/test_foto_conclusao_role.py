"""Foto/comprovante na conclusão: obrigatória só para motoboy (role 4)."""
from __future__ import annotations

import os
import types
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-foto-role")

try:
    import boto3  # noqa: F401
except ImportError:
    _boto3 = types.ModuleType("boto3")
    sys.modules["boto3"] = _boto3

from pedido_campos_obrigatorios_service import validate_campos_obrigatorios_conclusao


class _Saida:
    sub_base = "base-a"
    servico = "Shopee"


def test_staff_sem_foto_nao_falta():
    faltantes = validate_campos_obrigatorios_conclusao(
        db=None,  # type: ignore[arg-type]
        saida=_Saida(),  # type: ignore[arg-type]
        contexto="ENTREGUE",
        detail=None,
        campos_cache={("Shopee", "ENTREGUE"): ["foto", "recebedor"]},
        role=1,
    )
    assert "foto" not in faltantes
    assert "recebedor" in faltantes


def test_operador_e_root_isentos_de_foto():
    for role in (0, 1, 2):
        faltantes = validate_campos_obrigatorios_conclusao(
            db=None,  # type: ignore[arg-type]
            saida=_Saida(),  # type: ignore[arg-type]
            contexto="AUSENTE",
            detail=None,
            campos_cache={("Shopee", "AUSENTE"): ["foto"]},
            role=role,
        )
        assert faltantes == []


def test_motoboy_sem_foto_falta():
    faltantes = validate_campos_obrigatorios_conclusao(
        db=None,  # type: ignore[arg-type]
        saida=_Saida(),  # type: ignore[arg-type]
        contexto="ENTREGUE",
        detail=None,
        campos_cache={("Shopee", "ENTREGUE"): ["foto"]},
        role=4,
    )
    assert faltantes == ["foto"]


def test_sem_role_legado_exige_foto():
    faltantes = validate_campos_obrigatorios_conclusao(
        db=None,  # type: ignore[arg-type]
        saida=_Saida(),  # type: ignore[arg-type]
        contexto="ENTREGUE",
        detail=None,
        campos_cache={("Shopee", "ENTREGUE"): ["foto"]},
        role=None,
    )
    assert faltantes == ["foto"]

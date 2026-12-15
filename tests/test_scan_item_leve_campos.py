"""Scan leve devolve campos obrigatórios via cache da sub_base."""
from __future__ import annotations

import os
import sys
import types
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

try:
    import boto3  # noqa: F401
except ImportError:
    _boto3 = types.ModuleType("boto3")
    _botocore = types.ModuleType("botocore")
    _client = types.ModuleType("botocore.client")

    class _Config:
        def __init__(self, *args, **kwargs):
            pass

    _client.Config = _Config
    sys.modules["boto3"] = _boto3
    sys.modules["botocore"] = _botocore
    sys.modules["botocore.client"] = _client

from mobile_entregas_routes import _scan_item_leve
from pedido_campos_obrigatorios_service import canonicalize_servico


def test_scan_item_leve_usa_campos_cache():
    saida = SimpleNamespace(
        id_saida=10,
        codigo="BR123",
        status="saiu",
        servico="Shopee",
        sub_base="RUB_TEST1",
        cliente=None,
        data=None,
        data_hora_entrega=None,
        qr_payload_raw=None,
    )
    serv = canonicalize_servico("Shopee")
    cache = {
        (serv, "ENTREGUE"): ["foto", "recebedor"],
        (serv, "AUSENTE"): ["foto"],
    }
    item = _scan_item_leve(saida, campos_cache=cache)
    assert "foto" in (item.get("campos_obrigatorios_entregue") or [])
    assert "recebedor" in (item.get("campos_obrigatorios_entregue") or [])
    assert "foto" in (item.get("campos_obrigatorios_ausente") or [])


def test_scan_item_leve_sem_cache_nao_inventa_regra():
    saida = SimpleNamespace(
        id_saida=11,
        codigo="BR124",
        status="saiu",
        servico="Shopee",
        sub_base="RUB_TEST1",
        cliente=None,
        data=None,
        data_hora_entrega=None,
        qr_payload_raw=None,
    )
    item = _scan_item_leve(saida, campos_cache={})
    assert item.get("campos_obrigatorios_entregue") == []
    assert item.get("campos_obrigatorios_ausente") == []

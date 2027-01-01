"""Leitura local do QR Mercado Livre. Sem HTTP externo."""
from __future__ import annotations

import json
from typing import Any, Optional


def extrair_qr_ml(raw: Optional[str]) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text.startswith("{"):
        return {}
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(obj, dict):
        return {}
    sender = obj.get("sender_id", obj.get("SENDER_ID"))
    shipment = obj.get("id", obj.get("ID"))
    return {
        "sender_id": str(sender).strip() if sender is not None and str(sender).strip() else None,
        "shipment_id": str(shipment).strip() if shipment is not None and str(shipment).strip() else None,
        "completo": sender is not None or obj.get("hash_code") is not None or obj.get("HASH_CODE") is not None,
    }

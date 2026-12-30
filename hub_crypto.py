"""Cifra credenciais do Hub. Nunca logar o texto puro."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("hub_crypto")

_PREFIX = "hub1:"


def _fernet() -> Fernet:
    raw = (os.getenv("HUB_CREDENTIALS_KEY") or os.getenv("SECRET_KEY") or "").strip()
    if not raw:
        raise RuntimeError("HUB_CREDENTIALS_KEY ou SECRET_KEY é necessário para cifrar credenciais do Hub.")
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: Optional[str]) -> str:
    text = value or ""
    if not text:
        return ""
    if text.startswith(_PREFIX):
        return text
    token = _fernet().encrypt(text.encode("utf-8")).decode("ascii")
    return _PREFIX + token


def decrypt_secret(value: Optional[str]) -> str:
    text = value or ""
    if not text:
        return ""
    if not text.startswith(_PREFIX):
        # Legado em claro só é aceito na leitura interna; a UI nunca devolve o valor.
        return text
    try:
        return _fernet().decrypt(text[len(_PREFIX) :].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning("hub_crypto: falha ao decifrar credencial")
        return ""


def secret_parece_cifrado(value: Optional[str]) -> bool:
    return bool(value) and str(value).startswith(_PREFIX)

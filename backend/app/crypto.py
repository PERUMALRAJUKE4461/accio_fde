"""PII at rest: Fernet encryption for customer fields + a peppered hash for phone matching.

Why: Legal said no customer phone numbers in third-party logs; we go further and keep as little
plaintext PII at rest as possible. Names, phones, address lines and raw NDR payloads are stored
encrypted. Opt-outs must still match the SAME customer across shipments ("STOP means never
message me again"), so we store HMAC(pepper, normalized phone): equal phones give equal hashes,
but the number can't be read back, and without the pepper it can't be brute-forced from a DB dump.

Key rotation: APP_ENCRYPTION_KEY may hold several comma-separated Fernet keys. MultiFernet
encrypts with the FIRST and tries all of them to decrypt, so rotation = prepend a new key,
re-encrypt in the background, then drop the old key.
Generate a key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from __future__ import annotations

import hashlib
import hmac
import re
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import get_settings

__all__ = ["InvalidToken", "decrypt_str", "encrypt_str", "hash_phone", "normalize_phone", "reset_crypto_cache"]


def _build(keys: str) -> MultiFernet:
    parts = [k.strip() for k in keys.split(",") if k.strip()]
    if not parts:
        raise RuntimeError("APP_ENCRYPTION_KEY is not set")
    return MultiFernet([Fernet(k.encode()) for k in parts])


@lru_cache
def _default_fernet() -> MultiFernet:
    key = get_settings().app_encryption_key
    return _build(key.get_secret_value() if key else "")


def reset_crypto_cache() -> None:
    """For tests / after changing env."""
    _default_fernet.cache_clear()


def encrypt_str(s: str, *, keys: str | None = None) -> str:
    """Encrypt text. Fernet adds a random IV, so equal plaintexts give different ciphertexts."""
    f = _build(keys) if keys is not None else _default_fernet()
    return f.encrypt(s.encode("utf-8")).decode("ascii")


def decrypt_str(token: str, *, keys: str | None = None) -> str:
    """Decrypt text; raises cryptography.fernet.InvalidToken with a wrong key or tampered data."""
    f = _build(keys) if keys is not None else _default_fernet()
    return f.decrypt(token.encode("ascii")).decode("utf-8")


def normalize_phone(phone: str) -> str:
    """'+91 98765-43210', '919876543210', '09876543210' → '9876543210'."""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits


def hash_phone(phone: str, *, pepper: str | None = None) -> str:
    """HMAC-SHA256(pepper, normalized phone) as hex."""
    if pepper is None:
        secret = get_settings().phone_hash_pepper
        if secret is None:
            raise RuntimeError("PHONE_HASH_PEPPER is not set")
        pepper = secret.get_secret_value()
    return hmac.new(pepper.encode(), normalize_phone(phone).encode(), hashlib.sha256).hexdigest()

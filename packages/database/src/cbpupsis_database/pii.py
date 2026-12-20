"""AES-256-GCM encryption at rest for personal data columns.

A stored value is ``enc:v2:<key id>:<payload>``. The key id picks the key to
read with, so a key is rotated by making a new one current and keeping the old
one in ``PII_ENCRYPTION_PREVIOUS_KEYS`` until every row is rewritten
(``docs/tech-book/PII-ENCRYPTION.md``).

Two older shapes still read: ``enc:v1:<payload>``, whose key is the previous key
named ``v1``, and plain text saved before encryption existed. Anything that looks
like an envelope but cannot be opened raises; ciphertext is never returned as if
it were data.
"""

from __future__ import annotations

import base64
import re
import secrets
from datetime import date
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Text, TypeDecorator

from cbpupsis_core.config import LEGACY_PII_KEY_ID, settings

_LEGACY_PREFIX = "enc:v1:"
_LEGACY_AAD = b"cbpupsis-pii-v1"
_PREFIX = "enc:v2:"
#: Any version, so a value written by a newer release is refused, not passed on.
_ENVELOPE = re.compile(r"enc:v\d+:")
_NONCE_BYTES = 12


class PiiDecryptionError(RuntimeError):
    """A stored personal data value cannot be read with the configured keys.

    The message names a key id at most, never the value or a key.
    """


class PiiKeyMissingError(PiiDecryptionError):
    """The key a stored value was encrypted with is not configured."""

    def __init__(self, key_id: str) -> None:
        self.key_id = key_id
        super().__init__(
            f"Personal data was encrypted with key id {key_id!r}, which is not "
            "configured. Add it to PII_ENCRYPTION_PREVIOUS_KEYS."
        )


def _aad(key_id: str) -> bytes:
    return f"cbpupsis-pii-v2:{key_id}".encode()


def current_pii_prefix() -> str:
    """What every value written with the current key starts with."""
    return f"{_PREFIX}{settings.pii_encryption_key_id}:"


def encrypt_pii(plaintext: str) -> str:
    """Encrypt ``plaintext`` with the current key and return its envelope."""
    key_id = settings.pii_encryption_key_id
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ciphertext = AESGCM(settings.pii_keys[key_id]).encrypt(
        nonce, plaintext.encode("utf-8"), _aad(key_id)
    )
    payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return f"{current_pii_prefix()}{payload}"


def pii_key_id(stored: str) -> str | None:
    """Return the key id ``stored`` was encrypted with, or ``None`` if plain text."""
    if stored.startswith(_LEGACY_PREFIX):
        return LEGACY_PII_KEY_ID
    if stored.startswith(_PREFIX):
        key_id, separator, _payload = stored[len(_PREFIX) :].partition(":")
        if separator and key_id:
            return key_id
    if _ENVELOPE.match(stored):
        raise PiiDecryptionError(
            "Stored personal data uses an encryption format this release cannot read"
        )
    return None


def decrypt_pii(stored: str) -> str:
    """Open an envelope with the key it names; plain legacy text passes through."""
    key_id = pii_key_id(stored)
    if key_id is None:
        return stored
    if stored.startswith(_LEGACY_PREFIX):
        payload, aad = stored[len(_LEGACY_PREFIX) :], _LEGACY_AAD
    else:
        payload, aad = stored[len(f"{_PREFIX}{key_id}:") :], _aad(key_id)
    key = settings.pii_keys.get(key_id)
    if key is None:
        raise PiiKeyMissingError(key_id)
    try:
        raw = base64.urlsafe_b64decode(payload)
        nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
        return AESGCM(key).decrypt(nonce, ciphertext, aad).decode("utf-8")
    except (InvalidTag, ValueError):
        raise PiiDecryptionError(
            f"Stored personal data does not open with key id {key_id!r}: the key "
            "is wrong or the value is damaged"
        ) from None


class EncryptedString(TypeDecorator[str]):
    """Transparent encryption at rest for string contact fields."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        if value is None:
            return None
        return encrypt_pii(value)

    def process_result_value(self, value: str | None, dialect: Any) -> str | None:
        if value is None:
            return None
        return decrypt_pii(value)


class EncryptedDate(TypeDecorator[date]):
    """Transparent encryption at rest for ``birthdate``."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: date | str | None, dialect: Any) -> str | None:
        if value is None:
            return None
        iso = value.isoformat() if isinstance(value, date) else str(value)
        return encrypt_pii(iso)

    def process_result_value(
        self, value: date | str | None, dialect: Any
    ) -> date | None:
        if value is None or isinstance(value, date):
            return value
        return date.fromisoformat(decrypt_pii(value))

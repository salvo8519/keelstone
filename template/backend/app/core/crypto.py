"""Field-level Fernet encryption for sensitive connector credentials.

Every caller keys this with ``settings.SECRET_KEY`` — keep it that way. The key
is only a *derivation input*, so any two callers using different keys produce
ciphertext the other cannot read: mixing keys silently strands rows rather than
raising at write time.

Consequence worth knowing before you rotate anything: rotating ``SECRET_KEY``
(the JWT signing key) makes every value encrypted with the old one
undecryptable. See ``app/services/mcp_connection.py`` for how that is handled.

Usage:
    from app.core.crypto import encrypt_value, decrypt_value, is_encrypted

    stored = encrypt_value(plaintext, settings.SECRET_KEY)
    original = decrypt_value(stored, settings.SECRET_KEY)
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

_PREFIX = "enc:"


def _fernet(raw_key: str) -> Fernet:
    """Derive a valid 32-byte Fernet key from any string via SHA-256."""
    digest = hashlib.sha256(raw_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_value(plaintext: str, raw_key: str) -> str:
    """Encrypt *plaintext* and return a prefixed ciphertext string."""
    token = _fernet(raw_key).encrypt(plaintext.encode()).decode()
    return f"{_PREFIX}{token}"


def decrypt_value(value: str, raw_key: str) -> str:
    """Decrypt a prefixed ciphertext; return the string unchanged if not encrypted."""
    if not value.startswith(_PREFIX):
        return value
    return _fernet(raw_key).decrypt(value[len(_PREFIX):].encode()).decode()


def is_encrypted(value: object) -> bool:
    """Return True if *value* is a string produced by :func:`encrypt_value`."""
    return isinstance(value, str) and value.startswith(_PREFIX)


# --- Keelstone: keys for data at rest, separate from the signing key ----------------------------
# ``DATA_ENCRYPTION_KEYS`` (newest first) encrypts secrets stored in the database. Older keys,
# and SECRET_KEY used before, still decrypt, so rotating means adding a key in front; values
# are re-encrypted with the newest key when written again (or by ``rotate_secret``). With no
# key configured (development) SECRET_KEY is used, as upstream did.
#
# A deployed turn worker (APP_PROCESS=turn_worker, record 0006) does not receive SECRET_KEY: its
# settings hold the published development default there. Its keys are DATA_ENCRYPTION_KEYS and
# CHANNEL_ENCRYPTION_KEY, both checked at its start, and never SECRET_KEY: a publicly known key
# must not open, or write, a stored secret. A value it cannot open raises UndecryptableSecret.
# Production data has always been under DATA_ENCRYPTION_KEYS (required since 0.1.0); in
# development the worker reads backend/.env whole and keeps the keys of the API.


class UndecryptableSecret(InvalidToken):
    """A stored secret that no key of this process opens. An ``InvalidToken``, so the callers that
    handle a wrong key handle it too."""


def _without_signing_key() -> bool:
    from app.core.config import DEPLOYED_ENVIRONMENTS, settings

    return settings.APP_PROCESS == "turn_worker" and settings.ENVIRONMENT in DEPLOYED_ENVIRONMENTS


def _keys() -> list[str]:
    """The keys of this process, newest first: the one place that chooses them."""
    from app.core.config import settings

    keys = [key for key in settings.DATA_ENCRYPTION_KEYS if key]
    legacy = getattr(settings, "CHANNEL_ENCRYPTION_KEY", None)
    keys += [legacy] if legacy else []
    if _without_signing_key():
        return keys
    return [*keys, settings.SECRET_KEY]


def _multi() -> MultiFernet:
    return MultiFernet([_fernet(key) for key in dict.fromkeys(_keys())])


def encrypt_secret(plaintext: str) -> str:
    """Encrypt with the newest data key."""
    return f"{_PREFIX}{_multi().encrypt(plaintext.encode()).decode()}"


def decrypt_secret(value: str) -> str:
    """Decrypt with any configured key; a value that is not encrypted is returned unchanged."""
    if not value.startswith(_PREFIX):
        return value
    try:
        return _multi().decrypt(value[len(_PREFIX) :].encode()).decode()
    except InvalidToken:
        if _without_signing_key():
            raise UndecryptableSecret(
                "no key of the turn worker opens this secret: it holds DATA_ENCRYPTION_KEYS and "
                "CHANNEL_ENCRYPTION_KEY, not SECRET_KEY; re-encrypt it with rotate_secret on the API"
            ) from None
        raise


def rotate_secret(value: str) -> str:
    """The same secret encrypted with the newest data key."""
    if not value.startswith(_PREFIX):
        return encrypt_secret(value)
    return f"{_PREFIX}{_multi().rotate(value[len(_PREFIX) :].encode()).decode()}"

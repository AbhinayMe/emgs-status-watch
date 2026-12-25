"""Encryption for the passport numbers the bot stores for "Notify me" (R6).

Each passport is sealed with AES-256-GCM under EMGS_PASSPORT_KEY, a key that
lives only in the environment (a Coolify secret), never on the data volume. So
a copy of the database, or of the whole volume, reveals no passport number.

The application's fingerprint is bound in as associated data: a sealed
passport moved to another row won't open there.
"""

import base64
import binascii
import os

from .config import ConfigError, env

VERSION = "v1"  # stored with every sealed value, so the scheme can change later
NONCE = 12  # bytes, the standard size for GCM


def new_key():
    """A fresh random key, as EMGS_PASSPORT_KEY expects it (URL-safe base64)."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


def passport_key():
    """The 32-byte key from EMGS_PASSPORT_KEY, or None when it isn't set."""
    raw = env("EMGS_PASSPORT_KEY")
    if not raw:
        return None
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != 32:
        raise ConfigError(
            "EMGS_PASSPORT_KEY must be a 32-byte key in URL-safe base64. "
            "Make one with: python3 emgs_status_watch.py --new-passport-key"
        )
    return key


def _aead(key):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:  # pragma: no cover - the image and the tests always have it
        raise ConfigError(
            "Storing passports for Notify me needs the 'cryptography' package: pip install cryptography"
        ) from None
    return AESGCM(key)


def seal(key, passport, bound_to):
    """The passport, encrypted: 'v1:' + base64(nonce + ciphertext)."""
    nonce = os.urandom(NONCE)
    sealed = _aead(key).encrypt(nonce, passport.encode(), bound_to.encode())
    return f"{VERSION}:" + base64.urlsafe_b64encode(nonce + sealed).decode()


def unseal(key, token, bound_to):
    """The passport back, or ValueError if it can't be opened (wrong key, the
    value was changed, or it belongs to another row)."""
    version, _, body = (token or "").partition(":")
    if version != VERSION:
        raise ValueError("unknown format")
    try:
        data = base64.urlsafe_b64decode(body)
        return _aead(key).decrypt(data[:NONCE], data[NONCE:], bound_to.encode()).decode()
    except Exception as e:  # cryptography's InvalidTag, bad base64, cut-short data
        raise ValueError("couldn't decrypt; is EMGS_PASSPORT_KEY the one it was saved with?") from e

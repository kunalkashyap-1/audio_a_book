"""Encrypt operator-supplied secrets at rest.

LLM provider API keys are entered in the admin UI and stored in the database, never in the
environment. The master key never lives in the database: it comes from ``AAB_SECRETS_KEY``
when set, otherwise a ``0600`` key file under the data directory is generated on first use
and reused by every process that mounts that directory.

Ciphertext is Fernet (AES-128-CBC + HMAC-SHA256) with a short version prefix, so the format
can be rotated later without guessing what an old value was.
"""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

PREFIX = "enc:v1:"
KEY_FILE = "secrets.key"


class SecretError(RuntimeError):
    """A stored secret cannot be encrypted or decrypted with the current master key."""


def _normalise_key(raw: str) -> bytes:
    """Accept a Fernet key, base64, hex or passphrase and return a Fernet key."""
    raw = raw.strip()
    if not raw:
        raise SecretError("empty secrets key")
    try:
        decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        if len(decoded) == 32:
            return base64.urlsafe_b64encode(decoded)
    except (ValueError, TypeError):
        pass
    try:
        decoded = bytes.fromhex(raw)
        if len(decoded) == 32:
            return base64.urlsafe_b64encode(decoded)
    except ValueError:
        pass
    # A human passphrase still works; it is stretched deterministically into a key.
    return base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())


def master_key(home: Path, configured: str = "") -> bytes:
    """Return the Fernet key, creating the ``0600`` key file when none is configured."""
    if configured.strip():
        return _normalise_key(configured)
    path = Path(home) / KEY_FILE
    try:
        return _normalise_key(path.read_text())
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process won the race
        return _normalise_key(path.read_text())
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return key


def encrypt(plaintext: str, *, home: Path, configured: str = "") -> str:
    if not plaintext:
        return ""
    token = Fernet(master_key(home, configured)).encrypt(plaintext.encode()).decode()
    return PREFIX + token


def decrypt(value: str, *, home: Path, configured: str = "") -> str:
    if not value:
        return ""
    if not value.startswith(PREFIX):
        raise SecretError("unrecognised ciphertext format")
    try:
        token = Fernet(master_key(home, configured)).decrypt(value[len(PREFIX):].encode())
    except InvalidToken as exc:
        raise SecretError(
            "cannot decrypt stored secret: the master key changed") from exc
    return token.decode()


def fingerprint(value: str) -> str:
    """Stable, non-reversible id for ciphertext (cache keys and audit rows)."""
    return hashlib.sha256(value.encode()).hexdigest()[:12] if value else ""

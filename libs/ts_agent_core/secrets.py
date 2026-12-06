"""Fail-closed secret validation and password hashing utilities."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets as py_secrets

_PLACEHOLDER_PREFIXES = ("change_me", "dev-", "placeholder", "example")


def is_placeholder(value: str) -> bool:
    """Return True if value matches a known insecure placeholder prefix."""
    lowered = value.strip().lower()
    return any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def require_secret(name: str, *, min_length: int = 32) -> str:
    """Load a required secret from the environment and fail closed if weak or missing."""
    raw = os.getenv(name, "").strip()
    if not raw:
        raise RuntimeError(f"Required secret '{name}' is missing or empty")
    if is_placeholder(raw):
        raise RuntimeError(f"Required secret '{name}' uses a forbidden placeholder value")
    if len(raw) < min_length:
        raise RuntimeError(
            f"Required secret '{name}' must be at least {min_length} characters long"
        )
    return raw


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password using scrypt and return 'scrypt$<b64_salt>$<b64_digest>'."""
    salt_bytes = salt or py_secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt_bytes, n=16384, r=8, p=1, dklen=32)
    return (
        f"scrypt${base64.urlsafe_b64encode(salt_bytes).decode('ascii')}"
        f"${base64.urlsafe_b64encode(digest).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash using constant-time comparison."""
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt_bytes = base64.urlsafe_b64decode(parts[1].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[2].encode("ascii"))
    except Exception:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt_bytes, n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)

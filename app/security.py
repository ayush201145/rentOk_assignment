"""Cryptographic helpers for virtual API keys and constant-time secret verification."""

import hashlib
import hmac
import secrets

VIRTUAL_KEY_PREFIX = "gw_"


def generate_virtual_key() -> tuple[str, str, str]:
    """Generate a new virtual API key and return (plaintext_key, key_hash, key_prefix).

    The plaintext key is returned only once at creation time and must never be persisted.
    """
    raw_token = secrets.token_urlsafe(32)
    plaintext_key = f"{VIRTUAL_KEY_PREFIX}{raw_token}"
    key_hash = hash_virtual_key(plaintext_key)
    key_prefix = format_key_prefix(plaintext_key)
    return plaintext_key, key_hash, key_prefix


def hash_virtual_key(api_key: str) -> str:
    """Compute the SHA-256 hex digest of a virtual API key."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def format_key_prefix(api_key: str) -> str:
    """Return a non-sensitive masked display prefix for operator inspection."""
    if len(api_key) <= 12:
        return f"{api_key[:4]}..."
    return f"{api_key[:10]}...{api_key[-4:]}"


def verify_admin_secret(provided: str, expected: str) -> bool:
    """Compare admin secrets in constant time."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

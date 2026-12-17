"""Recursive secret and PII redaction for structured logs and audit payloads."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

EXACT_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "current_password",
        "new_password",
        "token",
        "access_token",
        "refresh_token",
        "ingest_token",
        "secret",
        "jwt_secret_key",
        "api_key",
        "authorization",
        "x_service_key",
        "cookie",
        "set_cookie",
        "otp",
        "mongodb_url",
        "mongo_url",
    }
)

SUBSTRING_SENSITIVE_PATTERNS = (
    "password",
    "secret",
    "api_key",
    "access_token",
    "refresh_token",
    "ingest_token",
    "authorization",
    "service_key",
    "set_cookie",
    "mongodb_url",
    "mongo_url",
)

SAFE_TOKEN_KEYS = frozenset({"token_id", "token_type", "token_count", "tokens_count"})

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_MONGO_URI_RE = re.compile(r"mongodb(\+srv)?://([^:/\s@]+):([^@\s]+)@")
_SERVICE_KEY_RE = re.compile(
    r"""(?i)(['"]?x-service-key['"]?\s*[:=]\s*['"]?)([^'"\s,;\]\}]+)(['"]?)"""
)
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|access_token|refresh_token|ingest_token|api_key|password|secret|x-service-key)=)([^&\s]+)"
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a dict key holds credentials, tokens, or secrets."""
    normalized = key.strip().lower().replace("-", "_")
    if normalized in SAFE_TOKEN_KEYS:
        return False
    if normalized in EXACT_SENSITIVE_KEYS:
        return True
    if any(pattern in normalized for pattern in SUBSTRING_SENSITIVE_PATTERNS):
        return True
    if normalized.endswith("_token") or normalized.startswith("token_"):
        return True
    if normalized.endswith("_otp") or normalized.startswith("otp_"):
        return True
    if normalized.endswith("_cookie") or normalized.startswith("cookie_"):
        return True
    return False


def scrub_string(text: str) -> str:
    """Mask Bearer tokens, MongoDB credentials, and X-Service-Key values in strings."""
    cleaned = _BEARER_RE.sub(f"Bearer {REDACTED}", text)
    cleaned = _MONGO_URI_RE.sub(rf"mongodb\1://{REDACTED}@", cleaned)
    cleaned = _SERVICE_KEY_RE.sub(rf"\1{REDACTED}\3", cleaned)
    cleaned = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", cleaned)
    return cleaned


def redact_value(value: Any) -> Any:
    """Recursively redact sensitive keys in mappings/sequences and scrub strings."""
    if isinstance(value, Mapping):
        return redact_mapping(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return scrub_string(value)
    return value


def redact_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``mapping`` with sensitive values replaced by ``[REDACTED]``."""
    out: dict[str, Any] = {}
    for raw_key, value in mapping.items():
        key = str(raw_key)
        if is_sensitive_key(key):
            out[key] = REDACTED
        else:
            out[key] = redact_value(value)
    return out

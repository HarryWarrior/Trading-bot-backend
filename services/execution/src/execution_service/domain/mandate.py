"""Immutable human live-execution Mandate (Vibe-Trading Mandate pattern)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from execution_service.domain.errors import MandateRejected

VALID_TRADE_MODES = frozenset({"demo", "contest", "real"})


def build_consent_token_sha256(consent_phrase: str) -> str:
    cleaned = consent_phrase.strip()
    if len(cleaned) < 4:
        raise MandateRejected("Explicit consent confirmation phrase must be at least 4 characters")
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def _require_aware(dt: datetime, name: str) -> None:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True)
class Mandate:
    """Immutable authorization contract signed before live trading starts."""

    id: str
    user_id: str
    deployment_id: str
    account_ref: str
    expected_trade_mode: str
    max_daily_loss_usd: Decimal
    max_position_lots: Decimal
    max_open_positions: int
    allowed_symbols: tuple[str, ...]
    expires_at: datetime
    consent_token_sha256: str
    issued_at: datetime
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_aware(self.expires_at, "expires_at")
        _require_aware(self.issued_at, "issued_at")
        if self.revoked_at is not None:
            _require_aware(self.revoked_at, "revoked_at")
        if self.expected_trade_mode not in VALID_TRADE_MODES:
            raise MandateRejected(f"Invalid expected_trade_mode {self.expected_trade_mode!r}")
        if self.max_daily_loss_usd <= 0:
            raise MandateRejected("max_daily_loss_usd must be positive")
        if self.max_position_lots <= 0:
            raise MandateRejected("max_position_lots must be positive")
        if self.max_open_positions <= 0:
            raise MandateRejected("max_open_positions must be positive")
        if not self.allowed_symbols:
            raise MandateRejected("allowed_symbols must include at least one symbol")
        if not self.consent_token_sha256:
            raise MandateRejected("consent_token_sha256 is required")

    def is_active(self, now: datetime) -> bool:
        return self.revoked_at is None and now < self.expires_at

"""Global HALT kill switch per user tenant."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime


@dataclass(frozen=True)
class KillSwitchState:
    user_id: str
    active: bool
    reason: str
    activated_at: datetime | None
    updated_at: datetime

    @classmethod
    def idle(cls, user_id: str, now: datetime) -> KillSwitchState:
        return cls(
            user_id=user_id,
            active=False,
            reason="",
            activated_at=None,
            updated_at=now,
        )

    def activate(self, reason: str, now: datetime) -> KillSwitchState:
        clean = reason.strip() or "Manual emergency HALT"
        return replace(
            self,
            active=True,
            reason=clean,
            activated_at=self.activated_at or now,
            updated_at=now,
        )

    def resume(self, now: datetime) -> KillSwitchState:
        return replace(
            self,
            active=False,
            reason="",
            activated_at=None,
            updated_at=now,
        )

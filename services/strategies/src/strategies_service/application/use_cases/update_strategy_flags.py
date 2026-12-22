"""Use cases for toggling strategy favorite status and approval lock."""

from __future__ import annotations

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.errors import StrategyNotFound
from strategies_service.domain.models import UserStrategy
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class SetStrategyFavorite:
    def __init__(
        self,
        repository: StrategyRepository,
        clock: Clock,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._audit = audit or NoOpAuditRecorder()

    async def execute(self, user_id: str, strategy_id: str, *, is_favorite: bool) -> UserStrategy:
        updated = await self._repository.set_favorite(
            user_id,
            strategy_id,
            is_favorite=bool(is_favorite),
            updated_at=self._clock.now(),
        )
        if updated is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        await self._audit.record(
            AuditEventDraft(
                action="strategies.strategy_favorited",
                service="strategies",
                resource_type="strategy",
                resource_id=updated.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={"strategy_id": updated.id, "is_favorite": updated.is_favorite},
            )
        )
        return updated


class SetStrategyLock:
    def __init__(
        self,
        repository: StrategyRepository,
        clock: Clock,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._audit = audit or NoOpAuditRecorder()

    async def execute(
        self,
        user_id: str,
        strategy_id: str,
        *,
        is_locked: bool,
        reason: str | None = None,
    ) -> UserStrategy:
        now = self._clock.now()
        clean_reason = (reason.strip() if reason else None) or None
        updated = await self._repository.set_lock(
            user_id,
            strategy_id,
            is_locked=bool(is_locked),
            locked_at=now if is_locked else None,
            locked_reason=clean_reason if is_locked else None,
            updated_at=now,
        )
        if updated is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        await self._audit.record(
            AuditEventDraft(
                action="strategies.strategy_locked"
                if updated.is_locked
                else "strategies.strategy_unlocked",
                service="strategies",
                resource_type="strategy",
                resource_id=updated.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "strategy_id": updated.id,
                    "is_locked": updated.is_locked,
                    "reason": updated.locked_reason,
                },
            )
        )
        return updated

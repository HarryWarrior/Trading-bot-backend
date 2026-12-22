"""Append an immutable StrategyVersion (template params or custom_dsl definition)."""

from __future__ import annotations

from typing import Any

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.catalog import validate_template_params
from strategies_service.domain.dsl import StrategyAstValidator
from strategies_service.domain.errors import InvalidDslDefinition, StrategyLocked, StrategyNotFound
from strategies_service.domain.models import StrategyVersion
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class AddStrategyVersion:
    def __init__(
        self,
        repository: StrategyRepository,
        clock: Clock,
        ids: IdGenerator,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._ids = ids
        self._audit = audit or NoOpAuditRecorder()
        self._validator = StrategyAstValidator()

    async def execute(
        self,
        user_id: str,
        *,
        strategy_id: str,
        params: dict[str, Any] | None = None,
        definition: dict[str, Any] | None = None,
        notes: str | None = None,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> StrategyVersion:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        if strategy.is_locked:
            raise StrategyLocked(
                "Strategy is approved and locked against modifications. "
                "Unlock it or export/clone a new strategy to edit."
            )

        clean_risk = dict(risk_config) if risk_config is not None else None
        clean_guards = dict(execution_guards) if execution_guards is not None else None

        clean_params: dict[str, Any] = {}
        canonical_def: dict[str, Any] | None = None
        definition_sha256: str | None = None
        warmup_bars = 0

        if strategy.kind == "custom_dsl":
            if definition is None:
                raise InvalidDslDefinition("definition is required for custom_dsl strategy version")
            val = self._validator.validate_or_raise(
                definition,
                risk_config=clean_risk,
                execution_guards=clean_guards,
            )
            canonical_def = val.canonical_definition
            definition_sha256 = val.definition_sha256
            warmup_bars = val.warmup_bars
        else:
            assert strategy.template_key is not None
            clean_params = validate_template_params(strategy.template_key, params or {})

        existing = await self._repository.list_versions(user_id, strategy_id)
        next_num = max((v.version_number for v in existing), default=0) + 1
        version = StrategyVersion(
            id=self._ids.new_id(),
            user_id=user_id,
            strategy_id=strategy_id,
            version_number=next_num,
            template_key=strategy.template_key,
            params=clean_params,
            causality_mode="closed_bar",
            notes=(notes.strip() if notes else None) or None,
            created_at=self._clock.now(),
            risk_config=clean_risk,
            execution_guards=clean_guards,
            kind=strategy.kind,
            definition=canonical_def,
            definition_sha256=definition_sha256,
            warmup_bars=warmup_bars,
            last_rigor_run_id=None,
        )
        await self._repository.add_version(user_id, version)
        await self._audit.record(
            AuditEventDraft(
                action="strategies.create_version",
                service="strategies",
                resource_type="strategy_version",
                resource_id=version.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "strategy_id": strategy_id,
                    "version_number": next_num,
                    "kind": strategy.kind,
                    "definition_sha256": definition_sha256,
                },
            )
        )
        return version

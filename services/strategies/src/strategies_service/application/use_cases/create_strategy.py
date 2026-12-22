"""Create a template or custom_dsl UserStrategy with immutable initial version v1."""

from __future__ import annotations

from typing import Any, Literal

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.ids import IdGenerator
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.blueprints import get_blueprint
from strategies_service.domain.catalog import validate_template_params
from strategies_service.domain.dsl import StrategyAstValidator
from strategies_service.domain.errors import (
    DuplicateStrategyName,
    InvalidDslDefinition,
    InvalidStrategyName,
    UnknownTemplate,
)
from strategies_service.domain.models import StrategyVersion, UserStrategy
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


class CreateStrategy:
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
        name: str,
        kind: Literal["template", "custom_dsl"] = "template",
        template_key: str | None = None,
        params: dict[str, Any] | None = None,
        blueprint_key: str | None = None,
        definition: dict[str, Any] | None = None,
        description: str | None = None,
        notes: str | None = None,
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> tuple[UserStrategy, StrategyVersion]:
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 80:
            raise InvalidStrategyName("Strategy name must be 1 to 80 characters")

        if await self._repository.find_by_name(user_id, clean_name) is not None:
            raise DuplicateStrategyName(f"Strategy {clean_name!r} already exists")

        clean_risk = dict(risk_config) if risk_config is not None else None
        clean_guards = dict(execution_guards) if execution_guards is not None else None

        resolved_template_key: str | None = None
        clean_params: dict[str, Any] = {}
        canonical_def: dict[str, Any] | None = None
        definition_sha256: str | None = None
        warmup_bars = 0
        resolved_blueprint_key: str | None = None

        if kind == "template":
            if not template_key:
                raise UnknownTemplate("template_key is required when kind='template'")
            resolved_template_key = template_key
            clean_params = validate_template_params(template_key, params or {})
        else:
            if blueprint_key is not None:
                bp = get_blueprint(blueprint_key)
                resolved_blueprint_key = bp.key
                if definition is None:
                    definition = bp.definition
                if clean_risk is None:
                    clean_risk = dict(bp.risk_config)
                if clean_guards is None:
                    clean_guards = dict(bp.execution_guards)

            if definition is None:
                raise InvalidDslDefinition("definition is required when kind='custom_dsl'")

            val = self._validator.validate_or_raise(
                definition,
                risk_config=clean_risk,
                execution_guards=clean_guards,
            )
            canonical_def = val.canonical_definition
            definition_sha256 = val.definition_sha256
            warmup_bars = val.warmup_bars

        now = self._clock.now()
        strategy_id = self._ids.new_id()
        version_id = self._ids.new_id()
        strategy = UserStrategy(
            id=strategy_id,
            user_id=user_id,
            name=clean_name,
            template_key=resolved_template_key,
            description=(description.strip() if description else None) or None,
            active_version=1,
            created_at=now,
            updated_at=now,
            kind=kind,
            blueprint_key=resolved_blueprint_key,
            active_version_id=version_id,
        )
        version = StrategyVersion(
            id=version_id,
            user_id=user_id,
            strategy_id=strategy_id,
            version_number=1,
            template_key=resolved_template_key,
            params=clean_params,
            causality_mode="closed_bar",
            notes=(notes.strip() if notes else None) or None,
            created_at=now,
            risk_config=clean_risk,
            execution_guards=clean_guards,
            kind=kind,
            definition=canonical_def,
            definition_sha256=definition_sha256,
            warmup_bars=warmup_bars,
            last_rigor_run_id=None,
        )
        await self._repository.create_strategy(strategy, version)
        await self._audit.record(
            AuditEventDraft(
                action="strategies.create_strategy",
                service="strategies",
                resource_type="strategy",
                resource_id=strategy.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "kind": kind,
                    "blueprint_key": resolved_blueprint_key,
                    "version_id": version.id,
                    "definition_sha256": definition_sha256,
                },
            )
        )
        return strategy, version

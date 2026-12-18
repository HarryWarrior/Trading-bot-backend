"""Export a strategy version configuration as a portable JSON payload."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from strategies_service.application.ports.clock import Clock
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.catalog import get_template
from strategies_service.domain.dsl import format_rule_summaries, parse_strategy_definition
from strategies_service.domain.errors import StrategyNotFound, VersionNotFound
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder


@dataclass(frozen=True)
class StrategyConfigExport:
    export_schema_version: int
    exported_at: datetime
    strategy_id: str
    strategy_name: str
    strategy_description: str | None
    kind: str
    template_key: str | None
    blueprint_key: str | None
    version_id: str
    version_number: int
    causality_mode: str
    notes: str | None
    params: dict[str, Any]
    definition: dict[str, Any] | None
    definition_sha256: str | None
    warmup_bars: int
    risk_config: dict[str, Any] | None
    execution_guards: dict[str, Any] | None
    rule_summary_en: str
    rule_summary_es: str


class ExportStrategyVersion:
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
        *,
        strategy_id: str,
        version_id: str,
    ) -> StrategyConfigExport:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        version = await self._repository.get_version(user_id, strategy_id, version_id)
        if version is None:
            raise VersionNotFound(f"Strategy version {version_id} not found")

        if version.kind == "custom_dsl" and version.definition is not None:
            defn = parse_strategy_definition(version.definition)
            summary_en, summary_es = format_rule_summaries(defn)
        else:
            tmpl_desc = strategy.description or ""
            if version.template_key:
                try:
                    tmpl_desc = get_template(version.template_key).description
                except Exception:
                    pass
            summary_en = f"Template {version.template_key or strategy.template_key or 'custom'}: {tmpl_desc}".strip()
            summary_es = f"Plantilla {version.template_key or strategy.template_key or 'custom'}: {tmpl_desc}".strip()

        now = self._clock.now()
        await self._audit.record(
            AuditEventDraft(
                action="strategies.strategy_exported",
                service="strategies",
                resource_type="strategy_version",
                resource_id=version.id,
                outcome="success",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "strategy_id": strategy.id,
                    "version_id": version.id,
                    "kind": version.kind,
                    "definition_sha256": version.definition_sha256,
                },
            )
        )

        return StrategyConfigExport(
            export_schema_version=1,
            exported_at=now,
            strategy_id=strategy.id,
            strategy_name=strategy.name,
            strategy_description=strategy.description,
            kind=version.kind,
            template_key=version.template_key,
            blueprint_key=strategy.blueprint_key,
            version_id=version.id,
            version_number=version.version_number,
            causality_mode=version.causality_mode,
            notes=version.notes,
            params=dict(version.params),
            definition=dict(version.definition) if version.definition is not None else None,
            definition_sha256=version.definition_sha256,
            warmup_bars=version.warmup_bars,
            risk_config=dict(version.risk_config) if version.risk_config is not None else None,
            execution_guards=(
                dict(version.execution_guards) if version.execution_guards is not None else None
            ),
            rule_summary_en=summary_en,
            rule_summary_es=summary_es,
        )

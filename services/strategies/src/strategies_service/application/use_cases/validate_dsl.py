"""Validate a custom StrategyDefinition AST and return warmup, SHA-256, warnings, and summaries."""

from __future__ import annotations

from typing import Any

from strategies_service.domain.dsl import DslValidationResult, StrategyAstValidator


class ValidateDsl:
    def __init__(self, validator: StrategyAstValidator | None = None) -> None:
        self._validator = validator or StrategyAstValidator()

    def execute(
        self,
        *,
        definition: dict[str, Any],
        risk_config: dict[str, Any] | None = None,
        execution_guards: dict[str, Any] | None = None,
    ) -> DslValidationResult:
        return self._validator.validate(
            definition,
            risk_config=risk_config,
            execution_guards=execution_guards,
        )

"""Verify Spec 010 backtest rigor readiness before Spec 003 paper/live promotion."""

from __future__ import annotations

from dataclasses import dataclass

from strategies_service.application.ports.backtester_gateway import BacktesterGateway
from strategies_service.application.ports.strategy_repository import StrategyRepository
from strategies_service.domain.errors import StrategyNotFound, VersionNotFound
from trading_shared.audit import AuditEventDraft, AuditRecorder, NoOpAuditRecorder

_NON_SINGLE_MODES = frozenset({"is_oos_split", "train_val_test", "walk_forward"})


@dataclass(frozen=True)
class PromotionGateCheck:
    key: str
    label: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class PromotionReadinessResult:
    strategy_id: str
    version_id: str
    definition_sha256: str | None
    matched_run_id: str | None
    paper_ready: bool
    live_ready: bool
    checks: list[PromotionGateCheck]
    blocking_reasons: list[str]


class CheckPromotionReadiness:
    def __init__(
        self,
        repository: StrategyRepository,
        backtester: BacktesterGateway,
        *,
        audit: AuditRecorder | None = None,
    ) -> None:
        self._repository = repository
        self._backtester = backtester
        self._audit = audit or NoOpAuditRecorder()

    async def execute(
        self,
        user_id: str,
        *,
        strategy_id: str,
        version_id: str,
        run_id: str | None = None,
    ) -> PromotionReadinessResult:
        strategy = await self._repository.get_strategy(user_id, strategy_id)
        if strategy is None:
            raise StrategyNotFound(f"Strategy {strategy_id} not found")
        version = await self._repository.get_version(user_id, strategy_id, version_id)
        if version is None:
            raise VersionNotFound(f"Strategy version {version_id} not found")

        run = await self._backtester.get_rigor_run_for_version(
            user_id, strategy_id, version_id, run_id=run_id
        )

        matched_run_id: str | None = None if run is None else run.get("run_id")

        if run is None:
            checks = [
                PromotionGateCheck(
                    key="definition_sha256_match",
                    label="Definition SHA-256 Match",
                    passed=False,
                    detail="No completed backtest run found for this strategy version",
                ),
                PromotionGateCheck(
                    key="data_integrity_passed",
                    label="Data Integrity Passed",
                    passed=False,
                    detail="No completed backtest run available",
                ),
                PromotionGateCheck(
                    key="validation_mode_non_single",
                    label="Out-of-Sample / Walk-Forward Validation",
                    passed=False,
                    detail="No completed backtest run available",
                ),
                PromotionGateCheck(
                    key="benchmark_suite_present",
                    label="Benchmark Suite Present",
                    passed=False,
                    detail="No completed backtest run available",
                ),
                PromotionGateCheck(
                    key="cost_sensitivity_1_5x_tested",
                    label="Cost Sensitivity >= 1.5x Tested",
                    passed=False,
                    detail="No completed backtest run available",
                ),
            ]
        else:
            if version.kind == "custom_dsl":
                sha_ok = (
                    version.definition_sha256 is not None
                    and run.get("definition_sha256") == version.definition_sha256
                )
                sha_detail = (
                    "Backtest run matches version definition_sha256"
                    if sha_ok
                    else "Backtest run definition_sha256 does not match this version"
                )
            else:
                sha_ok = True
                sha_detail = "Template version matched"

            integrity_ok = bool(run.get("data_integrity_passed"))
            val_mode = str(run.get("validation_mode", "single"))
            has_period = bool(run.get("has_period_stability"))
            val_ok = val_mode in _NON_SINGLE_MODES and has_period
            bench_ok = bool(run.get("has_benchmark_suite"))
            multipliers = [float(m) for m in run.get("cost_sensitivity_multipliers", [])]
            cost_ok = any(m >= 1.5 for m in multipliers)

            checks = [
                PromotionGateCheck(
                    key="definition_sha256_match",
                    label="Definition SHA-256 Match",
                    passed=sha_ok,
                    detail=sha_detail,
                ),
                PromotionGateCheck(
                    key="data_integrity_passed",
                    label="Data Integrity Passed",
                    passed=integrity_ok,
                    detail=(
                        "OHLCV integrity check passed"
                        if integrity_ok
                        else "Backtest OHLCV integrity check did not pass"
                    ),
                ),
                PromotionGateCheck(
                    key="validation_mode_non_single",
                    label="Out-of-Sample / Walk-Forward Validation",
                    passed=val_ok,
                    detail=(
                        f"Validated with {val_mode} and PeriodStabilityReport"
                        if val_ok
                        else f"validation_mode={val_mode!r} is single or missing PeriodStabilityReport"
                    ),
                ),
                PromotionGateCheck(
                    key="benchmark_suite_present",
                    label="Benchmark Suite Present",
                    passed=bench_ok,
                    detail=(
                        "Buy-and-Hold and Monte Carlo BenchmarkSuite computed"
                        if bench_ok
                        else "BenchmarkSuite missing on backtest run"
                    ),
                ),
                PromotionGateCheck(
                    key="cost_sensitivity_1_5x_tested",
                    label="Cost Sensitivity >= 1.5x Tested",
                    passed=cost_ok,
                    detail=(
                        "CostSensitivityReport includes >= 1.5x friction sweep"
                        if cost_ok
                        else "CostSensitivityReport missing >= 1.5x friction multiplier"
                    ),
                ),
            ]

        paper_ready = all(c.passed for c in checks)
        live_ready = False
        blocking = [c.detail for c in checks if not c.passed]

        if paper_ready and matched_run_id is not None:
            await self._repository.update_last_rigor_run_id(
                user_id, strategy_id, version_id, matched_run_id
            )

        await self._audit.record(
            AuditEventDraft(
                action="strategies.promotion_readiness",
                service="strategies",
                resource_type="strategy_version",
                resource_id=version_id,
                outcome="success" if paper_ready else "denied",
                actor_role="trader",
                user_id=user_id,
                metadata={
                    "strategy_id": strategy_id,
                    "version_id": version_id,
                    "definition_sha256": version.definition_sha256,
                    "matched_run_id": matched_run_id,
                    "paper_ready": paper_ready,
                },
            )
        )

        return PromotionReadinessResult(
            strategy_id=strategy_id,
            version_id=version_id,
            definition_sha256=version.definition_sha256,
            matched_run_id=matched_run_id,
            paper_ready=paper_ready,
            live_ready=live_ready,
            checks=checks,
            blocking_reasons=blocking,
        )

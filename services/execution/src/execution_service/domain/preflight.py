"""Pure 7-check PreflightReport and dynamic warmup/HTF inspection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from execution_service.domain.parity import ParityDriftReport

LIVE_PREFLIGHT_CHECK_KEYS: tuple[str, ...] = (
    "ea_heartbeat_fresh",
    "trade_mode_is_real",
    "ea_real_execution_unlocked",
    "broker_symbol_verified",
    "warmup_bars_ready",
    "promotion_readiness_passed",
    "demo_gate_and_parity_passed",
    "kill_switch_clear",
)


@dataclass(frozen=True)
class PreflightCheck:
    key: str
    passed: bool
    reason: str
    detail: str | None = None
    label: str = ""


@dataclass(frozen=True)
class PreflightReport:
    deployment_id: str
    ready: bool
    required_warmup_bars: int
    available_bars: int
    blocking_reasons: tuple[str, ...]
    checks: dict[str, PreflightCheck]


@dataclass(frozen=True)
class LivePreflightReport:
    deployment_id: str
    target_account_ref: str
    target_broker_symbol: str
    ready: bool
    required_warmup_bars: int
    available_bars: int
    blocking_reasons: tuple[str, ...]
    checks: tuple[PreflightCheck, ...]


def compute_required_warmup_bars(
    reported_warmup: int,
    params: dict[str, Any] | None = None,
) -> int:
    """Return strategy warmup_bars or derive safely from *_period params."""
    if reported_warmup > 0:
        return reported_warmup
    period_max = max(
        (
            int(v)
            for k, v in (params or {}).items()
            if k.endswith("_period") and isinstance(v, (int, float)) and not isinstance(v, bool)
        ),
        default=20,
    )
    return period_max + 5


def extract_required_htf_timeframes(definition: dict[str, Any] | None) -> tuple[str, ...]:
    """Extract sorted unique HTF timeframes referenced by HigherTimeframeEMA indicators."""
    if not isinstance(definition, dict):
        return ()
    indicators = definition.get("indicators")
    if not isinstance(indicators, list):
        return ()
    found: set[str] = set()
    for ind in indicators:
        if not isinstance(ind, dict):
            continue
        if ind.get("type") != "HigherTimeframeEMA":
            continue
        params = ind.get("params")
        raw_htf = params.get("htf") if isinstance(params, dict) else ind.get("htf")
        if isinstance(raw_htf, str) and raw_htf.strip():
            found.add(raw_htf.strip().upper())
    return tuple(sorted(found))


def evaluate_preflight(
    *,
    deployment_id: str,
    account_connected: bool,
    heartbeat_age_seconds: int | None,
    account_trade_mode: str | None,
    order_execution_enabled: bool,
    broker_symbol: str,
    broker_symbol_available: bool,
    required_warmup_bars: int,
    available_bars: int,
    htf_warmup_ready: bool = True,
    htf_missing_details: str | None = None,
    promotion_readiness_passed: bool,
    promotion_readiness_reasons: Sequence[str] = (),
    kill_switch_active: bool,
    max_heartbeat_age_seconds: int = 120,
) -> PreflightReport:
    """Evaluate all 7 preflight checks required before starting broker_demo."""
    hb_ok = account_connected and (
        heartbeat_age_seconds is None or heartbeat_age_seconds <= max_heartbeat_age_seconds
    )
    hb_reason = (
        "EA heartbeat fresh"
        if hb_ok
        else (
            "No active EA heartbeat for account"
            if not account_connected
            else f"EA heartbeat stale ({heartbeat_age_seconds}s > {max_heartbeat_age_seconds}s)"
        )
    )

    mode_ok = account_trade_mode == "demo"
    mode_reason = (
        "MT5 account is in demo mode"
        if mode_ok
        else f"Account trade_mode is {account_trade_mode!r}; broker_demo requires 'demo'"
    )

    exec_ok = bool(order_execution_enabled)
    exec_reason = (
        "EA order execution enabled"
        if exec_ok
        else "EA order execution is disabled in terminal inputs"
    )

    sym_ok = bool(broker_symbol_available)
    sym_reason = (
        f"Broker symbol {broker_symbol} verified"
        if sym_ok
        else f"Broker symbol {broker_symbol} not available in MT5 bridge quotes"
    )

    bars_ok = available_bars >= required_warmup_bars and htf_warmup_ready
    if bars_ok:
        bars_reason = f"Warmup history ready ({available_bars}/{required_warmup_bars} bars)"
    elif available_bars < required_warmup_bars:
        bars_reason = (
            f"Insufficient closed bars for {broker_symbol}: "
            f"{available_bars} < required {required_warmup_bars}"
        )
    else:
        bars_reason = htf_missing_details or "Higher-timeframe warmup history incomplete"

    ready_ok = bool(promotion_readiness_passed)
    ready_reason = (
        "Strategy promotion readiness passed"
        if ready_ok
        else (
            "; ".join(str(r) for r in promotion_readiness_reasons)
            if promotion_readiness_reasons
            else "Strategy promotion readiness check failed"
        )
    )

    ks_ok = not kill_switch_active
    ks_reason = "Kill switch clear" if ks_ok else "Global kill switch HALT is active"

    checks = {
        "ea_heartbeat_fresh": PreflightCheck("ea_heartbeat_fresh", hb_ok, hb_reason),
        "trade_mode_is_demo": PreflightCheck("trade_mode_is_demo", mode_ok, mode_reason),
        "order_execution_enabled": PreflightCheck("order_execution_enabled", exec_ok, exec_reason),
        "broker_symbol_verified": PreflightCheck("broker_symbol_verified", sym_ok, sym_reason),
        "warmup_bars_ready": PreflightCheck("warmup_bars_ready", bars_ok, bars_reason),
        "promotion_readiness_passed": PreflightCheck(
            "promotion_readiness_passed", ready_ok, ready_reason
        ),
        "kill_switch_clear": PreflightCheck("kill_switch_clear", ks_ok, ks_reason),
    }
    blocking = tuple(c.reason for c in checks.values() if not c.passed)
    return PreflightReport(
        deployment_id=deployment_id,
        ready=len(blocking) == 0,
        required_warmup_bars=required_warmup_bars,
        available_bars=available_bars,
        blocking_reasons=blocking,
        checks=checks,
    )


def evaluate_live_preflight(
    *,
    deployment_id: str,
    target_account_ref: str,
    target_broker_symbol: str,
    account_connected: bool,
    heartbeat_age_seconds: int | None,
    account_trade_mode: str | None,
    order_execution_enabled: bool,
    allow_real_execution: bool,
    broker_symbol_available: bool,
    required_warmup_bars: int,
    available_bars: int,
    htf_warmup_ready: bool = True,
    htf_missing_details: str | None = None,
    promotion_readiness_passed: bool,
    promotion_readiness_reasons: Sequence[str] = (),
    demo_trades_count: int,
    min_paper_trades: int,
    has_unresolved_mismatch: bool,
    parity_report: ParityDriftReport | None,
    demo_orders_queued: int,
    allow_min_lot_floor_override: bool = False,
    kill_switch_active: bool,
    max_heartbeat_age_seconds: int = 120,
) -> LivePreflightReport:
    """Evaluate all 8 fail-closed live preflight checks required before real-money promotion."""
    hb_ok = account_connected and (
        heartbeat_age_seconds is None or heartbeat_age_seconds <= max_heartbeat_age_seconds
    )
    hb_reason = (
        "EA heartbeat fresh"
        if hb_ok
        else (
            "No active EA heartbeat for target account"
            if not account_connected
            else f"EA heartbeat stale ({heartbeat_age_seconds}s > {max_heartbeat_age_seconds}s)"
        )
    )

    mode_ok = account_trade_mode == "real"
    mode_reason = (
        "Target MT5 account is in real mode"
        if mode_ok
        else f"Account trade_mode is {account_trade_mode!r}; real-money promotion requires 'real'"
    )

    unlock_ok = bool(order_execution_enabled) and bool(allow_real_execution)
    if unlock_ok:
        unlock_reason = "EA order execution and AllowRealAccountExecution are unlocked"
    elif not order_execution_enabled:
        unlock_reason = "EA order execution is disabled in terminal inputs"
    else:
        unlock_reason = "EA AllowRealAccountExecution is locked (false) in terminal inputs"

    sym_ok = bool(broker_symbol_available)
    sym_reason = (
        f"Target broker symbol {target_broker_symbol} verified"
        if sym_ok
        else f"Broker symbol {target_broker_symbol} not available on target account quotes"
    )

    bars_ok = available_bars >= required_warmup_bars and htf_warmup_ready
    if bars_ok:
        bars_reason = f"Warmup history ready ({available_bars}/{required_warmup_bars} bars)"
    elif available_bars < required_warmup_bars:
        bars_reason = (
            f"Insufficient closed bars for {target_broker_symbol}: "
            f"{available_bars} < required {required_warmup_bars}"
        )
    else:
        bars_reason = htf_missing_details or "Higher-timeframe warmup history incomplete"

    ready_ok = bool(promotion_readiness_passed)
    ready_reason = (
        "Strategy promotion readiness passed"
        if ready_ok
        else (
            "; ".join(str(r) for r in promotion_readiness_reasons)
            if promotion_readiness_reasons
            else "Strategy promotion readiness check failed"
        )
    )

    gate_reasons: list[str] = []
    if has_unresolved_mismatch:
        gate_reasons.append("Unresolved BookMismatch must be cleared before live promotion")
    if demo_trades_count < min_paper_trades:
        gate_reasons.append(
            f"Need {min_paper_trades} broker_demo closed trades; have {demo_trades_count}"
        )
    if demo_orders_queued <= 0:
        gate_reasons.append("At least one broker_demo order must have been queued before live")
    if parity_report is None:
        gate_reasons.append("Parity drift report unavailable")
    else:
        if parity_report.baseline is None:
            gate_reasons.append("Parity baseline backtest is required for live promotion")
        if not parity_report.sufficient_sample:
            gate_reasons.append(
                f"Parity drift sample insufficient (need >= {min_paper_trades} closed trades)"
            )
        if parity_report.status == "high_drift":
            gate_reasons.append("Parity drift status is high_drift; resolve drift before live")
    if allow_min_lot_floor_override:
        gate_reasons.append("allow_min_lot_floor_override is forbidden on real-money accounts")

    gate_ok = len(gate_reasons) == 0
    gate_reason = (
        "Broker-demo gate and parity drift checks passed" if gate_ok else "; ".join(gate_reasons)
    )

    ks_ok = not kill_switch_active
    ks_reason = "Kill switch clear" if ks_ok else "Global kill switch HALT is active"

    checks = (
        PreflightCheck(
            key="ea_heartbeat_fresh",
            label="EA Heartbeat Fresh",
            passed=hb_ok,
            reason=hb_reason,
            detail=f"account_ref={target_account_ref}",
        ),
        PreflightCheck(
            key="trade_mode_is_real",
            label="Target Account Is Real Mode",
            passed=mode_ok,
            reason=mode_reason,
            detail=f"trade_mode={account_trade_mode}",
        ),
        PreflightCheck(
            key="ea_real_execution_unlocked",
            label="EA Real Execution Unlocked",
            passed=unlock_ok,
            reason=unlock_reason,
            detail=(
                f"order_execution_enabled={order_execution_enabled}, "
                f"allow_real_execution={allow_real_execution}"
            ),
        ),
        PreflightCheck(
            key="broker_symbol_verified",
            label="Target Broker Symbol Verified",
            passed=sym_ok,
            reason=sym_reason,
            detail=f"symbol={target_broker_symbol}",
        ),
        PreflightCheck(
            key="warmup_bars_ready",
            label="Closed-Bar Warmup Ready",
            passed=bars_ok,
            reason=bars_reason,
            detail=f"{available_bars}/{required_warmup_bars}",
        ),
        PreflightCheck(
            key="promotion_readiness_passed",
            label="Strategy Promotion Readiness",
            passed=ready_ok,
            reason=ready_reason,
        ),
        PreflightCheck(
            key="demo_gate_and_parity_passed",
            label="Demo Gate & Parity Check",
            passed=gate_ok,
            reason=gate_reason,
            detail=(
                f"trades={demo_trades_count}/{min_paper_trades}, "
                f"orders_queued={demo_orders_queued}, "
                f"status={parity_report.status if parity_report else 'none'}"
            ),
        ),
        PreflightCheck(
            key="kill_switch_clear",
            label="Kill Switch Clear",
            passed=ks_ok,
            reason=ks_reason,
        ),
    )
    blocking = tuple(c.reason for c in checks if not c.passed)
    return LivePreflightReport(
        deployment_id=deployment_id,
        target_account_ref=target_account_ref,
        target_broker_symbol=target_broker_symbol,
        ready=len(blocking) == 0,
        required_warmup_bars=required_warmup_bars,
        available_bars=available_bars,
        blocking_reasons=blocking,
        checks=checks,
    )

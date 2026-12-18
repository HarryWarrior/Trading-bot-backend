"""Pure 7-check PreflightReport and dynamic warmup/HTF inspection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PreflightCheck:
    key: str
    passed: bool
    reason: str
    detail: str | None = None


@dataclass(frozen=True)
class PreflightReport:
    deployment_id: str
    ready: bool
    required_warmup_bars: int
    available_bars: int
    blocking_reasons: tuple[str, ...]
    checks: dict[str, PreflightCheck]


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

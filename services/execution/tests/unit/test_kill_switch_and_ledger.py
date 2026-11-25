"""Unit tests for global KillSwitch (HALT) and SHA-256 hash-chained audit ledger."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from execution_service.domain.errors import LedgerTampered
from execution_service.domain.kill_switch import KillSwitchState
from execution_service.domain.ledger import build_session_record, verify_ledger_chain

T0 = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def test_kill_switch_activate_and_resume():
    idle = KillSwitchState.idle("u1", T0)
    assert idle.active is False
    halted = idle.activate("Daily limit breach", T0 + timedelta(seconds=5))
    assert halted.active is True
    assert halted.reason == "Daily limit breach"
    resumed = halted.resume(T0 + timedelta(seconds=10))
    assert resumed.active is False


def test_session_record_hash_chain_detects_tampering():
    r1 = build_session_record(
        id="rec-1",
        user_id="u1",
        deployment_id="dep-1",
        seq=1,
        event_type="PAPER_STARTED",
        payload={"symbol": "EURUSD"},
        prev_hash="GENESIS",
        created_at=T0,
    )
    r2 = build_session_record(
        id="rec-2",
        user_id="u1",
        deployment_id="dep-1",
        seq=2,
        event_type="ORDER_PLACED",
        payload={"ticket": 100, "lots": "0.10"},
        prev_hash=r1.record_hash,
        created_at=T0 + timedelta(seconds=5),
    )

    assert verify_ledger_chain([r1, r2]) is True

    # Tamper payload of r1 -> breaks chain integrity
    tampered = replace(r1, payload={"symbol": "XAUUSD"})
    with pytest.raises(LedgerTampered):
        verify_ledger_chain([tampered, r2])

    # Tamper prev_hash of r2 -> breaks link
    broken_link = replace(r2, prev_hash="0" * 64)
    with pytest.raises(LedgerTampered):
        verify_ledger_chain([r1, broken_link])

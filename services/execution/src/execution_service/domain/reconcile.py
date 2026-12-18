"""Hedging-aware position book reconciliation (ai-hedge-fund BookMismatch + Decimal)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ExpectedPositionView:
    position_ticket: int
    symbol: str
    side: str
    volume_lots: Decimal
    entry_price: Decimal = Decimal("0")
    sl: Decimal | None = None
    tp: Decimal | None = None


@dataclass(frozen=True)
class BrokerPositionView:
    ticket: int
    symbol: str
    side: str
    volume_lots: Decimal
    open_price: Decimal
    sl: Decimal | None
    tp: Decimal | None
    profit: Decimal = Decimal("0.00")
    magic: int = 3001
    comment: str = ""


@dataclass(frozen=True)
class BookMismatch:
    symbol: str
    position_ticket: int | None
    reason: str


def reconcile_positions(
    expected: list[ExpectedPositionView],
    actual: list[BrokerPositionView],
    *,
    tracked_magic: int = 3001,
    strict_magic: bool = False,
) -> list[BookMismatch]:
    """Compare expected deployment book against broker positions by MT5 hedging ticket."""
    expected_by_ticket = {e.position_ticket: e for e in expected}
    actual_by_ticket = {a.ticket: a for a in actual}
    mismatches: list[BookMismatch] = []

    for ticket, exp in expected_by_ticket.items():
        act = actual_by_ticket.get(ticket)
        if act is None:
            mismatches.append(
                BookMismatch(
                    symbol=exp.symbol,
                    position_ticket=ticket,
                    reason=f"Expected position ticket {ticket} missing on broker",
                )
            )
            continue
        if act.symbol.upper() != exp.symbol.upper() or act.side.upper() != exp.side.upper():
            mismatches.append(
                BookMismatch(
                    symbol=exp.symbol,
                    position_ticket=ticket,
                    reason=f"Side/symbol mismatch on ticket {ticket}: broker={act.symbol}/{act.side}",
                )
            )
        if abs(act.volume_lots - exp.volume_lots) > Decimal("0.001"):
            mismatches.append(
                BookMismatch(
                    symbol=exp.symbol,
                    position_ticket=ticket,
                    reason=f"Volume mismatch on ticket {ticket}: expected {exp.volume_lots}, got {act.volume_lots}",
                )
            )

    for ticket, act in actual_by_ticket.items():
        belongs_to_bot = (
            act.magic == tracked_magic
            if strict_magic
            else (act.magic == tracked_magic or act.comment.startswith("TB:"))
        )
        if belongs_to_bot and ticket not in expected_by_ticket:
            mismatches.append(
                BookMismatch(
                    symbol=act.symbol,
                    position_ticket=ticket,
                    reason=f"Unexpected tracked broker position ticket {ticket}",
                )
            )
    return mismatches

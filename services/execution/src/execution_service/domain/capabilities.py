"""Explicit broker capability matrix (Lumibot ORDER_SUPPORT clean-room pattern)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BrokerCapabilities:
    broker: str
    hedging_mode: bool
    close_by_ticket_required: bool
    market: bool
    limit: bool
    stop: bool
    bracket: bool
    oco: bool
    trailing: bool


BROKER_CAPABILITIES: dict[str, BrokerCapabilities] = {
    "mt5-hedging": BrokerCapabilities(
        broker="mt5-hedging",
        hedging_mode=True,
        close_by_ticket_required=True,
        market=True,
        limit=True,
        stop=True,
        bracket=True,
        oco=False,
        trailing=False,
    ),
    "mt5-netting": BrokerCapabilities(
        broker="mt5-netting",
        hedging_mode=False,
        close_by_ticket_required=False,
        market=True,
        limit=True,
        stop=True,
        bracket=True,
        oco=False,
        trailing=False,
    ),
    "paper": BrokerCapabilities(
        broker="paper",
        hedging_mode=True,
        close_by_ticket_required=True,
        market=True,
        limit=False,
        stop=False,
        bracket=True,
        oco=False,
        trailing=False,
    ),
}


def get_capabilities(broker_key: str) -> BrokerCapabilities:
    key = broker_key.strip().lower()
    if key in ("mt5", "mt5_hedging", "mt5-bridge"):
        key = "mt5-hedging"
    return BROKER_CAPABILITIES.get(key, BROKER_CAPABILITIES["mt5-hedging"])

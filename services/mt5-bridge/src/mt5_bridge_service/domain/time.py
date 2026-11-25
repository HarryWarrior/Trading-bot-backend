"""Broker server timezone conversion (clean-room port of DST-aware broker clock rules).

MT5 history/bars sometimes arrive in broker server clock (e.g. ``America/New_York+7`` which equals
GMT+2 in US winter and GMT+3 in US summer) rather than UTC. ``ZoneConverter`` evaluates the
offset at each timestamp independently so historical dates across DST boundaries align with UTC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mt5_bridge_service.domain.errors import ServerTimezoneMismatch

_SHIFT_SPEC = re.compile(
    r"^(?P<zone>\S+?)(?P<sign>[+-])(?P<hours>\d{1,2})(?::(?P<minutes>\d{2}))?$"
)
_MAX_SHIFT = timedelta(hours=14)
_MAX_RESIDUAL = timedelta(minutes=10)


def _load_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown time zone {name!r}") from None


def _parse_zone_spec(spec: str) -> tuple[ZoneInfo, timedelta]:
    """Parse ``<IANA zone>`` or ``<IANA zone>+-H[:MM]`` server clock expressions."""
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("time zone spec must not be empty")
    try:
        return _load_zone(cleaned), timedelta(0)
    except ValueError:
        pass
    match = _SHIFT_SPEC.match(cleaned)
    if match is None:
        raise ValueError(
            f"invalid time zone {spec!r}; use e.g. Europe/Athens or America/New_York+7"
        )
    minutes = int(match["minutes"] or 0)
    shift = timedelta(hours=int(match["hours"]), minutes=minutes)
    if minutes >= 60 or shift > _MAX_SHIFT:  # noqa: PLR2004
        raise ValueError(f"invalid time zone shift in {spec!r}")
    return _load_zone(match["zone"]), -shift if match["sign"] == "-" else shift


class TimeConverter(Protocol):
    def to_utc(self, server_time: datetime) -> datetime:
        """Convert naive broker server time into timezone-aware UTC."""
        ...


@dataclass(frozen=True)
class FixedOffsetConverter:
    """Constant offset converter (when a broker never shifts for DST)."""

    offset: timedelta

    def to_utc(self, server_time: datetime) -> datetime:
        if server_time.tzinfo is not None:
            raise ValueError("server_time must be naive (broker server time)")
        return (server_time - self.offset).replace(tzinfo=UTC)


class ZoneConverter:
    """Converts naive broker server timestamps to UTC using DST-aware zone rules."""

    def __init__(self, zone_spec: str) -> None:
        self._spec = zone_spec.strip()
        self._zone, self._shift = _parse_zone_spec(zone_spec)

    @property
    def spec(self) -> str:
        return self._spec

    def to_utc(self, server_time: datetime) -> datetime:
        if server_time.tzinfo is not None:
            raise ValueError("server_time must be naive (broker server time)")
        local = server_time - self._shift
        return local.replace(tzinfo=self._zone, fold=0).astimezone(UTC)

    def verify_against_tick(self, tick_time_server: datetime, utc_now: datetime) -> None:
        """Reject a configured zone if a live server tick sits ahead of that zone's clock."""
        if tick_time_server.tzinfo is not None:
            raise ValueError("tick_time_server must be naive")
        if utc_now.tzinfo is None:
            raise ValueError("utc_now must be timezone-aware")
        now = utc_now.astimezone(UTC)
        raw_offset = tick_time_server - now.replace(tzinfo=None)
        zone_offset = (now.astimezone(self._zone).utcoffset() or timedelta(0)) + self._shift
        if raw_offset - zone_offset > _MAX_RESIDUAL:
            raise ServerTimezoneMismatch()

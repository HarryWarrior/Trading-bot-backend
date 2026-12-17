"""Candle CSV import and symbol discovery use cases."""

from __future__ import annotations

import csv
import io
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from backtester_service.application.ports.gateways import Clock, MarketDataSource
from backtester_service.application.ports.repositories import CandleRepository
from backtester_service.domain.errors import InvalidBacktestRequest, InvalidCandlesCsv
from backtester_service.domain.models import Bar

logger = logging.getLogger(__name__)

_MAX_CSV_ROWS = 50000


def _parse_time(raw: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M"):
            try:
                dt = datetime.strptime(raw.strip(), fmt).replace(tzinfo=UTC)
                return dt
            except ValueError:
                continue
        raise InvalidCandlesCsv(f"Unparseable candle timestamp: {raw!r}") from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_dec(raw: str, col: str) -> Decimal:
    try:
        return Decimal(raw.strip())
    except InvalidOperation as exc:
        raise InvalidCandlesCsv(f"Invalid decimal for {col}: {raw!r}") from exc


class ImportCandlesCsv:
    def __init__(self, candles: CandleRepository, clock: Clock) -> None:
        self._candles = candles
        self._clock = clock

    async def execute(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        csv_content: str,
    ) -> int:
        clean_symbol = symbol.strip().upper()
        clean_tf = timeframe.strip().upper()
        if not clean_symbol or not clean_tf:
            raise InvalidCandlesCsv("symbol and timeframe are required")

        reader = csv.DictReader(io.StringIO(csv_content.strip()))
        if not reader.fieldnames:
            raise InvalidCandlesCsv("CSV header row is required")
        normalized_fields = {f.strip().lower(): f for f in reader.fieldnames}
        required = {"time", "open", "high", "low", "close"}
        if not required <= set(normalized_fields):
            raise InvalidCandlesCsv(f"CSV must include columns {sorted(required)}")

        bars: list[Bar] = []
        for idx, row in enumerate(reader, start=1):
            if idx > _MAX_CSV_ROWS:
                raise InvalidCandlesCsv(f"At most {_MAX_CSV_ROWS} candles per CSV import")
            lowered = {k.strip().lower(): (v or "") for k, v in row.items() if k is not None}
            try:
                bar = Bar(
                    time=_parse_time(lowered["time"]),
                    open=_parse_dec(lowered["open"], "open"),
                    high=_parse_dec(lowered["high"], "high"),
                    low=_parse_dec(lowered["low"], "low"),
                    close=_parse_dec(lowered["close"], "close"),
                    volume=int(float(lowered.get("volume") or lowered.get("tick_volume") or 0)),
                    spread_points=int(float(lowered.get("spread_points") or 0)),
                )
            except (ValueError, InvalidOperation) as exc:
                raise InvalidCandlesCsv(f"Invalid candle row {idx}: {exc}") from exc
            bars.append(bar)

        if not bars:
            raise InvalidCandlesCsv("CSV contains no candle rows")
        bars.sort(key=lambda b: b.time)
        return await self._candles.upsert_candles(user_id, clean_symbol, clean_tf, bars)


class ListCandleSymbols:
    def __init__(
        self,
        candles: CandleRepository,
        market_source: MarketDataSource | None = None,
    ) -> None:
        self._candles = candles
        self._market_source = market_source

    async def execute(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        local_rows = await self._candles.list_symbols(user_id)
        bridge_rows: list[tuple[str, str, int, datetime | None, datetime | None]] = []
        if self._market_source is not None:
            try:
                bridge_rows = await self._market_source.list_available_symbols(user_id)
            except Exception as exc:
                logger.warning("Unable to load bridge candle symbols for user %s: %s", user_id, exc)
                bridge_rows = []
        merged: dict[tuple[str, str], tuple[int, datetime | None, datetime | None]] = {}
        for sym, tf, count, first, last in [*local_rows, *bridge_rows]:
            key = (sym.strip().upper(), tf.strip().upper())
            if key not in merged:
                merged[key] = (count, first, last)
                continue
            prev_count, prev_first, prev_last = merged[key]
            merged_first = (
                first
                if prev_first is None
                else (prev_first if first is None else min(prev_first, first))
            )
            merged_last = (
                last if prev_last is None else (prev_last if last is None else max(prev_last, last))
            )
            merged[key] = (max(prev_count, count), merged_first, merged_last)
        return [
            (sym, tf, cnt, first, last) for (sym, tf), (cnt, first, last) in sorted(merged.items())
        ]


_VALID_SYNC_TIMEFRAMES = frozenset({"M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"})


class SyncCandlesFromBridge:
    def __init__(self, market_source: MarketDataSource) -> None:
        self._market_source = market_source

    async def execute(
        self,
        user_id: str,
        *,
        symbol: str,
        timeframe: str,
        start_date: datetime,
        end_date: datetime,
        account_ref: str | None = None,
    ) -> dict[str, Any]:
        clean_symbol = symbol.strip().upper()
        clean_tf = timeframe.strip().upper()
        if not clean_symbol:
            raise InvalidBacktestRequest("symbol is required")
        if clean_tf not in _VALID_SYNC_TIMEFRAMES:
            raise InvalidBacktestRequest(f"Unsupported timeframe: {timeframe!r}")
        if start_date >= end_date:
            raise InvalidBacktestRequest("start_date must be before end_date")
        return await self._market_source.request_candle_sync(
            user_id,
            symbol=clean_symbol,
            timeframe=clean_tf,
            start=start_date,
            end=end_date,
            account_ref=account_ref,
        )


class GetCandleSyncStatus:
    def __init__(self, market_source: MarketDataSource) -> None:
        self._market_source = market_source

    async def execute(self, user_id: str, command_id: str) -> dict[str, Any]:
        clean_id = command_id.strip()
        if not clean_id:
            raise InvalidBacktestRequest("command_id is required")
        return await self._market_source.get_candle_sync_status(user_id, clean_id)

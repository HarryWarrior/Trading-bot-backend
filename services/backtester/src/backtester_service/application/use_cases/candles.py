"""Candle CSV import and symbol discovery use cases."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from backtester_service.application.ports.gateways import Clock
from backtester_service.application.ports.repositories import CandleRepository
from backtester_service.domain.errors import InvalidCandlesCsv
from backtester_service.domain.models import Bar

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
    def __init__(self, candles: CandleRepository) -> None:
        self._candles = candles

    async def execute(
        self, user_id: str
    ) -> list[tuple[str, str, int, datetime | None, datetime | None]]:
        return await self._candles.list_symbols(user_id)

"""Lazy bounded trade chart context builder with two-anchor truncation."""

from __future__ import annotations

from bisect import bisect_left, bisect_right

from backtester_service.domain.models import Bar, SimulatedTrade, TradeChartContext


def build_trade_chart_context(
    bars: list[Bar],
    trade: SimulatedTrade,
    *,
    bars_before: int = 60,
    bars_after: int = 30,
    max_bars: int = 200,
) -> TradeChartContext:
    """Slice a trade chart window capped at ``max_bars`` (two-anchor truncation if longer)."""
    if not bars:
        return TradeChartContext(
            trade=trade,
            bars=[],
            entry_bar_index=0,
            exit_bar_index=0,
            window_truncated=False,
            anchor_gap_bars=0,
        )

    times = [b.time for b in bars]
    entry_pos = bisect_left(times, trade.entry_time)
    if entry_pos >= len(bars):
        entry_pos = len(bars) - 1

    exit_pos = bisect_right(times, trade.exit_time) - 1
    if exit_pos < entry_pos:
        exit_pos = entry_pos
    if exit_pos >= len(bars):
        exit_pos = len(bars) - 1

    start_idx = max(0, entry_pos - bars_before)
    end_idx = min(len(bars) - 1, exit_pos + bars_after)
    total_len = end_idx - start_idx + 1

    if total_len <= max_bars:
        sliced = list(bars[start_idx : end_idx + 1])
        return TradeChartContext(
            trade=trade,
            bars=sliced,
            entry_bar_index=entry_pos - start_idx,
            exit_bar_index=exit_pos - start_idx,
            window_truncated=False,
            anchor_gap_bars=0,
        )

    # Two-anchor truncation: preserve entry neighborhood + exit neighborhood within max_bars
    head_cap = max_bars // 2
    if (entry_pos - start_idx + 1) <= head_cap:
        head_start = start_idx
        head_end = min(exit_pos - 1, head_start + head_cap - 1)
    else:
        head_start = entry_pos - (head_cap - 1)
        head_end = entry_pos

    head_len = head_end - head_start + 1
    tail_cap = max(1, max_bars - head_len)
    tail_post = min(end_idx - exit_pos, max(0, tail_cap - 1))
    tail_end = exit_pos + tail_post
    tail_start = max(head_end + 1, tail_end - tail_cap + 1)

    head_bars = bars[head_start : head_end + 1]
    tail_bars = bars[tail_start : tail_end + 1]
    anchor_gap = max(0, tail_start - head_end - 1)

    return TradeChartContext(
        trade=trade,
        bars=[*head_bars, *tail_bars],
        entry_bar_index=entry_pos - head_start,
        exit_bar_index=len(head_bars) + (exit_pos - tail_start),
        window_truncated=True,
        anchor_gap_bars=anchor_gap,
    )

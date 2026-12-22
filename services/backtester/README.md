# Backtester Service

Causal `advance()` strategy backtester with pessimistic SL-before-TP intra-bar collision resolution, spread/slippage/commission modeling, pure Python/NumPy risk metrics, and user-isolated OHLCV candle storage (Spec 003).

- **Port:** 8007
- **Database:** `backtester_db` (`backtest_runs`, `backtest_trades`, `backtest_benchmarks`, `candles`)
- **Internal Routes:** `GET /api/v1/backtester/internal/runs/rigor` (`X-Service-Key`) for `strategies` promotion-readiness checks.

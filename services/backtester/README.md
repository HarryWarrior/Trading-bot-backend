# Backtester Service

Causal `advance()` strategy backtester with pessimistic SL-before-TP intra-bar collision resolution, spread/slippage/commission modeling, pure Python/NumPy risk metrics, and user-isolated OHLCV candle storage (Spec 003).

- **Port:** 8007
- **Database:** `backtester_db` (`backtest_runs`, `candles`)

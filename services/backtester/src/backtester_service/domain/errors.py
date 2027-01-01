"""Domain errors for the backtester service."""


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http_status = 400


class BacktestNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Backtest run {run_id} not found")
        self.run_id = run_id


class InvalidCandlesCsv(DomainError):
    code = "INVALID_CANDLES_CSV"
    http_status = 422


class InsufficientCandles(DomainError):
    code = "INSUFFICIENT_CANDLES"
    http_status = 422


class UpstreamUnavailable(DomainError):
    code = "UPSTREAM_UNAVAILABLE"
    http_status = 503


class InvalidBacktestRequest(DomainError):
    code = "INVALID_BACKTEST_REQUEST"
    http_status = 422


class SyncCommandNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404

    def __init__(self, command_id: str) -> None:
        super().__init__(f"Candle sync command {command_id} not found")
        self.command_id = command_id


class BacktestTradeNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404

    def __init__(self, run_id: str, trade_number: int) -> None:
        super().__init__(f"Trade #{trade_number} not found in backtest run {run_id}")
        self.run_id = run_id
        self.trade_number = trade_number


class BacktestBatchNotFound(DomainError):
    code = "BACKTEST_BATCH_NOT_FOUND"
    http_status = 404

    def __init__(self, batch_id: str) -> None:
        super().__init__(f"Backtest batch {batch_id} not found")
        self.batch_id = batch_id

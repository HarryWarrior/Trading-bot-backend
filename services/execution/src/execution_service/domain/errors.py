"""Domain errors for the execution service."""


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http_status = 400


class DeploymentNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class DeploymentConflict(DomainError):
    code = "DEPLOYMENT_CONFLICT"
    http_status = 409


class InvalidExecutionRequest(DomainError):
    code = "INVALID_EXECUTION_REQUEST"
    http_status = 422


class MandateRejected(DomainError):
    code = "MANDATE_REJECTED"
    http_status = 400


class MandateExpired(DomainError):
    code = "MANDATE_EXPIRED"
    http_status = 403


class SymbolNotAllowed(DomainError):
    code = "SYMBOL_NOT_ALLOWED"
    http_status = 403


class DailyLossLimitBreached(DomainError):
    code = "DAILY_LOSS_LIMIT_BREACHED"
    http_status = 403


class MaxPositionsReached(DomainError):
    code = "MAX_POSITIONS_REACHED"
    http_status = 403


class KillSwitchActive(DomainError):
    code = "KILL_SWITCH_ACTIVE"
    http_status = 423

    def __init__(self, message: str = "Global kill switch HALT is active") -> None:
        super().__init__(message)


class ClosedMarketOrderMutationError(DomainError):
    code = "CLOSED_MARKET"
    http_status = 409

    def __init__(self, message: str = "Market is closed for order mutation") -> None:
        super().__init__(message)


class StaleMarketData(DomainError):
    code = "STALE_MARKET_DATA"
    http_status = 503


class PromotionGateRejected(DomainError):
    code = "PROMOTION_GATE_REJECTED"
    http_status = 409


class PromotionGateBlocked(DomainError):
    code = "PROMOTION_GATE_BLOCKED"
    http_status = 409


class AccountModeMismatch(DomainError):
    code = "ACCOUNT_MODE_MISMATCH"
    http_status = 409


class BookMismatchError(DomainError):
    code = "BOOK_MISMATCH"
    http_status = 409


class BrokerAmbiguousTimeout(DomainError):
    code = "BROKER_AMBIGUOUS_TIMEOUT"
    http_status = 504


class BrokerUnavailable(DomainError):
    code = "BROKER_UNAVAILABLE"
    http_status = 503


class LedgerTampered(DomainError):
    code = "LEDGER_TAMPERED"
    http_status = 500


class VersionSaveRequired(DomainError):
    code = "VERSION_SAVE_REQUIRED"
    http_status = 409


class PreflightFailed(DomainError):
    code = "PREFLIGHT_FAILED"
    http_status = 409


class BacktestRunNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class BacktestNotCompleted(DomainError):
    code = "BACKTEST_NOT_COMPLETED"
    http_status = 409


class SandboxExecutionForbidden(DomainError):
    code = "SANDBOX_EXECUTION_FORBIDDEN"
    http_status = 403


class RiskDisclaimerRequired(DomainError):
    code = "RISK_DISCLAIMER_REQUIRED"
    http_status = 400


class DisclaimerVersionMismatch(DomainError):
    code = "DISCLAIMER_VERSION_MISMATCH"
    http_status = 409


class LivePreflightFailed(DomainError):
    code = "LIVE_PREFLIGHT_FAILED"
    http_status = 409


class ManualResumeRequired(DomainError):
    code = "MANUAL_RESUME_REQUIRED"
    http_status = 409

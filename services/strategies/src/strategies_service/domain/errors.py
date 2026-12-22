"""Domain errors for the strategies service."""

from typing import Any


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http_status = 400


class InvalidStrategyName(DomainError):
    code = "INVALID_STRATEGY_NAME"
    http_status = 400


class UnknownTemplate(DomainError):
    code = "UNKNOWN_STRATEGY_TEMPLATE"
    http_status = 400


class UnknownBlueprint(DomainError):
    code = "UNKNOWN_BLUEPRINT"
    http_status = 400


class InvalidStrategyParams(DomainError):
    code = "INVALID_STRATEGY_PARAMS"
    http_status = 400


class InvalidDslDefinition(DomainError):
    code = "VALIDATION_ERROR"
    http_status = 422

    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.details = details or []


class DuplicateStrategyName(DomainError):
    code = "DUPLICATE_STRATEGY_NAME"
    http_status = 409


class StrategyLocked(DomainError):
    code = "STRATEGY_LOCKED"
    http_status = 409


class StrategyNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class VersionNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class UpstreamUnavailable(DomainError):
    code = "BACKTESTER_UNAVAILABLE"
    http_status = 503

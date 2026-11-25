"""Domain errors for the strategies service."""


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http_status = 400


class InvalidStrategyName(DomainError):
    code = "INVALID_STRATEGY_NAME"
    http_status = 400


class UnknownTemplate(DomainError):
    code = "UNKNOWN_STRATEGY_TEMPLATE"
    http_status = 400


class InvalidStrategyParams(DomainError):
    code = "INVALID_STRATEGY_PARAMS"
    http_status = 400


class DuplicateStrategyName(DomainError):
    code = "DUPLICATE_STRATEGY_NAME"
    http_status = 409


class StrategyNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class VersionNotFound(DomainError):
    code = "NOT_FOUND"
    http_status = 404

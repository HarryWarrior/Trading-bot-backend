"""Domain errors for the audit service."""


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http_status = 400


class InvalidAuditEvent(DomainError):
    code = "INVALID_AUDIT_EVENT"
    http_status = 400


class AuditEventNotFound(DomainError):
    code = "AUDIT_EVENT_NOT_FOUND"
    http_status = 404

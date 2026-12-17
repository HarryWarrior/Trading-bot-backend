"""Structured single-line UTC JSON logging with contextvar and secret redaction."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from trading_shared.context import (
    get_http_method,
    get_http_path,
    get_request_id,
    get_service_name,
    get_user_id,
    set_service_name,
)
from trading_shared.redaction import redact_mapping, scrub_string

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)

_SCHEMA_KEYS = frozenset(
    {
        "timestamp",
        "level",
        "service",
        "logger",
        "message",
        "request_id",
        "user_id",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "exc_info",
        "trace_id",
        "span_id",
    }
)


class JsonFormatter(logging.Formatter):
    """Formats every LogRecord as a single-line UTC ISO-8601 JSON object."""

    def __init__(self, service_name: str | None = None) -> None:
        super().__init__()
        self._default_service = service_name

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat().replace("+00:00", "Z")
        exc_text: str | None = None
        if record.exc_info:
            exc_text = scrub_string(self.formatException(record.exc_info))
        elif record.exc_text:
            exc_text = scrub_string(str(record.exc_text))

        service = getattr(record, "service", None) or self._default_service or get_service_name()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "service": service,
            "logger": record.name,
            "message": scrub_string(record.getMessage()),
            "request_id": getattr(record, "request_id", None) or get_request_id(),
            "user_id": getattr(record, "user_id", None) or get_user_id(),
            "method": getattr(record, "method", None) or get_http_method(),
            "path": getattr(record, "path", None) or get_http_path(),
            "status_code": getattr(record, "status_code", None),
            "duration_ms": getattr(record, "duration_ms", None),
            "exc_info": exc_text,
            "trace_id": getattr(record, "trace_id", None),
            "span_id": getattr(record, "span_id", None),
        }

        extra_fields = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _STANDARD_RECORD_ATTRS and key not in _SCHEMA_KEYS
        }
        if extra_fields:
            payload.update(redact_mapping(extra_fields))

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str, service_name: str = "service") -> None:
    """Configure root and uvicorn JSON logging to stdout once per process."""
    set_service_name(service_name)
    resolved_level = level.upper()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service_name=service_name))

    logging.basicConfig(level=resolved_level, handlers=[handler], force=True)

    for logger_name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(logger_name)
        uv_logger.handlers = [handler]
        uv_logger.setLevel(resolved_level)
        uv_logger.propagate = False

    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.handlers.clear()
    uvicorn_access.propagate = False
    uvicorn_access.setLevel(logging.CRITICAL + 1)

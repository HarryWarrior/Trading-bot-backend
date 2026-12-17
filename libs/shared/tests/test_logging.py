import io
import json
import logging

from trading_shared.context import (
    http_method_var,
    http_path_var,
    request_id_var,
    user_id_var,
)
from trading_shared.logging import JsonFormatter, configure_logging


def test_json_formatter_outputs_single_line_utc_schema_and_scrubs_secrets():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter(service_name="analytics"))

    log = logging.getLogger("test.json.logger")
    log.handlers = [handler]
    log.setLevel(logging.INFO)
    log.propagate = False

    rid = request_id_var.set("req-abc-1")
    uid = user_id_var.set("usr-99")
    m = http_method_var.set("POST")
    p = http_path_var.set("/api/v1/analytics/summary")
    try:
        try:
            raise RuntimeError(
                "Connect failed for mongodb://admin:topsecret@mongo:27017 with Bearer tok.en.123"
            )
        except RuntimeError:
            log.exception(
                "Upstream failed with X-Service-Key: svc-999",
                extra={
                    "status_code": 502,
                    "duration_ms": 12.34,
                    "payload": {"password": "pw", "token_id": "tok_1"},
                },
            )
    finally:
        http_path_var.reset(p)
        http_method_var.reset(m)
        user_id_var.reset(uid)
        request_id_var.reset(rid)

    lines = stream.getvalue().strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])

    assert record["timestamp"].endswith("Z")
    assert record["level"] == "ERROR"
    assert record["service"] == "analytics"
    assert record["logger"] == "test.json.logger"
    assert record["request_id"] == "req-abc-1"
    assert record["user_id"] == "usr-99"
    assert record["method"] == "POST"
    assert record["path"] == "/api/v1/analytics/summary"
    assert record["status_code"] == 502
    assert record["duration_ms"] == 12.34
    assert record["trace_id"] is None
    assert record["span_id"] is None
    assert "svc-999" not in record["message"]
    assert "topsecret" not in record["exc_info"]
    assert "tok.en.123" not in record["exc_info"]
    assert record["payload"]["password"] == "[REDACTED]"
    assert record["payload"]["token_id"] == "tok_1"


def test_configure_logging_backwards_compatible_and_configures_uvicorn():
    configure_logging("INFO")
    configure_logging("DEBUG", service_name="journal")

    root = logging.getLogger()
    assert root.level == logging.DEBUG
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)

    uvicorn_err = logging.getLogger("uvicorn.error")
    assert uvicorn_err.propagate is False
    assert any(isinstance(h.formatter, JsonFormatter) for h in uvicorn_err.handlers)

    uvicorn_access = logging.getLogger("uvicorn.access")
    assert uvicorn_access.handlers == []
    assert uvicorn_access.propagate is False

import json
import logging

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from trading_shared.context import get_request_id, get_user_id, set_user_id
from trading_shared.errors import register_error_handlers
from trading_shared.logging import configure_logging
from trading_shared.request_id import RequestIdMiddleware


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)

    @app.get("/ping")
    async def ping(request: Request):
        set_user_id("usr-ctx-1")
        return {
            "state_id": request.state.request_id,
            "ctx_id": get_request_id(),
            "ctx_user": get_user_id(),
        }

    @app.get("/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/crash")
    async def crash():
        raise RuntimeError("boom")

    return TestClient(app, raise_server_exceptions=False)


def test_request_id_is_echoed_and_bound_to_context_and_reset():
    response = _client().get("/ping?token=secret-query", headers={"X-Request-ID": "abc-123.xyz_9"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "abc-123.xyz_9"
    assert response.json() == {
        "state_id": "abc-123.xyz_9",
        "ctx_id": "abc-123.xyz_9",
        "ctx_user": "usr-ctx-1",
    }
    assert get_request_id() is None
    assert get_user_id() is None


def test_invalid_request_id_is_replaced_with_uuid_hex():
    for bad in ("bad\nheader", "has space", "a" * 65, "semi;colon"):
        response = _client().get("/ping", headers={"X-Request-ID": bad})
        rid = response.headers["X-Request-ID"]
        assert rid != bad
        assert len(rid) == 32


def test_request_id_is_generated_and_echoed_on_500():
    client = _client()
    first = client.get("/ping").headers["X-Request-ID"]
    second = client.get("/ping").headers["X-Request-ID"]
    assert len(first) == 32
    assert first != second

    err = client.get("/crash", headers={"X-Request-ID": "err-trace-1"})
    assert err.status_code == 500
    assert err.headers["X-Request-ID"] == "err-trace-1"
    assert err.json()["request_id"] == "err-trace-1"


def test_access_log_levels_and_no_query_params(capsys):
    configure_logging("DEBUG", service_name="test-svc")
    client = _client()
    client.get("/health")
    client.get("/ping?secret=should-not-appear", headers={"X-Request-ID": "req-log-1"})

    out_lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    access_logs = [entry for entry in out_lines if entry.get("logger") == "trading_shared.access"]

    health_log = next(e for e in access_logs if e["path"] == "/health")
    ping_log = next(e for e in access_logs if e["path"] == "/ping")

    assert health_log["level"] == "DEBUG"
    assert health_log["status_code"] == 200
    assert isinstance(health_log["duration_ms"], float)

    assert ping_log["level"] == "INFO"
    assert ping_log["request_id"] == "req-log-1"
    assert ping_log["user_id"] == "usr-ctx-1"
    assert ping_log["method"] == "GET"
    assert ping_log["path"] == "/ping"
    assert "should-not-appear" not in json.dumps(ping_log)
    logging.getLogger().handlers.clear()

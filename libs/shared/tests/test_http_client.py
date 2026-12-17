import httpx

from trading_shared.context import request_id_var
from trading_shared.http_client import create_async_client, outbound_trace_headers


def test_outbound_trace_headers_injects_request_id_without_overwriting_explicit():
    assert outbound_trace_headers({"X-Service-Key": "k"}) == {"X-Service-Key": "k"}

    tok = request_id_var.set("req-trace-99")
    try:
        headers = outbound_trace_headers({"X-Service-Key": "k"})
        assert headers == {"X-Service-Key": "k", "X-Request-ID": "req-trace-99"}

        explicit = outbound_trace_headers({"x-request-id": "custom-id"})
        assert explicit == {"x-request-id": "custom-id"}
    finally:
        request_id_var.reset(tok)


async def test_create_async_client_propagates_request_id_via_hook():
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    tok = request_id_var.set("req-hop-1")
    try:
        async with create_async_client(
            base_url="http://upstream.test", transport=httpx.MockTransport(handler)
        ) as client:
            await client.get("/check")
            await client.get("/override", headers={"X-Request-ID": "explicit-hop"})
    finally:
        request_id_var.reset(tok)

    assert seen[0]["x-request-id"] == "req-hop-1"
    assert seen[1]["x-request-id"] == "explicit-hop"

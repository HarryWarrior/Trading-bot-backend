from trading_shared.context import (
    get_http_method,
    get_http_path,
    get_request_id,
    get_service_name,
    get_user_id,
    http_method_var,
    http_path_var,
    request_id_var,
    service_name_var,
    set_request_id,
    set_service_name,
    set_user_id,
    user_id_var,
)


def test_context_vars_default_and_roundtrip():
    assert get_request_id() is None
    assert get_user_id() is None
    assert get_http_method() is None
    assert get_http_path() is None
    assert get_service_name() == "service"

    rid_tok = set_request_id("req-123")
    uid_tok = set_user_id("usr-456")
    svc_tok = set_service_name("analytics")
    method_tok = http_method_var.set("GET")
    path_tok = http_path_var.set("/api/v1/analytics/summary")
    try:
        assert request_id_var.get() == "req-123"
        assert get_request_id() == "req-123"
        assert user_id_var.get() == "usr-456"
        assert get_user_id() == "usr-456"
        assert service_name_var.get() == "analytics"
        assert get_service_name() == "analytics"
        assert get_http_method() == "GET"
        assert get_http_path() == "/api/v1/analytics/summary"
    finally:
        http_path_var.reset(path_tok)
        http_method_var.reset(method_tok)
        service_name_var.reset(svc_tok)
        user_id_var.reset(uid_tok)
        request_id_var.reset(rid_tok)

    assert get_request_id() is None
    assert get_user_id() is None
    assert get_service_name() == "service"

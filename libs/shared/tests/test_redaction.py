from trading_shared.redaction import REDACTED, redact_mapping, redact_value, scrub_string


def test_redact_mapping_redacts_sensitive_keys_recursively():
    payload = {
        "user_id": "usr_1",
        "token_id": "tok_abc",
        "password": "p1",
        "Current_Password": "p2",
        "new_password": "p3",
        "token": "raw-token",
        "access_token": "jwt-access",
        "refresh_token": "jwt-refresh",
        "ingest_token": "ea-ingest",
        "secret": "s",
        "JWT_SECRET_KEY": "k",
        "api_key": "ak",
        "Authorization": "Bearer xyz.123",
        "X-Service-Key": "svc-key-123",
        "cookie": "session=abc",
        "Set-Cookie": "sid=xyz",
        "otp": "123456",
        "mongodb_url": "mongodb://admin:secret@db:27017",
        "nested": {
            "client_secret": "cs",
            "items": [
                {"my_api_key": "ak2", "safe": "ok"},
                {"email_otp": "654321"},
            ],
        },
    }

    redacted = redact_mapping(payload)

    assert redacted["user_id"] == "usr_1"
    assert redacted["token_id"] == "tok_abc"
    for key in (
        "password",
        "Current_Password",
        "new_password",
        "token",
        "access_token",
        "refresh_token",
        "ingest_token",
        "secret",
        "JWT_SECRET_KEY",
        "api_key",
        "Authorization",
        "X-Service-Key",
        "cookie",
        "Set-Cookie",
        "otp",
        "mongodb_url",
    ):
        assert redacted[key] == REDACTED, f"{key} was not redacted"

    assert redacted["nested"]["client_secret"] == REDACTED
    assert redacted["nested"]["items"][0]["my_api_key"] == REDACTED
    assert redacted["nested"]["items"][0]["safe"] == "ok"
    assert redacted["nested"]["items"][1]["email_otp"] == REDACTED
    # Original input is not mutated
    assert payload["password"] == "p1"


def test_scrub_string_masks_bearer_mongo_and_service_key():
    raw = (
        "Failed calling upstream with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def "
        "on mongodb+srv://trader:s3cr3tPass@cluster0.mongodb.net/db "
        "and mongodb://root:pw123@localhost:27017/auth_db "
        "with X-Service-Key: super-secret-key-999 and {'x-service-key': 'inline-key'}"
    )
    scrubbed = scrub_string(raw)

    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "Bearer [REDACTED]" in scrubbed
    assert "s3cr3tPass" not in scrubbed
    assert "mongodb+srv://[REDACTED]@cluster0.mongodb.net/db" in scrubbed
    assert "pw123" not in scrubbed
    assert "mongodb://[REDACTED]@localhost:27017/auth_db" in scrubbed
    assert "super-secret-key-999" not in scrubbed
    assert "inline-key" not in scrubbed


def test_redact_value_scrubs_strings_inside_safe_keys():
    data = {"error": "Auth failed: Bearer secret.jwt.token on mongodb://u:p@host:27017"}
    cleaned = redact_value(data)
    assert "secret.jwt.token" not in cleaned["error"]
    assert "u:p@" not in cleaned["error"]

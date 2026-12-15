"""Gateway API validation, health/readiness, and secret redaction tests."""

import logging

import pytest

from app.config import Settings
from tests.conftest import (
    TEST_ADMIN_KEY,
    FakeProvider,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)


@pytest.mark.asyncio
async def test_health_and_readiness_endpoints(gateway_app, test_settings: Settings) -> None:
    async with make_async_client(gateway_app) as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert "X-Request-ID" in health.headers

        ready = await client.get("/ready")
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready", "database": "ok"}
        assert test_settings.ADMIN_API_KEY.get_secret_value() not in health.text
        assert test_settings.GEMINI_API_KEY.get_secret_value() not in ready.text


@pytest.mark.asyncio
async def test_readiness_returns_503_when_database_fails(make_app) -> None:
    bad_settings = Settings(
        GEMINI_API_KEY="AIzaFakeKey",
        GEMINI_MODEL="gemini-3.5-flash-lite",
        DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:59999/does_not_exist",
        ADMIN_API_KEY=TEST_ADMIN_KEY,
        APP_ENV="test",
    )
    app = make_app(settings_override=bad_settings)
    async with make_async_client(app) as client:
        ready = await client.get("/ready")
        assert ready.status_code == 503
        assert ready.json() == {"status": "not_ready", "database": "unavailable"}
        assert "postgres:postgres" not in ready.text


@pytest.mark.asyncio
async def test_chat_completion_response_and_input_validation(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="validation-key", request_budget=5)
        headers = bearer_headers(issued["api_key"])

        valid = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "messages": [
                    {"role": "system", "content": "You are concise."},
                    {"role": "user", "content": "Explain B-tree indexes."},
                ],
                "temperature": 0.3,
                "max_tokens": 200,
            },
        )
        assert valid.status_code == 200
        body = valid.json()
        assert body["id"].startswith("chatcmpl_req_")
        assert body["object"] == "chat.completion"
        assert body["model"] == "gemini-3.5-flash-lite"
        assert body["choices"][0]["message"]["role"] == "assistant"
        assert body["choices"][0]["finish_reason"] == "stop"
        assert body["usage"]["prompt_tokens"] == 20
        assert body["usage"]["completion_tokens"] == 12
        assert body["usage"]["total_tokens"] == 32
        assert body["usage"]["estimated_cost_usd"] == 0.0
        assert body["usage"]["usage_metadata_available"] is True

        invalid_cases = [
            {"messages": [{"role": "system", "content": "Only system"}]},
            {"messages": [{"role": "user", "content": "hello"}], "temperature": -0.1},
            {"messages": [{"role": "user", "content": "hello"}], "temperature": 2.5},
            {"messages": [{"role": "user", "content": "hello"}], "max_tokens": 0},
            {"messages": [{"role": "user", "content": "hello"}], "tools": []},
            {"messages": [{"role": "user", "content": "hello"}], "top_p": 0.9},
        ]
        for bad in invalid_cases:
            resp = await client.post("/v1/chat/completions", headers=headers, json=bad)
            assert resp.status_code == 422
            assert "error" in resp.json()

    assert len(fake_provider.calls) == 1


@pytest.mark.asyncio
async def test_no_secrets_leak_into_responses_or_logs(
    gateway_app,
    caplog: pytest.LogCaptureFixture,
    test_settings: Settings,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="log-check", request_budget=2)
        virtual_key = issued["api_key"]

        resp = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(virtual_key),
            json={"messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 200
        assert virtual_key not in resp.text
        assert test_settings.GEMINI_API_KEY.get_secret_value() not in resp.text
        assert TEST_ADMIN_KEY not in resp.text

    joined_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert virtual_key not in joined_logs
    assert test_settings.GEMINI_API_KEY.get_secret_value() not in joined_logs
    assert TEST_ADMIN_KEY not in joined_logs


def test_secret_redacting_log_filter_masks_keys_and_bearer_tokens() -> None:
    from app.logging_config import SecretRedactingFilter, redact_sensitive_text

    raw = (
        "Authorization: Bearer super-secret-admin-token "
        "key=gw_abcdef1234567890abcdef123456 "
        "gemini=AIzaSyDummySecretValue1234567890 "
        "aq_key=AQ.Ab8DummySecretValue1234567890"
    )
    masked = redact_sensitive_text(raw)
    assert "super-secret-admin-token" not in masked
    assert "gw_abcdef1234567890abcdef123456" not in masked
    assert "AIzaSyDummySecretValue1234567890" not in masked
    assert "AQ.Ab8DummySecretValue1234567890" not in masked
    assert "gw_***REDACTED***" in masked
    assert "AIza***REDACTED***" in masked
    assert "AQ.***REDACTED***" in masked

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed with key %s",
        args=("gw_abcdef1234567890abcdef123456",),
        exc_info=None,
    )
    assert SecretRedactingFilter().filter(record) is True
    assert "gw_abcdef1234567890abcdef123456" not in record.getMessage()


@pytest.mark.asyncio
async def test_explicit_allowlist_model_parameter(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="model-allowlist", request_budget=3)
        headers = bearer_headers(issued["api_key"])

        allowed = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "gemini-3.5-flash-lite",
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert allowed.status_code == 200

        blocked = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "gemini-4-carbon",
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "unsupported_model"

    assert len(fake_provider.calls) == 1


def test_settings_load_empty_and_csv_lists_from_dotenv(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "DATABASE_URL",
        "ADMIN_API_KEY",
        "GEMINI_MODEL",
        "ALLOWED_GEMINI_MODELS",
        "CORS_ALLOWED_ORIGINS",
    ):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "ADMIN_API_KEY=test-admin-secret",
                "DATABASE_URL=postgres://user:pass@db.example.com:5432/postgres?sslmode=require",
                "GEMINI_MODEL=gemini-3.5-flash-lite",
                "ALLOWED_GEMINI_MODELS=gemini-3.5-flash-lite,gemini-4-hydrogen",
                "CORS_ALLOWED_ORIGINS=",
            ]
        ),
        encoding="utf-8",
    )
    loaded = Settings(_env_file=env_file)
    assert loaded.CORS_ALLOWED_ORIGINS == []
    assert loaded.ALLOWED_GEMINI_MODELS == ["gemini-3.5-flash-lite", "gemini-4-hydrogen"]
    assert (
        loaded.DATABASE_URL
        == "postgresql+psycopg://user:pass@db.example.com:5432/postgres?sslmode=require"
    )


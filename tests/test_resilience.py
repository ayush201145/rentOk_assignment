"""Provider adapter, error mapping, bounded retries, and failure persistence tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import pytest
from google.genai import errors as genai_errors
from google.genai import types
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import UsageLog
from app.providers.base import (
    ProviderAuthError,
    ProviderContentError,
    ProviderMessage,
    ProviderQuotaError,
    ProviderRequest,
    ProviderResponse,
    ProviderTimeoutError,
    ProviderTransientError,
)
from app.providers.gemini import GeminiProvider, extract_gemini_response, map_messages_to_gemini
from tests.conftest import (
    FakeProvider,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)


def _sample_provider_request(model: str = "gemini-3.5-flash-lite") -> ProviderRequest:
    return ProviderRequest(
        request_id="req_unit_test",
        model=model,
        messages=(
            ProviderMessage(role="system", content="Be brief."),
            ProviderMessage(role="user", content="Hi"),
            ProviderMessage(role="assistant", content="Hello!"),
            ProviderMessage(role="user", content="Explain indexes."),
        ),
        temperature=0.2,
        max_tokens=150,
    )


def test_message_mapping_and_thought_part_filtering() -> None:
    req = _sample_provider_request()
    system_instruction, contents = map_messages_to_gemini(req.messages)

    assert system_instruction == "Be brief."
    assert len(contents) == 3
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[0].parts[0].text == "Hi"
    assert contents[1].parts[0].text == "Hello!"
    assert contents[2].parts[0].text == "Explain indexes."

    fake_resp = SimpleNamespace(
        prompt_feedback=None,
        model_version="gemini-3.5-flash-lite",
        candidates=[
            SimpleNamespace(
                finish_reason=types.FinishReason.STOP,
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(text="internal reasoning", thought=True),
                        SimpleNamespace(text="An index speeds up queries.", thought=False),
                    ]
                ),
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=15,
            candidates_token_count=8,
            thoughts_token_count=42,
            total_token_count=65,
        ),
    )

    parsed = extract_gemini_response(fake_resp, fallback_model="gemini-3.5-flash-lite")
    assert parsed.content == "An index speeds up queries."
    assert parsed.finish_reason == "stop"
    assert parsed.input_tokens == 15
    assert parsed.output_tokens == 8
    assert parsed.thinking_tokens == 42
    assert parsed.total_tokens == 65
    assert parsed.usage_metadata_available is True


def test_missing_usage_metadata_and_safety_or_empty_responses() -> None:
    no_usage_resp = SimpleNamespace(
        prompt_feedback=None,
        model_version=None,
        candidates=[
            SimpleNamespace(
                finish_reason=types.FinishReason.MAX_TOKENS,
                content=SimpleNamespace(
                    parts=[SimpleNamespace(text="Partial text", thought=False)]
                ),
            )
        ],
        usage_metadata=None,
    )
    parsed = extract_gemini_response(no_usage_resp, fallback_model="gemini-3.5-flash-lite")
    assert parsed.finish_reason == "length"
    assert parsed.usage_metadata_available is False
    assert parsed.input_tokens is None
    assert parsed.output_tokens is None
    assert parsed.total_tokens is None

    safety_resp = SimpleNamespace(
        prompt_feedback=SimpleNamespace(block_reason=types.BlockedReason.SAFETY),
        candidates=[],
    )
    with pytest.raises(ProviderContentError) as exc_info:
        extract_gemini_response(safety_resp, fallback_model="gemini-3.5-flash-lite")
    assert exc_info.value.code == "provider_content_blocked"

    empty_resp = SimpleNamespace(
        prompt_feedback=None,
        candidates=[
            SimpleNamespace(
                finish_reason=types.FinishReason.STOP,
                content=SimpleNamespace(parts=[SimpleNamespace(text="   ", thought=False)]),
            )
        ],
        text="   ",
    )
    with pytest.raises(ProviderContentError) as empty_exc:
        extract_gemini_response(empty_resp, fallback_model="gemini-3.5-flash-lite")
    assert empty_exc.value.code == "provider_empty_response"


@pytest.mark.asyncio
async def test_gemini_provider_sdk_error_mapping_and_sdk_retry_disabled() -> None:
    provider = GeminiProvider(api_key="AIzaFakeTestKey1234567890", default_timeout_seconds=10.0)
    client = provider._get_client()
    assert client._api_client._http_options.retry_options.attempts == 1

    mock_generate = AsyncMock()
    client.aio.models.generate_content = mock_generate  # type: ignore[method-assign]

    mock_generate.side_effect = genai_errors.ClientError(
        429, {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}
    )
    with pytest.raises(ProviderQuotaError) as quota_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert quota_err.value.retryable is False
    assert quota_err.value.status_code == 503

    mock_generate.side_effect = genai_errors.ClientError(
        401, {"error": {"code": 401, "message": "API key AIzaSecretLeak invalid"}}
    )
    with pytest.raises(ProviderAuthError) as auth_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert auth_err.value.retryable is False
    assert "AIzaSecretLeak" not in auth_err.value.message

    mock_generate.side_effect = genai_errors.ServerError(
        503, {"error": {"code": 503, "message": "Backend unavailable"}}
    )
    with pytest.raises(ProviderTransientError) as srv_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert srv_err.value.retryable is True
    assert srv_err.value.status_code == 503

    mock_generate.side_effect = httpx2.ReadTimeout("timed out")
    with pytest.raises(ProviderTimeoutError) as to_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert to_err.value.status_code == 504

    mock_generate.side_effect = httpx2.ConnectError("connection reset")
    with pytest.raises(ProviderTransientError) as conn_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert conn_err.value.retryable is True
    assert conn_err.value.code == "provider_connection_error"

    from app.providers.base import ProviderBadRequestError

    mock_generate.side_effect = genai_errors.ClientError(
        400, {"error": {"code": 400, "message": "Bad argument"}}
    )
    with pytest.raises(ProviderBadRequestError) as bad_err:
        await provider.generate(_sample_provider_request(), timeout_seconds=5.0)
    assert bad_err.value.retryable is False


@pytest.mark.asyncio
async def test_gateway_bounded_retry_recovers_on_transient_503_and_fails_fast_on_429(
    gateway_app,
    fake_provider: FakeProvider,
    db_session: Session,
) -> None:
    fake_provider.outcomes = [
        ProviderTransientError(status_code=503, message="Temporary glitch"),
        ProviderResponse(
            content="Recovered after retry.",
            model="gemini-3.5-flash-lite",
            finish_reason="stop",
            input_tokens=10,
            output_tokens=5,
            thinking_tokens=None,
            total_tokens=15,
            usage_metadata_available=True,
        ),
        ProviderQuotaError(),
    ]

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="resilience-key", request_budget=3)
        headers = bearer_headers(issued["api_key"])

        recovered = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"messages": [{"role": "user", "content": "Retry test"}]},
        )
        assert recovered.status_code == 200
        assert recovered.json()["choices"][0]["message"]["content"] == "Recovered after retry."

        quota_fail = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"messages": [{"role": "user", "content": "Quota fail fast"}]},
        )
        assert quota_fail.status_code == 503
        assert quota_fail.json()["error"]["code"] == "provider_quota_exhausted"

    assert len(fake_provider.calls) == 3

    logs = db_session.scalars(
        select(UsageLog).order_by(UsageLog.created_at.asc(), UsageLog.id.asc())
    ).all()
    assert len(logs) == 2
    assert logs[0].status == "success"
    assert logs[0].provider_attempts == 2
    assert logs[1].status == "failed"
    assert logs[1].provider_attempts == 1
    assert logs[1].error_code == "provider_quota_exhausted"


@pytest.mark.asyncio
async def test_gateway_enforces_end_to_end_timeout_and_logs_incomplete_accounting(
    make_app,
    test_settings,
    db_session: Session,
) -> None:
    slow_provider = FakeProvider(delay_seconds=0.4)
    tight_settings = test_settings.model_copy(
        update={"PROVIDER_TIMEOUT_SECONDS": 0.15, "PROVIDER_MAX_RETRIES": 1}
    )
    app = make_app(settings_override=tight_settings, provider_override=slow_provider)

    async with make_async_client(app) as client:
        issued = await issue_virtual_key(client, name="timeout-key", request_budget=2)
        resp = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(issued["api_key"]),
            json={"messages": [{"role": "user", "content": "Slow call"}]},
        )
        assert resp.status_code == 504
        assert resp.json()["error"]["code"] == "provider_timeout"

        usage = await client.get("/v1/usage", headers=bearer_headers(issued["api_key"]))
        summary = usage.json()["summary"]
        assert summary["failed_requests"] == 1
        assert summary["requests_with_unavailable_usage_metadata"] == 1
        assert summary["accounting_complete"] is False

    log_row = db_session.scalar(select(UsageLog))
    assert log_row is not None
    assert log_row.input_tokens is None
    assert log_row.output_tokens is None
    assert log_row.estimated_cost_usd is None
    assert log_row.equivalent_paid_cost_usd is None


@pytest.mark.asyncio
async def test_final_persistence_failure_returns_503_and_leaves_pending_record(
    gateway_app,
    monkeypatch: pytest.MonkeyPatch,
    db_session: Session,
) -> None:
    failing_finalize = MagicMock(side_effect=RuntimeError("simulated disk full"))
    monkeypatch.setattr("app.services.gateway._finalize_usage_sync", failing_finalize)

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="persist-fail", request_budget=2)
        resp = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(issued["api_key"]),
            json={"messages": [{"role": "user", "content": "Persist fail test"}]},
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "usage_persistence_failed"

    pending_row = db_session.scalar(select(UsageLog))
    assert pending_row is not None
    assert pending_row.status == "pending"

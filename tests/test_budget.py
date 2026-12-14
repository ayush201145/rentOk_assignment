"""Per-key budget enforcement and accounting policy tests."""

import pytest

from app.providers.base import ProviderQuotaError, ProviderTransientError
from tests.conftest import (
    FakeProvider,
    admin_headers,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)

VALID_BODY = {"messages": [{"role": "user", "content": "Explain PostgreSQL VACUUM."}]}


@pytest.mark.asyncio
async def test_exact_budget_exhaustion_blocks_provider_calls(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="exact-exhaust", request_budget=2)
        headers = bearer_headers(issued["api_key"])

        first = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        second = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        third = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)

        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["error"]["code"] == "budget_exhausted"

    assert len(fake_provider.calls) == 2


@pytest.mark.asyncio
async def test_invalid_requests_do_not_consume_budget(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="no-charge-invalid", request_budget=1)
        headers = bearer_headers(issued["api_key"])

        bad_payloads = [
            {"messages": []},
            {"messages": [{"role": "invalid", "content": "hi"}]},
            {"messages": [{"role": "user", "content": "   "}]},
            {"messages": [{"role": "user", "content": "hi"}], "stream": True},
            {"messages": [{"role": "user", "content": "hi"}], "model": "gpt-4o"},
            {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 9999},
            {"messages": [{"role": "user", "content": "x" * 12001}]},
        ]
        for payload in bad_payloads:
            resp = await client.post("/v1/chat/completions", headers=headers, json=payload)
            assert resp.status_code == 422

        valid = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        assert valid.status_code == 200

    assert len(fake_provider.calls) == 1


@pytest.mark.asyncio
async def test_failed_provider_request_and_retries_consume_exactly_one_budget_unit(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    fake_provider.outcomes = [
        ProviderTransientError(status_code=503, message="Down 1"),
        ProviderTransientError(status_code=503, message="Down 2"),
        ProviderQuotaError(),
    ]

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="retry-budget", request_budget=2)
        headers = bearer_headers(issued["api_key"])

        failed_retry = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        assert failed_retry.status_code == 503
        assert failed_retry.json()["error"]["code"] == "provider_unavailable"

        # One logical request (retried once = 2 provider calls) must consume only 1 budget unit.
        usage_mid = await client.get("/v1/usage", headers=headers)
        assert usage_mid.json()["key"]["requests_used"] == 1
        assert usage_mid.json()["key"]["remaining_budget"] == 1

        failed_quota = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        assert failed_quota.status_code == 503
        assert failed_quota.json()["error"]["code"] == "provider_quota_exhausted"

        blocked = await client.post("/v1/chat/completions", headers=headers, json=VALID_BODY)
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "budget_exhausted"

    assert len(fake_provider.calls) == 3


@pytest.mark.asyncio
async def test_different_keys_have_independent_budgets(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        key_a = await issue_virtual_key(client, name="team-a", request_budget=1)
        key_b = await issue_virtual_key(client, name="team-b", request_budget=2)

        assert (
            await client.post(
                "/v1/chat/completions",
                headers=bearer_headers(key_a["api_key"]),
                json=VALID_BODY,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/v1/chat/completions",
                headers=bearer_headers(key_a["api_key"]),
                json=VALID_BODY,
            )
        ).status_code == 429

        assert (
            await client.post(
                "/v1/chat/completions",
                headers=bearer_headers(key_b["api_key"]),
                json=VALID_BODY,
            )
        ).status_code == 200

        usage_b = await client.get(
            f"/admin/usage?key_id={key_b['id']}",
            headers=admin_headers(),
        )
        assert usage_b.json()["key"]["remaining_budget"] == 1

    assert len(fake_provider.calls) == 2


@pytest.mark.asyncio
async def test_database_constraints_and_fail_closed_when_db_unavailable_before_reserve(
    gateway_app,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    db_session,
) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="fail-closed", request_budget=2)

        def fail_reserve(*args, **kwargs):
            raise RuntimeError("simulated database outage")

        monkeypatch.setattr("app.services.gateway._reserve_budget_sync", fail_reserve)
        resp = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(issued["api_key"]),
            json=VALID_BODY,
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "database_unavailable"

    assert len(fake_provider.calls) == 0

    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "UPDATE virtual_keys SET requests_used = request_budget + 1 WHERE id = :kid"
            ),
            {"kid": issued["id"]},
        )
    db_session.rollback()


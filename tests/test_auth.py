"""Authentication, authorization, key storage, and isolation tests."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import VirtualKey
from app.security import hash_virtual_key
from tests.conftest import (
    FakeProvider,
    admin_headers,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)

SAMPLE_MESSAGES = [{"role": "user", "content": "Say hello."}]


@pytest.mark.asyncio
async def test_missing_and_invalid_virtual_api_key_return_401(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        missing = await client.post("/v1/chat/completions", json={"messages": SAMPLE_MESSAGES})
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "invalid_api_key"

        bad_scheme = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Basic abc123"},
            json={"messages": SAMPLE_MESSAGES},
        )
        assert bad_scheme.status_code == 401
        assert bad_scheme.json()["error"]["code"] == "invalid_api_key"

        invalid = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers("gw_nonexistent_secret_value"),
            json={"messages": SAMPLE_MESSAGES},
        )
        assert invalid.status_code == 401
        assert invalid.json()["error"]["code"] == "invalid_api_key"

    assert len(fake_provider.calls) == 0


@pytest.mark.asyncio
async def test_valid_and_revoked_virtual_key_behavior(
    gateway_app,
    fake_provider: FakeProvider,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="revoke-test", request_budget=3)
        api_key = issued["api_key"]
        key_id = issued["id"]

        ok = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(api_key),
            json={"messages": SAMPLE_MESSAGES},
        )
        assert ok.status_code == 200

        revoked = await client.delete(f"/admin/keys/{key_id}", headers=admin_headers())
        assert revoked.status_code == 200
        assert revoked.json()["is_active"] is False

        after_revoke = await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(api_key),
            json={"messages": SAMPLE_MESSAGES},
        )
        assert after_revoke.status_code == 401
        assert after_revoke.json()["error"]["code"] == "invalid_api_key"

        usage_after_revoke = await client.get("/v1/usage", headers=bearer_headers(api_key))
        assert usage_after_revoke.status_code == 401

    assert len(fake_provider.calls) == 1


@pytest.mark.asyncio
async def test_admin_endpoints_reject_missing_wrong_and_virtual_keys(gateway_app) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="regular-caller", request_budget=2)
        virtual_key = issued["api_key"]
        key_id = issued["id"]

        for method, path in [
            ("POST", "/admin/keys"),
            ("GET", "/admin/keys"),
            ("PATCH", f"/admin/keys/{key_id}"),
            ("DELETE", f"/admin/keys/{key_id}"),
            ("GET", f"/admin/usage?key_id={key_id}"),
        ]:
            no_auth = await client.request(method, path)
            assert no_auth.status_code == 401

            wrong_admin = await client.request(method, path, headers=admin_headers("wrong-secret"))
            assert wrong_admin.status_code == 401

            virtual_as_admin = await client.request(
                method, path, headers=bearer_headers(virtual_key)
            )
            assert virtual_as_admin.status_code == 401


@pytest.mark.asyncio
async def test_caller_cannot_access_another_keys_usage(gateway_app) -> None:
    async with make_async_client(gateway_app) as client:
        key_a = await issue_virtual_key(client, name="caller-a", request_budget=2)
        key_b = await issue_virtual_key(client, name="caller-b", request_budget=2)

        await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(key_a["api_key"]),
            json={"messages": SAMPLE_MESSAGES},
        )

        own_b = await client.get("/v1/usage", headers=bearer_headers(key_b["api_key"]))
        assert own_b.status_code == 200
        assert own_b.json()["key"]["id"] == key_b["id"]
        assert own_b.json()["summary"]["total_admitted_requests"] == 0

        cross_probe = await client.get(
            f"/v1/usage?key_id={key_a['id']}",
            headers=bearer_headers(key_b["api_key"]),
        )
        assert cross_probe.status_code == 403
        assert cross_probe.json()["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_plaintext_virtual_key_never_stored_in_database(
    gateway_app,
    db_session: Session,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="hash-check", request_budget=5)
        plaintext = issued["api_key"]
        assert plaintext.startswith("gw_")

        row = db_session.scalar(select(VirtualKey).where(VirtualKey.id == issued["id"]))
        assert row is not None
        assert row.key_hash == hash_virtual_key(plaintext)
        assert row.key_hash != plaintext
        assert plaintext not in row.key_prefix
        assert len(row.key_hash) == 64

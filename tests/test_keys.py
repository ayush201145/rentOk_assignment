"""Admin key management tests: create, list, update budget, and soft revoke."""

import uuid

import pytest

from tests.conftest import (
    admin_headers,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)


@pytest.mark.asyncio
async def test_create_and_list_keys_never_exposes_plaintext_or_hash(gateway_app) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="rentok-demo", request_budget=10)
        assert issued["api_key"].startswith("gw_")
        assert issued["request_budget"] == 10
        assert issued["requests_used"] == 0
        assert issued["remaining_budget"] == 10

        listed = await client.get("/admin/keys", headers=admin_headers())
        assert listed.status_code == 200
        body = listed.json()
        assert body["total"] == 1
        entry = body["keys"][0]
        assert entry["id"] == issued["id"]
        assert entry["name"] == "rentok-demo"
        assert entry["key_prefix"] == issued["key_prefix"]
        assert entry["request_budget"] == 10
        assert entry["requests_used"] == 0
        assert entry["remaining_budget"] == 10
        assert entry["is_active"] is True
        assert "api_key" not in entry
        assert "key_hash" not in entry
        assert issued["api_key"] not in listed.text


@pytest.mark.asyncio
async def test_update_key_budget_validation_and_consumption_invariant(gateway_app) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="budget-adjust", request_budget=3)
        key_id = issued["id"]

        for _ in range(2):
            resp = await client.post(
                "/v1/chat/completions",
                headers=bearer_headers(issued["api_key"]),
                json={"messages": [{"role": "user", "content": "Hello"}]},
            )
            assert resp.status_code == 200

        negative = await client.patch(
            f"/admin/keys/{key_id}",
            headers=admin_headers(),
            json={"request_budget": -1},
        )
        assert negative.status_code == 422

        below_used = await client.patch(
            f"/admin/keys/{key_id}",
            headers=admin_headers(),
            json={"request_budget": 1},
        )
        assert below_used.status_code == 409
        assert below_used.json()["error"]["code"] == "budget_below_usage"

        exact_used = await client.patch(
            f"/admin/keys/{key_id}",
            headers=admin_headers(),
            json={"request_budget": 2},
        )
        assert exact_used.status_code == 200
        assert exact_used.json()["remaining_budget"] == 0

        increased = await client.patch(
            f"/admin/keys/{key_id}",
            headers=admin_headers(),
            json={"request_budget": 5},
        )
        assert increased.status_code == 200
        assert increased.json()["remaining_budget"] == 3


@pytest.mark.asyncio
async def test_soft_revoke_preserves_usage_history_and_missing_key_returns_404(
    gateway_app,
) -> None:
    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="history-preserve", request_budget=2)
        key_id = issued["id"]

        await client.post(
            "/v1/chat/completions",
            headers=bearer_headers(issued["api_key"]),
            json={"messages": [{"role": "user", "content": "Keep history"}]},
        )

        revoked = await client.delete(f"/admin/keys/{key_id}", headers=admin_headers())
        assert revoked.status_code == 200
        assert revoked.json()["is_active"] is False

        usage = await client.get(f"/admin/usage?key_id={key_id}", headers=admin_headers())
        assert usage.status_code == 200
        assert usage.json()["summary"]["total_admitted_requests"] == 1

        missing_id = uuid.uuid4()
        assert (
            await client.patch(
                f"/admin/keys/{missing_id}",
                headers=admin_headers(),
                json={"request_budget": 5},
            )
        ).status_code == 404
        assert (
            await client.delete(f"/admin/keys/{missing_id}", headers=admin_headers())
        ).status_code == 404
        assert (
            await client.get(f"/admin/usage?key_id={missing_id}", headers=admin_headers())
        ).status_code == 404

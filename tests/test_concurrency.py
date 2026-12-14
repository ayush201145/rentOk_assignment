"""Real PostgreSQL concurrency tests for atomic budget reservation and updates."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.errors import GatewayError
from app.models import UsageLog, VirtualKey
from app.services.budget import reserve_budget_and_create_pending_log
from app.services.keys import update_key_budget
from tests.conftest import (
    FakeProvider,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)


@pytest.mark.asyncio
async def test_ten_concurrent_http_requests_with_one_budget_remaining(
    gateway_app,
    fake_provider: FakeProvider,
    db_session: Session,
) -> None:
    """Critical concurrency invariant: budget=1, 10 concurrent callers -> 1 OK, 9 x 429."""
    fake_provider.delay_seconds = 0.08

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="race-1-left", request_budget=3)
        headers = bearer_headers(issued["api_key"])

        # Consume 2 units sequentially so exactly 1 unit remains before the burst.
        for _ in range(2):
            r = await client.post(
                "/v1/chat/completions",
                headers=headers,
                json={"messages": [{"role": "user", "content": "warm up"}]},
            )
            assert r.status_code == 200

        assert len(fake_provider.calls) == 2

        responses = await asyncio.gather(
            *[
                client.post(
                    "/v1/chat/completions",
                    headers=headers,
                    json={"messages": [{"role": "user", "content": f"concurrent {idx}"}]},
                )
                for idx in range(10)
            ]
        )

    statuses = [resp.status_code for resp in responses]
    assert statuses.count(200) == 1
    assert statuses.count(429) == 9
    for resp in responses:
        if resp.status_code == 429:
            assert resp.json()["error"]["code"] == "budget_exhausted"

    assert len(fake_provider.calls) == 3

    db_session.expire_all()
    key_row = db_session.get(VirtualKey, UUID(issued["id"]))
    assert key_row is not None
    assert key_row.requests_used == 3
    assert key_row.request_budget == 3

    total_logs = db_session.scalar(
        select(func.count(UsageLog.id)).where(UsageLog.key_id == key_row.id)
    )
    assert total_logs == 3


def test_threaded_postgresql_barrier_reservation_race(
    db_session_factory: sessionmaker[Session],
) -> None:
    """Synchronize 10 OS threads behind a barrier against real PostgreSQL connections."""
    from app.services.keys import create_virtual_key

    with db_session_factory() as setup_session:
        created = create_virtual_key(setup_session, name="thread-race", request_budget=2)
        key_id = created.id

    barrier = Barrier(10)

    def attempt_reserve(idx: int) -> str:
        barrier.wait(timeout=5)
        with db_session_factory() as session:
            try:
                reserve_budget_and_create_pending_log(
                    session,
                    key_id=key_id,
                    request_id=f"thread_req_{idx}",
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                )
                return "admitted"
            except GatewayError as exc:
                assert exc.status_code == 429
                assert exc.code == "budget_exhausted"
                return "rejected"

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(attempt_reserve, range(10)))

    assert results.count("admitted") == 2
    assert results.count("rejected") == 8

    with db_session_factory() as verify_session:
        key_row = verify_session.get(VirtualKey, key_id)
        assert key_row is not None
        assert key_row.requests_used == 2
        assert key_row.requests_used <= key_row.request_budget


def test_concurrent_admin_budget_reduction_vs_reservation_preserves_invariant(
    db_session_factory: sessionmaker[Session],
) -> None:
    """Concurrent budget reductions and reservations must never violate used <= budget."""
    from app.services.keys import create_virtual_key

    with db_session_factory() as setup_session:
        created = create_virtual_key(setup_session, name="patch-race", request_budget=5)
        key_id = created.id

    barrier = Barrier(8)

    def worker(idx: int) -> str:
        barrier.wait(timeout=5)
        with db_session_factory() as session:
            if idx % 2 == 0:
                try:
                    reserve_budget_and_create_pending_log(
                        session,
                        key_id=key_id,
                        request_id=f"patch_race_req_{idx}",
                        provider="gemini",
                        model="gemini-3.5-flash-lite",
                    )
                    return "reserved"
                except GatewayError:
                    return "reserve_rejected"
            else:
                try:
                    update_key_budget(session, key_id=key_id, new_budget=2)
                    return "budget_updated"
                except GatewayError:
                    return "budget_rejected"

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(worker, range(8)))

    assert "reserved" in outcomes or "budget_updated" in outcomes

    with db_session_factory() as verify_session:
        key_row = verify_session.get(VirtualKey, key_id)
        assert key_row is not None
        assert 0 <= key_row.requests_used <= key_row.request_budget

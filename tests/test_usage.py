"""Usage logging, cost estimation, aggregation, and pagination tests."""

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.models import UsageLog
from app.providers.base import ProviderResponse, ProviderTransientError
from app.services.pricing import calculate_cost_estimate
from tests.conftest import (
    FakeProvider,
    admin_headers,
    bearer_headers,
    issue_virtual_key,
    make_async_client,
)


def test_pricing_calculations_and_thinking_tokens_without_double_counting() -> None:
    est = calculate_cost_estimate(
        model="gemini-3.5-flash-lite",
        input_tokens=1_000_000,
        output_tokens=200_000,
        thinking_tokens=300_000,
        total_tokens=1_500_000,
    )
    assert est.estimated_cost_usd == Decimal("0.00000000")
    # 1M * $0.30 + (200k + 300k) * $2.50 = $0.30 + $1.25 = $1.55
    assert est.equivalent_paid_cost_usd == Decimal("1.55000000")

    unreported_thinking = calculate_cost_estimate(
        model="gemini-3.5-flash-lite",
        input_tokens=100_000,
        output_tokens=50_000,
        thinking_tokens=None,
        total_tokens=250_000,
    )
    # 100k * $0.30/1M ($0.03) + (250k - 100k = 150k) * $2.50/1M ($0.375) = $0.405
    assert unreported_thinking.equivalent_paid_cost_usd == Decimal("0.40500000")

    intro_38 = calculate_cost_estimate(
        model="gemini-3.8-flash",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        thinking_tokens=0,
        as_of_date=date(2026, 12, 14),
    )
    assert intro_38.equivalent_paid_cost_usd == Decimal("4.50000000")

    std_38 = calculate_cost_estimate(
        model="gemini-3.8-flash",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        thinking_tokens=0,
        as_of_date=date(2027, 1, 2),
    )
    assert std_38.equivalent_paid_cost_usd == Decimal("9.00000000")

    missing = calculate_cost_estimate(
        model="gemini-3.5-flash-lite",
        input_tokens=None,
        output_tokens=None,
        thinking_tokens=None,
    )
    assert missing.estimated_cost_usd is None
    assert missing.equivalent_paid_cost_usd is None

    unknown_model = calculate_cost_estimate(
        model="custom-unpriced-model",
        input_tokens=100,
        output_tokens=50,
        thinking_tokens=None,
    )
    assert unknown_model.estimated_cost_usd is None
    assert unknown_model.equivalent_paid_cost_usd is None


@pytest.mark.asyncio
async def test_usage_summary_matches_persisted_records_including_pending_and_missing_metadata(
    gateway_app,
    fake_provider: FakeProvider,
    db_session: Session,
) -> None:
    fake_provider.outcomes = [
        ProviderResponse(
            content="First response",
            model="gemini-3.5-flash-lite",
            finish_reason="stop",
            input_tokens=100,
            output_tokens=50,
            thinking_tokens=20,
            total_tokens=170,
            usage_metadata_available=True,
        ),
        ProviderResponse(
            content="Response without metadata",
            model="gemini-3.5-flash-lite",
            finish_reason="stop",
            input_tokens=None,
            output_tokens=None,
            thinking_tokens=None,
            total_tokens=None,
            usage_metadata_available=False,
        ),
        ProviderTransientError(status_code=503, retryable=False, message="Hard fail"),
    ]

    async with make_async_client(gateway_app) as client:
        issued = await issue_virtual_key(client, name="usage-report", request_budget=5)
        key_id = issued["id"]
        headers = bearer_headers(issued["api_key"])

        assert (
            await client.post(
                "/v1/chat/completions",
                headers=headers,
                json={"messages": [{"role": "user", "content": "Req 1"}]},
            )
        ).status_code == 200
        assert (
            await client.post(
                "/v1/chat/completions",
                headers=headers,
                json={"messages": [{"role": "user", "content": "Req 2"}]},
            )
        ).status_code == 200
        assert (
            await client.post(
                "/v1/chat/completions",
                headers=headers,
                json={"messages": [{"role": "user", "content": "Req 3"}]},
            )
        ).status_code == 503

        # Simulate an orphaned pending log from a mid-flight process crash.
        db_session.add(
            UsageLog(
                request_id="req_orphaned_crash",
                key_id=UUID(key_id),
                provider="gemini",
                model="gemini-3.5-flash-lite",
                status="pending",
                provider_attempts=0,
                usage_metadata_available=False,
            )
        )
        db_session.commit()

        page1 = await client.get(
            f"/admin/usage?key_id={key_id}&limit=2&offset=0",
            headers=admin_headers(),
        )
        assert page1.status_code == 200
        data = page1.json()
        assert data["pagination"] == {"total": 4, "limit": 2, "offset": 0}
        assert len(data["records"]) == 2

        summary = data["summary"]
        assert summary["total_admitted_requests"] == 4
        assert summary["successful_requests"] == 2
        assert summary["failed_requests"] == 1
        assert summary["pending_requests"] == 1
        assert summary["requests_with_unavailable_usage_metadata"] == 3
        assert summary["accounting_complete"] is False
        assert summary["input_tokens"] == 100
        assert summary["output_tokens"] == 50
        assert summary["thinking_tokens"] == 20
        assert summary["total_tokens"] == 170
        assert Decimal(str(summary["estimated_cost_usd"])) == Decimal("0.00000000")
        # 100 * 0.30/1M + (50 + 20) * 2.50/1M = 0.000030 + 0.000175 = 0.000205
        assert Decimal(str(summary["equivalent_paid_cost_usd"])) == Decimal("0.00020500")

        page2 = await client.get(
            "/v1/usage?limit=2&offset=2",
            headers=headers,
        )
        assert page2.status_code == 200
        assert len(page2.json()["records"]) == 2

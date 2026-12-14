"""Persistent usage logging and per-key usage/spend reporting."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.errors import GatewayError
from app.models import UsageLog, VirtualKey
from app.schemas import (
    PaginationInfo,
    UsageRecordResponse,
    UsageReportResponse,
    UsageSummaryTotals,
)
from app.services.keys import to_key_summary


def finalize_usage_log(
    session: Session,
    *,
    request_id: str,
    status: str,
    http_status: int,
    provider_attempts: int,
    latency_ms: int,
    input_tokens: int | None,
    output_tokens: int | None,
    thinking_tokens: int | None,
    total_tokens: int | None,
    estimated_cost_usd: Decimal | None,
    equivalent_paid_cost_usd: Decimal | None,
    pricing_version: str | None,
    usage_metadata_available: bool,
    error_code: str | None = None,
) -> None:
    """Persist final provider outcome, token metrics, and cost estimates on a pending log."""
    now = datetime.now(UTC)
    stmt = (
        update(UsageLog)
        .where(UsageLog.request_id == request_id)
        .values(
            status=status,
            http_status=http_status,
            provider_attempts=provider_attempts,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
            equivalent_paid_cost_usd=equivalent_paid_cost_usd,
            pricing_version=pricing_version,
            usage_metadata_available=usage_metadata_available,
            error_code=error_code,
            completed_at=now,
        )
    )
    result = session.execute(stmt)
    if result.rowcount != 1:
        session.rollback()
        raise RuntimeError(
            f"Expected 1 usage_log row for request_id={request_id}, got {result.rowcount}"
        )
    session.commit()


def get_key_usage_report(
    session: Session,
    *,
    key_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> UsageReportResponse:
    """Return aggregated usage/spend totals and paginated logs for a virtual key."""
    key = session.get(VirtualKey, key_id)
    if key is None:
        raise GatewayError(status_code=404, code="key_not_found", message="Virtual key not found.")

    agg_stmt = select(
        func.count(UsageLog.id).label("total_admitted"),
        func.coalesce(func.sum(case((UsageLog.status == "success", 1), else_=0)), 0).label(
            "successful_requests"
        ),
        func.coalesce(func.sum(case((UsageLog.status == "failed", 1), else_=0)), 0).label(
            "failed_requests"
        ),
        func.coalesce(func.sum(case((UsageLog.status == "pending", 1), else_=0)), 0).label(
            "pending_requests"
        ),
        func.coalesce(
            func.sum(case((UsageLog.usage_metadata_available.is_(False), 1), else_=0)), 0
        ).label("unavailable_metadata"),
        func.coalesce(func.sum(UsageLog.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(UsageLog.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(UsageLog.thinking_tokens), 0).label("thinking_tokens"),
        func.coalesce(func.sum(UsageLog.total_tokens), 0).label("total_tokens"),
        func.coalesce(func.sum(UsageLog.estimated_cost_usd), Decimal("0.00000000")).label(
            "estimated_cost_usd"
        ),
        func.coalesce(
            func.sum(UsageLog.equivalent_paid_cost_usd), Decimal("0.00000000")
        ).label("equivalent_paid_cost_usd"),
    ).where(UsageLog.key_id == key_id)

    agg = session.execute(agg_stmt).one()
    unavailable_count = int(agg.unavailable_metadata)

    summary = UsageSummaryTotals(
        total_admitted_requests=int(agg.total_admitted),
        successful_requests=int(agg.successful_requests),
        failed_requests=int(agg.failed_requests),
        pending_requests=int(agg.pending_requests),
        requests_with_unavailable_usage_metadata=unavailable_count,
        accounting_complete=(unavailable_count == 0),
        input_tokens=int(agg.input_tokens),
        output_tokens=int(agg.output_tokens),
        thinking_tokens=int(agg.thinking_tokens),
        total_tokens=int(agg.total_tokens),
        estimated_cost_usd=Decimal(agg.estimated_cost_usd).quantize(Decimal("0.00000001")),
        equivalent_paid_cost_usd=Decimal(agg.equivalent_paid_cost_usd).quantize(
            Decimal("0.00000001")
        ),
    )

    records_stmt = (
        select(UsageLog)
        .where(UsageLog.key_id == key_id)
        .order_by(UsageLog.created_at.desc(), UsageLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = session.scalars(records_stmt).all()
    records = [
        UsageRecordResponse(
            id=row.id,
            request_id=row.request_id,
            provider=row.provider,
            model=row.model,
            input_tokens=row.input_tokens,
            output_tokens=row.output_tokens,
            thinking_tokens=row.thinking_tokens,
            total_tokens=row.total_tokens,
            estimated_cost_usd=row.estimated_cost_usd,
            equivalent_paid_cost_usd=row.equivalent_paid_cost_usd,
            pricing_version=row.pricing_version,
            status=row.status,
            http_status=row.http_status,
            provider_attempts=row.provider_attempts,
            latency_ms=row.latency_ms,
            error_code=row.error_code,
            usage_metadata_available=row.usage_metadata_available,
            created_at=row.created_at,
            completed_at=row.completed_at,
        )
        for row in rows
    ]

    return UsageReportResponse(
        key=to_key_summary(key),
        summary=summary,
        pagination=PaginationInfo(total=int(agg.total_admitted), limit=limit, offset=offset),
        records=records,
    )

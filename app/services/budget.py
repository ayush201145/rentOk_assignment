"""Atomic PostgreSQL budget reservation and pending usage record creation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.errors import GatewayError
from app.models import UsageLog, VirtualKey


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    """Result of atomically reserving one unit of a key's lifetime request budget."""

    key_id: UUID
    request_id: str
    requests_used: int
    request_budget: int


def reserve_budget_and_create_pending_log(
    session: Session,
    *,
    key_id: UUID,
    request_id: str,
    provider: str,
    model: str,
) -> BudgetReservation:
    """Atomically increment ``requests_used`` and insert a ``pending`` usage log.

    Commits the transaction before returning so no database row lock or transaction
    is ever held open during an upstream LLM API call.
    """
    now = datetime.now(UTC)
    stmt = (
        update(VirtualKey)
        .where(
            VirtualKey.id == key_id,
            VirtualKey.is_active.is_(True),
            VirtualKey.requests_used < VirtualKey.request_budget,
        )
        .values(requests_used=VirtualKey.requests_used + 1, updated_at=now)
        .returning(VirtualKey.requests_used, VirtualKey.request_budget)
    )
    row = session.execute(stmt).first()
    if row is None:
        key_state = session.execute(
            select(VirtualKey.is_active).where(VirtualKey.id == key_id)
        ).first()
        session.rollback()
        if key_state is None or not key_state.is_active:
            raise GatewayError(
                status_code=401,
                code="invalid_api_key",
                message="Invalid or revoked virtual API key.",
            )
        raise GatewayError(
            status_code=429,
            code="budget_exhausted",
            message="This API key has reached its request budget.",
        )

    pending_log = UsageLog(
        request_id=request_id,
        key_id=key_id,
        provider=provider,
        model=model,
        status="pending",
        provider_attempts=0,
        usage_metadata_available=False,
        created_at=now,
    )
    session.add(pending_log)
    session.commit()

    return BudgetReservation(
        key_id=key_id,
        request_id=request_id,
        requests_used=int(row.requests_used),
        request_budget=int(row.request_budget),
    )

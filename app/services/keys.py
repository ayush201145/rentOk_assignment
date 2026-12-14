"""Virtual API key lifecycle management (creation, lookup, budget update, revocation)."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import GatewayError
from app.models import VirtualKey
from app.schemas import CreateKeyResponse, KeyListResponse, KeySummaryResponse
from app.security import generate_virtual_key, hash_virtual_key


def to_key_summary(key: VirtualKey) -> KeySummaryResponse:
    """Convert a VirtualKey ORM row into a sanitized response schema."""
    return KeySummaryResponse(
        id=key.id,
        name=key.name,
        key_prefix=key.key_prefix,
        request_budget=key.request_budget,
        requests_used=key.requests_used,
        remaining_budget=max(0, key.request_budget - key.requests_used),
        is_active=key.is_active,
        created_at=key.created_at,
        updated_at=key.updated_at,
    )


def create_virtual_key(session: Session, *, name: str, request_budget: int) -> CreateKeyResponse:
    """Issue a new virtual API key, persisting only its SHA-256 hash and display prefix."""
    plaintext_key, key_hash, key_prefix = generate_virtual_key()
    key = VirtualKey(
        name=name,
        key_hash=key_hash,
        key_prefix=key_prefix,
        request_budget=request_budget,
        requests_used=0,
        is_active=True,
    )
    session.add(key)
    session.commit()
    session.refresh(key)
    return CreateKeyResponse(
        id=key.id,
        name=key.name,
        api_key=plaintext_key,
        key_prefix=key.key_prefix,
        request_budget=key.request_budget,
        requests_used=key.requests_used,
        remaining_budget=key.request_budget - key.requests_used,
        is_active=key.is_active,
        created_at=key.created_at,
    )


def list_virtual_keys(session: Session) -> KeyListResponse:
    """Return all virtual keys ordered by creation time descending."""
    rows = session.scalars(select(VirtualKey).order_by(VirtualKey.created_at.desc())).all()
    summaries = [to_key_summary(row) for row in rows]
    return KeyListResponse(keys=summaries, total=len(summaries))


def get_active_key_by_plaintext(session: Session, plaintext_key: str) -> VirtualKey | None:
    """Look up an active virtual key by hashing the incoming plaintext Bearer token."""
    if not plaintext_key:
        return None
    key_hash = hash_virtual_key(plaintext_key)
    stmt = select(VirtualKey).where(VirtualKey.key_hash == key_hash)
    key = session.scalar(stmt)
    if key is None or not key.is_active:
        return None
    return key


def update_key_budget(
    session: Session,
    *,
    key_id: UUID,
    new_budget: int,
) -> KeySummaryResponse:
    """Atomically update a virtual key's lifetime request budget.

    Uses a conditional UPDATE (`requests_used <= :new_budget`) so concurrent
    reservations cannot cause ``request_budget`` to drop below ``requests_used``.
    """
    now = datetime.now(UTC)
    stmt = (
        update(VirtualKey)
        .where(
            VirtualKey.id == key_id,
            VirtualKey.requests_used <= new_budget,
        )
        .values(request_budget=new_budget, updated_at=now)
        .returning(VirtualKey)
    )
    try:
        updated = session.scalars(stmt).first()
    except IntegrityError as exc:
        session.rollback()
        raise GatewayError(
            status_code=409,
            code="invalid_budget_update",
            message="Requested budget violates consumed request count.",
        ) from exc

    if updated is not None:
        session.commit()
        return to_key_summary(updated)

    session.rollback()
    existing = session.get(VirtualKey, key_id)
    if existing is None:
        raise GatewayError(status_code=404, code="key_not_found", message="Virtual key not found.")

    raise GatewayError(
        status_code=409,
        code="budget_below_usage",
        message=(
            f"Cannot set request_budget ({new_budget}) below already consumed "
            f"requests ({existing.requests_used})."
        ),
    )


def revoke_virtual_key(session: Session, *, key_id: UUID) -> KeySummaryResponse:
    """Soft-revoke a virtual key while preserving all historical usage logs."""
    now = func.now()
    stmt = (
        update(VirtualKey)
        .where(VirtualKey.id == key_id)
        .values(is_active=False, updated_at=now)
        .returning(VirtualKey)
    )
    updated = session.scalars(stmt).first()
    if updated is None:
        session.rollback()
        raise GatewayError(status_code=404, code="key_not_found", message="Virtual key not found.")
    session.commit()
    return to_key_summary(updated)

"""Admin endpoints for virtual key lifecycle management and per-key usage inspection."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.dependencies import get_db_session, require_admin_key
from app.schemas import (
    CreateKeyRequest,
    CreateKeyResponse,
    KeyListResponse,
    KeySummaryResponse,
    UpdateKeyBudgetRequest,
    UsageReportResponse,
)
from app.services.keys import (
    create_virtual_key,
    list_virtual_keys,
    revoke_virtual_key,
    update_key_budget,
)
from app.services.usage import get_key_usage_report

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_key)],
)


@router.post("/keys", response_model=CreateKeyResponse, status_code=status.HTTP_201_CREATED)
def admin_create_key(
    payload: CreateKeyRequest,
    session: Session = Depends(get_db_session),
) -> CreateKeyResponse:
    """Issue a new virtual API key. The plaintext key is returned only once."""
    return create_virtual_key(
        session,
        name=payload.name,
        request_budget=payload.request_budget,
    )


@router.get("/keys", response_model=KeyListResponse)
def admin_list_keys(
    session: Session = Depends(get_db_session),
) -> KeyListResponse:
    """List virtual API keys with masked prefixes, budgets, and usage counts."""
    return list_virtual_keys(session)


@router.patch("/keys/{key_id}", response_model=KeySummaryResponse)
def admin_update_key_budget(
    key_id: UUID,
    payload: UpdateKeyBudgetRequest,
    session: Session = Depends(get_db_session),
) -> KeySummaryResponse:
    """Atomically update a virtual key's lifetime request budget."""
    return update_key_budget(
        session,
        key_id=key_id,
        new_budget=payload.request_budget,
    )


@router.delete("/keys/{key_id}", response_model=KeySummaryResponse)
def admin_revoke_key(
    key_id: UUID,
    session: Session = Depends(get_db_session),
) -> KeySummaryResponse:
    """Soft-revoke a virtual API key while preserving historical usage records."""
    return revoke_virtual_key(session, key_id=key_id)


@router.get("/usage", response_model=UsageReportResponse)
def admin_get_usage(
    key_id: UUID = Query(..., description="Virtual key UUID to inspect."),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db_session),
) -> UsageReportResponse:
    """Return usage totals, estimated spend, and paginated request logs for a virtual key."""
    return get_key_usage_report(session, key_id=key_id, limit=limit, offset=offset)

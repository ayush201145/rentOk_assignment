"""Caller self-service usage endpoint scoped strictly to the authenticated virtual key."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.dependencies import AuthenticatedKey, get_db_session, require_virtual_key_sync
from app.errors import GatewayError
from app.schemas import UsageReportResponse
from app.services.usage import get_key_usage_report

router = APIRouter(prefix="/v1", tags=["usage"])


@router.get("/usage", response_model=UsageReportResponse)
def get_own_usage(
    key_id: UUID | None = Query(
        default=None,
        description="Optional key_id; must match the authenticated virtual key if provided.",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    auth_key: AuthenticatedKey = Depends(require_virtual_key_sync),
    session: Session = Depends(get_db_session),
) -> UsageReportResponse:
    """Return usage and remaining request budget for the authenticated virtual key only."""
    if key_id is not None and key_id != auth_key.id:
        raise GatewayError(
            status_code=403,
            code="forbidden",
            message="Callers may only access usage for their own API key.",
        )
    return get_key_usage_report(session, key_id=auth_key.id, limit=limit, offset=offset)

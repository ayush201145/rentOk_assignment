"""Health and database readiness endpoints."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.database import check_database_ready
from app.schemas import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Lightweight liveness endpoint exposing no secrets or internal configuration."""
    return HealthResponse(status="ok")


@router.get("/ready", response_model=ReadinessResponse)
def readiness_check(request: Request) -> JSONResponse:
    """Verify PostgreSQL connectivity without invoking the upstream Gemini API."""
    try:
        check_database_ready(request.app.state.engine)
        return JSONResponse(
            status_code=200,
            content=ReadinessResponse(status="ready", database="ok").model_dump(),
        )
    except Exception:
        return JSONResponse(
            status_code=503,
            content=ReadinessResponse(status="not_ready", database="unavailable").model_dump(),
        )

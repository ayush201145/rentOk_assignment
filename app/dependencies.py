"""FastAPI dependencies for configuration, database sessions, and authentication."""

from collections.abc import Generator
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import GatewayError
from app.providers.base import LLMProvider
from app.security import verify_admin_secret
from app.services.keys import get_active_key_by_plaintext

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class AuthenticatedKey:
    """Lightweight authenticated virtual-key identity detached from any DB session."""

    id: UUID
    name: str
    key_prefix: str


def get_app_settings(request: Request) -> Settings:
    """Return Settings attached to the application state."""
    return request.app.state.settings


def get_session_factory(request: Request) -> sessionmaker[Session]:
    """Return SQLAlchemy session factory attached to the application state."""
    return request.app.state.session_factory


def get_provider(request: Request) -> LLMProvider:
    """Return configured LLM provider adapter from the application state."""
    return request.app.state.provider


def get_db_session(
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Generator[Session, None, None]:
    """Yield a short-lived SQLAlchemy session for synchronous DB-only endpoints."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _lookup_active_key_sync(
    session_factory: sessionmaker[Session],
    token: str,
) -> AuthenticatedKey | None:
    with session_factory() as session:
        key = get_active_key_by_plaintext(session, token)
        if key is None:
            return None
        return AuthenticatedKey(id=key.id, name=key.name, key_prefix=key.key_prefix)


def require_admin_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Authenticate an administrator using constant-time comparison against ADMIN_API_KEY."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise GatewayError(
            status_code=401,
            code="unauthorized",
            message="Missing or invalid admin credentials.",
        )

    expected = settings.ADMIN_API_KEY.get_secret_value()
    if not verify_admin_secret(credentials.credentials, expected):
        raise GatewayError(
            status_code=401,
            code="unauthorized",
            message="Missing or invalid admin credentials.",
        )


def require_virtual_key_sync(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: Session = Depends(get_db_session),
) -> AuthenticatedKey:
    """Authenticate a virtual key synchronously (used on sync DB-only routes)."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise GatewayError(
            status_code=401,
            code="invalid_api_key",
            message="Missing or invalid virtual API key.",
        )

    try:
        key = get_active_key_by_plaintext(session, credentials.credentials)
    except Exception as exc:
        raise GatewayError(
            status_code=503,
            code="database_unavailable",
            message="Authentication store is temporarily unavailable.",
        ) from exc

    if key is None:
        raise GatewayError(
            status_code=401,
            code="invalid_api_key",
            message="Invalid or revoked virtual API key.",
        )

    return AuthenticatedKey(id=key.id, name=key.name, key_prefix=key.key_prefix)


async def require_virtual_key_async(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> AuthenticatedKey:
    """Authenticate a virtual key asynchronously without holding a DB session open afterward."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise GatewayError(
            status_code=401,
            code="invalid_api_key",
            message="Missing or invalid virtual API key.",
        )

    try:
        auth_key = await run_in_threadpool(
            _lookup_active_key_sync,
            session_factory,
            credentials.credentials,
        )
    except Exception as exc:
        raise GatewayError(
            status_code=503,
            code="database_unavailable",
            message="Authentication store is temporarily unavailable.",
        ) from exc

    if auth_key is None:
        raise GatewayError(
            status_code=401,
            code="invalid_api_key",
            message="Invalid or revoked virtual API key.",
        )

    return auth_key

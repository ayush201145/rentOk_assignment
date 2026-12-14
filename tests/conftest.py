"""Shared pytest fixtures backed by real PostgreSQL and a controllable fake provider."""

import asyncio
import os
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, normalize_database_url
from app.database import create_db_engine, create_session_factory
from app.main import create_app
from app.providers.base import ProviderRequest, ProviderResponse

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/llm_gateway_test"
)
TEST_ADMIN_KEY = "test-admin-secret-key-0123456789"


def get_test_database_url() -> str:
    """Resolve PostgreSQL URL for tests without ever falling back to SQLite."""
    raw = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or DEFAULT_TEST_DATABASE_URL
    return normalize_database_url(raw)


@dataclass
class FakeProvider:
    """Programmable async LLMProvider double for deterministic gateway tests."""

    name: str = "gemini"
    outcomes: list[ProviderResponse | Exception] = field(default_factory=list)
    default_response: ProviderResponse = field(
        default_factory=lambda: ProviderResponse(
            content="Database indexing speeds up lookups using auxiliary data structures.",
            model="gemini-3.5-flash-lite",
            finish_reason="stop",
            input_tokens=20,
            output_tokens=12,
            thinking_tokens=None,
            total_tokens=32,
            usage_metadata_available=True,
        )
    )
    delay_seconds: float = 0.0
    calls: list[ProviderRequest] = field(default_factory=list)
    active_calls: int = 0
    max_concurrent_calls: int = 0

    async def generate(
        self,
        request: ProviderRequest,
        *,
        timeout_seconds: float,
    ) -> ProviderResponse:
        self.calls.append(request)
        self.active_calls += 1
        self.max_concurrent_calls = max(self.max_concurrent_calls, self.active_calls)
        try:
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            if self.outcomes:
                outcome = self.outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return self.default_response
        finally:
            self.active_calls -= 1


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Return normalized PostgreSQL test database URL."""
    return get_test_database_url()


@pytest.fixture(scope="session")
def migrated_engine(test_database_url: str) -> Generator[Engine, None, None]:
    """Run Alembic migrations against the PostgreSQL test database once per session."""
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", test_database_url)
    os.environ["DATABASE_URL"] = test_database_url
    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session_factory(migrated_engine: Engine) -> Generator[sessionmaker[Session], None, None]:
    """Provide a clean PostgreSQL database before each test."""
    with migrated_engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE usage_logs, virtual_keys RESTART IDENTITY CASCADE"))
    yield create_session_factory(migrated_engine)


@pytest.fixture()
def db_session(db_session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Provide a single SQLAlchemy session for direct service/DB assertions."""
    with db_session_factory() as session:
        yield session


@pytest.fixture()
def fake_provider() -> FakeProvider:
    """Return a fresh FakeProvider instance per test."""
    return FakeProvider()


@pytest.fixture()
def test_settings(test_database_url: str) -> Settings:
    """Return isolated gateway settings for tests."""
    return Settings(
        GEMINI_API_KEY=SecretStr("AIzaFakeSecretKeyForUnitTestsOnly0000"),
        GEMINI_MODEL="gemini-3.5-flash-lite",
        ALLOWED_GEMINI_MODELS=["gemini-3.5-flash-lite"],
        DATABASE_URL=test_database_url,
        ADMIN_API_KEY=SecretStr(TEST_ADMIN_KEY),
        PROVIDER_TIMEOUT_SECONDS=5.0,
        PROVIDER_MAX_RETRIES=1,
        PROVIDER_MAX_CONCURRENCY=10,
        MAX_OUTPUT_TOKENS=512,
        MAX_INPUT_CHARACTERS=12000,
        LOG_LEVEL="INFO",
        APP_ENV="test",
    )


@pytest.fixture()
def make_app(
    db_session_factory: sessionmaker[Session],
    test_settings: Settings,
    fake_provider: FakeProvider,
) -> Callable[..., Any]:
    """Factory to build FastAPI test apps with optional settings or provider overrides."""

    def _factory(
        *,
        settings_override: Settings | None = None,
        provider_override: FakeProvider | None = None,
    ) -> Any:
        return create_app(
            settings=settings_override or test_settings,
            provider=provider_override or fake_provider,
        )

    return _factory


@pytest.fixture()
def gateway_app(make_app: Callable[..., Any]) -> Any:
    """Default FastAPI test application wired to PostgreSQL and FakeProvider."""
    return make_app()


def make_async_client(app: Any) -> httpx.AsyncClient:
    """Create an HTTPX AsyncClient backed by ASGITransport."""
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


def admin_headers(secret: str = TEST_ADMIN_KEY) -> dict[str, str]:
    """Return Authorization header for admin endpoints."""
    return {"Authorization": f"Bearer {secret}"}


def bearer_headers(api_key: str) -> dict[str, str]:
    """Return Authorization header for virtual-key client endpoints."""
    return {"Authorization": f"Bearer {api_key}"}


async def issue_virtual_key(
    client: httpx.AsyncClient,
    *,
    name: str = "test-key",
    request_budget: int = 5,
) -> dict[str, Any]:
    """Helper to issue a virtual key through POST /admin/keys."""
    resp = await client.post(
        "/admin/keys",
        headers=admin_headers(),
        json={"name": name, "request_budget": request_budget},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()

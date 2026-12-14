"""FastAPI application factory, middleware, lifecycle management, and ASGI entrypoint."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings, mask_database_url
from app.database import create_db_engine, create_session_factory
from app.errors import register_exception_handlers
from app.logging_config import configure_logging
from app.providers.base import LLMProvider
from app.providers.gemini import GeminiProvider
from app.routes.admin import router as admin_router
from app.routes.chat import router as chat_router
from app.routes.health import router as health_router
from app.routes.usage import router as usage_router

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    provider: LLMProvider | None = None,
) -> FastAPI:
    """Create and configure the LLM Gateway FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.LOG_LEVEL)

    engine = create_db_engine(resolved_settings.DATABASE_URL)
    session_factory = create_session_factory(engine)
    resolved_provider = provider or GeminiProvider(
        api_key=(
            resolved_settings.GEMINI_API_KEY.get_secret_value()
            if resolved_settings.GEMINI_API_KEY is not None
            else None
        ),
        default_timeout_seconds=resolved_settings.PROVIDER_TIMEOUT_SECONDS,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting LLM Gateway (env=%s, model=%s, db=%s, gemini_key_configured=%s)",
            resolved_settings.APP_ENV,
            resolved_settings.GEMINI_MODEL,
            mask_database_url(resolved_settings.DATABASE_URL),
            resolved_settings.has_gemini_api_key,
        )
        try:
            yield
        finally:
            logger.info("Shutting down LLM Gateway")
            engine.dispose()

    application = FastAPI(
        title="Minimal LLM Gateway",
        description=(
            "Minimal OpenAI-inspired LLM Gateway for Google Gemini with virtual API keys, "
            "atomic PostgreSQL request budgets, persistent usage logging, and bounded retries."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )

    application.state.settings = resolved_settings
    application.state.engine = engine
    application.state.session_factory = session_factory
    application.state.provider = resolved_provider
    application.state.provider_semaphore = asyncio.Semaphore(
        resolved_settings.PROVIDER_MAX_CONCURRENCY
    )

    if resolved_settings.CORS_ALLOWED_ORIGINS:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.CORS_ALLOWED_ORIGINS,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )

    @application.middleware("http")
    async def attach_request_id(request: Request, call_next) -> Response:
        request_id = f"req_{uuid4().hex}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    register_exception_handlers(application)

    application.include_router(health_router)
    application.include_router(chat_router)
    application.include_router(admin_router)
    application.include_router(usage_router)

    return application


def __getattr__(name: str) -> FastAPI:
    """Lazily initialize the default ASGI ``app`` for uvicorn ``app.main:app``."""
    if name == "app":
        return create_app()
    raise AttributeError(name)

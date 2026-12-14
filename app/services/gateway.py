"""Gateway request orchestration: validation, atomic budget reservation, retries, and logging."""

import asyncio
import logging
import random
import time
from uuid import UUID

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import GatewayError
from app.providers.base import (
    LLMProvider,
    ProviderError,
    ProviderMessage,
    ProviderRequest,
    ProviderResponse,
    ProviderTimeoutError,
)
from app.schemas import (
    ChatCompletionChoice,
    ChatCompletionChoiceMessage,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatCompletionUsage,
)
from app.services.budget import reserve_budget_and_create_pending_log
from app.services.pricing import calculate_cost_estimate
from app.services.usage import finalize_usage_log

logger = logging.getLogger(__name__)


def _validate_request_constraints(
    payload: ChatCompletionRequest,
    settings: Settings,
) -> tuple[str, int]:
    """Validate gateway-level policy limits before reserving virtual-key budget."""
    if payload.stream:
        raise GatewayError(
            status_code=422,
            code="unsupported_feature",
            message="Streaming responses are not supported by this gateway.",
        )

    target_model = payload.model or settings.GEMINI_MODEL
    if target_model not in settings.allowed_models_set:
        raise GatewayError(
            status_code=422,
            code="unsupported_model",
            message=f"Model '{target_model}' is not in the gateway's allowed model list.",
        )

    max_tokens = (
        payload.max_tokens if payload.max_tokens is not None else settings.MAX_OUTPUT_TOKENS
    )
    if max_tokens > settings.MAX_OUTPUT_TOKENS:
        raise GatewayError(
            status_code=422,
            code="invalid_request",
            message=(
                f"max_tokens ({max_tokens}) exceeds configured gateway limit "
                f"({settings.MAX_OUTPUT_TOKENS})."
            ),
        )

    total_chars = sum(len(msg.content) for msg in payload.messages)
    if total_chars > settings.MAX_INPUT_CHARACTERS:
        raise GatewayError(
            status_code=422,
            code="input_too_large",
            message=(
                f"Total input length ({total_chars} characters) exceeds configured "
                f"limit ({settings.MAX_INPUT_CHARACTERS})."
            ),
        )

    return target_model, max_tokens


async def _call_provider_with_retries(
    provider: LLMProvider,
    provider_request: ProviderRequest,
    *,
    timeout_seconds: float,
    max_retries: int,
    semaphore: asyncio.Semaphore,
) -> tuple[ProviderResponse, int, int]:
    """Execute provider request with bounded retries, jitter backoff, and hard deadline."""
    started_at = time.monotonic()
    deadline = started_at + timeout_seconds
    max_attempts = 1 + max(0, max_retries)
    attempts = 0
    last_error: ProviderError | None = None

    for attempt in range(1, max_attempts + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            last_error = ProviderTimeoutError()
            break

        attempts = attempt
        try:
            await asyncio.wait_for(semaphore.acquire(), timeout=remaining)
        except TimeoutError as exc:
            last_error = ProviderTimeoutError(
                "Gateway concurrency queue timed out before calling upstream provider."
            )
            raise _ProviderAttemptError(
                last_error, attempts=attempts - 1, started=started_at
            ) from exc

        try:
            call_remaining = deadline - time.monotonic()
            if call_remaining <= 0:
                last_error = ProviderTimeoutError()
                break
            response = await asyncio.wait_for(
                provider.generate(provider_request, timeout_seconds=call_remaining),
                timeout=call_remaining,
            )
            latency_ms = max(0, int((time.monotonic() - started_at) * 1000))
            return response, attempts, latency_ms
        except TimeoutError:
            last_error = ProviderTimeoutError()
        except ProviderError as exc:
            last_error = exc
        finally:
            semaphore.release()

        if not last_error.retryable or attempt >= max_attempts:
            break

        backoff = min(0.25 * (2 ** (attempt - 1)) + random.uniform(0.02, 0.12), 1.5)
        if (deadline - time.monotonic()) - backoff <= 0.15:
            break
        await asyncio.sleep(backoff)

    assert last_error is not None
    raise _ProviderAttemptError(last_error, attempts=attempts, started=started_at)


class _ProviderAttemptError(Exception):
    def __init__(self, error: ProviderError, *, attempts: int, started: float) -> None:
        super().__init__(error.message)
        self.error = error
        self.attempts = attempts
        self.latency_ms = max(0, int((time.monotonic() - started) * 1000))


def _reserve_budget_sync(
    session_factory: sessionmaker[Session],
    *,
    key_id: UUID,
    request_id: str,
    provider_name: str,
    model: str,
) -> None:
    with session_factory() as session:
        reserve_budget_and_create_pending_log(
            session,
            key_id=key_id,
            request_id=request_id,
            provider=provider_name,
            model=model,
        )


def _finalize_usage_sync(
    session_factory: sessionmaker[Session],
    **kwargs: object,
) -> None:
    with session_factory() as session:
        finalize_usage_log(session, **kwargs)  # type: ignore[arg-type]


async def process_chat_completion(
    *,
    payload: ChatCompletionRequest,
    key_id: UUID,
    request_id: str,
    settings: Settings,
    session_factory: sessionmaker[Session],
    provider: LLMProvider,
    provider_semaphore: asyncio.Semaphore,
) -> ChatCompletionResponse:
    """Validate, reserve budget, invoke provider with bounded retries, and persist usage."""
    target_model, max_tokens = _validate_request_constraints(payload, settings)

    # Phase 1 DB transaction: atomically reserve 1 budget unit & insert pending usage record.
    # Fails closed if the database is unavailable; commits before any upstream network call.
    try:
        await run_in_threadpool(
            _reserve_budget_sync,
            session_factory,
            key_id=key_id,
            request_id=request_id,
            provider_name=provider.name,
            model=target_model,
        )
    except GatewayError:
        raise
    except Exception as exc:
        logger.exception(
            "Database failure reserving budget",
            extra={"request_id": request_id, "key_id": str(key_id)},
        )
        raise GatewayError(
            status_code=503,
            code="database_unavailable",
            message="Service is temporarily unable to verify request budget.",
        ) from exc

    provider_req = ProviderRequest(
        request_id=request_id,
        model=target_model,
        messages=tuple(
            ProviderMessage(role=msg.role, content=msg.content) for msg in payload.messages
        ),
        temperature=payload.temperature,
        max_tokens=max_tokens,
    )

    try:
        provider_resp, attempts, latency_ms = await _call_provider_with_retries(
            provider,
            provider_req,
            timeout_seconds=settings.PROVIDER_TIMEOUT_SECONDS,
            max_retries=settings.PROVIDER_MAX_RETRIES,
            semaphore=provider_semaphore,
        )
    except _ProviderAttemptError as failure:
        err = failure.error
        try:
            await run_in_threadpool(
                _finalize_usage_sync,
                session_factory,
                request_id=request_id,
                status="failed",
                http_status=err.status_code,
                provider_attempts=failure.attempts,
                latency_ms=failure.latency_ms,
                input_tokens=None,
                output_tokens=None,
                thinking_tokens=None,
                total_tokens=None,
                estimated_cost_usd=None,
                equivalent_paid_cost_usd=None,
                pricing_version=None,
                usage_metadata_available=False,
                error_code=err.code,
            )
        except Exception:
            logger.exception(
                "Failed to finalize failed usage log",
                extra={"request_id": request_id, "key_id": str(key_id)},
            )
        raise GatewayError(
            status_code=err.status_code,
            code=err.code,
            message=err.message,
        ) from err

    cost_estimate = calculate_cost_estimate(
        model=target_model,
        input_tokens=provider_resp.input_tokens,
        output_tokens=provider_resp.output_tokens,
        thinking_tokens=provider_resp.thinking_tokens,
        total_tokens=provider_resp.total_tokens,
    )

    try:
        await run_in_threadpool(
            _finalize_usage_sync,
            session_factory,
            request_id=request_id,
            status="success",
            http_status=200,
            provider_attempts=attempts,
            latency_ms=latency_ms,
            input_tokens=provider_resp.input_tokens,
            output_tokens=provider_resp.output_tokens,
            thinking_tokens=provider_resp.thinking_tokens,
            total_tokens=provider_resp.total_tokens,
            estimated_cost_usd=cost_estimate.estimated_cost_usd,
            equivalent_paid_cost_usd=cost_estimate.equivalent_paid_cost_usd,
            pricing_version=cost_estimate.pricing_version,
            usage_metadata_available=provider_resp.usage_metadata_available,
            error_code=None,
        )
    except Exception as exc:
        logger.exception(
            "Usage persistence failed after upstream completion succeeded",
            extra={"request_id": request_id, "key_id": str(key_id)},
        )
        raise GatewayError(
            status_code=503,
            code="usage_persistence_failed",
            message=(
                "Upstream completion succeeded, but persisting usage metrics failed. "
                "The pending usage record remains flagged for reconciliation."
            ),
        ) from exc

    logger.info(
        "Completed chat completion request",
        extra={
            "request_id": request_id,
            "key_id": str(key_id),
            "status": "success",
            "http_status": 200,
            "latency_ms": latency_ms,
        },
    )

    return ChatCompletionResponse(
        id=f"chatcmpl_{request_id}",
        model=target_model,
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatCompletionChoiceMessage(content=provider_resp.content),
                finish_reason=provider_resp.finish_reason,
            )
        ],
        usage=ChatCompletionUsage(
            prompt_tokens=provider_resp.input_tokens,
            completion_tokens=provider_resp.output_tokens,
            thinking_tokens=provider_resp.thinking_tokens,
            total_tokens=provider_resp.total_tokens,
            estimated_cost_usd=(
                float(cost_estimate.estimated_cost_usd)
                if cost_estimate.estimated_cost_usd is not None
                else None
            ),
            equivalent_paid_cost_usd=(
                float(cost_estimate.equivalent_paid_cost_usd)
                if cost_estimate.equivalent_paid_cost_usd is not None
                else None
            ),
            usage_metadata_available=provider_resp.usage_metadata_available,
        ),
    )

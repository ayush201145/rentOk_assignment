"""Google Gemini Developer API adapter using the official google-genai SDK."""

import logging
from typing import Any

import httpx
import httpx2
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.providers.base import (
    ProviderAuthError,
    ProviderBadRequestError,
    ProviderContentError,
    ProviderMessage,
    ProviderQuotaError,
    ProviderRequest,
    ProviderResponse,
    ProviderTimeoutError,
    ProviderTransientError,
)

logger = logging.getLogger(__name__)

_BLOCKING_FINISH_REASONS = {
    "SAFETY",
    "RECITATION",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "IMAGE_PROHIBITED_CONTENT",
    "IMAGE_RECITATION",
    "MODEL_ARMOR",
}

_FINISH_REASON_MAP = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
}

_NO_SAMPLING_MODELS = {"gemini-3.8-flash", "gemini-4-hydrogen"}


def _enum_name(value: Any) -> str | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return name
    raw = str(value)
    return raw.split(".")[-1]


def map_messages_to_gemini(
    messages: tuple[ProviderMessage, ...],
) -> tuple[str | None, list[types.Content]]:
    """Map OpenAI-style system/user/assistant messages into Gemini format."""
    system_parts: list[str] = []
    contents: list[types.Content] = []

    for message in messages:
        if message.role == "system":
            system_parts.append(message.content)
        elif message.role == "user":
            contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=message.content)],
                )
            )
        elif message.role == "assistant":
            contents.append(
                types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=message.content)],
                )
            )

    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


def extract_gemini_response(response: Any, *, fallback_model: str) -> ProviderResponse:
    """Validate a Gemini generate_content response and extract text + token metadata."""
    prompt_feedback = getattr(response, "prompt_feedback", None)
    block_reason = _enum_name(getattr(prompt_feedback, "block_reason", None))
    if block_reason and block_reason != "BLOCKED_REASON_UNSPECIFIED":
        raise ProviderContentError(
            code="provider_content_blocked",
            message="Upstream provider blocked the prompt due to safety policy.",
        )

    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        raise ProviderContentError(
            code="provider_empty_response",
            message="Upstream provider returned no completion candidates.",
        )

    candidate = candidates[0]
    raw_finish = _enum_name(getattr(candidate, "finish_reason", None))
    if raw_finish in _BLOCKING_FINISH_REASONS:
        raise ProviderContentError(
            code="provider_content_blocked",
            message="Upstream provider blocked the generated response due to safety policy.",
        )

    text_chunks: list[str] = []
    content_obj = getattr(candidate, "content", None)
    parts = getattr(content_obj, "parts", None) or []
    for part in parts:
        if getattr(part, "thought", False):
            continue
        part_text = getattr(part, "text", None)
        if isinstance(part_text, str) and part_text:
            text_chunks.append(part_text)

    combined_text = "".join(text_chunks)
    if not combined_text:
        direct_text = getattr(response, "text", None)
        if isinstance(direct_text, str):
            combined_text = direct_text

    if not combined_text.strip():
        raise ProviderContentError(
            code="provider_empty_response",
            message="Upstream provider returned an empty completion.",
        )

    usage = getattr(response, "usage_metadata", None)
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    usage_metadata_available = False

    if usage is not None:
        input_tokens = getattr(usage, "prompt_token_count", None)
        output_tokens = getattr(usage, "candidates_token_count", None)
        thinking_tokens = getattr(usage, "thoughts_token_count", None)
        total_tokens = getattr(usage, "total_token_count", None)
        usage_metadata_available = input_tokens is not None and output_tokens is not None

    model_version = getattr(response, "model_version", None) or fallback_model
    finish_reason = _FINISH_REASON_MAP.get(raw_finish or "STOP", (raw_finish or "stop").lower())

    return ProviderResponse(
        content=combined_text,
        model=str(model_version),
        finish_reason=finish_reason,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        total_tokens=total_tokens,
        usage_metadata_available=usage_metadata_available,
    )


class GeminiProvider:
    """Google Gemini Developer API provider using official google-genai async client."""

    name = "gemini"

    def __init__(self, *, api_key: str | None, default_timeout_seconds: float = 20.0) -> None:
        self._api_key = (api_key or "").strip()
        self._default_timeout_seconds = default_timeout_seconds
        self._client: genai.Client | None = None

    def _get_client(self) -> genai.Client:
        if not self._api_key or self._api_key == "your-google-ai-studio-api-key":
            raise ProviderAuthError(
                message="Upstream LLM provider API key is not configured on the server."
            )
        if self._client is None:
            # Disable SDK-level retries (attempts=1) so the gateway controls retry budget cleanly.
            self._client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(
                    timeout=max(1000, int(self._default_timeout_seconds * 1000)),
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
        return self._client

    async def generate(
        self,
        request: ProviderRequest,
        *,
        timeout_seconds: float,
    ) -> ProviderResponse:
        """Execute a single generate_content call against Google Gemini."""
        client = self._get_client()
        system_instruction, contents = map_messages_to_gemini(request.messages)
        timeout_ms = max(1000, int(timeout_seconds * 1000))

        config_kwargs: dict[str, Any] = {
            "http_options": types.HttpOptions(
                timeout=timeout_ms,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        }
        if system_instruction is not None:
            config_kwargs["system_instruction"] = system_instruction
        if request.max_tokens is not None:
            config_kwargs["max_output_tokens"] = request.max_tokens
        if request.temperature is not None and request.model not in _NO_SAMPLING_MODELS:
            config_kwargs["temperature"] = request.temperature

        config = types.GenerateContentConfig(**config_kwargs)

        try:
            response = await client.aio.models.generate_content(
                model=request.model,
                contents=contents,
                config=config,
            )
        except genai_errors.ClientError as exc:
            status_code = getattr(exc, "code", None)
            if status_code == 429:
                raise ProviderQuotaError() from exc
            if status_code in {401, 403}:
                raise ProviderAuthError() from exc
            if status_code == 408:
                raise ProviderTimeoutError() from exc
            raise ProviderBadRequestError() from exc
        except genai_errors.ServerError as exc:
            status_code = getattr(exc, "code", None)
            if status_code == 504:
                raise ProviderTimeoutError() from exc
            mapped_status = 503 if status_code in {503, 529} else 502
            raise ProviderTransientError(
                status_code=mapped_status,
                code="provider_unavailable" if mapped_status == 503 else "provider_error",
                message="Upstream LLM provider encountered a temporary error.",
                retryable=True,
            ) from exc
        except genai_errors.APIError as exc:
            raise ProviderTransientError(
                status_code=502,
                code="provider_error",
                message="Upstream LLM provider returned an unexpected API error.",
                retryable=False,
            ) from exc
        except (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException) as exc:
            raise ProviderTimeoutError() from exc
        except (
            httpx.ConnectError,
            httpx2.ConnectError,
            httpx.NetworkError,
            httpx2.NetworkError,
            ConnectionError,
        ) as exc:
            raise ProviderTransientError(
                status_code=503,
                code="provider_connection_error",
                message="Unable to connect to upstream LLM provider.",
                retryable=True,
            ) from exc
        except Exception as exc:
            logger.warning(
                "Unexpected non-SDK exception calling Gemini provider: %s",
                type(exc).__name__,
                extra={"request_id": request.request_id},
            )
            raise ProviderTransientError(
                status_code=502,
                code="provider_error",
                message="Upstream LLM provider request failed.",
                retryable=False,
            ) from exc

        return extract_gemini_response(response, fallback_model=request.model)

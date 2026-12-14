"""Provider protocol, normalized request/response types, and mapped errors."""

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    """Normalized chat message passed to an upstream provider."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """Provider-agnostic non-streaming completion request."""

    request_id: str
    model: str
    messages: tuple[ProviderMessage, ...]
    temperature: float | None = None
    max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    """Normalized completion response and usage metadata."""

    content: str
    model: str
    finish_reason: str
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    total_tokens: int | None
    usage_metadata_available: bool


class ProviderError(Exception):
    """Base sanitized exception raised by provider adapters."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        retryable: bool,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable


class ProviderTimeoutError(ProviderError):
    """Upstream provider request exceeded its timeout."""

    def __init__(self, message: str = "Upstream LLM provider timed out.") -> None:
        super().__init__(
            status_code=504,
            code="provider_timeout",
            message=message,
            retryable=True,
        )


class ProviderTransientError(ProviderError):
    """Temporary upstream network or 5xx error eligible for bounded retry."""

    def __init__(
        self,
        *,
        status_code: int = 502,
        code: str = "provider_unavailable",
        message: str = "Upstream LLM provider is temporarily unavailable.",
        retryable: bool = True,
    ) -> None:
        super().__init__(
            status_code=status_code,
            code=code,
            message=message,
            retryable=retryable,
        )


class ProviderQuotaError(ProviderError):
    """Upstream provider rate limit or quota exhausted (fail fast)."""

    def __init__(
        self,
        message: str = "Upstream LLM provider quota or rate limit was exhausted.",
    ) -> None:
        super().__init__(
            status_code=503,
            code="provider_quota_exhausted",
            message=message,
            retryable=False,
        )


class ProviderAuthError(ProviderError):
    """Upstream provider credentials rejected (fail fast with sanitized error)."""

    def __init__(
        self,
        message: str = "Upstream LLM provider authentication failed.",
    ) -> None:
        super().__init__(
            status_code=502,
            code="provider_auth_error",
            message=message,
            retryable=False,
        )


class ProviderContentError(ProviderError):
    """Provider blocked content or returned an empty response."""

    def __init__(
        self,
        *,
        code: str = "provider_empty_response",
        message: str = "Upstream LLM provider returned an empty or blocked response.",
    ) -> None:
        super().__init__(
            status_code=502,
            code=code,
            message=message,
            retryable=False,
        )


class ProviderBadRequestError(ProviderError):
    """Provider rejected the normalized request as invalid."""

    def __init__(
        self,
        message: str = "Upstream LLM provider rejected the request parameters.",
    ) -> None:
        super().__init__(
            status_code=400,
            code="provider_rejected_request",
            message=message,
            retryable=False,
        )


class LLMProvider(Protocol):
    """Protocol implemented by upstream LLM provider adapters."""

    name: str

    async def generate(
        self,
        request: ProviderRequest,
        *,
        timeout_seconds: float,
    ) -> ProviderResponse:
        """Execute a single non-streaming completion call against the upstream provider."""
        ...

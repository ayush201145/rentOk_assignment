"""Pydantic request and response schemas for gateway, admin, health, and usage APIs."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HealthResponse(BaseModel):
    """Lightweight liveness check response."""

    status: str = "ok"


class ReadinessResponse(BaseModel):
    """Database readiness check response."""

    status: str
    database: str


class ChatMessage(BaseModel):
    """Single message in an OpenAI-inspired chat completion request."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str = Field(..., min_length=1)

    @field_validator("content")
    @classmethod
    def _validate_non_blank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content must not be blank.")
        return value


class ChatCompletionRequest(BaseModel):
    """Minimal non-streaming chat completion request schema.

    Unsupported OpenAI parameters (e.g., tools, top_p, n, response_format) are
    explicitly rejected via ``extra='forbid'`` instead of being silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(..., min_length=1)
    model: str | None = Field(default=None, min_length=1, max_length=64)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False

    @field_validator("messages")
    @classmethod
    def _validate_has_non_system_turn(cls, messages: list[ChatMessage]) -> list[ChatMessage]:
        if not any(msg.role in {"user", "assistant"} for msg in messages):
            raise ValueError("At least one 'user' or 'assistant' message is required.")
        return messages


class ChatCompletionChoiceMessage(BaseModel):
    """Assistant response message."""

    role: Literal["assistant"] = "assistant"
    content: str


class ChatCompletionChoice(BaseModel):
    """Single completion choice."""

    index: int = 0
    message: ChatCompletionChoiceMessage
    finish_reason: str = "stop"


class ChatCompletionUsage(BaseModel):
    """Token counts and cost estimates returned with a completion response."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None
    equivalent_paid_cost_usd: float | None = None
    usage_metadata_available: bool = False


class ChatCompletionResponse(BaseModel):
    """Minimal OpenAI-inspired non-streaming chat completion response."""

    id: str
    object: Literal["chat.completion"] = "chat.completion"
    model: str
    choices: list[ChatCompletionChoice]
    usage: ChatCompletionUsage


class CreateKeyRequest(BaseModel):
    """Admin request to issue a new virtual API key."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    request_budget: int = Field(..., ge=0, le=1_000_000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Key name must not be blank.")
        return stripped


class CreateKeyResponse(BaseModel):
    """Admin response returning the one-time plaintext virtual key."""

    id: UUID
    name: str
    api_key: str
    key_prefix: str
    request_budget: int
    requests_used: int
    remaining_budget: int
    is_active: bool
    created_at: datetime


class KeySummaryResponse(BaseModel):
    """Sanitized virtual key metadata (never includes plaintext key or hash)."""

    id: UUID
    name: str
    key_prefix: str
    request_budget: int
    requests_used: int
    remaining_budget: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class KeyListResponse(BaseModel):
    """List of virtual keys managed by the gateway."""

    keys: list[KeySummaryResponse]
    total: int


class UpdateKeyBudgetRequest(BaseModel):
    """Admin request to adjust a virtual key's lifetime request budget."""

    model_config = ConfigDict(extra="forbid")

    request_budget: int = Field(..., ge=0, le=1_000_000)


class UsageRecordResponse(BaseModel):
    """Single persisted usage log record (excludes prompts and responses)."""

    id: UUID
    request_id: str
    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    thinking_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: Decimal | None
    equivalent_paid_cost_usd: Decimal | None
    pricing_version: str | None
    status: str
    http_status: int | None
    provider_attempts: int
    latency_ms: int | None
    error_code: str | None
    usage_metadata_available: bool
    created_at: datetime
    completed_at: datetime | None


class UsageSummaryTotals(BaseModel):
    """Aggregated usage and cost summary for a virtual key."""

    total_admitted_requests: int
    successful_requests: int
    failed_requests: int
    pending_requests: int
    requests_with_unavailable_usage_metadata: int
    accounting_complete: bool
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    total_tokens: int
    estimated_cost_usd: Decimal
    equivalent_paid_cost_usd: Decimal


class PaginationInfo(BaseModel):
    """Pagination metadata for usage record lists."""

    total: int
    limit: int
    offset: int


class UsageReportResponse(BaseModel):
    """Key metadata, aggregated usage summary, and paginated request records."""

    key: KeySummaryResponse
    summary: UsageSummaryTotals
    pagination: PaginationInfo
    records: list[UsageRecordResponse]

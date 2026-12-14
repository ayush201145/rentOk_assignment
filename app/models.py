"""SQLAlchemy ORM models for virtual API keys and persistent usage logs."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class VirtualKey(Base):
    """Gateway-issued virtual API key with lifetime request budget."""

    __tablename__ = "virtual_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    request_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    requests_used: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    usage_logs: Mapped[list["UsageLog"]] = relationship(
        back_populates="virtual_key",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint("request_budget >= 0", name="ck_virtual_keys_budget_non_negative"),
        CheckConstraint("requests_used >= 0", name="ck_virtual_keys_used_non_negative"),
        CheckConstraint("requests_used <= request_budget", name="ck_virtual_keys_used_lte_budget"),
    )


class UsageLog(Base):
    """Persistent per-request execution, token usage, and estimated spend record."""

    __tablename__ = "usage_logs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    key_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("virtual_keys.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="gemini")
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    equivalent_paid_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    pricing_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    usage_metadata_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    virtual_key: Mapped["VirtualKey"] = relationship(back_populates="usage_logs")

    __table_args__ = (
        Index("ix_usage_logs_key_id_created_at", "key_id", "created_at"),
        Index("ix_usage_logs_key_id_status", "key_id", "status"),
        CheckConstraint(
            "status IN ('pending', 'success', 'failed')",
            name="ck_usage_logs_status_valid",
        ),
        CheckConstraint("provider_attempts >= 0", name="ck_usage_logs_attempts_non_negative"),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_usage_logs_input_tokens_non_neg",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_usage_logs_output_tokens_non_neg",
        ),
        CheckConstraint(
            "thinking_tokens IS NULL OR thinking_tokens >= 0",
            name="ck_usage_logs_thinking_tokens_non_neg",
        ),
        CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= 0",
            name="ck_usage_logs_total_tokens_non_neg",
        ),
    )

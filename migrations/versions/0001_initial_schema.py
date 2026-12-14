"""Initial virtual_keys and usage_logs schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-14 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create virtual_keys and usage_logs tables with constraints and indexes."""
    op.create_table(
        "virtual_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("key_prefix", sa.String(length=32), nullable=False),
        sa.Column("request_budget", sa.Integer(), nullable=False),
        sa.Column("requests_used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("request_budget >= 0", name="ck_virtual_keys_budget_non_negative"),
        sa.CheckConstraint("requests_used >= 0", name="ck_virtual_keys_used_non_negative"),
        sa.CheckConstraint(
            "requests_used <= request_budget",
            name="ck_virtual_keys_used_lte_budget",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_virtual_keys_key_hash", "virtual_keys", ["key_hash"], unique=True)

    op.create_table(
        "usage_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("thinking_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Numeric(precision=12, scale=8), nullable=True),
        sa.Column("equivalent_paid_cost_usd", sa.Numeric(precision=12, scale=8), nullable=True),
        sa.Column("pricing_version", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("provider_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "usage_metadata_available",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'success', 'failed')",
            name="ck_usage_logs_status_valid",
        ),
        sa.CheckConstraint("provider_attempts >= 0", name="ck_usage_logs_attempts_non_negative"),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_usage_logs_input_tokens_non_neg",
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_usage_logs_output_tokens_non_neg",
        ),
        sa.CheckConstraint(
            "thinking_tokens IS NULL OR thinking_tokens >= 0",
            name="ck_usage_logs_thinking_tokens_non_neg",
        ),
        sa.CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= 0",
            name="ck_usage_logs_total_tokens_non_neg",
        ),
        sa.ForeignKeyConstraint(["key_id"], ["virtual_keys.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_usage_logs_created_at", "usage_logs", ["created_at"], unique=False)
    op.create_index("ix_usage_logs_key_id", "usage_logs", ["key_id"], unique=False)
    op.create_index(
        "ix_usage_logs_key_id_created_at", "usage_logs", ["key_id", "created_at"], unique=False
    )
    op.create_index("ix_usage_logs_key_id_status", "usage_logs", ["key_id", "status"], unique=False)
    op.create_index("ix_usage_logs_request_id", "usage_logs", ["request_id"], unique=True)


def downgrade() -> None:
    """Drop usage_logs and virtual_keys tables."""
    op.drop_index("ix_usage_logs_request_id", table_name="usage_logs")
    op.drop_index("ix_usage_logs_key_id_status", table_name="usage_logs")
    op.drop_index("ix_usage_logs_key_id_created_at", table_name="usage_logs")
    op.drop_index("ix_usage_logs_key_id", table_name="usage_logs")
    op.drop_index("ix_usage_logs_created_at", table_name="usage_logs")
    op.drop_table("usage_logs")

    op.drop_index("ix_virtual_keys_key_hash", table_name="virtual_keys")
    op.drop_table("virtual_keys")

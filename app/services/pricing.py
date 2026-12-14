"""Verified Gemini model pricing table and cost estimation helpers.

Pricing source: https://ai.google.dev/gemini-api/docs/pricing
Date verified: 2026-12-14

Important billing assumptions:
- The gateway targets Google's Gemini Developer API Free Tier, where supported text
  requests incur $0.00 monetary charge (subject to project-level RPM/TPM/RPD quotas).
- ``equivalent_paid_cost_usd`` estimates what the same token usage would cost on
  Google's Standard Paid Tier for comparison only; it does NOT represent an actual
  Google Cloud billing charge.
- Per Gemini pricing rules, thinking tokens (``thoughts_token_count``) are billed at
  the model's output token rate. Visible output tokens (``candidates_token_count``)
  and thinking tokens are summed once so neither is double-counted.
- When provider usage metadata is missing, token counts and costs remain ``None``
  rather than substituting synthetic zeros.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

PRICING_SOURCE_URL = "https://ai.google.dev/gemini-api/docs/pricing"
PRICING_VERIFIED_DATE = "2026-12-14"
_ONE_MILLION = Decimal("1000000")
_USD_PRECISION = Decimal("0.00000001")
_INTRO_38_FLASH_CUTOFF = date(2026, 12, 31)


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Standard Paid Tier token rates (USD per 1M tokens) and Free Tier support."""

    model: str
    pricing_version: str
    free_tier_supported: bool
    paid_input_per_1m_usd: Decimal
    paid_output_per_1m_usd: Decimal  # Includes thinking tokens per Gemini billing rules


@dataclass(frozen=True, slots=True)
class CostEstimate:
    """Computed free-tier and equivalent paid-tier cost estimates."""

    estimated_cost_usd: Decimal | None
    equivalent_paid_cost_usd: Decimal | None
    pricing_version: str | None


_STATIC_MODEL_PRICING: dict[str, ModelPricing] = {
    "gemini-3.5-flash-lite": ModelPricing(
        model="gemini-3.5-flash-lite",
        pricing_version="gemini-2026-12-14-v1",
        free_tier_supported=True,
        paid_input_per_1m_usd=Decimal("0.30"),
        paid_output_per_1m_usd=Decimal("2.50"),
    ),
    "gemini-3.1-flash-lite": ModelPricing(
        model="gemini-3.1-flash-lite",
        pricing_version="gemini-2026-12-14-v1",
        free_tier_supported=True,
        paid_input_per_1m_usd=Decimal("0.25"),
        paid_output_per_1m_usd=Decimal("1.50"),
    ),
    "gemini-4-hydrogen": ModelPricing(
        model="gemini-4-hydrogen",
        pricing_version="gemini-2026-12-14-v1",
        free_tier_supported=True,
        paid_input_per_1m_usd=Decimal("1.50"),
        paid_output_per_1m_usd=Decimal("7.50"),
    ),
}


def get_model_pricing(model: str, as_of_date: date | None = None) -> ModelPricing | None:
    """Return verified pricing metadata for ``model``, or ``None`` if unknown."""
    if model == "gemini-3.8-flash":
        effective_date = as_of_date or datetime.now(UTC).date()
        if effective_date <= _INTRO_38_FLASH_CUTOFF:
            return ModelPricing(
                model="gemini-3.8-flash",
                pricing_version="gemini-2026-12-14-intro-v1",
                free_tier_supported=True,
                paid_input_per_1m_usd=Decimal("0.75"),
                paid_output_per_1m_usd=Decimal("3.75"),
            )
        return ModelPricing(
            model="gemini-3.8-flash",
            pricing_version="gemini-2027-01-01-standard-v1",
            free_tier_supported=True,
            paid_input_per_1m_usd=Decimal("1.50"),
            paid_output_per_1m_usd=Decimal("7.50"),
        )
    return _STATIC_MODEL_PRICING.get(model)


def calculate_cost_estimate(
    *,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    thinking_tokens: int | None,
    total_tokens: int | None = None,
    as_of_date: date | None = None,
) -> CostEstimate:
    """Calculate free-tier cost and equivalent paid-tier cost from token counts.

    Returns ``None`` costs when token usage metadata is unavailable or model pricing
    is not verified in the pricing registry.
    """
    if input_tokens is None or output_tokens is None:
        return CostEstimate(
            estimated_cost_usd=None,
            equivalent_paid_cost_usd=None,
            pricing_version=None,
        )

    pricing = get_model_pricing(model, as_of_date=as_of_date)
    if pricing is None:
        return CostEstimate(
            estimated_cost_usd=None,
            equivalent_paid_cost_usd=None,
            pricing_version="unverified",
        )

    if thinking_tokens is not None:
        billable_output_tokens = output_tokens + thinking_tokens
    elif total_tokens is not None and total_tokens > (input_tokens + output_tokens):
        # Capture unreported reasoning/output tokens without double-counting visible output.
        billable_output_tokens = total_tokens - input_tokens
    else:
        billable_output_tokens = output_tokens

    input_cost = (Decimal(input_tokens) / _ONE_MILLION) * pricing.paid_input_per_1m_usd
    output_cost = (Decimal(billable_output_tokens) / _ONE_MILLION) * pricing.paid_output_per_1m_usd
    equivalent_paid = (input_cost + output_cost).quantize(_USD_PRECISION, rounding=ROUND_HALF_UP)

    free_tier_cost = Decimal("0.00000000") if pricing.free_tier_supported else equivalent_paid
    return CostEstimate(
        estimated_cost_usd=free_tier_cost,
        equivalent_paid_cost_usd=equivalent_paid,
        pricing_version=pricing.pricing_version,
    )

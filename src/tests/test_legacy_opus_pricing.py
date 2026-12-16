"""Opus 4 / 4.1 and other 4.x ids in Bedrock/Vertex/suffixed forms."""

import pytest

from claude_monitor.core.models import normalize_model_name
from claude_monitor.core.pricing import PricingCalculator

M = 1_000_000

LEGACY_OPUS_IDS = [
    "claude-opus-4-1-20250805",
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
    "anthropic.claude-opus-4-1-20250805-v1:0",
    "claude-opus-4-1@20250805",
    "claude-opus-4-1-20250805[1m]",
    "claude-opus-4-1",
    "Claude-Opus-4-1-20250805",
    "claude-opus-4-20250514",
    "us.anthropic.claude-opus-4-20250514-v1:0",
    "claude-opus-4@20250514",
    "claude-opus-4-20250514[1m]",
    "claude-opus-4-0",
    "claude-opus-4",
    # a snapshot date we have no row for still means Opus 4 / 4.1
    "claude-opus-4-1-20991231",
    "claude-opus-4-1@20991231",
    "claude-opus-4-0-20991231",
    "claude-opus-4-20991231",
    "us.anthropic.claude-opus-4-1-20991231-v1:0",
]


@pytest.mark.parametrize("model", LEGACY_OPUS_IDS)
def test_legacy_opus_gets_15_75_rates(model: str) -> None:
    calc = PricingCalculator()
    assert calc.calculate_cost(model, input_tokens=M) == pytest.approx(15.0)
    assert calc.calculate_cost(model, output_tokens=M) == pytest.approx(75.0)
    assert calc.calculate_cost(model, cache_creation_tokens=M) == pytest.approx(18.75)
    assert calc.calculate_cost(model, cache_read_tokens=M) == pytest.approx(1.5)


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-4-5-20251101",
        "us.anthropic.claude-opus-4-5-20251101-v1:0",
        "claude-opus-4-5@20251101",
        "claude-opus-4-5[1m]",
        "claude-opus-4-6",
        "claude-opus-4-7[1m]",
    ],
)
def test_current_opus_4x_keeps_5_25_rates(model: str) -> None:
    calc = PricingCalculator()
    assert calc.calculate_cost(model, input_tokens=M) == pytest.approx(5.0)
    assert calc.calculate_cost(model, output_tokens=M) == pytest.approx(25.0)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("us.anthropic.claude-opus-4-1-20250805-v1:0", "claude-opus-4-1-20250805"),
        ("claude-opus-4-1@20250805", "claude-opus-4-1-20250805"),
        ("claude-opus-4-1-20250805[1m]", "claude-opus-4-1-20250805"),
        ("us.anthropic.claude-opus-4-20250514-v1:0", "claude-opus-4-20250514"),
        ("claude-sonnet-4-5@20250929", "claude-sonnet-4-5-20250929"),
        (
            "global.anthropic.claude-haiku-4-5-20251001-v1:0",
            "claude-haiku-4-5-20251001",
        ),
        ("claude-sonnet-4-6[1m]", "claude-sonnet-4-6"),
        ("claude-opus-4-5-20251101", "claude-opus-4-5-20251101"),
        ("claude-opus-4-20250514", "claude-opus-4-20250514"),
    ],
)
def test_normalize_4x(raw: str, expected: str) -> None:
    assert normalize_model_name(raw) == expected


@pytest.mark.parametrize(
    "model,rate",
    [
        ("claude-sonnet-4-5@20250929", 3.0),
        ("us.anthropic.claude-sonnet-4-20250514-v1:0", 3.0),
        ("global.anthropic.claude-haiku-4-5-20251001-v1:0", 1.0),
    ],
)
def test_sonnet_haiku_4x_family_rates(model: str, rate: float) -> None:
    assert PricingCalculator().calculate_cost(model, input_tokens=M) == pytest.approx(
        rate
    )


@pytest.mark.parametrize(
    "model,rate",
    [
        ("us.anthropic.claude-opus-5-5-v1:0", 4.0),
        ("claude-opus-5-5@20260101", 4.0),
        ("claude-opus-5-5[1m]", 4.0),
        ("claude-sonnet-5-5-20260101", 2.0),
        ("claude-fable-5-2", 8.0),
    ],
)
def test_gen5_rates_unchanged(model: str, rate: float) -> None:
    assert PricingCalculator().calculate_cost(model, input_tokens=M) == pytest.approx(
        rate
    )

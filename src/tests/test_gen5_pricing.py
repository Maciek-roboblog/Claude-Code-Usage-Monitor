"""Tests for Claude 5.x model normalization and pricing."""

import pytest

from claude_monitor.core.data_processors import TokenExtractor
from claude_monitor.core.models import CostMode, TokenCounts, normalize_model_name
from claude_monitor.core.pricing import PricingCalculator

M = 1_000_000


@pytest.fixture
def calc() -> PricingCalculator:
    return PricingCalculator()


class TestNormalizeGen5:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("claude-opus-5-5", "claude-opus-5-5"),
            ("claude-opus-5-5-20260101", "claude-opus-5-5"),
            ("claude-opus-5-5[1m]", "claude-opus-5-5"),
            ("claude-opus-5-5-fast", "claude-opus-5-5"),
            ("claude-opus-5-20260101", "claude-opus-5"),
            ("Claude-Sonnet-5", "claude-sonnet-5"),
            ("claude-sonnet-5-5", "claude-sonnet-5-5"),
            ("claude-haiku-5-5", "claude-haiku-5-5"),
            ("claude-fable-5-2", "claude-fable-5-2"),
            ("claude-fable-5-2[1m]", "claude-fable-5-2"),
            ("claude-mythos-5-1", "claude-mythos-5-1"),
            ("claude-opus-6-1", "claude-opus-6-1"),
            ("claude-sonnet-7", "claude-sonnet-7"),
        ],
    )
    def test_gen5_plus(self, raw: str, expected: str) -> None:
        assert normalize_model_name(raw) == expected

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("claude-3-opus-20240229", "claude-3-opus"),
            ("claude-3-5-sonnet-20241022", "claude-3-5-sonnet"),
            ("claude-3-haiku-20240307", "claude-3-haiku"),
            ("claude-opus-4-5-20251101", "claude-opus-4-5-20251101"),
            ("claude-sonnet-4-6", "claude-sonnet-4-6"),
            ("claude-opus-4-20250514", "claude-opus-4-20250514"),
            ("Claude 3.5 Sonnet", "claude-3-5-sonnet"),
        ],
    )
    def test_legacy_unchanged(self, raw: str, expected: str) -> None:
        assert normalize_model_name(raw) == expected


class TestGen5Cost:
    def test_opus_5_5(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-opus-5-5", input_tokens=M, output_tokens=M, cache_read_tokens=M
        ) == pytest.approx(24.2)

    def test_sonnet_5_5(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-sonnet-5-5", input_tokens=M, output_tokens=M, cache_read_tokens=M
        ) == pytest.approx(12.1)

    def test_fable_5_2(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-fable-5-2", input_tokens=M, output_tokens=M, cache_read_tokens=M
        ) == pytest.approx(48.2)

    def test_dated_id_uses_exact_rate(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-opus-5-5-20260101", input_tokens=M
        ) == pytest.approx(4.0)

    def test_haiku_low_tier_boundary(self, calc: PricingCalculator) -> None:
        # prompt = 100,000 exactly -> low tier
        cost = calc.calculate_cost(
            "claude-haiku-5-5", input_tokens=100_000, output_tokens=M
        )
        assert cost == pytest.approx(0.1 * 0.1 + 0.5)

    def test_haiku_high_tier_boundary(self, calc: PricingCalculator) -> None:
        cost = calc.calculate_cost(
            "claude-haiku-5-5", input_tokens=100_001, output_tokens=M
        )
        assert cost == pytest.approx(0.5 * 0.100001 + 2.5, abs=1e-5)

    def test_haiku_tier_counts_cache_in_prompt(self, calc: PricingCalculator) -> None:
        cost = calc.calculate_cost(
            "claude-haiku-5-5", input_tokens=1, cache_read_tokens=100_000
        )
        assert cost == pytest.approx(0.5 * 1e-6 + 0.05 * 0.1, abs=1e-6)

    def test_haiku_2m_prompt_high_tier(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-haiku-5-5", input_tokens=M, output_tokens=M, cache_read_tokens=M
        ) == pytest.approx(3.05)

    def test_cache_1h_vs_5m(self, calc: PricingCalculator) -> None:
        five = calc.calculate_cost("claude-opus-5-5", cache_creation_tokens=M)
        one = calc.calculate_cost(
            "claude-opus-5-5", cache_creation_tokens=M, cache_creation_1h_tokens=M
        )
        mixed = calc.calculate_cost(
            "claude-opus-5-5",
            cache_creation_tokens=M,
            cache_creation_1h_tokens=M // 4,
        )
        assert five == pytest.approx(5.0)
        assert one == pytest.approx(8.0)
        assert mixed == pytest.approx(0.75 * 5.0 + 0.25 * 8.0)

    def test_cache_1h_legacy_models_2x_input(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-opus-4-5", cache_creation_tokens=M, cache_creation_1h_tokens=M
        ) == pytest.approx(10.0)
        assert calc.calculate_cost(
            "claude-opus-4-5", cache_creation_tokens=M
        ) == pytest.approx(6.25)

    def test_1h_via_token_counts(self, calc: PricingCalculator) -> None:
        tc = TokenCounts(cache_creation_tokens=M, cache_creation_1h_tokens=M)
        assert calc.calculate_cost("claude-sonnet-5-5", tokens=tc) == pytest.approx(4.0)

    def test_fast_mode(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-fable-5-2", input_tokens=M, output_tokens=M, speed="fast"
        ) == pytest.approx(16 + 80)
        assert calc.calculate_cost(
            "claude-opus-5-5", input_tokens=M, output_tokens=M, speed="fast"
        ) == pytest.approx(8 + 40)
        assert calc.calculate_cost(
            "claude-opus-5-5", cache_read_tokens=M, speed="fast"
        ) == pytest.approx(8 * 0.05)
        assert calc.calculate_cost(
            "claude-opus-5", input_tokens=M, output_tokens=M, speed="fast"
        ) == pytest.approx(10 + 50)

    def test_fast_ignored_for_other_models(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-sonnet-5-5", input_tokens=M, speed="fast"
        ) == pytest.approx(2.0)

    def test_us_geo_multiplier(self, calc: PricingCalculator) -> None:
        assert calc.calculate_cost(
            "claude-opus-5-5", input_tokens=M, inference_geo="us"
        ) == pytest.approx(4.4)
        assert calc.calculate_cost(
            "claude-opus-5-5", input_tokens=M, inference_geo="global"
        ) == pytest.approx(4.0)

    def test_entry_dict_plumbing(self, calc: PricingCalculator) -> None:
        cost = calc.calculate_cost_for_entry(
            {
                "model": "claude-opus-5-5",
                "input_tokens": 0,
                "cache_creation_tokens": M,
                "cache_creation_1h_tokens": M,
                "speed": "fast",
                "inference_geo": "us",
            },
            CostMode.CALCULATED,
        )
        assert cost == pytest.approx(8.0 * 2 * 1.1)


class TestTokenExtractor1h:
    def test_extracts_1h_split(self) -> None:
        data = {
            "type": "assistant",
            "message": {
                "usage": {
                    "input_tokens": 2,
                    "cache_creation_input_tokens": 310,
                    "cache_read_input_tokens": 219051,
                    "output_tokens": 1161,
                    "cache_creation": {
                        "ephemeral_1h_input_tokens": 310,
                        "ephemeral_5m_input_tokens": 0,
                    },
                }
            },
        }
        t = TokenExtractor.extract_tokens(data)
        assert t["cache_creation_tokens"] == 310
        assert t["cache_creation_1h_tokens"] == 310

    def test_absent_split_is_zero(self) -> None:
        t = TokenExtractor.extract_tokens(
            {"usage": {"input_tokens": 1, "cache_creation_input_tokens": 5}}
        )
        assert t["cache_creation_1h_tokens"] == 0


class TestUsageMetadataSource:
    """speed / inference_geo come from the same usage object as the tokens."""

    def test_assistant_empty_message_usage_uses_top_level(self) -> None:
        data = {
            "type": "assistant",
            "message": {"usage": {}},
            "usage": {"input_tokens": 10, "output_tokens": 5, "speed": "fast"},
        }
        source = TokenExtractor.select_usage_source(data)
        assert source is data["usage"]
        assert TokenExtractor.extract_tokens(data)["input_tokens"] == 10

    def test_non_assistant_prefers_top_level_like_tokens(self) -> None:
        data = {
            "type": "user",
            "usage": {"input_tokens": 3, "output_tokens": 1, "inference_geo": "us"},
            "message": {
                "usage": {"input_tokens": 9, "output_tokens": 9, "speed": "fast"}
            },
        }
        source = TokenExtractor.select_usage_source(data)
        assert source is data["usage"]
        assert TokenExtractor.extract_tokens(data)["input_tokens"] == 3

    def test_no_tokens_anywhere(self) -> None:
        assert TokenExtractor.select_usage_source({"type": "assistant"}) is None

    def test_reader_applies_fast_from_token_source(self) -> None:
        from datetime import datetime, timezone

        from claude_monitor.data.reader import _map_to_usage_entry
        from claude_monitor.utils.time_utils import TimezoneHandler

        data = {
            "type": "assistant",
            "timestamp": datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat(),
            "message": {"model": "claude-opus-5-5", "usage": {}},
            "usage": {"input_tokens": 1_000_000, "output_tokens": 0, "speed": "fast"},
        }
        entry = _map_to_usage_entry(
            data, CostMode.CALCULATED, TimezoneHandler(), PricingCalculator()
        )
        assert entry is not None
        assert entry.cost_usd == pytest.approx(8.0)  # Opus 5.5 fast input

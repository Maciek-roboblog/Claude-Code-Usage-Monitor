"""Pricing calculations for Claude models.

This module provides the PricingCalculator class for calculating costs
based on token usage and model pricing. It supports all Claude model types
(Opus, Sonnet, Haiku) and provides both simple and detailed cost calculations
with caching.
"""

import logging
import re
from typing import Any, Dict, Optional

from claude_monitor.core.models import CostMode, TokenCounts, normalize_model_name

logger = logging.getLogger(__name__)

# Generation 3/4 ids without an exact row (e.g. dated Sonnet 4.5, Haiku 4.5) are
# documented at their family rate, so that fallback is not a guess.
_SNAPSHOT_DATE_RE = re.compile(r"-\d{8}$")
_FAMILY_RATE_RE = re.compile(r"^claude-(opus|sonnet|haiku)-4(-\d{1,2})?(-\d{8})?$")


class PricingCalculator:
    """Calculates costs based on model pricing with caching support.

    This class provides methods for calculating costs for individual models/tokens
    as well as detailed cost breakdowns for collections of usage entries.
    It supports custom pricing configurations and caches calculations for performance.

    Features:
    - Configurable pricing (from config or custom)
    - Fallback hardcoded pricing for robustness
    - Caching for performance
    - Support for all token types including cache
    - Backward compatible with both APIs
    """

    # Current per-family rates (Opus 4.5+, Sonnet 3.5+, Haiku 4.5, Fable 5).
    # Cache create = input * 1.25 (5-min TTL); cache read = input * 0.1.
    FALLBACK_PRICING: Dict[str, Dict[str, float]] = {
        "opus": {
            "input": 5.0,
            "output": 25.0,
            "cache_creation": 6.25,
            "cache_read": 0.5,
        },
        "sonnet": {
            "input": 3.0,
            "output": 15.0,
            "cache_creation": 3.75,
            "cache_read": 0.3,
        },
        "haiku": {
            "input": 1.0,
            "output": 5.0,
            "cache_creation": 1.25,
            "cache_read": 0.1,
        },
        "fable": {
            "input": 10.0,
            "output": 50.0,
            "cache_creation": 12.5,
            "cache_read": 1.0,
        },
    }

    # A non-Anthropic model (e.g. routed through Claude Code Router) has no Claude
    # rate; price it as unknown ($0) rather than fabricating a Claude one (#217, #199).
    UNKNOWN_PRICING: Dict[str, float] = {
        "input": 0.0,
        "output": 0.0,
        "cache_creation": 0.0,
        "cache_read": 0.0,
    }

    # Versions priced differently from the current family rate.
    LEGACY_PRICING: Dict[str, Dict[str, float]] = {
        # Opus 3 / 4.0 / 4.1 were $15/$75 before Opus 4.5 dropped to $5/$25
        "claude-3-opus": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        "claude-opus-4-20250514": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        "claude-opus-4-1-20250805": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        "claude-opus-4": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        "claude-opus-4-1": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        "claude-opus-4-0": {
            "input": 15.0,
            "output": 75.0,
            "cache_creation": 18.75,
            "cache_read": 1.5,
        },
        # Haiku 3 / 3.5 were cheaper than Haiku 4.5
        "claude-3-haiku": {
            "input": 0.25,
            "output": 1.25,
            "cache_creation": 0.3,
            "cache_read": 0.03,
        },
        "claude-3-5-haiku": {
            "input": 0.8,
            "output": 4.0,
            "cache_creation": 1.0,
            "cache_read": 0.08,
        },
    }

    # Generation 5+ exact rates (USD per 1M tokens). ``cache_creation`` is the
    # 5-minute write rate, ``cache_creation_1h`` the 1-hour write rate.
    GEN5_PRICING: Dict[str, Dict[str, float]] = {
        "claude-fable-5-2": {
            "input": 8.0,
            "output": 40.0,
            "cache_creation": 10.0,
            "cache_creation_1h": 16.0,
            "cache_read": 0.2,
        },
        "claude-mythos-5-2": {
            "input": 8.0,
            "output": 40.0,
            "cache_creation": 10.0,
            "cache_creation_1h": 16.0,
            "cache_read": 0.2,
        },
        "claude-fable-5-1": {
            "input": 10.0,
            "output": 50.0,
            "cache_creation": 12.5,
            "cache_creation_1h": 20.0,
            "cache_read": 0.25,
        },
        "claude-mythos-5-1": {
            "input": 10.0,
            "output": 50.0,
            "cache_creation": 12.5,
            "cache_creation_1h": 20.0,
            "cache_read": 0.25,
        },
        "claude-fable-5": {
            "input": 10.0,
            "output": 50.0,
            "cache_creation": 12.5,
            "cache_creation_1h": 20.0,
            "cache_read": 1.0,
        },
        "claude-mythos-5": {
            "input": 10.0,
            "output": 50.0,
            "cache_creation": 12.5,
            "cache_creation_1h": 20.0,
            "cache_read": 1.0,
        },
        "claude-opus-5-5": {
            "input": 4.0,
            "output": 20.0,
            "cache_creation": 5.0,
            "cache_creation_1h": 8.0,
            "cache_read": 0.2,
        },
        "claude-opus-5": {
            "input": 5.0,
            "output": 25.0,
            "cache_creation": 6.25,
            "cache_creation_1h": 10.0,
            "cache_read": 0.5,
        },
        "claude-sonnet-5-5": {
            "input": 2.0,
            "output": 10.0,
            "cache_creation": 2.5,
            "cache_creation_1h": 4.0,
            "cache_read": 0.1,
        },
        "claude-sonnet-5": {
            "input": 2.0,
            "output": 10.0,
            "cache_creation": 2.5,
            "cache_creation_1h": 4.0,
            "cache_read": 0.2,
        },
        "claude-sonnet-4-6": {
            "input": 3.0,
            "output": 15.0,
            "cache_creation": 3.75,
            "cache_creation_1h": 6.0,
            "cache_read": 0.3,
        },
        # Haiku 5.5, prompt <= HAIKU_TIER_THRESHOLD tokens (see TIERED_PRICING)
        "claude-haiku-5-5": {
            "input": 0.1,
            "output": 0.5,
            "cache_creation": 0.125,
            "cache_creation_1h": 0.2,
            "cache_read": 0.01,
        },
    }

    # Per-request tiers: model -> (prompt-token threshold, rates when prompt > threshold).
    # Prompt = input + cache creation + cache read tokens of the single request.
    TIERED_PRICING: Dict[str, Any] = {
        "claude-haiku-5-5": (
            100_000,
            {
                "input": 0.5,
                "output": 2.5,
                "cache_creation": 0.625,
                "cache_creation_1h": 1.0,
                "cache_read": 0.05,
            },
        ),
    }

    # Fast mode (speed == "fast") bills every rate at 2x the standard row.
    FAST_MODE_PRICING: Dict[str, float] = {
        "claude-fable-5-2": 2.0,
        "claude-mythos-5-2": 2.0,
        "claude-opus-5-5": 2.0,
        "claude-opus-5": 2.0,
    }

    # Surcharge for US-only inference (inference_geo == "us").
    US_GEO_MULTIPLIER = 1.1

    # Web search tool: $10 per 1,000 searches, flat (no model, fast-mode or geo
    # multiplier). Batch discounts are not applied: Claude Code does not use the
    # Batch API.
    WEB_SEARCH_USD_PER_REQUEST = 10.0 / 1000

    def __init__(
        self, custom_pricing: Optional[Dict[str, Dict[str, float]]] = None
    ) -> None:
        """Initialize with optional custom pricing.

        Args:
            custom_pricing: Optional custom pricing dictionary to override defaults.
                          Should follow same structure as MODEL_PRICING.
        """
        # Use fallback pricing if no custom pricing provided
        self._use_default_pricing = not custom_pricing
        self.pricing: Dict[str, Dict[str, float]] = custom_pricing or {
            **self.LEGACY_PRICING,
            **self.GEN5_PRICING,
            "claude-3-sonnet": self.FALLBACK_PRICING["sonnet"],
            "claude-3-5-sonnet": self.FALLBACK_PRICING["sonnet"],
            "claude-sonnet-4-20250514": self.FALLBACK_PRICING["sonnet"],
            "claude-opus-4-5": self.FALLBACK_PRICING["opus"],
            "claude-opus-4-6": self.FALLBACK_PRICING["opus"],
            "claude-opus-4-7": self.FALLBACK_PRICING["opus"],
            "claude-opus-4-8": self.FALLBACK_PRICING["opus"],
            "claude-haiku-4-5": self.FALLBACK_PRICING["haiku"],
            "claude-fable-5": self.FALLBACK_PRICING["fable"],
        }
        self._cost_cache: Dict[str, float] = {}
        self._warned_models: set = set()

    def _price_key(self, model: str) -> str:
        """Normalized model id, minus a snapshot date when only the undated row exists."""
        normalized = normalize_model_name(model)
        if normalized not in self.pricing:
            undated = _SNAPSHOT_DATE_RE.sub("", normalized)
            if undated in self.pricing:
                return undated
        return normalized

    def is_estimated(self, model: str) -> bool:
        """Whether ``model`` is priced with a guessed family rate (no known price).

        Exact table rows, documented generation 4 family rates, the synthetic
        marker and non-Claude ids (priced $0, nothing is guessed) are not estimates.
        """
        if not model or model == "<synthetic>":
            return False
        if self._get_pricing_for_model(model) is self.UNKNOWN_PRICING:
            return False
        normalized = self._price_key(model)
        if normalized in self.pricing or model in self.pricing:
            return False
        return not _FAMILY_RATE_RE.match(normalized)

    def calculate_cost(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
        tokens: Optional[TokenCounts] = None,
        strict: bool = False,
        cache_creation_1h_tokens: int = 0,
        speed: Optional[str] = None,
        inference_geo: Optional[str] = None,
        web_search_requests: int = 0,
    ) -> float:
        """Calculate cost with flexible API supporting both signatures.

        Args:
            model: Model name
            input_tokens: Number of input tokens (ignored if tokens provided)
            output_tokens: Number of output tokens (ignored if tokens provided)
            cache_creation_tokens: Number of cache creation tokens
            cache_read_tokens: Number of cache read tokens
            tokens: Optional TokenCounts object (takes precedence)
            cache_creation_1h_tokens: Part of cache_creation_tokens written with
                the 1-hour TTL (priced at the 1h rate; the rest at the 5m rate)
            speed: "fast" for fast mode (models in FAST_MODE_PRICING only)
            inference_geo: "us" applies the US-inference multiplier
            web_search_requests: Web search tool calls, billed per request on top
                of the token cost

        Returns:
            Total cost in USD
        """
        # Handle synthetic model
        if model == "<synthetic>":
            return 0.0

        # Support TokenCounts object
        if tokens is not None:
            input_tokens = tokens.input_tokens
            output_tokens = tokens.output_tokens
            cache_creation_tokens = tokens.cache_creation_tokens
            cache_read_tokens = tokens.cache_read_tokens
            cache_creation_1h_tokens = tokens.cache_creation_1h_tokens

        cache_creation_1h_tokens = max(
            0, min(cache_creation_1h_tokens, cache_creation_tokens)
        )
        is_fast = (speed or "").lower() == "fast" or model.lower().endswith("-fast")
        is_us = (inference_geo or "").lower() == "us"

        # Create cache key
        cache_key = (
            f"{model}:{input_tokens}:{output_tokens}:"
            f"{cache_creation_tokens}:{cache_read_tokens}:"
            f"{cache_creation_1h_tokens}:{is_fast}:{is_us}:{web_search_requests}"
        )

        # Check cache
        if cache_key in self._cost_cache:
            return self._cost_cache[cache_key]

        # Get pricing for model
        pricing = self._get_pricing_for_model(model, strict=strict)
        normalized = normalize_model_name(model)
        if model not in self._warned_models and self.is_estimated(model):
            self._warned_models.add(model)
            logger.warning(
                f"No known price for model '{model}'; its cost is an estimate "
                "billed at a guessed family rate"
            )

        # Per-request tier (e.g. Haiku 5.5 above 100k prompt tokens)
        tier = (
            self.TIERED_PRICING.get(normalized) if self._use_default_pricing else None
        )
        if tier:
            prompt_tokens = input_tokens + cache_creation_tokens + cache_read_tokens
            if prompt_tokens > tier[0]:
                pricing = tier[1]

        # Calculate costs (pricing is per million tokens)
        cache_5m_tokens = cache_creation_tokens - cache_creation_1h_tokens
        cost = (
            (input_tokens / 1_000_000) * pricing["input"]
            + (output_tokens / 1_000_000) * pricing["output"]
            + (cache_5m_tokens / 1_000_000)
            * pricing.get("cache_creation", pricing["input"] * 1.25)
            + (cache_creation_1h_tokens / 1_000_000)
            * pricing.get("cache_creation_1h", pricing["input"] * 2.0)
            + (cache_read_tokens / 1_000_000)
            * pricing.get("cache_read", pricing["input"] * 0.1)
        )

        if is_fast and self._use_default_pricing:
            if normalized not in self.FAST_MODE_PRICING:
                logger.debug(
                    f"Fast mode on {model}: no fast-mode rate known, "
                    "billing at the standard rate (may underestimate)"
                )
            cost *= self.FAST_MODE_PRICING.get(normalized, 1.0)
        if is_us:
            cost *= self.US_GEO_MULTIPLIER
        cost += max(0, web_search_requests) * self.WEB_SEARCH_USD_PER_REQUEST

        # Round to 6 decimal places
        cost = round(cost, 6)

        # Cache result
        self._cost_cache[cache_key] = cost
        return cost

    def _get_pricing_for_model(
        self, model: str, strict: bool = False
    ) -> Dict[str, float]:
        """Get pricing for a model with optional fallback logic.

        Args:
            model: Model name
            strict: If True, raise KeyError for unknown models

        Returns:
            Pricing dictionary with input/output/cache costs

        Raises:
            KeyError: If strict=True and model is unknown
        """
        # Try normalized model name first
        normalized = self._price_key(model)

        # Check configured pricing
        if normalized in self.pricing:
            pricing = self.pricing[normalized]
            # Ensure cache pricing exists
            if "cache_creation" not in pricing:
                pricing["cache_creation"] = pricing["input"] * 1.25
            if "cache_read" not in pricing:
                pricing["cache_read"] = pricing["input"] * 0.1
            return pricing

        # Check original model name
        if model in self.pricing:
            pricing = self.pricing[model]
            if "cache_creation" not in pricing:
                pricing["cache_creation"] = pricing["input"] * 1.25
            if "cache_read" not in pricing:
                pricing["cache_read"] = pricing["input"] * 0.1
            return pricing

        # If strict mode, raise KeyError for unknown models
        if strict:
            raise KeyError(f"Unknown model: {model}")

        # Fallback to the current family rate by name.
        # ponytail: *-fast premium variants and unknown models get the base
        # family rate (underestimates fast mode); add verified keys above if needed.
        model_lower = model.lower()
        if "fable" in model_lower:
            return self.FALLBACK_PRICING["fable"]
        if "opus" in model_lower:
            return self.FALLBACK_PRICING["opus"]
        if "haiku" in model_lower:
            return self.FALLBACK_PRICING["haiku"]
        if "claude" in model_lower or "sonnet" in model_lower:
            return self.FALLBACK_PRICING["sonnet"]
        # Not a recognizable Anthropic model: don't fabricate a Claude rate.
        return self.UNKNOWN_PRICING

    @staticmethod
    def _recorded_cost(entry_data: Dict[str, Any], mode: CostMode) -> Optional[float]:
        """Cost stored in the data, used only in cached mode."""
        if mode.value == "cached":
            cost_value = entry_data.get("costUSD") or entry_data.get("cost_usd")
            if cost_value is not None:
                return float(cost_value)
        return None

    def is_cost_estimated(self, entry_data: Dict[str, Any], mode: CostMode) -> bool:
        """Whether ``calculate_cost_for_entry`` would price this entry with a guess."""
        if self._recorded_cost(entry_data, mode) is not None:
            return False
        model = entry_data.get("model") or entry_data.get("Model")
        return bool(model) and self.is_estimated(model)

    def calculate_cost_for_entry(
        self, entry_data: Dict[str, Any], mode: CostMode
    ) -> float:
        """Calculate cost for a single entry (backward compatibility).

        Args:
            entry_data: Entry data dictionary
            mode: Cost mode (for backward compatibility)

        Returns:
            Cost in USD
        """
        recorded = self._recorded_cost(entry_data, mode)
        if recorded is not None:
            return recorded

        # Otherwise calculate from tokens
        model = entry_data.get("model") or entry_data.get("Model")
        if not model:
            raise KeyError("Missing 'model' key in entry_data")

        # Extract token counts with different possible keys
        input_tokens = entry_data.get("inputTokens", 0) or entry_data.get(
            "input_tokens", 0
        )
        output_tokens = entry_data.get("outputTokens", 0) or entry_data.get(
            "output_tokens", 0
        )
        cache_creation = entry_data.get(
            "cacheCreationInputTokens", 0
        ) or entry_data.get("cache_creation_tokens", 0)
        cache_read = (
            entry_data.get("cacheReadInputTokens", 0)
            or entry_data.get("cache_read_input_tokens", 0)
            or entry_data.get("cache_read_tokens", 0)
        )

        return self.calculate_cost(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_creation_tokens=cache_creation,
            cache_read_tokens=cache_read,
            cache_creation_1h_tokens=entry_data.get("cache_creation_1h_tokens", 0) or 0,
            speed=entry_data.get("speed"),
            inference_geo=entry_data.get("inference_geo"),
            web_search_requests=entry_data.get("web_search_requests") or 0,
        )

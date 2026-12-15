"""Data models for Claude Monitor.
Core data structures for usage tracking, session management, and token calculations.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class CostMode(Enum):
    """Cost calculation modes for token usage analysis."""

    AUTO = "auto"
    CACHED = "cached"
    CALCULATED = "calculate"


def default_source() -> Dict[str, Any]:
    return {"kind": "claude_code_jsonl", "account": None}


@dataclass
class UsageEntry:
    """Individual usage record from Claude usage data."""

    timestamp: datetime
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    message_id: str = ""
    request_id: str = ""
    project: str = "unknown"
    source: Dict[str, Any] = field(default_factory=default_source)
    # True when cost_usd was computed with a guessed rate (model id has no known price)
    cost_estimated: bool = False
    session_id: Optional[str] = field(default=None, repr=False)
    is_subagent: Optional[bool] = None


@dataclass
class TokenCounts:
    """Token aggregation structure with computed totals."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    # Part of cache_creation_tokens written with the 1-hour TTL (already included
    # in cache_creation_tokens; the rest is priced as 5-minute writes).
    cache_creation_1h_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        """Get total tokens across all types."""
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_creation_tokens
            + self.cache_read_tokens
        )


@dataclass
class BurnRate:
    """Token consumption rate metrics."""

    tokens_per_minute: float
    cost_per_hour: float


@dataclass
class UsageProjection:
    """Usage projection calculations for active blocks."""

    projected_total_tokens: int
    projected_total_cost: float
    remaining_minutes: float


@dataclass
class SessionBlock:
    """Aggregated session block representing a 5-hour period."""

    id: str
    start_time: datetime
    end_time: datetime
    entries: List[UsageEntry] = field(default_factory=list)
    token_counts: TokenCounts = field(default_factory=TokenCounts)
    is_active: bool = False
    is_gap: bool = False
    burn_rate: Optional[BurnRate] = None
    actual_end_time: Optional[datetime] = None
    per_model_stats: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    models: List[str] = field(default_factory=list)
    sent_messages_count: int = 0
    cost_usd: float = 0.0
    limit_messages: List[Dict[str, Any]] = field(default_factory=list)
    projection_data: Optional[Dict[str, Any]] = None
    burn_rate_snapshot: Optional[BurnRate] = None
    source: Dict[str, Any] = field(default_factory=default_source)
    # Reset time parsed from a limit message in this block, when present. Preferred
    # over start+5h for displaying the reset, since it is what Claude actually told
    # the user (issues #114, #106). Does not mutate end_time / block segmentation.
    usage_limit_reset_time: Optional[datetime] = None

    @property
    def total_tokens(self) -> int:
        """Get total tokens from token_counts."""
        return self.token_counts.total_tokens

    @property
    def total_cost(self) -> float:
        """Get total cost - alias for cost_usd."""
        return self.cost_usd

    @property
    def duration_minutes(self) -> float:
        """Get duration in minutes."""
        if self.actual_end_time:
            duration = (self.actual_end_time - self.start_time).total_seconds() / 60
        else:
            duration = (self.end_time - self.start_time).total_seconds() / 60
        return max(duration, 1.0)


# Generation 5+ ids: family-MAJOR[-MINOR], optionally followed by a -YYYYMMDD date,
# a -fast variant or a [1m] context suffix.
_GEN5_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:claude-)?"
    r"(opus|sonnet|haiku|fable|mythos)-(\d{1,2})(?:-(\d{1,2}))?"
    r"(?=$|-\d{8}|-fast|\[|@|:|-v\d)"
)


def _normalize_gen5_plus(model_lower: str) -> Optional[str]:
    """Return ``claude-<family>-<major>[-<minor>]`` for generation 5+ ids, else None."""
    match = _GEN5_RE.search(model_lower)
    if not match:
        return None
    family, major, minor = match.groups()
    if int(major) < 5:
        return None
    return f"claude-{family}-{major}" + (f"-{minor}" if minor else "")


# Generation 4 ids keep their -YYYYMMDD date (legacy Opus 4/4.1 rates are keyed by
# it); provider prefixes (``us.anthropic.``), ``@date``, ``-vN:0``, ``[1m]`` and
# ``-fast`` are stripped so every spelling lands on one key.
_GEN4_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:claude-)?(opus|sonnet|haiku)-4(?:-(\d{1,2})(?!\d))?"
    r"(?:[-@](\d{8}))?(?=$|-fast|\[|:|-v\d)"
)


def _normalize_gen4(model_lower: str) -> Optional[str]:
    """Return ``claude-<family>-4[-minor][-date]`` for generation 4 ids, else None."""
    match = _GEN4_RE.search(model_lower)
    if not match:
        return None
    family, minor, date = match.groups()
    return (
        f"claude-{family}-4"
        + (f"-{minor}" if minor else "")
        + (f"-{date}" if date else "")
    )


def normalize_model_name(model: str) -> str:
    """Normalize model name for consistent usage across the application.

    Handles various model name formats and maps them to standard keys.
    (Moved from utils/model_utils.py)

    Args:
        model: Raw model name from usage data

    Returns:
        Normalized model key

    Examples:
        >>> normalize_model_name("claude-3-opus-20240229")
        'claude-3-opus'
        >>> normalize_model_name("Claude 3.5 Sonnet")
        'claude-3-5-sonnet'
    """
    if not model:
        return ""

    model_lower = model.lower()

    gen5_plus = _normalize_gen5_plus(model_lower)
    if gen5_plus:
        return gen5_plus

    gen4 = _normalize_gen4(model_lower)
    if gen4:
        return gen4

    if (
        "claude-opus-4-" in model_lower
        or "claude-sonnet-4-" in model_lower
        or "claude-haiku-4-" in model_lower
        or "sonnet-4-" in model_lower
        or "opus-4-" in model_lower
        or "haiku-4-" in model_lower
    ):
        return model_lower

    if "opus" in model_lower:
        if "4-" in model_lower:
            return model_lower
        return "claude-3-opus"
    if "sonnet" in model_lower:
        if "4-" in model_lower:
            return model_lower
        if "3.5" in model_lower or "3-5" in model_lower:
            return "claude-3-5-sonnet"
        return "claude-3-sonnet"
    if "haiku" in model_lower:
        if "3.5" in model_lower or "3-5" in model_lower:
            return "claude-3-5-haiku"
        return "claude-3-haiku"
    if "fable" in model_lower:
        return model_lower

    return model


def is_anthropic_model(model: str) -> bool:
    """Whether ``model`` is recognizably Anthropic/Claude (or the Claude-internal
    ``<synthetic>`` marker).

    Used by ``--filter-models anthropic`` to drop foreign models routed through
    Claude Code Router (e.g. GPT, DeepSeek, Gemini) so they do not count toward
    the Claude limit or cost. Matches on ``claude`` / ``anthropic`` only: every
    real Claude model id carries one of those (direct, Bedrock ``anthropic.``,
    or Vertex ``claude-`` forms), and matching bare family words like ``opus``
    would wrongly admit foreign names such as ``gpt-4-opus``. Empty/unknown names
    are treated as non-Anthropic.
    """
    if not model:
        return False
    name = model.lower()
    if name == "<synthetic>":
        return True
    return "claude" in name or "anthropic" in name

"""Formatting utilities for Claude Monitor.

This module provides formatting functions for currency, time, and display output.
"""

import logging
from datetime import datetime
from typing import Any, Optional, Sequence, Union

from claude_monitor.utils.time_utils import format_display_time as _format_display_time
from claude_monitor.utils.time_utils import get_time_format_preference

logger = logging.getLogger(__name__)


def format_number(value: Union[int, float], decimals: int = 0) -> str:
    """Format number with thousands separator.

    Args:
        value: Number to format
        decimals: Number of decimal places (default: 0)

    Returns:
        Formatted number string with thousands separator
    """
    if decimals > 0:
        return f"{value:,.{decimals}f}"
    return f"{int(value):,}"


def format_number_abbreviated(value: Union[int, float]) -> str:
    """Format a number with compact token suffixes."""
    sign = "-" if value < 0 else ""
    absolute = abs(float(value))
    for threshold, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if absolute >= threshold or round(absolute * 1000 / threshold, 1) >= 1000:
            scaled = absolute / threshold
            text = f"{scaled:.1f}".rstrip("0").rstrip(".")
            return f"{sign}{text}{suffix}"
    return f"{int(value):,}"


def render_sparkline(values: Sequence[Union[int, float]]) -> str:
    """Render a compact sparkline for opt-in table views."""
    if not values:
        return ""
    blocks = "▁▂▃▄▅▆▇█"
    if len(values) == 1:
        return blocks[0]

    numeric = [float(value) for value in values]
    minimum = min(numeric)
    maximum = max(numeric)
    if maximum == minimum:
        return blocks[0] * len(numeric)

    span = maximum - minimum
    last_index = len(blocks) - 1
    return "".join(
        blocks[int(((value - minimum) / span) * last_index)] for value in numeric
    )


def format_currency(amount: float, currency: str = "USD") -> str:
    """Format currency amount with appropriate symbol and formatting.

    Args:
        amount: The amount to format
        currency: Currency code (default: USD)

    Returns:
        Formatted currency string
    """
    amount: float = round(amount, 2)

    if currency == "USD":
        if amount >= 0:
            return f"${amount:,.2f}"
        return f"$-{abs(amount):,.2f}"
    return f"{amount:,.2f} {currency}"


def format_time(minutes: float) -> str:
    """Format minutes into human-readable time (e.g., '3h 45m').

    This is a re-export from time_utils for backward compatibility.

    Args:
        minutes: Duration in minutes

    Returns:
        Formatted time string
    """
    from claude_monitor.utils.time_utils import format_time as _format_time

    return _format_time(minutes)


def format_display_time(
    dt_obj: datetime,
    use_12h_format: Optional[bool] = None,
    include_seconds: bool = True,
) -> str:
    """Format datetime for display with 12h/24h support.

    This is a re-export from time_utils for backward compatibility.

    Args:
        dt_obj: Datetime object to format
        use_12h_format: Whether to use 12-hour format (None for auto-detect)
        include_seconds: Whether to include seconds in output

    Returns:
        Formatted time string
    """
    return _format_display_time(dt_obj, use_12h_format, include_seconds)


def _get_pref(args: Any) -> bool:
    """Internal helper function for getting time format preference.

    Args:
        args: Arguments object or None

    Returns:
        True for 12-hour format, False for 24-hour format
    """
    return get_time_format_preference(args)

"""Web search requests are billed at $10 per 1,000 searches on top of tokens."""

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from claude_monitor.core.models import CostMode
from claude_monitor.core.pricing import PricingCalculator
from claude_monitor.data.reader import load_usage_entries

M = 1_000_000


def test_web_search_priced_per_request() -> None:
    calc = PricingCalculator()
    base = calc.calculate_cost("claude-opus-5-5", input_tokens=M)
    with_search = calc.calculate_cost(
        "claude-opus-5-5", input_tokens=M, web_search_requests=250
    )
    assert with_search - base == pytest.approx(2.5)


def test_web_search_independent_of_model_and_speed() -> None:
    calc = PricingCalculator()
    assert calc.calculate_cost(
        "claude-sonnet-4-5", web_search_requests=1000
    ) == pytest.approx(10.0)
    assert calc.calculate_cost(
        "claude-opus-5-5", web_search_requests=1000, speed="fast"
    ) == pytest.approx(10.0)


def test_no_web_search_unchanged() -> None:
    calc = PricingCalculator()
    assert calc.calculate_cost(
        "claude-opus-5-5", input_tokens=M, web_search_requests=0
    ) == calc.calculate_cost("claude-opus-5-5", input_tokens=M)


def test_entry_cost_includes_web_search() -> None:
    calc = PricingCalculator()
    entry: Dict[str, Any] = {
        "model": "claude-opus-5-5",
        "input_tokens": M,
        "web_search_requests": 100,
    }
    assert calc.calculate_cost_for_entry(entry, CostMode.CALCULATED) == pytest.approx(
        4.0 + 1.0
    )


def _cost_from_usage(tmp_path: Path, usage: Dict[str, Any]) -> float:
    d = tmp_path / "p"
    d.mkdir()
    rec = {
        "type": "assistant",
        "timestamp": "2026-11-24T12:00:00Z",
        "requestId": "r1",
        "message": {"id": "m1", "model": "claude-opus-5-5", "usage": usage},
    }
    (d / "s.jsonl").write_text(json.dumps(rec) + "\n")
    entries, _ = load_usage_entries(data_path=str(tmp_path))
    assert len(entries) == 1
    return entries[0].cost_usd


def test_reader_adds_web_search_from_server_tool_use(tmp_path: Path) -> None:
    cost = _cost_from_usage(
        tmp_path,
        {
            "input_tokens": 1000,
            "output_tokens": 0,
            "server_tool_use": {"web_search_requests": 3, "web_fetch_requests": 0},
        },
    )
    assert cost == pytest.approx(1000 / M * 4.0 + 0.03)


@pytest.mark.parametrize(
    "server_tool_use",
    [None, {}, {"web_search_requests": None}, {"web_search_requests": -2}, "x"],
)
def test_reader_ignores_missing_or_invalid_web_search(
    tmp_path: Path, server_tool_use: Any
) -> None:
    cost = _cost_from_usage(
        tmp_path,
        {"input_tokens": 1000, "output_tokens": 0, "server_tool_use": server_tool_use},
    )
    assert cost == pytest.approx(1000 / M * 4.0)

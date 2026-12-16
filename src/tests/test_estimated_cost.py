"""Costs priced with a guessed rate (unknown model id) are flagged as estimates."""

import json
import logging
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from claude_monitor.core.models import CostMode, UsageEntry
from claude_monitor.core.pricing import PricingCalculator
from claude_monitor.data.aggregator import UsageAggregator
from claude_monitor.data.reader import load_usage_entries
from claude_monitor.ui.table_views import TableViewsController

M = 1_000_000


@pytest.mark.parametrize(
    "model", ["claude-mythos-preview", "claude-opus-6", "claude-sonnet-7-1"]
)
def test_unknown_claude_ids_are_estimated(model: str) -> None:
    assert PricingCalculator().is_estimated(model) is True


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-5-5",
        "claude-opus-4-1-20250805",
        "us.anthropic.claude-opus-4-1-20250805-v1:0",
        "claude-opus-4-5-20251101",
        "claude-sonnet-4-5@20250929",
        "claude-haiku-4-5-20251001",
        "claude-3-5-sonnet-20241022",
        "claude-fable-5-2",
        "<synthetic>",
        "gpt-4o",  # not a Claude id: priced $0, nothing is guessed
    ],
)
def test_known_ids_are_not_estimated(model: str) -> None:
    assert PricingCalculator().is_estimated(model) is False


def test_recorded_cost_is_not_an_estimate() -> None:
    calc = PricingCalculator()
    entry = {"model": "claude-mythos-preview", "costUSD": 1.5, "input_tokens": 1}
    assert calc.is_cost_estimated(entry, CostMode.CACHED) is False
    assert calc.is_cost_estimated(entry, CostMode.CALCULATED) is True


def test_estimate_warns_once_per_model(caplog: pytest.LogCaptureFixture) -> None:
    calc = PricingCalculator()
    with caplog.at_level(logging.WARNING, logger="claude_monitor.core.pricing"):
        calc.calculate_cost("claude-mythos-preview", input_tokens=1)
        calc.calculate_cost("claude-mythos-preview", input_tokens=2)
        calc.calculate_cost("claude-opus-5-5", input_tokens=1)
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    assert "claude-mythos-preview" in messages[0]


def test_rate_for_unknown_model_is_unchanged() -> None:
    assert PricingCalculator().calculate_cost(
        "claude-mythos-preview", input_tokens=M
    ) == pytest.approx(3.0)


def _write_jsonl(tmp_path: Path, model: str) -> Path:
    d = tmp_path / "p"
    d.mkdir()
    rec = {
        "type": "assistant",
        "timestamp": "2026-11-24T12:00:00Z",
        "requestId": "r1",
        "message": {
            "id": "m1",
            "model": model,
            "usage": {"input_tokens": 1000, "output_tokens": 10},
        },
    }
    (d / "s.jsonl").write_text(json.dumps(rec) + "\n")
    return tmp_path


def test_reader_marks_entry_estimated(tmp_path: Path) -> None:
    entries, _ = load_usage_entries(
        data_path=str(_write_jsonl(tmp_path, "claude-mythos-preview"))
    )
    assert [e.cost_estimated for e in entries] == [True]


def test_reader_known_model_not_estimated(tmp_path: Path) -> None:
    entries, _ = load_usage_entries(
        data_path=str(_write_jsonl(tmp_path, "claude-opus-5-5"))
    )
    assert [e.cost_estimated for e in entries] == [False]


def _entry(model: str, estimated: bool) -> UsageEntry:
    return UsageEntry(
        timestamp=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc),
        input_tokens=10,
        output_tokens=5,
        cost_usd=1.0,
        model=model,
        message_id=model,
        request_id="r",
        cost_estimated=estimated,
    )


def test_aggregator_reports_estimated_models() -> None:
    rows = UsageAggregator(data_path="/x").aggregate_daily(
        [_entry("claude-mythos-preview", True), _entry("claude-opus-5-5", False)]
    )
    row = rows[0]
    assert row["cost_estimated"] is True
    assert row["estimated_models"] == ["claude-mythos-preview"]


def test_aggregator_no_estimates() -> None:
    row = UsageAggregator(data_path="/x").aggregate_daily(
        [_entry("claude-opus-5-5", False)]
    )[0]
    assert row["cost_estimated"] is False
    assert row["estimated_models"] == []


def _render(rows: list) -> str:
    buf = StringIO()
    TableViewsController(console=Console(file=buf, width=200)).display_aggregated_view(
        rows, "daily", "UTC", "pro", 1000, console=Console(file=buf, width=200)
    )
    return buf.getvalue()


def test_table_marks_estimated_cost_and_names_model() -> None:
    rows = UsageAggregator(data_path="/x").aggregate_daily(
        [_entry("claude-mythos-preview", True)]
    )
    out = _render(rows)
    assert "~$1.00" in out
    assert "claude-mythos-preview" in out.split("estimated", 1)[1]


def test_table_without_estimates_has_no_marker() -> None:
    rows = UsageAggregator(data_path="/x").aggregate_daily(
        [_entry("claude-opus-5-5", False)]
    )
    out = _render(rows)
    assert "~" not in out
    assert "estimated" not in out

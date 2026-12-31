"""--view daily|monthly: one-shot table output (--once / --output json)."""

import importlib
import json
from pathlib import Path
from typing import Any, List
from unittest.mock import patch

import pytest

cli_main = importlib.import_module("claude_monitor.cli.main")


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Claude data dir with two requests that fall on different Warsaw days."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "")
    projects = tmp_path / "projects" / "p"
    projects.mkdir(parents=True)
    lines = []
    # 22:30 UTC -> Nov 24 in Warsaw, 23:30 UTC -> Nov 25 00:30 in Warsaw.
    for i, ts in enumerate(("2026-11-24T22:30:00Z", "2026-11-24T23:30:00Z")):
        lines.append(
            {
                "type": "assistant",
                "timestamp": ts,
                "requestId": f"req_{i}",
                "message": {
                    "id": f"msg_{i}",
                    "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
                },
            }
        )
    (projects / "s.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return tmp_path / "projects"


def _run(data_dir: Path, *extra: str, capsys: pytest.CaptureFixture[str]) -> Any:
    argv: List[str] = [
        "--data-paths",
        str(data_dir),
        "--timezone",
        "Europe/Warsaw",
        "--plan",
        "pro",
        *extra,
    ]
    # A table view that falls through to the live loop would block here.
    with patch.object(
        cli_main.signal, "pause", side_effect=AssertionError("blocked on Ctrl+C")
    ):
        code = cli_main.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_daily_once_prints_table_and_exits(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(data_dir, "--view", "daily", "--once", capsys=capsys)
    assert code == 0
    assert "2026-11-25" in out  # table rows, not a session snapshot
    assert "Ctrl+C" not in out


def test_monthly_once_prints_table_and_exits(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(data_dir, "--view", "monthly", "--once", capsys=capsys)
    assert code == 0
    assert "2026-11" in out


def test_daily_json_returns_table_rows_in_display_timezone(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(data_dir, "--view", "daily", "--output", "json", capsys=capsys)
    assert code == 0
    payload = json.loads(out)
    assert payload["view"] == "daily"
    assert payload["timezone"] == "Europe/Warsaw"
    assert [r["date"] for r in payload["rows"]] == ["2026-11-24", "2026-11-25"]
    assert payload["rows"][0]["total_cost"] == pytest.approx(2.0)
    assert payload["totals"]["total_cost"] == pytest.approx(4.0)
    assert payload["totals"]["cost_estimated"] is False
    assert payload["totals"]["estimated_models"] == []


@pytest.mark.parametrize("view", ["daily", "monthly"])
def test_json_totals_flag_estimates_across_periods(
    data_dir: Path, capsys: pytest.CaptureFixture[str], view: str
) -> None:
    log = data_dir / "p" / "s.jsonl"
    log.write_text(
        log.read_text().replace("claude-sonnet-5-5", "claude-mythos-preview", 1)
    )

    code, out, _ = _run(data_dir, "--view", view, "--output", "json", capsys=capsys)
    assert code == 0
    payload = json.loads(out)
    assert payload["rows"][0]["cost_estimated"] is True
    if view == "daily":
        assert payload["rows"][1]["cost_estimated"] is False
    assert payload["totals"]["cost_estimated"] is True
    assert payload["totals"]["estimated_models"] == ["claude-mythos-preview"]


def test_json_stdout_stays_valid_with_write_state_warning(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(
        data_dir, "--view", "daily", "--output", "json", "--write-state", capsys=capsys
    )
    assert code == 0
    assert json.loads(out)["view"] == "daily"
    assert "--write-state" in err


def test_monthly_json_with_once(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(
        data_dir, "--view", "monthly", "--once", "--output", "json", capsys=capsys
    )
    assert code == 0
    assert [r["month"] for r in json.loads(out)["rows"]] == ["2026-11"]


@pytest.mark.parametrize("fmt", ["csv", "text"])
def test_table_view_rejects_unsupported_output(
    data_dir: Path, capsys: pytest.CaptureFixture[str], fmt: str
) -> None:
    code, out, err = _run(data_dir, "--view", "daily", "--output", fmt, capsys=capsys)
    assert code == 30
    assert out == ""
    assert "--output json" in err


def test_table_once_without_data_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _, _ = _run(empty, "--view", "daily", "--once", capsys=capsys)
    assert code == 30


def test_plain_table_view_still_waits_for_ctrl_c(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without --once/--output the interactive table keeps its Ctrl+C wait."""
    with patch.object(cli_main.signal, "pause", side_effect=KeyboardInterrupt) as p:
        cli_main.main(
            ["--data-paths", str(data_dir), "--view", "daily", "--plan", "pro"]
        )
    assert p.called
    assert "Press Ctrl+C" in capsys.readouterr().out

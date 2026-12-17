"""Tests for the opt-in persistent usage warehouse."""

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional
from unittest.mock import patch

import pytest

from claude_monitor.core.models import UsageEntry
from claude_monitor.data.reader import load_usage_entries
from claude_monitor.data.warehouse import (
    WAREHOUSE_SCHEMA_VERSION,
    UsageWarehouse,
    default_warehouse_path,
    persist_usage_to_warehouse,
)


def _entry(
    timestamp: datetime,
    *,
    message_id: str,
    request_id: str,
    project: str = "/workspace/app",
    model: str = "claude-3-haiku",
    source_account: str = "profile-a",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_tokens: int = 10,
    cache_read_tokens: int = 5,
    cost_usd: float = 0.25,
) -> UsageEntry:
    return UsageEntry(
        timestamp=timestamp,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cache_read_tokens=cache_read_tokens,
        cost_usd=cost_usd,
        model=model,
        message_id=message_id,
        request_id=request_id,
        project=project,
        source={"kind": "claude_code_jsonl", "account": source_account},
    )


def test_warehouse_roundtrips_versioned_records_atomically(tmp_path: Path) -> None:
    path = tmp_path / "warehouse" / "usage.json"
    entry = _entry(
        datetime(2024, 1, 2, 3, 4, tzinfo=timezone.utc),
        message_id="msg-1",
        request_id="req-1",
    )

    store = UsageWarehouse(path, retention_days=90)
    store.upsert_entries([entry], now=datetime(2024, 1, 2, tzinfo=timezone.utc))

    doc = store.load()
    assert doc["schema_version"] == WAREHOUSE_SCHEMA_VERSION
    assert len(doc["records"]) == 1
    record = doc["records"][0]
    assert record["record_version"] == 1
    assert record["day"] == "2024-01-02"
    assert record["project"] == "/workspace/app"
    assert record["model"] == "claude-3-haiku"
    assert record["message_id"] == "msg-1"
    assert record["request_id"] == "req-1"
    assert record["source"] == {
        "kind": "claude_code_jsonl",
        "account": "profile-a",
    }
    assert record["input_tokens"] == 100
    assert record["output_tokens"] == 50
    assert record["cache_creation_tokens"] == 10
    assert record["cache_read_tokens"] == 5
    assert record["cost_usd"] == 0.25
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize(
    ("metadata", "session_id", "is_subagent"),
    [
        ({"sessionId": "session-1", "isSidechain": False}, "session-1", False),
        ({"sessionId": "session-2", "isSidechain": True}, "session-2", True),
        ({}, None, None),
        ({"sessionId": None, "isSidechain": None}, None, None),
        ({"sessionId": "   ", "isSidechain": True}, None, True),
        ({"sessionId": "session-3", "isSidechain": "false"}, "session-3", None),
        ({"sessionId": 123, "isSidechain": 0}, None, None),
        ({"sessionId": {}, "isSidechain": 1}, None, None),
        pytest.param({"sessionId": "\ud800"}, None, None, id="invalid-unicode"),
        pytest.param({"sessionId": "x" * 4097}, None, None, id="oversized-id"),
    ],
)
def test_jsonl_session_metadata_reaches_warehouse(
    tmp_path: Path,
    metadata: Dict[str, object],
    session_id: Optional[str],
    is_subagent: Optional[bool],
) -> None:
    timestamp = datetime(2024, 1, 2, tzinfo=timezone.utc)
    row = {
        "timestamp": timestamp.isoformat(),
        **metadata,
        "requestId": "req-1",
        "message": {"id": "msg-1", "usage": {"input_tokens": 10}},
    }
    (tmp_path / "events.jsonl").write_text(json.dumps(row), encoding="utf-8")
    entries, _ = load_usage_entries(tmp_path)

    store = UsageWarehouse(tmp_path / "usage.json")
    store.upsert_entries(entries, now=timestamp)

    (record,) = store.load()["records"]
    assert record["session_id"] == session_id
    assert record["is_subagent"] is is_subagent


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("sidechain", "metadata", "expected_session", "expected_subagent"),
    [
        (False, {}, "session-1", False),
        (False, {"sessionId": "session-2"}, "session-2", False),
        (False, {"isSidechain": True}, "session-1", True),
        (True, {"isSidechain": False}, "session-1", False),
    ],
)
def test_streaming_records_keep_missing_session_metadata(
    tmp_path: Path,
    reverse: bool,
    sidechain: bool,
    metadata: Dict[str, object],
    expected_session: str,
    expected_subagent: bool,
) -> None:
    now = datetime(2024, 1, 2, tzinfo=timezone.utc)
    common = {"timestamp": now.isoformat(), "requestId": "req", "message_id": "msg"}
    rows = [
        {
            **common,
            "output_tokens": 1,
            "sessionId": "session-1",
            "isSidechain": sidechain,
        },
        {**common, "output_tokens": 20, **metadata},
    ]
    if reverse:
        rows.reverse()
    (tmp_path / "events.jsonl").write_text(
        "\n".join(map(json.dumps, rows)), encoding="utf-8"
    )
    entries, _ = load_usage_entries(tmp_path)
    store = UsageWarehouse(tmp_path / "usage.json")
    store.upsert_entries(entries, now=now)
    (record,) = store.load()["records"]
    assert record["output_tokens"] == 20
    assert record["session_id"] == expected_session
    assert record["is_subagent"] is expected_subagent


def test_reimport_enriches_legacy_rows_without_erasing_known_metadata(
    tmp_path: Path,
) -> None:
    store = UsageWarehouse(tmp_path / "usage.json")
    now = datetime(2024, 1, 2, tzinfo=timezone.utc)
    old = _entry(now, message_id="old", request_id="req-old")
    current = _entry(now.replace(hour=1), message_id="msg", request_id="req")
    store.upsert_entries([old, current], now=now)
    legacy = store.load()
    for row in legacy["records"]:
        del row["session_id"], row["is_subagent"]
    store.path.write_text(json.dumps(legacy), encoding="utf-8")

    enriched = replace(current, session_id="session-1", is_subagent=False)
    store.upsert_entries([enriched], now=now)
    store.upsert_entries([current], now=now)

    archived, updated = store.load()["records"]
    assert archived == legacy["records"][0]
    assert updated["key"] == legacy["records"][1]["key"]
    assert updated["session_id"] == "session-1"
    assert updated["is_subagent"] is False
    assert store.query_daily()[0]["entries_count"] == 2


def test_warehouse_retention_prunes_old_records(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    store = UsageWarehouse(path, retention_days=7)
    now = datetime(2024, 1, 8, 12, 0, tzinfo=timezone.utc)

    store.upsert_entries(
        [
            _entry(
                datetime(2023, 12, 31, 12, 0, tzinfo=timezone.utc),
                message_id="old",
                request_id="old",
            ),
            _entry(
                datetime(2024, 1, 8, 12, 0, tzinfo=timezone.utc),
                message_id="new",
                request_id="new",
            ),
        ],
        now=now,
    )

    assert [record["message_id"] for record in store.load()["records"]] == ["new"]


@pytest.mark.parametrize("retention_days", [99_999_999, 10**10])
def test_warehouse_retention_huge_value_keeps_all_records(
    tmp_path: Path, retention_days: int
) -> None:
    """Retention beyond the representable calendar keeps all records."""
    path = tmp_path / "usage.json"
    store = UsageWarehouse(path, retention_days=retention_days)
    now = datetime(2024, 1, 8, 12, 0, tzinfo=timezone.utc)

    store.upsert_entries(
        [
            _entry(
                datetime(2023, 12, 31, 12, 0, tzinfo=timezone.utc),
                message_id="old",
                request_id="old",
            ),
            _entry(
                datetime(2024, 1, 8, 12, 0, tzinfo=timezone.utc),
                message_id="new",
                request_id="new",
            ),
        ],
        now=now,
    )

    assert [record["message_id"] for record in store.load()["records"]] == [
        "old",
        "new",
    ]


def test_warehouse_query_daily_groups_by_project_model_day(tmp_path: Path) -> None:
    path = tmp_path / "usage.json"
    store = UsageWarehouse(path)
    day = datetime(2024, 1, 2, tzinfo=timezone.utc)

    store.upsert_entries(
        [
            _entry(
                day.replace(hour=9),
                message_id="msg-1",
                request_id="req-1",
                input_tokens=10,
                output_tokens=5,
                cost_usd=0.10,
            ),
            _entry(
                day.replace(hour=10),
                message_id="msg-2",
                request_id="req-2",
                input_tokens=20,
                output_tokens=7,
                cost_usd=0.20,
            ),
            _entry(
                day.replace(hour=11),
                message_id="msg-3",
                request_id="req-3",
                project="/workspace/other",
                input_tokens=99,
                output_tokens=99,
                cost_usd=0.99,
            ),
            _entry(
                day.replace(hour=12),
                message_id="msg-4",
                request_id="req-4",
                model="claude-3-opus",
                input_tokens=88,
                output_tokens=88,
                cost_usd=0.88,
            ),
        ],
        now=day,
    )

    rows = store.query_daily(project="/workspace/app", model="claude-3-haiku")

    assert rows == [
        {
            "day": "2024-01-02",
            "project": "/workspace/app",
            "model": "claude-3-haiku",
            "source_kind": "claude_code_jsonl",
            "source_account": "profile-a",
            "input_tokens": 30,
            "output_tokens": 12,
            "cache_creation_tokens": 20,
            "cache_read_tokens": 10,
            "total_tokens": 72,
            "total_cost": 0.30,
            "entries_count": 2,
        }
    ]


def test_default_warehouse_path_is_under_claude_monitor_config() -> None:
    path = default_warehouse_path()
    assert path.name == "usage.json"
    assert path.parent.name == "warehouse"
    assert path.parent.parent.name == ".claude-monitor"


def test_persist_usage_to_warehouse_writes_entries_and_limit_events(
    tmp_path: Path,
) -> None:
    store = UsageWarehouse(tmp_path / "usage.json")
    entry = _entry(datetime.now(timezone.utc), message_id="msg-1", request_id="req-1")
    limit_events = [
        {
            "type": "system_limit",
            "timestamp": datetime(2024, 1, 2, 5, 0, tzinfo=timezone.utc),
            "reset_time": datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc),
            "content": "limit reached",
            "source": {"kind": "claude_code_jsonl", "account": "profile-a"},
        }
    ]

    error = persist_usage_to_warehouse(store, [entry], limit_events=limit_events)

    assert error is None
    doc = store.load()
    assert [record["message_id"] for record in doc["records"]] == ["msg-1"]
    assert [event["content"] for event in doc["limit_events"]] == ["limit reached"]


def test_persist_usage_to_warehouse_returns_error_instead_of_raising(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = UsageWarehouse(tmp_path / "usage.json")
    entry = _entry(datetime.now(timezone.utc), message_id="msg-1", request_id="req-1")

    with patch.object(store, "upsert_entries", side_effect=OSError("disk full")):
        error = persist_usage_to_warehouse(store, [entry])

    assert error == "disk full"
    assert any(
        record.levelname == "WARNING" and "disk full" in record.message
        for record in caplog.records
    )

"""Tests for the opt-in persistent usage warehouse."""

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from claude_monitor.core.models import UsageEntry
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


def test_warehouse_keeps_one_complete_snapshot_across_refreshes(tmp_path: Path) -> None:
    store = UsageWarehouse(tmp_path / "usage.json")
    now = datetime(2024, 1, 2, 12, tzinfo=timezone.utc)
    partial = _entry(
        now,
        message_id="msg",
        request_id="req",
        input_tokens=3000,  # More total tokens must not outweigh fewer output tokens.
        output_tokens=3,
        cost_usd=0.01,
    )
    complete = _entry(
        now.replace(second=10),
        message_id="msg",
        request_id="req",
        output_tokens=2400,
        cost_usd=0.30,
    )

    same_output = _entry(
        now.replace(second=15),
        message_id="msg",
        request_id="req",
        input_tokens=80,
        output_tokens=2400,
    )

    store.upsert_entries([partial], now=now)
    store.upsert_entries([same_output], now=now)
    store.upsert_entries([complete], now=now)
    # A later rescan can see only the partial copy in another transcript.
    store.upsert_entries([partial], now=now)

    fresh = UsageWarehouse(tmp_path / "fresh.json")
    fresh.upsert_entries([complete], now=now)
    assert store.load() == fresh.load()


@pytest.mark.parametrize("reverse", [False, True])
def test_warehouse_equal_usage_uses_latest_day_for_retention(
    tmp_path: Path, reverse: bool
) -> None:
    store = UsageWarehouse(tmp_path / "usage.json", retention_days=1)
    now = datetime(2024, 1, 2, tzinfo=timezone.utc)
    snapshots = [
        _entry(now.replace(day=1, hour=23), message_id="msg", request_id="req"),
        _entry(now, message_id="msg", request_id="req"),
    ]
    for entry in reversed(snapshots) if reverse else snapshots:
        store.upsert_entries([entry], now=now)

    assert [row["day"] for row in store.query_daily()] == ["2024-01-02"]
    store.upsert_entries([], now=now.replace(day=3))
    assert [row["day"] for row in store.query_daily()] == ["2024-01-02"]
    store.upsert_entries([], now=now.replace(day=4))
    assert store.query_daily() == []


@pytest.mark.parametrize(
    "message_id, request_id, account",
    [
        ("", "req", "profile-a"),
        ("msg", "", "profile-a"),
        ("msg", "unknown", "profile-a"),
        ("msg", "req", "profile-b"),
    ],
)
def test_warehouse_keeps_incomplete_ids_and_different_accounts_separate(
    tmp_path: Path, message_id: str, request_id: str, account: str
) -> None:
    store = UsageWarehouse(tmp_path / "usage.json")
    now = datetime(2024, 1, 2, 12, tzinfo=timezone.utc)
    entries = [
        _entry(now, message_id=message_id, request_id=request_id),
        _entry(
            now.replace(second=1),
            message_id=message_id,
            request_id=request_id,
            source_account=account,
        ),
    ]

    store.upsert_entries(entries, now=now)

    assert len(store.load()["records"]) == 2

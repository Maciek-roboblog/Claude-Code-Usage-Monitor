"""Integration tests for incremental monitoring, using only synthetic JSONL."""

import builtins
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from claude_monitor.data.reader import load_usage_entries
from claude_monitor.monitoring.data_manager import DataManager


def usage(tokens=123, *, timestamp=None, message_id="msg", request_id="req"):
    return {
        "timestamp": (timestamp or datetime.now(timezone.utc)).isoformat(),
        "type": "assistant",
        "message": {
            "id": message_id,
            "model": "claude-3-haiku",
            "content": "not for the cache",
            "usage": {"input_tokens": tokens, "output_tokens": 0},
        },
        "requestId": request_id,
    }


def write(file, *entries, mode="w"):
    with file.open(mode, encoding="utf-8") as stream:
        for entry in entries:
            stream.write(json.dumps(entry) + "\n")


def refresh(manager):
    result = manager.get_data(force_refresh=True)
    assert result is not None
    return result


def total(manager):
    return sum(block["totalTokens"] for block in refresh(manager)["blocks"])


@pytest.fixture
def reads(monkeypatch):
    opened = []
    real_open = builtins.open

    def track(file, *args, **kwargs):
        if str(file).endswith(".jsonl"):
            opened.append(Path(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", track)
    return opened


def test_only_changed_files_read_on_refresh(tmp_path, reads):
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    write(first, usage(1))
    write(second, usage(2, message_id="b"))
    # A restored file can have an mtime older than the requested window.
    os.utime(first, (0, 0))
    manager = DataManager(data_path=tmp_path)
    assert total(manager) == 3
    assert set(reads) == {first, second}
    reads.clear()
    assert total(manager) == 3
    assert reads == []
    write(first, usage(4, message_id="c"), mode="a")
    assert total(manager) == 7
    assert reads == [first]
    reads.clear()
    write(first, usage(8))
    assert total(manager) == 10
    assert reads == [first]
    reads.clear()
    first.unlink()
    assert total(manager) == 2
    assert reads == []


def test_rotation_and_same_size_replacement_preserving_mtime(tmp_path, reads):
    old = usage(123)
    file = tmp_path / "session.jsonl"
    write(file, old)
    stamp = file.stat()
    manager = DataManager(data_path=tmp_path)
    assert total(manager) == 123
    new = tmp_path / "replacement"
    old["message"]["usage"]["input_tokens"] = 456
    write(new, old)
    os.utime(new, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert new.stat().st_size == stamp.st_size
    new.replace(file)
    assert total(manager) == 456
    file.rename(tmp_path / "archive.jsonl")
    write(file, usage(32, message_id="next"))
    assert total(manager) == 488


def test_clock_moves_and_duplicate_is_unmasked(tmp_path, reads):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    file = tmp_path / "session.jsonl"
    write(
        file, usage(1, timestamp=now - timedelta(minutes=59)), usage(2, timestamp=now)
    )
    manager = DataManager(hours_back=1, data_path=tmp_path)
    with patch("claude_monitor.data.reader.datetime") as clock:
        clock.now.return_value = now
        assert total(manager) == 1
        reads.clear()
        assert total(manager) == 1
        assert not reads
        clock.now.return_value = now + timedelta(minutes=2)
        assert total(manager) == 2
        clock.now.return_value = now + timedelta(hours=2)
        assert total(manager) == 0
        clock.now.return_value = now - timedelta(minutes=1)
        assert total(manager) == 1


def test_duplicate_across_accounts_and_filters(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    foreign = usage(3, message_id="foreign")
    foreign["message"]["model"] = "other-vendor"
    write(a / "x.jsonl", usage(1))
    write(b / "y.jsonl", usage(4), foreign)
    manager = DataManager(data_path=[str(a), str(b)])
    assert total(manager) == 4
    manager.filter_models = "anthropic"
    assert total(manager) == 1
    (a / "x.jsonl").unlink()
    assert total(manager) == 4
    manager.data_path = [str(b), str(a)]
    write(a / "x.jsonl", usage(1))
    assert total(manager) == 4
    manager.data_path.reverse()
    assert total(manager) == 1


def test_empty_expired_file_cache_and_wider_window(tmp_path, reads):
    file = tmp_path / "old.jsonl"
    write(file, usage(1, timestamp=datetime.now(timezone.utc) - timedelta(hours=2)))
    manager = DataManager(data_path=tmp_path, hours_back=1)
    assert total(manager) == 0
    reads.clear()
    assert total(manager) == 0
    assert not reads
    manager.hours_back = 3
    assert total(manager) == 1
    assert reads == [file]


def test_cache_is_local_to_one_manager_and_invalidatable(tmp_path, reads):
    file = tmp_path / "session.jsonl"
    write(file, usage())
    first = DataManager(data_path=tmp_path)
    second = DataManager(data_path=tmp_path)
    assert total(first) == total(second) == 123
    assert reads == [file, file]
    reads.clear()
    first.invalidate_cache()
    assert total(first) == total(second) == 123
    assert reads == [file]


def test_limits_are_preserved_and_full_raw_reads_still_available(tmp_path):
    t = datetime.now(timezone.utc)
    limit = {"timestamp": t.isoformat(), "type": "system", "content": "Rate limit"}
    write(tmp_path / "limits.jsonl", usage(timestamp=t), limit)
    manager = DataManager(data_path=tmp_path)
    for _ in range(2):
        data = refresh(manager)
        assert data["metadata"]["limits_detected"] == 1
        assert data["blocks"][0]["limitMessages"][0]["content"] == "Rate limit"
    _, raw = load_usage_entries(tmp_path, include_raw=True)
    assert raw[0]["message"]["content"] == "not for the cache"
    assert raw[1]["content"] == "Rate limit"


def test_moving_cutoff_keeps_epoch_zero_consistent_with_cold_reader(tmp_path):
    record = usage()
    record["timestamp"] = 0
    write(tmp_path / "epoch.jsonl", record)
    manager = DataManager(data_path=tmp_path)
    assert total(manager) == total(manager) == 123


def test_user_tool_limits_do_not_enter_cache(tmp_path, reads):
    t = datetime.now(timezone.utc)
    limit = {
        "type": "user",
        "timestamp": t.isoformat(),
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "content": [{"text": "Limit reached, sensitive text"}],
                }
            ]
        },
    }
    file = tmp_path / "limits.jsonl"
    write(file, usage(timestamp=t), limit)
    write(tmp_path / "unrelated.jsonl", usage(1, message_id="duplicate"))
    manager = DataManager(data_path=tmp_path)
    previous = refresh(manager)
    reads.clear()
    result = refresh(manager)
    assert reads == [file]
    assert (
        previous["metadata"]["limits_detected"]
        == result["metadata"]["limits_detected"]
        == 1
    )
    assert "sensitive text" not in repr(manager._file_cache._files)
    assert "not for the cache" not in repr(manager._file_cache._files)


def test_bounded_cache_does_not_drop_usage(tmp_path, reads):
    from claude_monitor.data.file_cache import UsageFileCache

    for name in "abc":
        write(tmp_path / f"{name}.jsonl", usage(message_id=name))
    manager = DataManager(data_path=tmp_path)
    for cache in [UsageFileCache(max_files=1), UsageFileCache(max_rows=1)]:
        manager._file_cache = cache
        assert total(manager) == 369
        reads.clear()
        assert total(manager) == 369
        assert len(reads) == 2
        assert len(cache._files) == 1
    manager._file_cache = UsageFileCache(max_rows=0)
    assert total(manager) == 369
    assert manager._file_cache._files == {}


def test_file_changes_during_read_and_failed_reads_do_not_poison_cache(tmp_path, reads):
    file = tmp_path / "session.jsonl"
    write(file, usage(7))
    manager = DataManager(data_path=tmp_path)
    original_open = builtins.open

    def append_on_open(path, *args, **kwargs):
        if path == file:
            write(file, usage(8, message_id="more"), mode="a")
        return original_open(path, *args, **kwargs)

    with patch("builtins.open", side_effect=append_on_open):
        assert total(manager) == 15
    reads.clear()
    assert total(manager) == 15
    assert reads == [file]
    write(file, usage(10))
    with patch("builtins.open", side_effect=PermissionError("read failed")):
        assert total(manager) == 0
    assert total(manager) == 10


def test_expiration_and_explicit_raw_reads(tmp_path, reads):
    from claude_monitor.data.file_cache import UsageFileCache

    file = tmp_path / "session.jsonl"
    write(file, usage())
    cache = UsageFileCache(ttl=10)
    with patch("claude_monitor.data.file_cache.time.monotonic") as clock:
        clock.return_value = 10
        cold, _ = load_usage_entries(tmp_path, file_cache=cache)
        cold[0].source["account"] = "modified"
        cold[0].input_tokens = 1
        clock.return_value = 15
        warm, _ = load_usage_entries(tmp_path, file_cache=cache)
        assert warm[0].source["account"] == str(tmp_path)
        assert warm[0].input_tokens == 123
        assert reads == [file]
        _, raw = load_usage_entries(tmp_path, file_cache=cache, include_raw=True)
        assert raw[0]["message"]["content"] == "not for the cache"
        clock.return_value = 21
        load_usage_entries(tmp_path, file_cache=cache)
        assert reads == [file, file, file]


def test_empty_cache_is_not_an_authority_for_changed_input(tmp_path):
    from claude_monitor.data.file_cache import UsageFileCache

    cache = UsageFileCache()
    file = tmp_path / "session.jsonl"
    file.write_text('{"message":', encoding="utf-8")
    assert load_usage_entries(tmp_path, file_cache=cache)[0] == []
    write(file, usage())
    assert len(load_usage_entries(tmp_path, file_cache=cache)[0]) == 1
    file.unlink()
    assert load_usage_entries(tmp_path, file_cache=cache)[0] == []
    assert cache._files == {}


def test_missing_identity_or_stat_failure_forces_a_fresh_read(tmp_path, reads):
    from claude_monitor.data.file_cache import signature

    file = tmp_path / "session.jsonl"
    assert signature(file) is None
    with patch.object(Path, "stat") as stat:
        stat.return_value.st_ino = 0
        assert signature(file) is None
    write(file, usage(12))
    manager = DataManager(data_path=tmp_path)
    assert total(manager) == 12
    with patch("claude_monitor.data.reader.signature", return_value=None):
        assert total(manager) == 12
    assert reads == [file, file]


def test_missing_ids_and_oversized_metadata(tmp_path, reads):
    from claude_monitor.data.file_cache import UsageFileCache

    cache = UsageFileCache()
    file = tmp_path / "session.jsonl"
    record = usage(request_id=None)
    write(file, record, record)
    for _ in range(2):
        assert len(load_usage_entries(tmp_path, file_cache=cache)[0]) == 2
    assert reads == [file]
    record["project"] = "x" * 4097
    write(file, record, record)
    for _ in range(2):
        assert len(load_usage_entries(tmp_path, file_cache=cache)[0]) == 2
    assert cache._files == {}
    assert reads == [file, file, file]


@pytest.mark.parametrize("changed", [False, True])
def test_live_custom_p90_reuses_only_unchanged_files(
    tmp_path, reads, monkeypatch, changed
):
    """Run startup and the first real fetch without a terminal or background thread."""
    from argparse import Namespace
    from importlib import import_module
    from unittest.mock import MagicMock

    cli = import_module("claude_monitor.cli.main")
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    now = datetime.now(timezone.utc)
    external = usage(8, message_id="external")
    external["message"]["model"] = "other-vendor"
    write(a, usage(1, timestamp=now - timedelta(hours=150)), external)
    write(
        b,
        usage(2, message_id="b"),
        usage(16, timestamp=now - timedelta(hours=193), message_id="old"),
    )
    args = Namespace(
        plan="custom", timezone="UTC", filter_models="anthropic", refresh_rate=10
    )
    for name in (
        "setup_terminal",
        "restore_terminal",
        "enter_alternate_screen",
        "print_themed",
        "DisplayController",
        "get_themed_console",
    ):
        monkeypatch.setattr(cli, name, MagicMock())
    monkeypatch.setattr(cli, "discover_claude_data_paths", lambda _: [tmp_path])
    monkeypatch.setattr(cli.signal, "pause", lambda: None, raising=False)

    totals = []

    def p90(plan, blocks):
        totals.append(sum(block["totalTokens"] for block in blocks))
        return 123

    def start(orchestrator):
        if changed:
            write(b, usage(4, message_id="new"), mode="a")
        totals.append(orchestrator.data_manager.get_data()["total_tokens"])

    monkeypatch.setattr(cli, "get_token_limit", p90)
    monkeypatch.setattr(cli.MonitoringOrchestrator, "start", start)
    monkeypatch.setattr(
        cli.MonitoringOrchestrator, "wait_for_initial_data", lambda *a, **k: True
    )
    cli._run_monitoring(args)
    assert totals == [3, 7 if changed else 3]
    assert set(reads[:2]) == {a, b}
    assert reads[2:] == ([b] if changed else [])

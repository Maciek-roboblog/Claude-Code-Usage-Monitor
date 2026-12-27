"""Tests for the opt-in experimental Anthropic OAuth usage API reader."""

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest

from claude_monitor.output import api_usage
from claude_monitor.output.api_usage import (
    API_TTL_SECONDS,
    read_api_limits,
    read_oauth_token,
)


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()


class _Opener:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: int = 10) -> _Response:
        _ = timeout
        self.requests.append(request)
        return _Response(self.payload)


def _cached_limits(captured_at_epoch: int = 1000) -> dict[str, Any]:
    return {
        "five_hour": {"used_percentage": 17.0, "resets_at_epoch": 1300},
        "seven_day": None,
        "captured_at_epoch": captured_at_epoch,
        "stale": False,
        "source": {"kind": "anthropic_oauth_usage_api"},
    }


def test_read_api_limits_disabled_does_not_call_network(tmp_path: Path) -> None:
    opener = _Opener({})

    out = read_api_limits(
        enabled=False,
        cache_path=tmp_path / "api.json",
        now_epoch=1000,
        opener=opener,
    )

    assert out is None
    assert opener.requests == []


def test_read_api_limits_uses_fresh_cache_without_network(tmp_path: Path) -> None:
    cache = tmp_path / "api.json"
    limits = _cached_limits(captured_at_epoch=1000)
    cache.write_text(json.dumps({"captured_at_epoch": 1000, "limits": limits}))
    opener = _Opener({})

    out = read_api_limits(
        enabled=True,
        cache_path=cache,
        now_epoch=1000 + API_TTL_SECONDS,
        opener=opener,
    )

    assert out == limits
    assert opener.requests == []


def test_read_api_limits_sanitizes_cached_non_finite_values(tmp_path: Path) -> None:
    cache = tmp_path / "api.json"
    cache.write_text(
        json.dumps(
            {
                "captured_at_epoch": 1000,
                "limits": {
                    "five_hour": {
                        "used_percentage": float("nan"),
                        "resets_at_epoch": 1300,
                    },
                    "seven_day": None,
                    "captured_at_epoch": 1000,
                    "stale": False,
                    "source": {"kind": "anthropic_oauth_usage_api"},
                },
            }
        )
    )

    out = read_api_limits(
        enabled=True,
        cache_path=cache,
        now_epoch=1100,
        opener=_Opener({}),
    )

    assert out is not None
    assert out["five_hour"]["used_percentage"] is None
    assert out["five_hour"]["resets_at_epoch"] == 1300


def test_read_api_limits_normalizes_response_and_writes_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "api.json"
    opener = _Opener(
        {
            "five_hour": {
                "utilization": 0.42,
                "resets_at": "2026-06-27T17:00:00Z",
            },
            "seven_day": {
                "utilization": 0.91,
                "resets_at": "2026-07-04T17:00:00Z",
            },
        }
    )
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-token")
    monkeypatch.setenv("CLAUDE_CODE_VERSION", "2.1.80")

    out = read_api_limits(
        enabled=True,
        cache_path=cache,
        now_epoch=2000,
        opener=opener,
    )

    assert out is not None
    assert out["source"]["kind"] == "anthropic_oauth_usage_api"
    assert out["five_hour"]["used_percentage"] == 42.0
    assert out["five_hour"]["resets_at_epoch"] == 1782579600
    assert out["seven_day"]["used_percentage"] == 91.0
    assert out["stale"] is False

    request = opener.requests[0]
    headers = {key.lower(): value for key, value in request.headers.items()}
    assert request.full_url == "https://api.anthropic.com/api/oauth/usage"
    assert headers["authorization"] == "Bearer test-token"
    assert headers["anthropic-beta"] == "oauth-2025-04-20"
    assert headers["user-agent"] == "claude-code/2.1.80"
    assert headers["content-type"] == "application/json"

    cached = json.loads(cache.read_text())
    assert cached["captured_at_epoch"] == 2000
    assert cached["limits"] == out


def test_retry_after_blocks_fetch_and_marks_old_cache_stale(tmp_path: Path) -> None:
    cache = tmp_path / "api.json"
    limits = _cached_limits(captured_at_epoch=1000)
    cache.write_text(
        json.dumps(
            {
                "captured_at_epoch": 1000,
                "retry_after_epoch": 2000,
                "limits": limits,
            }
        )
    )
    opener = _Opener({})

    out = read_api_limits(
        enabled=True,
        cache_path=cache,
        now_epoch=1500,
        ttl_seconds=180,
        opener=opener,
    )

    assert opener.requests == []
    assert out is not None
    assert out["stale"] is True
    assert out["five_hour"]["used_percentage"] is None
    assert out["five_hour"]["resets_at_epoch"] == 1300


def test_read_oauth_token_uses_macos_keychain_when_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(api_usage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api_usage.sys, "platform", "darwin")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"claudeAiOauth": {"accessToken": "keychain-tok"}}),
        )

    monkeypatch.setattr(api_usage.subprocess, "run", fake_run)

    assert read_oauth_token() == "keychain-tok"
    assert calls == [
        [
            "security",
            "find-generic-password",
            "-s",
            "Claude Code-credentials",
            "-w",
        ]
    ]


def test_read_oauth_token_keychain_failures_return_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(api_usage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api_usage.sys, "platform", "darwin")

    monkeypatch.setattr(
        api_usage.subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 44, stdout=""),
    )
    assert read_oauth_token() is None

    def raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired("security", 5)

    monkeypatch.setattr(api_usage.subprocess, "run", raise_timeout)
    assert read_oauth_token() is None

    monkeypatch.setattr(
        api_usage.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, stdout="{not json"
        ),
    )
    assert read_oauth_token() is None

    def raise_decode_error(*args: Any, **kwargs: Any) -> Any:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(api_usage.subprocess, "run", raise_decode_error)
    assert read_oauth_token() is None


def test_read_oauth_token_skips_keychain_off_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(api_usage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api_usage.sys, "platform", "linux")
    called: list[Any] = []

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        called.append(args)
        raise AssertionError("keychain must not be consulted off macOS")

    monkeypatch.setattr(api_usage.subprocess, "run", fake_run)

    assert read_oauth_token() is None
    assert called == []


def test_read_oauth_token_explicit_path_does_not_use_keychain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(api_usage.sys, "platform", "darwin")
    called: list[Any] = []

    def fake_run(*args: Any, **kwargs: Any) -> Any:
        called.append(args)
        raise AssertionError("explicit credentials path must be authoritative")

    monkeypatch.setattr(api_usage.subprocess, "run", fake_run)

    assert read_oauth_token(tmp_path / "missing.json") is None
    assert called == []


def test_read_oauth_token_reads_credentials_file_before_keychain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"accessToken": "file-tok"}))
    monkeypatch.setattr(api_usage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api_usage.sys, "platform", "darwin")
    monkeypatch.setattr(
        api_usage.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("keychain should not be needed"),
    )

    assert read_oauth_token() == "file-tok"


def test_read_api_limits_logs_debug_when_no_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(api_usage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api_usage.sys, "platform", "linux")
    opener = _Opener({})

    with caplog.at_level(logging.DEBUG, logger="claude_monitor.output.api_usage"):
        out = read_api_limits(
            enabled=True,
            cache_path=tmp_path / "api.json",
            now_epoch=1000,
            opener=opener,
        )

    assert out is None
    assert opener.requests == []
    assert "No OAuth token found for --api" in caplog.text
    assert "macOS Keychain" not in caplog.text

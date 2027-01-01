"""Offline loopback & security tests for claude_monitor.core.claude_mem."""

from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from claude_monitor.core.claude_mem import (
    HOSTED_MCP_URL,
    HOSTED_OAUTH_REGISTER_URL,
    LOCAL_MCP_COMMAND,
    MAX_RESPONSE_BYTES,
    USER_AGENT,
    ClaudeMemClient,
    ClaudeMemConfig,
    build_mcp_preset,
    derive_project_id,
    format_usage_observation,
    is_loopback_host,
    redact_metadata,
    redact_secrets,
    resolve_config,
    scrub_private_tags,
    strip_private_tags,
    validate_worker_url,
)
from claude_monitor.core.models import SessionBlock, TokenCounts


class _RecordedRequest:
    def __init__(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes,
    ) -> None:
        self.method = method
        self.path = path
        self.headers = headers
        self.body = body


class _MockWorkerState:
    def __init__(self) -> None:
        self.requests: list[_RecordedRequest] = []
        self.handler: Any = None


def _start_mock_server() -> tuple[ThreadingHTTPServer, _MockWorkerState, str]:
    state = _MockWorkerState()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _handle(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            state.requests.append(_RecordedRequest(method, self.path, hdrs, body))

            if state.handler is not None:
                status, extra_headers, raw_body = state.handler(
                    method, self.path, hdrs, body
                )
            else:
                status, extra_headers, raw_body = 200, {}, b'{"ok": true}'

            self.send_response(status)
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
            if raw_body is not None and "Content-Length" not in extra_headers:
                self.send_header("Content-Length", str(len(raw_body)))
            self.end_headers()
            if raw_body:
                self.wfile.write(raw_body)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host_raw, port = server.server_address[:2]
    host = host_raw.decode("ascii") if isinstance(host_raw, bytes) else str(host_raw)
    return server, state, f"http://{host}:{port}"


@pytest.fixture(autouse=True)
def _isolate_claude_mem_project_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_MEM_PROJECT", raising=False)


@pytest.fixture
def mock_worker():
    server, state, base_url = _start_mock_server()
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()


def test_disabled_by_default_zero_http_calls(
    mock_worker: tuple[str, _MockWorkerState],
    tmp_path: Path,
) -> None:
    base_url, state = mock_worker
    cfg = resolve_config(workspace_dir=tmp_path, environ={})
    assert cfg.enabled is False
    assert cfg.allow_save is False
    assert cfg.allow_remote is False

    cfg.worker_url = base_url
    client = ClaudeMemClient(cfg)
    assert client.health()["error"] == "disabled"
    assert client.search("anything")["error"] == "disabled"
    assert (
        client.semantic_context("a query longer than twenty chars")["error"]
        == "disabled"
    )
    assert client.timeline(query="q")["error"] == "disabled"
    assert client.get_observations([1])["error"] == "disabled"
    assert client.save_memory("note")["error"] == "disabled"
    assert client.record_session_usage({"id": "blk-1"})["error"] == "disabled"
    assert state.requests == []


def test_health_sends_zero_auth_headers_and_clean_user_agent(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    state.handler = lambda _m, _p, _h, _b: (200, {}, b'{"status": "ok"}')
    cfg = ClaudeMemConfig(
        enabled=True,
        worker_url=base_url,
        project="ccum-proj",
        token="secret-tok-123",
    )
    client = ClaudeMemClient(cfg)
    res = client.health()
    assert res["ok"] is True
    assert res["health"] == {"status": "ok"}
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.headers.get("user-agent") == USER_AGENT
    assert "authorization" not in req.headers
    assert "x-claude-mem-token" not in req.headers
    assert "origin" not in req.headers
    assert "referer" not in req.headers
    assert not any(k.startswith("sec-fetch-") for k in req.headers)


def test_authenticated_routes_send_both_token_headers(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {"observations": [{"id": 1, "project": "p1", "title": "hit"}]}
        ).encode(),
    )
    client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True, worker_url=base_url, project="p1", token="tok-abc"
        )
    )
    res = client.search("hit", obs_type="bugfix", result_type="observations")
    assert res["ok"] is True
    assert len(res["observations"]) == 1
    req = state.requests[0]
    assert req.headers.get("x-claude-mem-token") == "tok-abc"
    assert req.headers.get("authorization") == "Bearer tok-abc"
    assert "obs_type=bugfix" in req.path
    assert "type=observations" in req.path


def test_semantic_20_char_threshold_and_context_count_parsing(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker

    def _handler(
        _method: str, path: str, _hdrs: dict[str, str], _body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        if path.startswith("/api/search"):
            return (
                200,
                {},
                json.dumps(
                    {
                        "observations": [
                            {"id": 10, "project": "proj-a", "title": "short match"},
                            {"id": 11, "project": "other-proj", "title": "leak"},
                        ]
                    }
                ).encode(),
            )
        if path == "/api/context/semantic":
            payload = {
                "context": (
                    "## User Prompt #99\n"
                    "User quoted line #444\n"
                    "See issue #42 in prose.\n"
                    "| #77 | 2026-12-26 | Real structural observation |\n"
                ),
                "count": 1,
            }
            return 200, {}, json.dumps(payload).encode()
        return 404, {}, b"{}"

    state.handler = _handler
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )

    blank = client.semantic_context("   ")
    assert blank["ok"] is True
    assert blank["empty"] is True
    assert state.requests == []

    # 19 chars -> must fall back to /api/search?format=json without hitting semantic
    short_res = client.semantic_context("1234567890123456789")
    assert short_res["ok"] is True
    assert short_res["fallback"] == "search"
    assert [r["id"] for r in short_res["observations"]] == [10]
    assert state.requests[-1].path.startswith("/api/search?format=json")

    # 20 chars -> POST /api/context/semantic with {"q": ...} and parse {context, count}
    state.requests.clear()
    long_res = client.semantic_context("12345678901234567890")
    assert long_res["ok"] is True
    assert long_res["count"] == 1
    assert "Real structural observation" in long_res["context"]
    assert long_res["observation_ids"] == [77]
    assert state.requests[0].method == "POST"
    assert state.requests[0].path == "/api/context/semantic"
    sent = json.loads(state.requests[0].body.decode())
    assert sent["q"] == "12345678901234567890"


def test_semantic_failure_falls_back_to_search(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker

    def _handler(
        _method: str, path: str, _hdrs: dict[str, str], _body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/context/semantic":
            return 500, {}, b'{"error": "boom"}'
        return (
            200,
            {},
            json.dumps({"observations": [{"id": 5, "project": "proj-a"}]}).encode(),
        )

    state.handler = _handler
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )
    res = client.semantic_context("this query is definitely twenty chars or longer")
    assert res["ok"] is True
    assert res["fallback"] == "search"
    assert [r["id"] for r in res["observations"]] == [5]


def test_timeline_xor_is_error_and_id_parsing(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )

    both = client.timeline(anchor=1, query="q")
    assert both["ok"] is False
    assert both["error"] == "anchor_xor_query_required"
    neither = client.timeline()
    assert neither["ok"] is False
    assert state.requests == []

    # isError: true must fail closed before parsing any IDs
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {
                "isError": True,
                "content": [{"type": "text", "text": "| #888 | should not parse |"}],
            }
        ).encode(),
    )
    err_res = client.timeline(anchor=50)
    assert err_res["ok"] is False
    assert err_res["is_error"] is True
    assert err_res["observation_ids"] == []

    # Valid timeline ignores User Prompt #<n> (including multiline block) and prose #<n>
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {
                "observations": [
                    {"id": 101, "project": "proj-a"},
                    {"obs_id": 104, "project": "proj-a"},
                    {"id": 102, "project": "other-proj"},
                    {"id": 103, "project": None},
                ],
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "## User Prompt #999\n"
                            "Investigate issue #998 on line start:\n"
                            "#997 multiline prompt line\n"
                            "- #996 bullet inside prompt block\n"
                            "## Observations\n"
                            "Investigated bug #404 and PR #555 inline.\n"
                            "| #201 | 2026-12-26 | Structural row |\n"
                            "- #203 List item observation\n"
                            "### Observation #202: Structured heading\n"
                        ),
                    }
                ],
            }
        ).encode(),
    )
    ok_res = client.timeline(query="bug")
    assert ok_res["ok"] is True
    assert len(ok_res["observations"]) == 2
    assert ok_res["observation_ids"] == [101, 104, 201, 203, 202]


def test_observations_batch_sends_count_access_false_and_filters_project(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {
                "observations": [
                    {"id": 1, "project": "proj-a", "text": "ok"},
                    {"id": 2, "project": "proj-b", "text": "foreign"},
                    {"id": 3, "text": "missing project"},
                ]
            }
        ).encode(),
    )
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )
    res = client.get_observations([1, 2, 3])
    assert res["ok"] is True
    assert [r["id"] for r in res["observations"]] == [1]
    body = json.loads(state.requests[0].body.decode())
    assert body["countAccess"] is False


def test_save_memory_defaults_refusal_flags_and_redaction(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True, worker_url=base_url, project="proj-a", allow_save=False
        )
    )
    assert client.save_memory("hello")["error"] == "save_disabled"
    assert state.requests == []

    client.config.allow_save = True
    # Empty after scrubbing -> 0 HTTP calls
    assert (
        client.save_memory("<private>secret</private>   ")["error"]
        == "empty_after_redaction"
    )
    assert state.requests == []

    # 2xx refusal variants -> saved=False
    for refusal_body in (
        b'{"success": false, "error": "quota"}',
        b'{"saved": false}',
        b'{"ok": false}',
        b'{"isError": true}',
    ):
        state.handler = lambda _m, _p, _h, _b, rb=refusal_body: (200, {}, rb)
        refused = client.save_memory("valid note")
        assert refused["ok"] is False
        assert refused["saved"] is False

    # Successful save scrubs <private>, redacts secrets & metadata keys/values
    state.handler = lambda _m, _p, _h, _b: (200, {}, b'{"success": true, "id": 42}')
    saved = client.save_memory(
        "keep <private>hidden</private> token bearer abcdef123456 sk-proj-1234567890ab",
        title="Auth ghp_1234567890abcdef",
        metadata={
            "api_key": "AIzaSyA1234567890abcdefg",
            "note": "xoxb-1234567890-abcdef <private>secret</private>",
        },
    )
    assert saved["ok"] is True
    assert saved["saved"] is True
    posted = json.loads(state.requests[-1].body.decode())
    assert "hidden" not in posted["text"]
    assert "abcdef123456" not in posted["text"]
    assert "sk-proj-1234567890ab" not in posted["text"]
    assert "ghp_1234567890abcdef" not in posted["title"]
    assert posted["metadata"]["api_key"] == "[REDACTED]"
    assert "xoxb-1234567890-abcdef" not in posted["metadata"]["note"]
    assert "secret" not in posted["metadata"]["note"]


def test_private_scrubber_linear_time_quotes_reconstructed_and_unmonkeypatched_caps(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    # Quoted attributes containing '>' and '<' and '/'
    assert strip_private_tags('a<private attr="x>y">secret</private>b') == "ab"
    assert strip_private_tags("a<private attr='1<2>3'>secret</private>b") == "ab"
    assert strip_private_tags('a<private note="x/">secret</private>b') == "ab"
    assert strip_private_tags('a<private note="x"/>b') == "ab"
    # Nested & unclosed to EOF
    assert strip_private_tags("a<private>outer <private>inner</private> tail") == "a"
    assert strip_private_tags("a<private attr='unclosed>tail") == "a"
    # Stray closer
    assert strip_private_tags("a</private>b") == "ab"
    # Nested <private inside unclosed opener tag header must not leak past outer closer
    assert (
        strip_private_tags("<private <private>inner</private>>SECRET</private>") == ""
    )
    assert (
        strip_private_tags("<private x='1'<private>2</private>>SECRET</private>") == ""
    )
    # Reconstructed closer inside original outer scope cannot leak outer content
    assert (
        strip_private_tags(
            "<private>outer </priv<private>x</private>ate> LEAK</private>ok"
        )
        == "ok"
    )
    assert (
        strip_private_tags("<private>outer </priv<private>x</private>ate> LEAK") == ""
    )
    assert (
        strip_private_tags(
            "<priv<private>x</private>ate>inner </priv<private>y</private>ate> ok</private>"
        )
        == " ok"
    )

    # Pass exhaustion fails closed
    exhausted = scrub_private_tags(
        "ok <priv<private>x</private>ate>secret</private>", max_passes=1
    )
    assert exhausted.pass_exhausted is True
    assert exhausted.text == ""

    # max_ops enforcement fails closed
    op_capped = scrub_private_tags("abcdef", max_scan_ops=3)
    assert op_capped.truncated is True
    assert op_capped.text == ""

    # Linear-time performance on 5,000 malformed <private  tokens (<250ms)
    malformed = "<private " * 5000 + "tail"
    t0 = time.monotonic()
    assert strip_private_tags(malformed) == ""
    assert (time.monotonic() - t0) < 0.25

    # Real un-monkeypatched oversized inputs (>262,144 / 600k chars) across
    # text, title, metadata keys, and metadata values -> refused with 0 HTTP calls
    default_client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True,
            allow_save=True,
            worker_url=base_url,
            project="proj-a",
        )
    )
    oversized_cases: list[tuple[str, str, str, dict[str, Any] | None]] = [
        ("text", "x" * 600_000, "ok", None),
        ("title", "valid body", "t" * 600_000, None),
        ("meta_key", "valid body", "ok", {"k" * 600_000: "v"}),
        ("meta_val", "valid body", "ok", {"k": "v" * 600_000}),
    ]
    for label, text_val, title_val, meta_val in oversized_cases:
        res = default_client.save_memory(text_val, title=title_val, metadata=meta_val)
        assert res["ok"] is False, label
        assert res["saved"] is False, label
        assert res["truncated"] is True, label
        assert res["error"] == "private_scan_refused", label
    assert state.requests == []


def test_secret_redaction_and_metadata_patterns() -> None:
    sample = (
        "bearer tok123456 "
        "sk-ant-1234567890abcd "
        "github_pat_1234567890abcdef "
        "AKIAIOSFODNN7EXAMPLE "
        "-----BEGIN RSA PRIVATE KEY-----\nABC\n-----END RSA PRIVATE KEY-----"
    )
    redacted = redact_secrets(sample)
    for leak in (
        "tok123456",
        "sk-ant-1234567890abcd",
        "github_pat_1234567890abcdef",
        "AKIAIOSFODNN7EXAMPLE",
        "ABC",
    ):
        assert leak not in redacted

    meta, aborted = redact_metadata(
        {
            "Authorization": "Bearer xyz12345",
            "nested": [{"k": "AIzaSyA1234567890abcdefg"}],
        }
    )
    assert aborted is False
    assert meta["Authorization"] == "[REDACTED]"
    assert meta["nested"][0]["k"] == "[REDACTED]"


def test_url_revalidation_loopback_remote_and_project_lock(
    mock_worker: tuple[str, _MockWorkerState],
    tmp_path: Path,
) -> None:
    base_url, state = mock_worker
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("127.0.0.42") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("::ffff:127.0.0.1") is True
    assert is_loopback_host("192.168.1.5") is False
    assert is_loopback_host("2130706433") is False
    assert is_loopback_host("127.0.0.1%2eexample.com") is False

    assert (
        validate_worker_url("http://127.0.0.1%2eexample.com:37777")[1]
        == "invalid_worker_url"
    )
    assert (
        validate_worker_url("http://[::1%2eexample.com]:37777")[1]
        == "invalid_worker_url"
    )

    assert (
        validate_worker_url("http://user:pass@127.0.0.1:37777")[1]
        == "invalid_worker_url"
    )
    assert validate_worker_url("http://127.0.0.1:37777?x=1")[1] == "invalid_worker_url"
    assert validate_worker_url("http://127.0.0.1:37777\n")[1] == "invalid_worker_url"
    assert (
        validate_worker_url("http://example.com:37777", allow_remote=False)[1]
        == "remote_worker_disallowed"
    )
    assert (
        validate_worker_url(
            "http://example.com:37777", allow_remote=True, has_token=True
        )[1]
        == "remote_https_required"
    )
    assert validate_worker_url(
        "https://mem.example.com/", allow_remote=True, has_token=True
    ) == (
        "https://mem.example.com",
        None,
    )

    # Post-init mutation bypass resistance
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )
    client.config.worker_url = "http://evil.example:37777"
    assert client.health()["error"] == "remote_worker_disallowed"
    assert state.requests == []

    # Project locking via CLAUDE_MEM_PROJECT cannot be overridden by caller
    locked_cfg = resolve_config(
        workspace_dir=tmp_path,
        environ={
            "CLAUDE_MEM_ENABLED": "1",
            "CLAUDE_MEM_PROJECT": "locked-proj",
            "CLAUDE_MEM_WORKER_URL": base_url,
        },
    )
    locked_client = ClaudeMemClient(locked_cfg)
    mismatch = locked_client.search("test", project="other-proj")
    assert mismatch["ok"] is False
    assert mismatch["error"] == "project_mismatch"
    assert state.requests == []

    # Whitespace / CR-LF CLAUDE_MEM_PROJECT fails closed
    bad_cfg = resolve_config(
        workspace_dir=tmp_path,
        environ={
            "CLAUDE_MEM_ENABLED": "1",
            "CLAUDE_MEM_PROJECT": "   ",
            "CLAUDE_MEM_WORKER_URL": base_url,
        },
    )
    assert ClaudeMemClient(bad_cfg).search("test")["error"] == "invalid_project"


def test_redirects_proxies_size_caps_and_json_limits(
    mock_worker: tuple[str, _MockWorkerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = mock_worker
    client = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="proj-a")
    )

    # Redirects must be blocked
    state.handler = lambda _m, _p, _h, _b: (
        302,
        {"Location": f"{base_url}/api/health"},
        b"",
    )
    redir = client.health()
    assert redir["ok"] is False
    assert redir["error"] == "redirect_blocked"

    # Env proxy ignored (ProxyHandler({}))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    state.handler = lambda _m, _p, _h, _b: (200, {}, b'{"status": "ok"}')
    assert client.health()["ok"] is True

    # Content-Length with >20 leading zeros is accepted after stripping leading zeros
    padded_payload = json.dumps({"status": "ok", "pad": "x" * 46}).encode()
    assert len(padded_payload) == 73
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {"Content-Length": ("0" * 21) + "73"},
        padded_payload,
    )
    padded_res = client.health()
    assert padded_res["ok"] is True
    assert padded_res["health"]["status"] == "ok"

    # Signed or non-digit Content-Length (e.g. "+10") is rejected
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {"Content-Length": "+10"},
        b'{"ok": 1}',
    )
    assert client.health()["error"] == "invalid_content_length"

    # >1 MiB Content-Length refused
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {"Content-Length": str(MAX_RESPONSE_BYTES + 1)},
        b"",
    )
    assert client.health()["error"] == "response_too_large"

    # Deeply nested JSON triggers RecursionError -> invalid_json
    deep = "[" * 100_000 + "]" * 100_000
    state.handler = lambda _m, _p, _h, _b: (200, {}, deep.encode())
    assert client.health()["error"] == "invalid_json"

    # >4,300-digit integer triggers ValueError -> invalid_json (even if PYTHONINTMAXSTRDIGITS=0)
    huge_int = ('{"n": ' + ("9" * 4500) + "}").encode()
    state.handler = lambda _m, _p, _h, _b: (200, {}, huge_int)
    assert client.health()["error"] == "invalid_json"

    prev_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        assert client.health()["error"] == "invalid_json"
    finally:
        sys.set_int_max_str_digits(prev_limit)


def test_truncated_stream_and_offline_degradation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _TruncatedResp:
        status = 200
        headers = {"Content-Length": "100"}

        def __enter__(self) -> _TruncatedResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, _limit: int) -> bytes:
            return b'{"partial": true}'

    class _FakeOpener:
        def open(self, _req: object, timeout: float = 1.0) -> _TruncatedResp:
            return _TruncatedResp()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: _FakeOpener())
    client = ClaudeMemClient(ClaudeMemConfig(enabled=True, project="proj-a"))
    assert client.health()["error"] == "truncated_response"


def test_offline_worker_and_mcp_presets(tmp_path: Path) -> None:
    server, _, _ = _start_mock_server()
    _, dead_port = server.server_address
    server.shutdown()
    server.server_close()

    client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True,
            worker_url=f"http://127.0.0.1:{dead_port}",
            project=derive_project_id(tmp_path),
            timeout_seconds=1.0,
        )
    )
    res = client.health()
    assert res["ok"] is False
    assert res["offline"] is True

    stdio = build_mcp_preset("stdio", project="my-proj")
    assert stdio["mcpServers"]["claude-mem"]["command"] == LOCAL_MCP_COMMAND[0]
    assert stdio["mcpServers"]["claude-mem"]["args"] == list(LOCAL_MCP_COMMAND[1:])
    assert stdio["mcpServers"]["claude-mem"]["env"]["CLAUDE_MEM_PROJECT"] == "my-proj"

    http_preset = build_mcp_preset("http")
    assert http_preset["mcpServers"]["claude-mem"]["url"] == HOSTED_MCP_URL
    assert (
        http_preset["mcpServers"]["claude-mem"]["oauth"]["registrationUrl"]
        == HOSTED_OAUTH_REGISTER_URL
    )


def test_usage_block_bridge_and_progressive_recall(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker
    block = SessionBlock(
        id="2026-12-26T16:00:00Z",
        start_time=datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 12, 26, 21, 0, tzinfo=timezone.utc),
        token_counts=TokenCounts(input_tokens=1000, output_tokens=500),
        models=["claude-sonnet-4-5"],
        cost_usd=0.042,
    )
    title, text, meta = format_usage_observation(block, plan="max5", burn_rate=125.0)
    assert "max5" in title
    assert "tokens=1500" in text
    assert meta["total_tokens"] == 1500

    def _handler(
        _method: str, path: str, _hdrs: dict[str, str], _body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/memory/save":
            return 200, {}, b'{"success": true, "id": 7}'
        if path == "/api/context/semantic":
            return (
                200,
                {},
                json.dumps(
                    {"context": "| #7 | 2026-12-26 | usage |", "count": 1}
                ).encode(),
            )
        if path == "/api/observations/batch":
            return (
                200,
                {},
                json.dumps(
                    {"observations": [{"id": 7, "project": "p1", "title": "Detail"}]}
                ).encode(),
            )
        return 200, {}, b"{}"

    state.handler = _handler
    client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True, allow_save=True, worker_url=base_url, project="p1"
        )
    )
    save_res = client.record_session_usage(block, plan="max5", burn_rate=125.0)
    assert save_res["ok"] is True
    assert save_res["saved"] is True

    recall_res = client.recall("usage session block summary over twenty chars")
    assert recall_res["ok"] is True
    assert [r["id"] for r in recall_res["observations"]] == [7]

    # Posted usage metadata preserves numeric total_tokens while redacting credential keys
    save_req = next(r for r in state.requests if r.path == "/api/memory/save")
    posted_meta = json.loads(save_req.body.decode())["metadata"]
    assert posted_meta["total_tokens"] == 1500
    assert isinstance(posted_meta["total_tokens"], int)


def test_coderabbit_regressions_cycles_protocol_error_obs_type_and_recall_tl(
    mock_worker: tuple[str, _MockWorkerState],
) -> None:
    base_url, state = mock_worker

    # 1. Disabled/non-opt-in record_session_usage returns gate error before formatting malformed block
    disabled_client = ClaudeMemClient(
        ClaudeMemConfig(enabled=False, worker_url=base_url, project="p1")
    )
    assert (
        disabled_client.record_session_usage({"id": "b", "cost_usd": "n/a"})["error"]
        == "disabled"
    )
    no_save_client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True, allow_save=False, worker_url=base_url, project="p1"
        )
    )
    assert (
        no_save_client.record_session_usage({"id": "b", "cost_usd": "n/a"})["error"]
        == "save_disabled"
    )

    # 2. Cyclic metadata dict/list & metadata pass_exhausted + obs_type scrubbing
    cyclic_dict: dict[str, Any] = {}
    cyclic_dict["self"] = cyclic_dict
    assert redact_metadata(cyclic_dict) == ({}, True)

    cyclic_list: list[Any] = []
    cyclic_list.append(cyclic_list)
    assert redact_metadata({"items": cyclic_list}) == ({}, True)

    # Numeric token metric preserved while credential keys and non-numeric token values redacted
    clean_meta, meta_aborted = redact_metadata(
        {
            "total_tokens": 2048,
            "access_token": "secret-access",
            "api_token": "secret-api",
        }
    )
    assert meta_aborted is False
    assert clean_meta["total_tokens"] == 2048
    assert clean_meta["access_token"] == "[REDACTED]"
    assert clean_meta["api_token"] == "[REDACTED]"

    tight_client = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True,
            allow_save=True,
            worker_url=base_url,
            project="p1",
            max_scrub_passes=1,
        )
    )
    exhausted_meta_res = tight_client.save_memory(
        "clean body",
        metadata={"note": "ok <priv<private>x</private>ate>secret</private>"},
    )
    assert exhausted_meta_res["ok"] is False
    assert exhausted_meta_res["pass_exhausted"] is True
    assert exhausted_meta_res["truncated"] is False
    assert exhausted_meta_res["error"] == "private_scan_refused"

    # obs_type scrubbing
    state.handler = lambda _m, _p, _h, _b: (200, {}, b'{"success": true, "id": 9}')
    writer = ClaudeMemClient(
        ClaudeMemConfig(
            enabled=True, allow_save=True, worker_url=base_url, project="p1"
        )
    )
    obs_res = writer.save_memory("note", obs_type="<private>hidden</private>")
    assert obs_res["ok"] is True
    sent_save = json.loads(state.requests[-1].body.decode())
    assert "<private>" not in sent_save["type"]
    assert "hidden" not in sent_save["type"]
    assert sent_save["type"] == "discovery"

    # 3. >4300-digit ID inside structural string skipped cleanly without ValueError
    huge_id_str = "9" * 4500
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {"context": f"| #{huge_id_str} | huge |\n| #42 | valid |", "count": 2}
        ).encode(),
    )
    sem_huge = writer.semantic_context("query long enough for semantic endpoint")
    assert sem_huge["ok"] is True
    assert sem_huge["observation_ids"] == [42]

    # 4. Timeline fallback failure exposed in recall(), while empty ok timeline stays ok=True
    def _tl_fail_handler(
        _method: str, path: str, _hdrs: dict[str, str], _body: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/context/semantic":
            return 200, {}, json.dumps({"context": "", "count": 0}).encode()
        if path.startswith("/api/timeline"):
            return 503, {}, b'{"error": "unavailable"}'
        return 200, {}, b"{}"

    state.handler = _tl_fail_handler
    tl_fail_recall = writer.recall("semantic query with zero ids and failing timeline")
    assert tl_fail_recall["ok"] is False
    assert tl_fail_recall["error"] == "http_503"

    # 5. Malformed HTTP status line returns structured protocol_error (BadStatusLine)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    bad_port = srv.getsockname()[1]

    def _serve_bad_http() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"not-http\r\n\r\n")

    t = threading.Thread(target=_serve_bad_http, daemon=True)
    t.start()
    try:
        bad_http_client = ClaudeMemClient(
            ClaudeMemConfig(
                enabled=True, worker_url=f"http://127.0.0.1:{bad_port}", project="p1"
            )
        )
        bad_res = bad_http_client.health()
        assert bad_res["ok"] is False
        assert bad_res["error"] == "protocol_error"
    finally:
        t.join(timeout=2.0)
        srv.close()
    assert http.client.HTTPException is not None


def test_gate2_r2_invariants_repr_health_semantic_cl_and_project_lock(
    mock_worker: tuple[str, _MockWorkerState],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = mock_worker

    # 1. repr hides token
    cfg_with_tok = ClaudeMemConfig(
        enabled=True, worker_url=base_url, project="p1", token="super-secret-tok-99"
    )
    assert "super-secret-tok-99" not in repr(cfg_with_tok)

    client = ClaudeMemClient(cfg_with_tok)

    # 2. /api/health rejects 200 OK {"isError": true}, {"ok": false}, and []
    for bad_health in (b'{"isError": true}', b'{"ok": false}', b"[]"):
        state.handler = lambda _m, _p, _h, _b, bh=bad_health: (200, {}, bh)
        h = client.health()
        assert h["ok"] is False

    # 3. POST /api/context/semantic returns immediately with ZERO fallback on 302 & >1 MiB
    state.requests.clear()
    state.handler = lambda _m, _p, _h, _b: (
        302,
        {"Location": f"{base_url}/api/search"},
        b"",
    )
    sem_redir = client.semantic_context("semantic query blocked by redirect 302")
    assert sem_redir["ok"] is False
    assert sem_redir["error"] == "redirect_blocked"
    assert [r.path for r in state.requests] == ["/api/context/semantic"]

    state.requests.clear()
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps({"context": "x" * (MAX_RESPONSE_BYTES + 10)}).encode(),
    )
    sem_big = client.semantic_context("semantic query blocked by one mib response cap")
    assert sem_big["ok"] is False
    assert sem_big["error"] == "response_too_large"
    assert [r.path for r in state.requests] == ["/api/context/semantic"]

    # 4. Duplicate Content-Length headers rejected via raw socket; 80 leading zeros accepted
    dup_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    dup_srv.bind(("127.0.0.1", 0))
    dup_srv.listen(1)
    dup_port = dup_srv.getsockname()[1]

    def _serve_dup_cl() -> None:
        conn, _ = dup_srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Length: 12\r\n"
                b"Content-Length: 15\r\n"
                b"Connection: close\r\n\r\n"
                b'{"ok": true}'
            )

    dt = threading.Thread(target=_serve_dup_cl, daemon=True)
    dt.start()
    try:
        dup_client = ClaudeMemClient(
            ClaudeMemConfig(
                enabled=True, worker_url=f"http://127.0.0.1:{dup_port}", project="p1"
            )
        )
        # Patched http.client versions reject conflicting lengths before decoding.
        result = dup_client.health()
        assert result["ok"] is False
        assert result["error"] in {"invalid_content_length", "protocol_error"}
        headers = http.client.HTTPMessage()
        headers.add_header("Content-Length", "12")
        headers.add_header("Content-Length", "15")
        assert dup_client._parse_content_length(SimpleNamespace(headers=headers)) == (
            None,
            "invalid_content_length",
        )
    finally:
        dt.join(timeout=2.0)
        dup_srv.close()

    padded = json.dumps({"status": "ok", "pad": "x" * 46}).encode()
    assert len(padded) == 73
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {"Content-Length": ("0" * 80) + "73"},
        padded,
    )
    assert client.health()["ok"] is True

    # 5. get_observations drops missing-id rows; direct ClaudeMemConfig honors CLAUDE_MEM_PROJECT
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps(
            {
                "observations": [
                    {"id": 1, "project": "p1", "text": "keep"},
                    {"project": "p1", "text": "missing id"},
                    {"id": "", "project": "p1", "text": "empty id"},
                    {"id": True, "project": "p1", "text": "bool id"},
                ]
            }
        ).encode(),
    )
    batch_res = client.get_observations([1, 2])
    assert batch_res["ok"] is True
    assert [r["id"] for r in batch_res["observations"]] == [1]

    monkeypatch.setenv("CLAUDE_MEM_PROJECT", "env-locked-proj")
    state.requests.clear()
    direct_mismatch = ClaudeMemClient(
        ClaudeMemConfig(enabled=True, worker_url=base_url, project="other-proj")
    ).search("hello")
    assert direct_mismatch["ok"] is False
    assert direct_mismatch["error"] == "project_mismatch"
    assert state.requests == []

    # 6. resolve_config(environ=...) suppresses live process CLAUDE_MEM_PROJECT override
    state.requests.clear()
    state.handler = lambda _m, _p, _h, _b: (
        200,
        {},
        json.dumps({"observations": []}).encode(),
    )
    resolved_cfg = resolve_config(
        workspace_dir=Path("/tmp/resolved-env-proj"),
        environ={"CLAUDE_MEM_ENABLED": "1", "CLAUDE_MEM_WORKER_URL": base_url},
    )
    assert resolved_cfg.env_resolved is True
    resolved_res = ClaudeMemClient(resolved_cfg).search("hello")
    assert resolved_res["ok"] is True
    assert len(state.requests) == 1

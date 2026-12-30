"""Pins for three compaction-handling faults in the serve client.

Fault 1: a session that is still working (active or with pending inbox work)
must read as busy, never as finished.
Fault 2: a 2xx POST /api/session/{sid}/compact is not proof the compaction
landed — the transcript must carry a compaction message with
``status == "completed"`` (``ServeClient.completed_compactions_since``), and a
loop-guard-killed compaction carries ``status == "failed"`` with a loop
signature in ``error.message`` (``ServeClient.guard_killed_compactions_since``).
Fault 3: one blocking compaction on a large session can take minutes, so its
timeout is 1200 s, not 300 s.
"""

from __future__ import annotations

import pytest

import harness.serve_client as serve_client
from harness.adapters import opencode_harness
from harness.adapters.opencode_harness import OpencodeHarness
from harness.compaction_driver import compact_with_retry
from harness.harness_contract import CompactResult
from harness.serve_client import ServeClient, ServeClientError


def test_a_retrying_session_reads_as_busy(monkeypatch):
    # 2.7.0 has no `retry` status: a session still working is either active or
    # has pending inbox entries. A non-empty inbox reads as busy.
    calls = []

    def fake(method, url, body=None, timeout=5.0, *, password=None):
        calls.append(url)
        if url.endswith("/api/session/active"):
            return {"data": {}}
        return {"data": [{"id": "queued-entry"}]}

    monkeypatch.setattr(serve_client, "_http_json", fake)
    assert ServeClient("http://127.0.0.1:4096").session_busy("sid") is True
    assert any(u.endswith("/api/session/sid/inbox") for u in calls)


def test_compact_posts_to_the_compact_route_and_accepts_200(monkeypatch):
    seen = {}

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        seen.update(method=method, url=url, body=body, timeout=timeout)
        return 200

    monkeypatch.setattr(serve_client, "_http_status", fake_status)
    client = ServeClient("http://127.0.0.1:4096")
    assert client.compact("ses_1") is None
    assert seen["method"] == "POST"
    assert seen["url"] == "http://127.0.0.1:4096/api/session/ses_1/compact"
    assert seen["body"] == {}
    assert seen["timeout"] == serve_client.COMPACT_TIMEOUT_S


def test_compact_rejects_non_200(monkeypatch):
    monkeypatch.setattr(
        serve_client,
        "_http_status",
        lambda method, url, body=None, timeout=5.0, *, password=None: 500,
    )
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").compact("ses_1")


def test_completed_compactions_requirements(monkeypatch):
    client = ServeClient("http://127.0.0.1:4096")

    # NEGATIVE: 2xx compacted, but the transcript carries no completed
    # compaction message — the receipt count stays 0 (describe-and-doesn't-do
    # must not read as success).
    messages = [{"type": "user", "text": "hi", "time": {"created": 1}}]
    client.get_messages = lambda session_id: list(messages)  # type: ignore[method-assign]
    assert client.completed_compactions_since("ses_1", watermark=0) == 0

    # POSITIVE: a compaction message with status "completed" counts; a failed
    # one does not.
    messages = [
        {"type": "user", "text": "hi"},
        {"type": "compaction", "status": "completed"},
        {
            "type": "compaction",
            "status": "failed",
            "error": {"type": "UnknownError", "message": "boom"},
        },
    ]
    assert client.completed_compactions_since("ses_1", watermark=0) == 1
    assert client.completed_compactions_since("ses_1", watermark=1) == 1
    assert client.completed_compactions_since("ses_1", watermark=2) == 0


def test_guard_killed_compactions_requires_failed_loop_signature(monkeypatch):
    client = ServeClient("http://127.0.0.1:4096")
    messages = [
        {"type": "compaction", "status": "completed"},
        {
            "type": "compaction",
            "status": "failed",
            "error": {"type": "UnknownError", "message": "boom"},
        },
        {
            "type": "compaction",
            "status": "failed",
            "error": {
                "type": "UnknownError",
                "message": "relay: generation loop detected (<request-id>)",
            },
        },
    ]
    client.get_messages = lambda session_id: list(messages)  # type: ignore[method-assign]
    assert client.guard_killed_compactions_since("ses_1", watermark=0) == 1
    assert client.guard_killed_compactions_since("ses_1", watermark=1) == 1
    assert client.guard_killed_compactions_since("ses_1", watermark=2) == 1
    assert client.guard_killed_compactions_since("ses_1", watermark=3) == 0


def test_compact_timeout_is_1200():
    assert serve_client.COMPACT_TIMEOUT_S == 1200.0


# ── the adapter/driver side: no-op vs real failure, manual vs auto receipt ──


class _CompactClient:
    """Minimal serve client for OpencodeHarness.compact(): POST lands one message."""

    def __init__(self, messages, arrived):
        self.messages = list(messages)
        self.arrived = arrived
        self.compact_calls: list[str] = []
        self.aborted: list[str] = []
        self.idle_waits: list[tuple[str, float]] = []

    def get_messages(self, session_id: str) -> list:
        return list(self.messages)

    def compact(self, session_id: str) -> None:
        self.compact_calls.append(session_id)
        if self.arrived is not None:
            self.messages.append(self.arrived)

    def abort(self, session_id: str) -> None:
        self.aborted.append(session_id)

    def wait_idle(self, session_id: str, *, timeout_s: float) -> bool:
        self.idle_waits.append((session_id, timeout_s))
        return True


class _TickingTime:
    """A monotonic clock that advances 1 s per read so compact()'s poll ends."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        self.now += 1.0
        return self.now

    def sleep(self, _seconds: float) -> None:
        pass


def _compact_adapter(
    monkeypatch: pytest.MonkeyPatch, client: _CompactClient
) -> OpencodeHarness:
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": 262_144, "output": 32_768},
    )
    monkeypatch.setattr(opencode_harness.time, "sleep", lambda _seconds: None)
    return OpencodeHarness(
        client, model="local-llm-proxy/qwen3.6-35b-a3b-bench", version="2.7.0"
    )


def test_nothing_to_compact_yet_is_a_no_op_not_a_failure(monkeypatch):
    """opencode's 'Nothing to compact yet' (status failed, 0 model requests)
    maps to nothing_to_compact with no abort and no failure."""
    client = _CompactClient(
        [{"type": "assistant", "finish": "stop", "tokens": {"total": 4321}}],
        {
            "type": "compaction",
            "status": "failed",
            "reason": "manual",
            "error": {"type": "compaction.failed", "message": "Nothing to compact yet"},
        },
    )
    result = _compact_adapter(monkeypatch, client).compact("ses_1")
    assert result == CompactResult("nothing_to_compact", "nothing to compact", 4321)
    assert client.compact_calls == ["ses_1"]
    assert client.aborted == []


def test_nothing_to_compact_is_not_retried_by_the_driver(monkeypatch):
    """A no-op is terminal-success: compact_with_retry calls compact() once."""
    client = _CompactClient(
        [],
        {
            "type": "compaction",
            "status": "failed",
            "reason": "manual",
            "error": {"type": "compaction.failed", "message": "Nothing to compact yet"},
        },
    )
    outcome = compact_with_retry(_compact_adapter(monkeypatch, client), "ses_1")
    assert outcome.status == "nothing_to_compact"
    assert outcome.attempts == 1
    assert outcome.reason == "nothing to compact"
    assert client.compact_calls == ["ses_1"]
    assert client.aborted == []


def test_completed_auto_compaction_is_not_taken_as_our_receipt(monkeypatch):
    """A completed reason=='auto' compaction is opencode's own, not ours; the
    poll keeps waiting (here to its timeout) rather than reporting completed."""
    monkeypatch.setattr(opencode_harness, "COMPACT_TIMEOUT_S", 2.0)
    monkeypatch.setattr(opencode_harness, "time", _TickingTime())
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": 262_144, "output": 32_768},
    )
    client = _CompactClient(
        [{"type": "assistant", "finish": "stop", "tokens": {"total": 4321}}],
        {"type": "compaction", "status": "completed", "reason": "auto"},
    )
    result = OpencodeHarness(
        client, model="local-llm-proxy/qwen3.6-35b-a3b-bench", version="2.7.0"
    ).compact("ses_1")
    assert result.status == "failed"
    assert "timed out" in result.reason
    assert client.compact_calls == ["ses_1"]
    assert client.aborted == ["ses_1"]

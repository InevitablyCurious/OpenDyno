"""Family-aware waiting/stall/idle logic for the opencode serve client.

RESEARCH-HELPERS section E step 2: a lead that waits for helpers moves nothing
of its own, so the single-session stall bound would call it stalled, and idle
must mean the WHOLE family is quiet. Compaction counting stays LEAD-ONLY.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
import urllib.error
from typing import ClassVar

import pytest

from harness.serve_client import (
    LOOP_KILL_WAIT_REASON,
    DeltaCounter,
    ServeClient,
    ServeClientError,
)


# ---------------------------------------------------------------------------
# who is busy (2.7.0 active map + inbox)
# ---------------------------------------------------------------------------
def _fake_json(monkeypatch, responses):
    """Pop one response (or exception) per call to ``_http_json``."""
    calls = []

    def fake(method, url, body=None, timeout=5.0, *, password=None):
        calls.append((method, url, body))
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr("harness.serve_client._http_json", fake)
    return calls


def test_session_busy_is_true_when_the_session_is_active(monkeypatch):
    # The inbox first, then the active map: work moves from the one to the other,
    # and asked the other way round it can be missed in both.
    calls = _fake_json(
        monkeypatch, [{"data": []}, {"data": {"ses_1": {"id": "ses_1"}}}]
    )
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is True
    assert [c[1] for c in calls] == [
        "http://127.0.0.1:4096/api/session/ses_1/inbox",
        "http://127.0.0.1:4096/api/session/active",
    ]


def test_session_busy_is_true_when_the_inbox_is_non_empty(monkeypatch):
    # 2.7.0 has no `retry` status; pending inbox work is the "still working"
    # signal alongside the active map.
    _fake_json(monkeypatch, [{"data": [{"id": "queued-entry"}]}])
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is True


def test_session_busy_is_false_when_not_active_and_inbox_empty(monkeypatch):
    _fake_json(monkeypatch, [{"data": []}, {"data": {}}])
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is False


def test_session_busy_is_false_for_another_active_session(monkeypatch):
    _fake_json(monkeypatch, [{"data": []}, {"data": {"ses_2": {"id": "ses_2"}}}])
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is False


# ---------------------------------------------------------------------------
# ServeClient.children / family_busy
# ---------------------------------------------------------------------------


def test_children_parses_ids_and_hits_the_children_route(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {"kind": "subagent", "childSessionID": "ses_h1", "id": "j1"},
                    {"kind": "subagent", "childSessionID": "ses_h2", "id": "j2"},
                ]
            },
            {"data": []},
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.children("ses_lead") == ["ses_h1", "ses_h2"]
    assert calls == [
        (
            "GET",
            "http://127.0.0.1:4096/api/experimental/job"
            "?sessionID=ses_lead&descendants=false",
            None,
        ),
        (
            "GET",
            "http://127.0.0.1:4096/api/session/ses_lead/message?order=asc&limit=50",
            None,
        ),
    ]


def test_children_tolerates_a_non_list_payload(monkeypatch):
    _fake_json(monkeypatch, [{"data": {"not": "a list"}}, {"data": []}])
    assert ServeClient("http://127.0.0.1:4096").children("ses_lead") == []


def test_children_skips_entries_without_an_id(monkeypatch):
    _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {"kind": "subagent"},
                    "junk",
                    {"kind": "shell", "childSessionID": "ses_shell"},
                    {"kind": "subagent", "childSessionID": ""},
                    {"kind": "subagent", "childSessionID": "ses_h1"},
                ]
            },
            {"data": []},
        ],
    )
    assert ServeClient("http://127.0.0.1:4096").children("ses_lead") == ["ses_h1"]


def test_children_retries_transient_read_faults(monkeypatch):
    error = urllib.error.HTTPError(
        url="http://127.0.0.1:4096/api/experimental/job"
        "?sessionID=ses_lead&descendants=false",
        code=503,
        msg="Service Unavailable",
        hdrs=None,
        fp=None,
    )
    calls = []

    def flaky(method, url, body=None, timeout=5.0, *, password=None):
        calls.append(url)
        if "/message" in url:
            return {"data": []}
        if len(calls) == 1:
            raise ServeClientError(f"GET {url} failed: {error}") from error
        return {"data": [{"kind": "subagent", "childSessionID": "ses_h1"}]}

    monkeypatch.setattr("harness.serve_client._http_json", flaky)
    monkeypatch.setattr("harness.serve_client.time.sleep", lambda s: None)
    assert ServeClient("http://127.0.0.1:4096").children("ses_lead") == ["ses_h1"]
    assert len(calls) == 3, "children is an observation read and retries"


def test_family_busy_is_true_when_a_helper_is_busy(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {"data": []},  # jobs (descendants=true)
            {"data": []},  # inbox (lead)
            {"data": {}},  # active (lead)
            {"data": []},  # inbox (helper)
            {"data": {"ses_h1": {"id": "ses_h1"}}},  # active (helper)
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead", helper_ids=["ses_h1"]) is True
    assert calls[0][1] == (
        "http://127.0.0.1:4096/api/experimental/job?sessionID=ses_lead&descendants=true"
    )


def test_family_busy_is_false_when_the_whole_family_is_quiet(monkeypatch):
    _fake_json(
        monkeypatch,
        [
            {"data": []},  # jobs (descendants=true)
            {"data": []},  # inbox (lead)
            {"data": {}},  # active (lead)
            {"data": []},  # inbox (helper)
            {"data": {}},  # active (helper)
            {"data": {}},  # final active sweep
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead", helper_ids=["ses_h1"]) is False


def test_family_busy_is_true_when_a_family_member_has_a_running_shell_job(
    monkeypatch,
):
    """Row 25: a leftover background command is live work, so the family is busy."""
    _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {
                        "kind": "shell",
                        "id": "sh_1",
                        "sessionID": "ses_h1",
                        "status": "running",
                    }
                ]
            }
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead", helper_ids=["ses_h1"]) is True


def test_family_busy_ignores_a_shell_job_completed_or_outside_the_family(monkeypatch):
    _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {
                        "kind": "shell",
                        "id": "sh_done",
                        "sessionID": "ses_h1",
                        "status": "completed",
                    },
                    {
                        "kind": "shell",
                        "id": "sh_other",
                        "sessionID": "ses_other",
                        "status": "running",
                    },
                ]
            },
            {"data": []},  # inbox (lead)
            {"data": {}},  # active (lead)
            {"data": []},  # inbox (helper)
            {"data": {}},  # active (helper)
            {"data": {}},  # final active sweep
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead", helper_ids=["ses_h1"]) is False


def test_family_busy_is_true_when_the_lead_is_busy(monkeypatch):
    # The old session_busy(iterable) case: the lead itself active in the map.
    _fake_json(monkeypatch, [{"data": []}, {"data": []}, {"data": {"ses_lead": {}}}])
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead", helper_ids=["ses_h1"]) is True


def test_family_busy_discovers_descendants_when_helpers_not_given(monkeypatch):
    # descendants() walks children() breadth-first: the lead's children, then
    # each child's children (an empty list here), then the jobs/active reads.
    calls = _fake_json(
        monkeypatch,
        [
            {"data": [{"kind": "subagent", "childSessionID": "ses_h1"}]},
            {"data": []},  # lead transcript (no subagent tool parts)
            {"data": []},  # children(ses_h1) jobs
            {"data": []},  # ses_h1 transcript
            {"data": []},  # jobs (descendants=true)
            {"data": []},  # inbox (lead)
            {"data": {}},  # active (lead)
            {"data": []},  # inbox (helper)
            {"data": {"ses_h1": {"id": "ses_h1"}}},  # active (helper)
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.family_busy("ses_lead") is True
    assert [c[1] for c in calls] == [
        "http://127.0.0.1:4096/api/experimental/job"
        "?sessionID=ses_lead&descendants=false",
        "http://127.0.0.1:4096/api/session/ses_lead/message?order=asc&limit=50",
        "http://127.0.0.1:4096/api/experimental/job?sessionID=ses_h1&descendants=false",
        "http://127.0.0.1:4096/api/session/ses_h1/message?order=asc&limit=50",
        "http://127.0.0.1:4096/api/experimental/job"
        "?sessionID=ses_lead&descendants=true",
        "http://127.0.0.1:4096/api/session/ses_lead/inbox",
        "http://127.0.0.1:4096/api/session/active",
        "http://127.0.0.1:4096/api/session/ses_h1/inbox",
        "http://127.0.0.1:4096/api/session/active",
    ]


def test_descendants_returns_every_level_deduplicated_without_cycles(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {"kind": "subagent", "childSessionID": "ses_h1"},
                    {"kind": "subagent", "childSessionID": "ses_h2"},
                ]
            },
            {"data": []},  # lead transcript
            {
                "data": [
                    {"kind": "subagent", "childSessionID": "ses_h2"},
                    {"kind": "subagent", "childSessionID": "ses_g1"},
                ]
            },
            {"data": []},  # h1 transcript
            {"data": [{"kind": "subagent", "childSessionID": "ses_lead"}]},
            {"data": []},  # h2 transcript
            {"data": []},
            {"data": []},  # g1 transcript
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.descendants("ses_lead") == ["ses_h1", "ses_h2", "ses_g1"]
    assert len([c for c in calls if "/experimental/job" in c[1]]) == 4, (
        "every unique node is asked once; a cycle never loops"
    )


# ---------------------------------------------------------------------------
# DeltaCounter — family deltas count, lead compactions only
# ---------------------------------------------------------------------------
def _event(kind: str, session: str) -> dict:
    return {
        "type": kind,
        "data": {"sessionID": session},
    }


class _Stream(http.server.BaseHTTPRequestHandler):
    batches: ClassVar[list] = []
    served: ClassVar[int] = 0

    def do_GET(self) -> None:
        cls = type(self)
        n = cls.served
        cls.served += 1
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"type":"server.connected","data":{}}\n\n')
        for event in cls.batches[n] if n < len(cls.batches) else []:
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        self.wfile.flush()

    def log_message(self, *args) -> None:
        pass


def _serve(batches: list):
    handler = type("Handler", (_Stream,), {"batches": batches, "served": 0})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/api/event"


def _until(predicate, timeout_s: float = 5.0) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_helper_deltas_count_as_life_but_only_the_leads_compactions_count():
    server, url = _serve(
        [
            [
                _event("session.text.delta", "ses_lead"),
                _event("session.text.delta", "ses_h1"),
                _event("session.compaction.ended", "ses_h1"),
                _event("session.compaction.ended", "ses_lead"),
                _event("session.compaction.ended", "ses_h1"),
                _event("session.text.delta", "ses_other"),
            ]
        ]
    )
    counter = DeltaCounter(url, "ses_lead", extra_session_ids=frozenset({"ses_h1"}))
    try:
        assert _until(lambda: counter.count() == 2), "lead + helper deltas count"
        assert _until(lambda: counter.compacted_count() == 1)
        time.sleep(0.2)
        assert counter.count() == 2, "an unrelated session's delta never counts"
        assert counter.compacted_count() == 1, "a helper's compaction never counts"
    finally:
        counter.close()
        server.shutdown()


def test_a_helper_that_starts_later_is_counted_from_then_on():
    server, url = _serve([[]])
    counter = DeltaCounter(url, "ses_lead")
    try:
        line = f"data: {json.dumps(_event('session.text.delta', 'ses_h1'))}".encode()
        counter._take(line)
        assert counter.count() == 0
        counter.follow("ses_h1")
        counter._take(line)
        assert counter.count() == 1
    finally:
        counter.close()
        server.shutdown()


# ---------------------------------------------------------------------------
# wait_idle_detailed — family sign-of-life, lead-only stall/compaction
# ---------------------------------------------------------------------------
class _FakeDeltas:
    def __init__(self, *, streaming: bool = False) -> None:
        self._streaming = streaming
        self._n = 0
        self.closed = False

    def count(self) -> int:
        if self._streaming:
            self._n += 1
        return self._n

    def follow(self, session_id: str) -> None:
        pass

    def compacted_count(self) -> int:
        return 0

    def close(self) -> None:
        self.closed = True


class _FamilyClient(ServeClient):
    def __init__(self, *, helper_advances: bool, tool_running: bool = True) -> None:
        super().__init__("")
        self.poll_interval = 0.0
        self._helper_advances = helper_advances
        self._tool_running = tool_running
        self._calls = 0
        self._deltas = _FakeDeltas()
        self.family_helper_ids: list[str] | None = None
        self.delta_helper_ids: list[str] | None = None
        self.tool_running_sids: list[str] = []

    def family_busy(self, lead_id: str, *, helper_ids=None) -> bool:  # type: ignore[override]
        self.family_helper_ids = list(helper_ids or [])
        return True

    def session_busy(self, session_id) -> bool:  # type: ignore[override]
        raise AssertionError("a family wait must probe the family, not the lead alone")

    def session_progress_token(self, session_id: str):  # type: ignore[override]
        self._calls += 1
        if session_id == "ses_h1" and self._helper_advances:
            return (1, self._calls)
        return (1, 1)

    def open_delta_counter(self, session_id: str, *, helper_ids=None):  # type: ignore[override]
        self.delta_helper_ids = list(helper_ids or [])
        return self._deltas

    def session_tool_running(self, session_id: str) -> bool:  # type: ignore[override]
        self.tool_running_sids.append(session_id)
        return self._tool_running


def test_helper_transcript_activity_keeps_a_waiting_lead_alive():
    client = _FamilyClient(helper_advances=True)
    reached, reason = client.wait_idle_detailed(
        "ses_lead",
        helper_ids=["ses_h1"],
        timeout_s=0.25,
        stall_timeout_s=0.0,
        progress_interval_s=0.0,
    )
    assert (reached, reason) == (False, "timeout"), (
        "a lead waiting on a progressing helper must not be called stalled"
    )
    assert client.family_helper_ids == ["ses_h1"]
    assert client.delta_helper_ids == ["ses_h1"]


def test_helper_streamed_deltas_keep_a_waiting_lead_alive():
    client = _FamilyClient(helper_advances=False)
    client._deltas = _FakeDeltas(streaming=True)
    reached, reason = client.wait_idle_detailed(
        "ses_lead",
        helper_ids=["ses_h1"],
        timeout_s=0.25,
        stall_timeout_s=0.0,
        progress_interval_s=0.0,
    )
    assert (reached, reason) == (False, "timeout")
    assert client._deltas.closed


def test_a_silent_family_is_still_stalled_and_tool_check_stays_lead_scoped():
    client = _FamilyClient(helper_advances=False, tool_running=True)
    reached, reason = client.wait_idle_detailed(
        "ses_lead",
        helper_ids=["ses_h1"],
        timeout_s=5.0,
        stall_timeout_s=0.0,
        progress_interval_s=0.0,
    )
    assert (reached, reason) == (False, "stalled")
    assert client.tool_running_sids == ["ses_lead"], (
        "only the lead's tool calls decide stalled vs model_silent"
    )


def test_family_wait_returns_idle_when_the_whole_family_is_quiet(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {"data": []},  # jobs (descendants=true)
            {"data": []},  # inbox (lead)
            {"data": {}},  # active (lead)
            {"data": []},  # inbox (helper)
            {"data": {}},  # active (helper)
            {"data": {}},  # final active sweep
        ],
    )
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.0)
    reached, reason = client.wait_idle_detailed(
        "ses_lead", helper_ids=["ses_h1"], timeout_s=5.0, settle_s=0.0
    )
    assert (reached, reason) == (True, "idle")
    assert [c[1] for c in calls] == [
        "http://127.0.0.1:4096/api/experimental/job"
        "?sessionID=ses_lead&descendants=true",
        "http://127.0.0.1:4096/api/session/ses_lead/inbox",
        "http://127.0.0.1:4096/api/session/active",
        "http://127.0.0.1:4096/api/session/ses_h1/inbox",
        "http://127.0.0.1:4096/api/session/active",
        "http://127.0.0.1:4096/api/session/active",
    ]


def test_family_settle_recheck_does_not_return_idle_in_the_in_between_moment():
    class _ScriptedBusy(ServeClient):
        def __init__(self, script: list[bool]) -> None:
            super().__init__("http://fake", poll_interval=0.0)
            self._script = list(script)

        def session_busy(self, session_id) -> bool:  # type: ignore[override]
            return self._script.pop(0) if self._script else False

    client = _ScriptedBusy([False, True, False, False])
    reached, reason = client.wait_idle_detailed(
        "ses_lead", timeout_s=5.0, settle_s=0.001
    )
    assert (reached, reason) == (True, "idle")
    assert client._script == [], (
        "the first not-busy read (False) was followed by a settle read (True), "
        "so the wait did not release during the in-between moment"
    )


def test_a_helper_loop_kill_marker_ends_the_family_wait(tmp_path):
    marker = tmp_path / "loop-kill-ses_h1.json"
    marker.write_text(
        json.dumps(
            {
                "session_id": "ses_h1",
                "timestamp": int(time.time() * 1000),
                "signature": "relay_loop_detected",
            }
        ),
        encoding="utf-8",
    )
    client = _FamilyClient(helper_advances=True)
    reached, reason = client.wait_idle_detailed(
        "ses_lead",
        helper_ids=["ses_h1"],
        timeout_s=30.0,
        loop_kill_marker_dir=str(tmp_path),
        turn_start_ts_ms=int(time.time() * 1000) - 60_000,
    )
    assert (reached, reason) == (False, LOOP_KILL_WAIT_REASON)
    assert not marker.exists(), "the honoured helper marker is consumed"


# ---------------------------------------------------------------------------
# 2.7.0 background shells: running_shell_jobs / cancel_job / shell_pid
# ---------------------------------------------------------------------------


def test_running_shell_jobs_keeps_only_running_shell_kind(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {
                "data": [
                    {
                        "kind": "shell",
                        "id": "j1",
                        "shellID": "sh1",
                        "status": "running",
                    },
                    {
                        "kind": "shell",
                        "id": "j2",
                        "shellID": "sh2",
                        "status": "completed",
                    },
                    {"kind": "subagent", "id": "j3", "status": "running"},
                    "junk",
                ]
            }
        ],
    )
    jobs = ServeClient("http://127.0.0.1:4096").running_shell_jobs("ses_lead")
    assert jobs == [
        {"kind": "shell", "id": "j1", "shellID": "sh1", "status": "running"}
    ]
    assert calls == [
        (
            "GET",
            "http://127.0.0.1:4096/api/experimental/job"
            "?sessionID=ses_lead&descendants=true",
            None,
        )
    ]


def test_cancel_job_posts_quiet_cancel_and_accepts_2xx(monkeypatch):
    seen = {}

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        seen.update(method=method, url=url, body=body)
        return 204

    monkeypatch.setattr("harness.serve_client._http_status", fake_status)
    assert ServeClient("http://127.0.0.1:4096").cancel_job("job_1") is None
    assert seen["method"] == "POST"
    assert seen["body"] is None
    assert seen["url"] == (
        "http://127.0.0.1:4096/api/experimental/job/job_1/cancel?quiet=true"
    )


def test_cancel_job_quiet_false_omits_the_query_and_rejects_non_2xx(monkeypatch):
    seen = {}

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        seen["url"] = url
        return 500

    monkeypatch.setattr("harness.serve_client._http_status", fake_status)
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").cancel_job("job_1", quiet=False)
    assert seen["url"] == ("http://127.0.0.1:4096/api/experimental/job/job_1/cancel")


def test_shell_pid_reads_the_shell_info_pid(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [{"data": {"id": "sh_1", "pid": 4242, "status": "running"}}],
    )
    assert ServeClient("http://127.0.0.1:4096").shell_pid("sh_1") == 4242
    assert calls == [("GET", "http://127.0.0.1:4096/api/shell/sh_1", None)]


def test_shell_output_size_asks_for_the_number_without_the_text(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {"data": {"output": "", "cursor": 4, "size": 4, "truncated": False}},
            {"data": {"output": ""}},
            ServeClientError("GET /api/shell/sh_1/output failed: HTTP Error 404"),
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.shell_output_size("sh_1") == 4
    assert calls[0][:2] == (
        "GET",
        "http://127.0.0.1:4096/api/shell/sh_1/output?cursor=1000000000000",
    )
    assert client.shell_output_size("sh_1") is None
    assert client.shell_output_size("sh_1") is None


def test_shell_pid_is_best_effort_and_never_raises(monkeypatch):
    _fake_json(
        monkeypatch,
        [
            {"data": {"id": "sh_1"}},
            "not a dict",
            ServeClientError("GET /api/shell/sh_1 failed: HTTP Error 404"),
            ServeClientError("GET /api/shell/sh_1 failed: HTTP Error 404"),
        ],
    )
    client = ServeClient("http://127.0.0.1:4096")
    assert client.shell_pid("sh_1") is None
    assert client.shell_pid("sh_1") is None
    assert client.shell_pid("sh_1") is None
    assert client.shell_pid("sh_1") is None

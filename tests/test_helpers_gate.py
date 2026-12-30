"""Unit tests for the opencode helper concurrency gate (``harness/helpers_gate``).

No real opencode binary: the fake serve answers the 2.7.0 doors —
``GET /api/permission/request``, the subagent-job / inbox / active seams
(``children``/``descendants``/``session_busy`` or the ``/api/experimental/job``
and ``/api/session/...`` HTTP routes) — and records each
``POST /api/session/{sid}/permission/{rid}/reply {"decision": "once"}``.
Covers the cap (working + freshly admitted), admitting all when places are
free, repair after a failed reply / dropped connection / failed read, the run
loop stopping on ``stop_event`` and logging one line per distinct failure, and
the thin serve-drive wiring (started before the family wait, stopped in the
finally, helpers-off starts nothing).
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from harness import helpers_gate as helpers_gate_mod
from harness.adapters.challenge import serve as serve_mod
from harness.adapters.challenge.serve import (
    _helpers_cap,
    _start_helper_gate,
    _stop_helper_gate,
)
from harness.helpers_gate import HelperGate, HelperGateError
from harness.helpers_setting import UNLIMITED
from tests._serve_drive_fakes import _FakeCell, _FakeServeClient, _make_runner, _metrics

LEAD = "ses_lead"
JOB_PATH_LEAD_DESC = f"/api/experimental/job?sessionID={LEAD}&descendants=true"


class FakeServe:
    """In-memory opencode 2.7.0 serve: permission queue, jobs, inbox/active."""

    def __init__(self, lead_id: str = LEAD, *, admit_marks_busy: bool = True) -> None:
        self.base_url = "http://fake.invalid"
        self.lead_id = lead_id
        self.asks: list[dict[str, Any]] = []
        self.child_ids: list[str] = []
        self.children_by_session: dict[str, list[str]] = {}
        # Sessions whose OWN status is working (active or non-empty inbox).
        self.busy_sessions: set[str] = set()
        # Sessions whose inbox is non-empty (HTTP fallback inbox door).
        self.inbox_sessions: set[str] = set()
        # Child sessions whose ``subagent`` job has status ``running``.
        self.running_children: set[str] = set()
        # Every reply attempt, in order: (session_id, request_id, body).
        self.replies: list[tuple[str, str, dict[str, Any]]] = []
        self.reply_statuses: list[int] = []
        # Scripted failures (popped one per reply / one per GET path).
        self.reply_status_script: list[int] = []
        self.reply_error_script: list[BaseException] = []
        self.get_error_script: dict[str, list[BaseException]] = {}
        self.get_calls: list[str] = []
        self.admit_marks_busy = admit_marks_busy

    def add_asks(self, count: int) -> None:
        for i in range(count):
            self.asks.append(
                {
                    "id": f"ask-{i}",
                    "sessionID": self.lead_id,
                    "metadata": {"description": f"Part {i}"},
                }
            )

    # ── 2.7.0 seams (what ServeClient exposes) ─────────────────────────────

    def children(self, session_id: str) -> list[str]:
        if session_id in self.children_by_session:
            return list(self.children_by_session[session_id])
        if session_id != self.lead_id:
            return []
        return list(self.child_ids)

    def descendants(self, session_id: str) -> list[str]:
        found: list[str] = []
        seen: set[str] = {session_id}
        queue = [session_id]
        while queue:
            for child in self.children(queue.pop(0)):
                if child in seen:
                    continue
                seen.add(child)
                found.append(child)
                queue.append(child)
        return found

    def session_busy(self, session_id: str) -> bool:
        return session_id in self.busy_sessions

    # ── generic JSON seam (GET /api/... + POST reply) ──────────────────────

    def _jobs(self, session_id: str, *, descendants: bool) -> list[dict[str, Any]]:
        parents = (
            [session_id, *self.descendants(session_id)] if descendants else [session_id]
        )
        jobs: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for parent in parents:
            for child in self.children(parent):
                key = (parent, child)
                if key in seen:
                    continue
                seen.add(key)
                jobs.append(
                    {
                        "kind": "subagent",
                        "id": f"job-{child}",
                        "sessionID": parent,
                        "status": (
                            "running" if child in self.running_children else "completed"
                        ),
                        "childSessionID": child,
                        "agent": "helper",
                        "description": f"Part {child}",
                    }
                )
        return jobs

    def get_json(self, path: str) -> Any:
        self.get_calls.append(path)
        errors = self.get_error_script.get(path)
        if errors:
            raise errors.pop(0)
        if path == "/api/permission/request":
            return {"data": [dict(ask) for ask in self.asks]}
        if path == "/api/session/active":
            return {"data": {sid: {} for sid in self.busy_sessions}}
        parsed = urllib.parse.urlsplit(path)
        if parsed.path == "/api/experimental/job":
            query = urllib.parse.parse_qs(parsed.query)
            sid = query.get("sessionID", [self.lead_id])[0]
            desc = query.get("descendants", ["false"])[0] == "true"
            return {"data": self._jobs(sid, descendants=desc)}
        if parsed.path.startswith("/api/session/") and parsed.path.endswith("/inbox"):
            sid = parsed.path[len("/api/session/") : -len("/inbox")]
            return {"data": [{"text": "wake"}] if sid in self.inbox_sessions else []}
        raise AssertionError(f"unexpected GET {path}")

    def post_json(self, path: str, body: dict[str, Any]) -> int:
        parts = urllib.parse.urlsplit(path).path.strip("/").split("/")
        # api/session/<sid>/permission/<rid>/reply
        assert (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "session"
            and parts[3] == "permission"
            and parts[5] == "reply"
        ), path
        session_id = urllib.parse.unquote(parts[2])
        request_id = urllib.parse.unquote(parts[4])
        self.replies.append((session_id, request_id, dict(body)))
        if self.reply_error_script:
            raise self.reply_error_script.pop(0)
        status = self.reply_status_script.pop(0) if self.reply_status_script else 204
        self.reply_statuses.append(status)
        if status != 204:
            return status
        self.asks = [ask for ask in self.asks if ask.get("id") != request_id]
        if self.admit_marks_busy:
            child_id = f"child-{request_id}"
            self.child_ids.append(child_id)
            self.busy_sessions.add(child_id)
        return status


def _wait_until(predicate, timeout_s: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


# ── one round: the cap ──────────────────────────────────────────────────────


def test_admit_ready_admits_up_to_the_cap_and_never_beyond() -> None:
    fake = FakeServe()
    fake.add_asks(5)
    gate = HelperGate(fake, 2, LEAD)

    first = gate.admit_ready()

    assert first == {"pending": 5, "admitted": 2, "working": 0, "cap": 2}
    assert [(sid, rid) for sid, rid, _ in fake.replies] == [
        (LEAD, "ask-0"),
        (LEAD, "ask-1"),
    ]
    assert all(body == {"decision": "once"} for _, _, body in fake.replies)
    assert [ask["id"] for ask in fake.asks] == ["ask-2", "ask-3", "ask-4"]

    # The two admitted helpers are now busy in the session/job view: no places.
    second = gate.admit_ready()

    assert second == {"pending": 3, "admitted": 0, "working": 2, "cap": 2}
    assert len(fake.replies) == 2


def test_fresh_admissions_occupy_places_before_status_catches_up() -> None:
    fake = FakeServe(admit_marks_busy=False)  # opencode has not shown them busy
    fake.add_asks(5)
    gate = HelperGate(fake, 2, LEAD)

    assert gate.admit_ready()["admitted"] == 2
    second = gate.admit_ready()

    assert second["working"] == 0, "status has not caught up yet"
    assert second["admitted"] == 0, "fresh admissions still hold the places"
    assert len(fake.replies) == 2


def test_admit_ready_admits_all_when_places_are_free() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.add_asks(3)
    gate = HelperGate(fake, 3, LEAD)

    summary = gate.admit_ready()

    assert summary == {"pending": 3, "admitted": 3, "working": 0, "cap": 3}
    assert [rid for _, rid, _ in fake.replies] == ["ask-0", "ask-1", "ask-2"]
    assert fake.asks == []


def test_unlimited_admits_everybody_at_once_and_counts_nobody() -> None:
    fake = FakeServe()
    fake.child_ids = [f"busy-{i}" for i in range(9)]
    fake.busy_sessions = set(fake.child_ids)
    fake.running_children = set(fake.child_ids)
    fake.add_asks(12)
    logs: list[str] = []
    gate = HelperGate(fake, UNLIMITED, LEAD, log=logs.append)

    summary = gate.admit_ready()

    assert summary == {
        "pending": 12,
        "admitted": 12,
        "working": None,
        "cap": "unlimited",
    }
    assert [rid for _, rid, _ in fake.replies] == [f"ask-{i}" for i in range(12)]
    # With many helpers, asking after each of them twenty times a second would be the
    # work. Nobody needs the number, so nobody is asked.
    assert fake.get_calls == ["/api/permission/request"]
    assert "cap=unlimited" in logs[0] and "working=" not in logs[0]
    # An answered ask that lingers in the queue isn't answered twice.
    assert gate.admit_ready()["admitted"] == 0


def test_working_counts_busy_and_running_job_children_only() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-busy", "c-running", "c-idle"]
    fake.busy_sessions = {"c-busy"}
    fake.running_children = {"c-running"}
    fake.add_asks(2)
    gate = HelperGate(fake, 3, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 2
    assert summary["admitted"] == 1, "one free place admits exactly one helper"
    assert [rid for _, rid, _ in fake.replies] == ["ask-0"]


def test_working_counts_busy_descendants_at_every_level() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-level-1"]
    fake.children_by_session["c-level-1"] = ["c-level-2"]
    fake.busy_sessions = {"c-level-1", "c-level-2"}
    fake.add_asks(2)
    gate = HelperGate(fake, 3, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 2, "helpers at every level count toward the cap"
    assert summary["admitted"] == 1
    assert [rid for _, rid, _ in fake.replies] == ["ask-0"]


def test_helper_waiting_for_its_own_helpers_takes_no_slot() -> None:
    # As opencode 2.7.0 shows it (measured 2026-12-30): the parent's session is over,
    # and its job runs on until its helper is done.
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-parent"]
    fake.children_by_session["c-parent"] = ["c-waiting"]
    fake.busy_sessions = {"c-waiting"}
    fake.running_children = {"c-parent", "c-waiting"}
    fake.add_asks(2)
    gate = HelperGate(fake, 2, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 1, "waiting parent takes no slot"
    assert summary["admitted"] == 1
    assert [rid for _, rid, _ in fake.replies] == ["ask-0"]


def test_helpers_that_wait_for_a_place_never_take_the_places() -> None:
    """Three orchestrators, three places, each asks for a helper: all three stood still."""
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["o-1", "o-2", "o-3"]
    # While its ask is open, a helper's session is active and its job runs.
    fake.busy_sessions = fake.running_children = set(fake.child_ids)
    fake.asks = [{"id": f"a-{o}", "sessionID": o} for o in fake.child_ids]

    summary = HelperGate(fake, 3, LEAD).admit_ready()

    assert summary["working"] == 0
    assert [who for who, _, _ in fake.replies] == ["o-1", "o-2", "o-3"]


def test_a_helper_that_goes_on_beside_its_own_helpers_counts() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-parent"]
    fake.children_by_session["c-parent"] = ["c-child"]
    fake.busy_sessions = fake.running_children = {"c-parent", "c-child"}
    fake.add_asks(1)
    assert HelperGate(fake, 2, LEAD).admit_ready()["working"] == 2
    assert fake.replies == []


def test_a_drained_queue_never_exceeds_the_cap() -> None:
    fake = FakeServe(admit_marks_busy=True)
    fake.add_asks(5)
    gate = HelperGate(fake, 2, LEAD, fresh_window_s=0.05)
    max_busy = 0

    while fake.asks:
        gate.admit_ready()
        busy = [
            child_id
            for child_id in fake.descendants(LEAD)
            if fake.session_busy(child_id)
        ]
        max_busy = max(max_busy, len(busy))
        assert len(busy) <= 2, "gate admitted past the cap"
        if busy:
            fake.busy_sessions.discard(busy[0])
            fake.running_children.discard(busy[0])
        time.sleep(0.06)  # let the freshly-admitted window expire

    assert max_busy == 2
    assert [rid for _, rid, _ in fake.replies] == [
        "ask-0",
        "ask-1",
        "ask-2",
        "ask-3",
        "ask-4",
    ]


def test_lead_is_learned_from_the_ask_when_not_given() -> None:
    fake = FakeServe()
    fake.add_asks(1)
    gate = HelperGate(fake, 1)  # two-argument form: lead from ask sessionID

    summary = gate.admit_ready()

    assert summary["admitted"] == 1
    assert fake.asks == []


def test_admit_ready_logs_the_admitted_helper_description() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.add_asks(1)
    logs: list[str] = []
    gate = HelperGate(fake, 1, LEAD, log=logs.append)

    gate.admit_ready()

    assert any("admitted helper id=ask-0" in line for line in logs)
    assert any("Part 0" in line for line in logs)


def test_gate_requires_a_positive_whole_cap_or_unlimited() -> None:
    for bad in (0, -1, True, "2", 2.0, None, "off"):  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            HelperGate(FakeServe(), bad, LEAD)


# ── the dedicated 2.7.0 seams are preferred ────────────────────────────────


def test_gate_prefers_the_dedicated_270_seams_over_generic_json() -> None:
    class SeamOnly:
        base_url = "http://fake.invalid"

        def __init__(self) -> None:
            self.asks = [
                {
                    "id": "ask-0",
                    "sessionID": LEAD,
                    "metadata": {"description": "Part 0"},
                }
            ]
            self.replies: list[tuple[str, str, str]] = []

        def permission_requests(self) -> list[dict[str, Any]]:
            return [dict(ask) for ask in self.asks]

        def reply_permission(
            self, session_id: str, request_id: str, decision: str = "once"
        ) -> None:
            self.replies.append((session_id, request_id, decision))
            self.asks = [a for a in self.asks if a["id"] != request_id]

        def descendants(self, session_id: str) -> list[str]:
            return ["c-busy"]

        def session_busy(self, session_id: str) -> bool:
            return session_id == "c-busy"

        def get_json(self, path: str) -> Any:
            if path.startswith("/api/experimental/job?"):
                return {"data": []}  # no running subagent job; busy comes from the seam
            raise AssertionError(f"generic get_json must not be used: {path}")

        def post_json(self, path: str, body: dict[str, Any]) -> Any:
            raise AssertionError(f"generic post_json must not be used: {path}")

    seam = SeamOnly()
    gate = HelperGate(seam, 2, LEAD)

    summary = gate.admit_ready()

    assert summary == {"pending": 1, "admitted": 1, "working": 1, "cap": 2}
    assert seam.replies == [(LEAD, "ask-0", "once")]


# ── the base_url HTTP seam is monkeypatchable ──────────────────────────────


def test_gate_drives_a_plain_base_url_client_through_the_module_seam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeServe()
    fake.add_asks(1)
    calls: list[str] = []

    def fake_get(url: str, timeout: float) -> Any:
        calls.append(f"GET {url}")
        return fake.get_json(url[len("http://fake.invalid") :])

    def fake_post(url: str, body: dict[str, Any], timeout: float) -> int:
        calls.append(f"POST {url}")
        return fake.post_json(url[len("http://fake.invalid") :], body)

    monkeypatch.setattr(helpers_gate_mod, "_http_get_json", fake_get)
    monkeypatch.setattr(helpers_gate_mod, "_http_post_status", fake_post)

    class PlainServeClient:
        base_url = "http://fake.invalid/"
        poll_interval = 0.0

        def children(self, session_id: str) -> list[str]:
            return list(fake.child_ids)

    gate = HelperGate(PlainServeClient(), 1, LEAD)
    summary = gate.admit_ready()

    assert summary == {"pending": 1, "admitted": 1, "working": 0, "cap": 1}
    assert calls == [
        "GET http://fake.invalid/api/permission/request",
        f"GET http://fake.invalid{JOB_PATH_LEAD_DESC}",
        f"POST http://fake.invalid/api/session/{LEAD}/permission/ask-0/reply",
    ]
    assert fake.replies == [(LEAD, "ask-0", {"decision": "once"})]


def test_plain_base_url_fallback_reads_270_jobs_inbox_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-job", "c-inbox", "c-active", "c-idle"]
    fake.running_children = {"c-job"}
    fake.inbox_sessions = {"c-inbox"}
    fake.busy_sessions = {"c-active"}  # active session map only
    fake.add_asks(1)
    calls: list[str] = []

    def fake_get(url: str, timeout: float) -> Any:
        calls.append(f"GET {url}")
        return fake.get_json(url[len("http://fake.invalid") :])

    def fake_post(url: str, body: dict[str, Any], timeout: float) -> int:
        calls.append(f"POST {url}")
        return fake.post_json(url[len("http://fake.invalid") :], body)

    monkeypatch.setattr(helpers_gate_mod, "_http_get_json", fake_get)
    monkeypatch.setattr(helpers_gate_mod, "_http_post_status", fake_post)

    class PlainServeClient:
        base_url = "http://fake.invalid/"
        poll_interval = 0.0

    gate = HelperGate(PlainServeClient(), 5, LEAD)
    summary = gate.admit_ready()

    assert summary["working"] == 3
    assert summary["admitted"] == 1
    assert calls[:2] == [
        "GET http://fake.invalid/api/permission/request",
        f"GET http://fake.invalid/api/experimental/job?sessionID={LEAD}&descendants=false",
    ]
    assert f"GET http://fake.invalid{JOB_PATH_LEAD_DESC}" in calls
    assert any("/api/session/c-inbox/inbox" in c for c in calls)
    assert "GET http://fake.invalid/api/session/active" in calls
    # Every door is an opencode 2.7.0 /api/... route: none of the old
    # pre-/api doors can have been used.
    assert all(
        c.startswith(("GET http://fake.invalid/api/", "POST http://fake.invalid/api/"))
        for c in calls
    )


# ── repair: failed replies / dropped connections / failed reads ────────────


def test_gate_repairs_after_a_non_2xx_reply() -> None:
    fake = FakeServe()
    fake.add_asks(1)
    fake.reply_status_script = [503]
    gate = HelperGate(fake, 1, LEAD)

    with pytest.raises(HelperGateError):
        gate.admit_ready()
    assert [ask["id"] for ask in fake.asks] == ["ask-0"], "failed reply left it queued"

    summary = gate.admit_ready()

    assert summary["admitted"] == 1
    assert fake.asks == []
    assert [rid for _, rid, _ in fake.replies] == ["ask-0", "ask-0"]


def test_gate_repairs_after_a_connection_drop() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.add_asks(2)
    fake.reply_error_script = [ConnectionResetError("connection dropped")]
    gate = HelperGate(fake, 2, LEAD)

    with pytest.raises(ConnectionResetError):
        gate.admit_ready()
    assert len(fake.asks) == 2

    summary = gate.admit_ready()

    assert summary == {"pending": 2, "admitted": 2, "working": 0, "cap": 2}
    assert fake.asks == []


def test_gate_repairs_after_a_failed_read() -> None:
    fake = FakeServe()
    fake.add_asks(1)
    fake.get_error_script[JOB_PATH_LEAD_DESC] = [ConnectionResetError("dropped")]
    gate = HelperGate(fake, 1, LEAD)

    with pytest.raises(ConnectionResetError):
        gate.admit_ready()
    assert fake.asks != [], "nobody admitted while the status read failed"

    assert gate.admit_ready()["admitted"] == 1
    assert fake.asks == []


# ── the run loop ────────────────────────────────────────────────────────────


def test_run_loop_stops_on_stop_event() -> None:
    fake = FakeServe()
    fake.add_asks(1)
    gate = HelperGate(fake, 1, LEAD)
    stop = threading.Event()
    thread = threading.Thread(target=gate.run, args=(stop, 0.005), daemon=True)

    thread.start()
    try:
        assert _wait_until(lambda: bool(fake.replies))
    finally:
        stop.set()
        thread.join(timeout=2.0)

    assert fake.replies == [(LEAD, "ask-0", {"decision": "once"})]
    assert not thread.is_alive()


def test_run_loop_logs_each_distinct_failure_once_and_recovers() -> None:
    fake = FakeServe()
    fake.add_asks(1)
    fake.reply_error_script = [
        ConnectionResetError("connection dropped"),
        ConnectionResetError("connection dropped"),
    ]
    logs: list[str] = []
    gate = HelperGate(fake, 1, LEAD, log=logs.append)
    stop = threading.Event()
    thread = threading.Thread(target=gate.run, args=(stop, 0.005), daemon=True)

    thread.start()
    try:
        assert _wait_until(lambda: fake.asks == []), "gate never recovered"
    finally:
        stop.set()
        thread.join(timeout=2.0)

    assert not thread.is_alive()
    failures = [line for line in logs if "transient failure" in line]
    assert len(failures) == 1, failures
    assert any("recovered" in line for line in logs), logs
    assert any("admitted helper id=ask-0" in line for line in logs), logs
    assert fake.replies == [
        (LEAD, "ask-0", {"decision": "once"}),
        (LEAD, "ask-0", {"decision": "once"}),
        (LEAD, "ask-0", {"decision": "once"}),
    ]


def test_run_loop_never_crashes_on_a_malformed_permission_payload() -> None:
    class Malformed(FakeServe):
        def get_json(self, path: str) -> Any:
            if path == "/api/permission/request":
                return {"data": {"not": "a list"}}
            return super().get_json(path)

    logs: list[str] = []
    gate = HelperGate(Malformed(), 1, LEAD, log=logs.append)
    stop = threading.Event()
    thread = threading.Thread(target=gate.run, args=(stop, 0.005), daemon=True)

    thread.start()
    try:
        assert _wait_until(lambda: bool(logs))
    finally:
        stop.set()
        thread.join(timeout=2.0)

    assert not thread.is_alive()
    assert len([line for line in logs if "transient failure" in line]) == 1, logs


# ── serve-drive wiring ──────────────────────────────────────────────────────


def test_helpers_cap_accepts_only_a_positive_whole_number_or_unlimited() -> None:
    class Runner:
        pass

    runner = Runner()
    assert _helpers_cap(runner) is None
    for bad in (None, 0, -1, True, False, "2", 2.0):
        runner._helpers = bad
        assert _helpers_cap(runner) is None
    for good in (2, UNLIMITED):
        runner._helpers = good
        assert _helpers_cap(runner) == good


def test_start_helper_gate_returns_none_when_helpers_are_off() -> None:
    class Runner:
        _helpers = None

        def _progress(self, message: str) -> None:
            pass

    handle = _start_helper_gate(
        Runner(), FakeServe(), LEAD, run_label="cell-g", phase="initial-chunk-1"
    )
    assert handle is None


@pytest.mark.parametrize(
    ("helpers", "answered"), [(1, ["ask-0"]), (UNLIMITED, ["ask-0", "ask-1"])]
)
def test_start_helper_gate_starts_an_daemon_that_answers_and_stops(
    helpers: int | str, answered: list[str]
) -> None:
    class Runner:
        _helpers = helpers

        def __init__(self) -> None:
            self.lines: list[str] = []

        def _progress(self, message: str) -> None:
            self.lines.append(message)

    runner = Runner()
    fake = FakeServe()
    fake.add_asks(2)
    handle = _start_helper_gate(
        runner, fake, LEAD, run_label="cell-g", phase="initial-chunk-1"
    )
    assert handle is not None
    stop_event, thread = handle
    try:
        assert thread.daemon is True
        assert _wait_until(lambda: len(fake.replies) == len(answered))
        assert [rid for _, rid, _ in fake.replies] == answered
        assert any("step=helper-gate" in line for line in runner.lines)
    finally:
        _stop_helper_gate(handle)

    assert stop_event.is_set()
    assert not thread.is_alive()


class _GateAwareServeClient(_FakeServeClient):
    """A drive fake that also speaks the gate's 2.7.0 permission queue."""

    def __init__(self) -> None:
        super().__init__()
        self.permission_asks: list[dict[str, Any]] = []
        self.permission_replies: list[str] = []
        self.answered = threading.Event()

    def get_json(self, path: str) -> Any:
        if path == "/api/permission/request":
            return {"data": [dict(ask) for ask in self.permission_asks]}
        if path.startswith("/api/experimental/job?"):
            return {"data": []}
        raise AssertionError(path)

    def post_json(self, path: str, body: dict[str, Any]) -> int:
        parts = urllib.parse.urlsplit(path).path.strip("/").split("/")
        assert (
            len(parts) == 6
            and parts[0] == "api"
            and parts[1] == "session"
            and parts[3] == "permission"
            and parts[5] == "reply"
        ), path
        assert body == {"decision": "once"}
        request_id = urllib.parse.unquote(parts[4])
        self.permission_replies.append(request_id)
        self.permission_asks = [
            ask for ask in self.permission_asks if ask["id"] != request_id
        ]
        child_id = f"child-{request_id}"
        self.children_ids.append(child_id)
        self.busy_sessions.add(child_id)
        self.messages_by_session[child_id] = [
            {
                "type": "assistant",
                "finish": "stop",
                "content": [],
                "tokens": {
                    "input": 0,
                    "output": 0,
                    "reasoning": 0,
                    "cache": {"read": 0, "write": 0},
                },
            }
        ]
        self.answered.set()
        return 204

    def wait_idle_detailed(self, session_id: str, **kwargs: Any) -> tuple[bool, str]:
        # Let the gate thread answer an ask while the family wait is in flight.
        self.answered.wait(timeout=2.0)
        result = super().wait_idle_detailed(session_id, **kwargs)
        # The admitted helper has finished by the time the family wait returns
        # idle: the drive's continuous discovery reads the tree again before
        # settling, and a helper left in busy_sessions forever would keep the
        # family alive for the rest of the drive. The gate's fresh window still
        # holds the slot, so the queued ask stays pending.
        self.busy_sessions.clear()
        return result


def _run_drive(runner: Any, client: Any) -> Any:
    return runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id=LEAD,
        prompt="build the game",
        run_label="cell-g",
        phase="initial-chunk-1",
    )


def test_drive_runs_the_gate_during_the_wait_and_stops_it_in_the_finally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _make_runner(tmp_path)
    runner._helpers = 1
    progress: list[str] = []
    monkeypatch.setattr(runner, "_progress", progress.append)

    client = _GateAwareServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.permission_asks = [
        {"id": "ask-0", "sessionID": LEAD, "metadata": {"description": "Part 0"}},
        {"id": "ask-1", "sessionID": LEAD, "metadata": {"description": "Part 1"}},
    ]
    handles: list[Any] = []
    real_stop = serve_mod._stop_helper_gate

    def capture(handle: Any) -> None:
        handles.append(handle)
        real_stop(handle)

    monkeypatch.setattr(serve_mod, "_stop_helper_gate", capture)

    stats = _run_drive(runner, client)

    assert stats.exit_code == 0
    assert client.permission_replies == ["ask-0"], "cap 1 admits one helper at a time"
    assert [ask["id"] for ask in client.permission_asks] == ["ask-1"]
    assert len(handles) == 1 and handles[0] is not None
    stop_event, thread = handles[0]
    assert stop_event.is_set()
    assert not thread.is_alive()
    assert any(
        "step=helper-gate" in line and "admitted helper id=ask-0" in line
        for line in progress
    )
    assert not any(
        t.name == "helper-gate" and t.is_alive() for t in threading.enumerate()
    )


def test_drive_with_helpers_off_starts_no_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _make_runner(tmp_path)  # _helpers is None = helpers off
    progress: list[str] = []
    monkeypatch.setattr(runner, "_progress", progress.append)

    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    started: list[Any] = []
    real_start = serve_mod._start_helper_gate

    def capture(*args: Any, **kwargs: Any) -> Any:
        handle = real_start(*args, **kwargs)
        started.append(handle)
        return handle

    monkeypatch.setattr(serve_mod, "_start_helper_gate", capture)

    stats = _run_drive(runner, client)

    assert stats.exit_code == 0
    assert started == [None], "helpers off: the gate starter must return None"
    assert not any("helper-gate" in line for line in progress)
    assert not any(
        t.name == "helper-gate" and t.is_alive() for t in threading.enumerate()
    )

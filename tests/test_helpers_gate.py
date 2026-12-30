"""Unit tests for the opencode helper concurrency gate (``harness/helpers_gate``).

No real opencode binary: the fake serve answers ``GET /permission``,
``GET /session/status``, ``GET /session/{lead}/children`` and records each
``POST /permission/{id}/reply``. Covers the cap (working + freshly admitted),
admitting all when places are free, repair after a failed reply / dropped
connection / failed read, the run loop stopping on ``stop_event`` and logging
one line per distinct failure, and the thin serve-drive wiring (started before
the family wait, stopped in the finally, helpers-off starts nothing).
"""

from __future__ import annotations

import threading
import time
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
from tests._serve_drive_fakes import _FakeCell, _FakeServeClient, _make_runner, _metrics

LEAD = "ses_lead"


class FakeServe:
    """In-memory opencode serve: permission queue, status, children, replies."""

    def __init__(self, lead_id: str = LEAD, *, admit_marks_busy: bool = True) -> None:
        self.base_url = "http://fake.invalid"
        self.lead_id = lead_id
        self.asks: list[dict[str, Any]] = []
        self.child_ids: list[str] = []
        self.children_by_session: dict[str, list[str]] = {}
        self.status: dict[str, dict[str, Any]] = {}
        # Every reply attempt, in order: (ask_id, body).
        self.replies: list[tuple[str, dict[str, Any]]] = []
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

    def get_json(self, path: str) -> Any:
        self.get_calls.append(path)
        errors = self.get_error_script.get(path)
        if errors:
            raise errors.pop(0)
        if path == "/permission":
            return [dict(ask) for ask in self.asks]
        if path == "/session/status":
            return {sid: dict(state) for sid, state in self.status.items()}
        if path.startswith("/session/") and path.endswith("/children"):
            sid = path[len("/session/") : -len("/children")]
            if sid in self.children_by_session:
                return [{"id": c} for c in self.children_by_session[sid]]
            if sid != self.lead_id:
                return []
            return [{"id": child_id} for child_id in self.child_ids]
        raise AssertionError(f"unexpected GET {path}")

    def post_json(self, path: str, body: dict[str, Any]) -> int:
        assert path.startswith("/permission/") and path.endswith("/reply"), path
        ask_id = path[len("/permission/") : -len("/reply")]
        self.replies.append((ask_id, dict(body)))
        if self.reply_error_script:
            raise self.reply_error_script.pop(0)
        status = self.reply_status_script.pop(0) if self.reply_status_script else 200
        self.reply_statuses.append(status)
        if not (200 <= status < 300):
            return status
        self.asks = [ask for ask in self.asks if ask.get("id") != ask_id]
        if self.admit_marks_busy:
            child_id = f"child-{ask_id}"
            self.child_ids.append(child_id)
            self.status[child_id] = {"type": "busy"}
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
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0", "ask-1"]
    assert all(body == {"reply": "once"} for _, body in fake.replies)
    assert [ask["id"] for ask in fake.asks] == ["ask-2", "ask-3", "ask-4"]

    # The two admitted helpers are now busy in /session/status: no more places.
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
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0", "ask-1", "ask-2"]
    assert fake.asks == []


def test_working_counts_busy_and_retry_children_only() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-busy", "c-retry", "c-idle"]
    fake.status = {
        "c-busy": {"type": "busy"},
        "c-retry": {"type": "retry"},
        "c-idle": {"type": "idle"},
    }
    fake.add_asks(2)
    gate = HelperGate(fake, 3, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 2
    assert summary["admitted"] == 1, "one free place admits exactly one helper"
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0"]


def test_working_counts_busy_descendants_at_every_level() -> None:
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-level-1"]
    fake.children_by_session["c-level-1"] = ["c-level-2"]
    fake.status = {
        "c-level-1": {"type": "busy"},
        "c-level-2": {"type": "busy"},
    }
    fake.add_asks(2)
    gate = HelperGate(fake, 3, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 2, "helpers at every level count toward the cap"
    assert summary["admitted"] == 1
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0"]


def test_helper_waiting_for_its_own_helpers_takes_no_slot() -> None:
    # The parent helper is only waiting on its child (not busy/retry); it must
    # not hold a place, so cap 2 admits the child and one queued ask.
    fake = FakeServe(admit_marks_busy=False)
    fake.child_ids = ["c-parent"]
    fake.children_by_session["c-parent"] = ["c-waiting"]
    fake.status = {
        "c-parent": {"type": "idle"},
        "c-waiting": {"type": "busy"},
    }
    fake.add_asks(2)
    gate = HelperGate(fake, 2, LEAD)

    summary = gate.admit_ready()

    assert summary["working"] == 1, "waiting parent takes no slot"
    assert summary["admitted"] == 1
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0"]


def test_a_drained_queue_never_exceeds_the_cap() -> None:
    fake = FakeServe(admit_marks_busy=True)
    fake.add_asks(5)
    gate = HelperGate(fake, 2, LEAD, fresh_window_s=0.05)
    max_busy = 0

    while fake.asks:
        gate.admit_ready()
        busy = [
            child_id
            for child_id, state in fake.status.items()
            if state.get("type") in ("busy", "retry")
        ]
        max_busy = max(max_busy, len(busy))
        assert len(busy) <= 2, "gate admitted past the cap"
        if busy:
            fake.status[busy[0]] = {"type": "idle"}
        time.sleep(0.06)  # let the freshly-admitted window expire

    assert max_busy == 2
    assert [ask_id for ask_id, _ in fake.replies] == [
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


def test_gate_requires_a_positive_whole_cap() -> None:
    for bad in (0, -1, True, "2", 2.0):  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            HelperGate(FakeServe(), bad, LEAD)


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
        "GET http://fake.invalid/permission",
        "GET http://fake.invalid/session/status",
        "POST http://fake.invalid/permission/ask-0/reply",
    ]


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
    assert [ask_id for ask_id, _ in fake.replies] == ["ask-0", "ask-0"]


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
    fake.get_error_script["/session/status"] = [ConnectionResetError("dropped")]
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

    assert fake.replies == [("ask-0", {"reply": "once"})]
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
        ("ask-0", {"reply": "once"}),
        ("ask-0", {"reply": "once"}),
        ("ask-0", {"reply": "once"}),
    ]


def test_run_loop_never_crashes_on_a_malformed_permission_payload() -> None:
    class Malformed(FakeServe):
        def get_json(self, path: str) -> Any:
            if path == "/permission":
                return {"not": "a list"}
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


def test_helpers_cap_accepts_only_a_positive_whole_number() -> None:
    class Runner:
        pass

    runner = Runner()
    assert _helpers_cap(runner) is None
    for bad in (None, 0, -1, True, False, "2", 2.0):
        runner._helpers = bad
        assert _helpers_cap(runner) is None
    runner._helpers = 2
    assert _helpers_cap(runner) == 2


def test_start_helper_gate_returns_none_when_helpers_are_off() -> None:
    class Runner:
        _helpers = None

        def _progress(self, message: str) -> None:
            pass

    handle = _start_helper_gate(
        Runner(), FakeServe(), LEAD, run_label="cell-g", phase="initial-chunk-1"
    )
    assert handle is None


def test_start_helper_gate_starts_an_daemon_that_answers_and_stops() -> None:
    class Runner:
        _helpers = 1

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
        assert _wait_until(lambda: bool(fake.replies))
        assert [ask_id for ask_id, _ in fake.replies] == ["ask-0"]
        assert any("step=helper-gate" in line for line in runner.lines)
    finally:
        _stop_helper_gate(handle)

    assert stop_event.is_set()
    assert not thread.is_alive()


class _GateAwareServeClient(_FakeServeClient):
    """A drive fake that also speaks the gate's /permission seam."""

    def __init__(self) -> None:
        super().__init__()
        self.permission_asks: list[dict[str, Any]] = []
        self.permission_replies: list[str] = []
        self.answered = threading.Event()

    def get_json(self, path: str) -> Any:
        if path == "/permission":
            return [dict(ask) for ask in self.permission_asks]
        if path == "/session/status":
            return {sid: {"type": "busy"} for sid in self.busy_sessions}
        raise AssertionError(path)

    def post_json(self, path: str, body: dict[str, Any]) -> int:
        assert body == {"reply": "once"}
        ask_id = path[len("/permission/") : -len("/reply")]
        self.permission_replies.append(ask_id)
        self.permission_asks = [
            ask for ask in self.permission_asks if ask["id"] != ask_id
        ]
        child_id = f"child-{ask_id}"
        self.children_ids.append(child_id)
        self.busy_sessions.add(child_id)
        self.messages_by_session[child_id] = [
            {"info": {"role": "assistant", "finish": "stop"}, "parts": []}
        ]
        self.answered.set()
        return 200

    def wait_idle_detailed(self, session_id: str, **kwargs: Any) -> tuple[bool, str]:
        # Let the gate thread answer an ask while the family wait is in flight.
        self.answered.wait(timeout=2.0)
        return super().wait_idle_detailed(session_id, **kwargs)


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

"""Helpers carried through the real serve drive (RESEARCH-HELPERS E steps 2/4/6).

Covers the family wait (``helper_ids`` handed to ``wait_idle_detailed``), the
family abort (each helper, then the lead, then a bounded family_busy wait), the
``helper`` live records + heartbeat ``lead_waiting`` flag, the combined helper
token number on ``turn.tokens``, and the helpers-off drive keeping its old
shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from harness.adapters.challenge.serve import (
    _discover_helper_ids,
    _emit_helper_records,
    _helpers_turn_metrics,
    _merge_helper_ids,
    _wait_family_quiet,
)
from harness.live_stream import LiveStream
from harness.serve_client import REASON_PROVIDER_UNAVAILABLE, ServeClientError
from tests._serve_drive_fakes import _FakeCell, _FakeServeClient, _make_runner, _metrics

LEAD = "ses_lead"


class _StatementStub:
    def __init__(self, *, stop_one_helper: bool) -> None:
        self.stop_one_helper = stop_one_helper


class _AbortHarness:
    """A harness adapter's per-helper stop seam (opencode/Hermes/Pi shaped).

    ``stop_helper`` mirrors opencode's adapter: it stops ONLY the helper's own
    session through the drive client. A harness whose ``stop_one_helper`` is
    False (Pi: the subagent tool aborts all children together) raises
    ``NotImplementedError`` exactly as ``PiHarness.stop_helper`` does and must
    never be called.
    """

    def __init__(
        self,
        client: Any,
        *,
        stop_one_helper: bool,
        failures: dict[str, Exception] | None = None,
    ) -> None:
        self._client = client
        self.statement = _StatementStub(stop_one_helper=stop_one_helper)
        self.failures = dict(failures or {})
        self.stopped_helpers: list[tuple[str, str]] = []

    def self_compactions(self, session: str) -> list:
        return []

    def helpers(self, session: str) -> list:
        return []

    def stop_helper(self, session: str, id: str) -> None:
        self.stopped_helpers.append((session, id))
        if not self.statement.stop_one_helper:
            raise NotImplementedError("joined harness cannot stop one helper alone")
        exc = self.failures.pop(id, None)
        if exc is not None:
            raise exc
        self._client.abort(id)


class _HeartbeatStub:
    def __init__(self) -> None:
        self.lead_waiting_calls: list[bool | None] = []

    def set_phase(self, *args: Any, **kwargs: Any) -> None:
        pass

    def set_lead_waiting(self, value: bool | None) -> None:
        self.lead_waiting_calls.append(value)


def _records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _subagent_job(
    child_id: str,
    *,
    description: str,
    status: str,
    agent: str = "general",
    start: int = 1_700_000_000_000,
) -> dict[str, Any]:
    """A 2.7.0 subagent job, the lead's record of one helper."""
    return {
        "kind": "subagent",
        "id": f"job-{child_id}",
        "sessionID": LEAD,
        "status": status,
        "childSessionID": child_id,
        "agent": agent,
        "description": description,
        "time": {"started": start},
    }


def _finished_child() -> list[dict[str, Any]]:
    return [
        {
            "type": "assistant",
            "finish": "stop",
            "content": [],
            "tokens": {},
        }
    ]


def _run(runner, client, session_id: str = LEAD, *, harness: Any = None):
    return runner._run_serve(
        active_cell=_FakeCell(),
        client=client,
        harness=harness,
        session_id=session_id,
        prompt="build the game",
        run_label="cell-h",
        phase="initial-chunk-1",
    )


# ── 1. family wait ──────────────────────────────────────────────────────────
def test_drive_passes_helper_ids_to_the_family_wait(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1", "ses_h2"]
    client.messages_by_session["ses_h1"] = _finished_child()
    client.messages_by_session["ses_h2"] = _finished_child()

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert LEAD in client.children_calls
    assert client.helper_ids_seen == ["ses_h1", "ses_h2"], (
        "the waiter must be told about the lead's helpers so idle is strict "
        "and a waiting lead is never stalled"
    )


def test_a_helper_starting_mid_wait_is_tracked_by_the_family_wait(
    tmp_path: Path,
) -> None:
    """Helpers are detached and start AFTER the prompt: the wait re-discovers
    the tree so a helper that appears during the family wait is tracked."""

    class _LateHelperClient(_FakeServeClient):
        def __init__(self) -> None:
            super().__init__()
            self.late_id = "ses_late"
            self.started = False
            self.wait_helper_ids: list[list[str] | None] = []

        def wait_idle_detailed(self, session_id, *, helper_ids=None, **kwargs):
            self.wait_helper_ids.append(
                None if helper_ids is None else list(helper_ids)
            )
            result = super().wait_idle_detailed(
                session_id, helper_ids=helper_ids, **kwargs
            )
            if not self.started:
                self.started = True
                self.children_ids = [self.late_id]
                self.messages_by_session[self.late_id] = _finished_child()
            return result

    runner = _make_runner(tmp_path)
    client = _LateHelperClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.wait_script = [(True, "idle"), (True, "idle")]
    # The lead reads idle while the late helper is still at work: the settle
    # re-busies the family, then the wait is re-entered WITH the helper id.
    client.family_busy_script = [True]

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert client.wait_helper_ids == [[], ["ses_late"]], (
        "the first wait saw no helpers; the re-entered wait is armed with the "
        "helper discovered mid-wait"
    )
    assert (LEAD, ["ses_late"]) in client.family_busy_calls
    assert len(client.sent_prompts) == 1, "a late helper must not re-send the prompt"
    assert client.call_sequence.count("wait_idle_detailed") == 2


def test_merge_helper_ids_never_forgets_a_known_helper() -> None:
    assert _merge_helper_ids(["ses_h1"], []) == ["ses_h1"], (
        "a failed discovery read must never drop an id already seen"
    )
    assert _merge_helper_ids(["ses_h1"], ["ses_h1", "ses_h2"]) == [
        "ses_h1",
        "ses_h2",
    ]


def test_discover_helper_ids_swallows_a_failed_read() -> None:
    class Boom:
        def descendants(self, session_id: str):
            raise ServeClientError("descendants read failed")

    assert _discover_helper_ids(Boom(), LEAD) == []


def test_discover_helper_ids_is_multi_level() -> None:
    class Tree:
        def __init__(self) -> None:
            self.tree = {
                LEAD: ["ses_h1"],
                "ses_h1": ["ses_h2", "ses_h1"],
                "ses_h2": [LEAD],
            }

        def descendants(self, session_id: str) -> list[str]:
            found: list[str] = []
            seen = {session_id}
            queue = [session_id]
            while queue:
                parent = queue.pop(0)
                for child in self.tree.get(parent, []):
                    if child in seen:
                        continue
                    seen.add(child)
                    found.append(child)
                    queue.append(child)
            return found

    assert _discover_helper_ids(Tree(), LEAD) == ["ses_h1", "ses_h2"], (
        "helpers of helpers are discoverable, with the lead and duplicates dropped"
    )


# ── 2. family abort ─────────────────────────────────────────────────────────
def test_abort_stops_helpers_then_the_lead_then_waits_for_the_family(
    tmp_path: Path, monkeypatch
) -> None:
    import harness.adapters.challenge.serve as serve_mod

    # The stay-quiet window is exercised by its own test; collapse it here so
    # the abort ORDER and quiet poll stay the subject.
    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.0)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1", "ses_h2"]
    client.messages_by_session["ses_h1"] = _finished_child()
    client.messages_by_session["ses_h2"] = _finished_child()
    client.wait_script = [(False, "stalled"), (True, "idle")]
    client.family_busy_script = [True, False]
    harness = _AbortHarness(client, stop_one_helper=True)

    stats = _run(runner, client, harness=harness)

    assert stats.exit_code == 0
    assert harness.stopped_helpers == [(LEAD, "ses_h1"), (LEAD, "ses_h2")], (
        "each helper is stopped through the harness's honest per-helper seam"
    )
    assert client.aborted_sessions == ["ses_h1", "ses_h2", LEAD], (
        "every helper is aborted before the lead"
    )
    assert client.family_busy_calls == [(LEAD, ["ses_h1", "ses_h2"])] * 5, (
        "after the abort the whole family is polled until quiet, then once to stay "
        "quiet; and twice more before the resumed turn counts as over"
    )
    seq = client.call_sequence
    first_abort = seq.index("abort")
    assert seq[first_abort : first_abort + 4] == [
        "abort",
        "abort",
        "abort",
        "family_busy",
    ], "helpers, lead, then the family quiet poll"


def test_abort_skips_per_helper_stop_when_the_harness_cannot_stop_one_helper(
    tmp_path: Path, monkeypatch
) -> None:
    """Pi-like joined harness (``stop_one_helper=False``): no per-helper abort.

    Pi's drive client raises ``PiSessionMismatch`` (a ``ServeClientError``) for
    any session id that is not the lead, so the old per-helper client abort
    only ever produced a false ``helper_abort_failed`` line. The harness has no
    single-helper stop; the lead abort cascade stops the whole family.
    """
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.0)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()

    def _pi_abort(session_id: str) -> None:
        client.call_sequence.append("abort")
        client.aborted_sessions.append(session_id)
        if session_id != LEAD:
            raise ServeClientError(
                f"PiSessionMismatch: {session_id} is not the lead session"
            )

    client.abort = _pi_abort  # type: ignore[method-assign]
    harness = _AbortHarness(client, stop_one_helper=False)
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)

    runner._abort_family(
        client,
        LEAD,
        ["ses_h1", "ses_h2"],
        harness=harness,
        run_label="cell-pi-abort",
        phase="initial",
    )

    assert harness.stopped_helpers == [], (
        "Pi has no per-helper stop; stop_helper must never be called"
    )
    assert not any("status=helper_abort_failed" in line for line in logged), logged
    assert not any("status=helper_abort_issued" in line for line in logged), logged
    assert client.aborted_sessions == [LEAD], (
        "only the lead abort is issued — the joined harness cascade stops every helper"
    )
    assert any("status=abort_issued" in line for line in logged), logged


def test_abort_stops_each_helper_through_the_harness_seam(
    tmp_path: Path, monkeypatch
) -> None:
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.0)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    harness = _AbortHarness(client, stop_one_helper=True)
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)

    runner._abort_family(
        client,
        LEAD,
        ["ses_h1", "ses_h2"],
        harness=harness,
        run_label="cell-stop-one",
        phase="initial",
    )

    assert harness.stopped_helpers == [(LEAD, "ses_h1"), (LEAD, "ses_h2")]
    assert client.aborted_sessions == ["ses_h1", "ses_h2", LEAD], (
        "the harness seam stops each helper before the lead abort"
    )
    assert sum("status=helper_abort_issued" in line for line in logged) == 2
    assert not any("status=helper_abort_failed" in line for line in logged), logged


def test_abort_logs_helper_abort_failed_only_for_a_real_stop_helper_error(
    tmp_path: Path, monkeypatch
) -> None:
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.0)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    harness = _AbortHarness(
        client,
        stop_one_helper=True,
        failures={"ses_h1": ServeClientError("helper abort refused")},
    )
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)

    runner._abort_family(
        client,
        LEAD,
        ["ses_h1", "ses_h2"],
        harness=harness,
        run_label="cell-stop-err",
        phase="initial",
    )

    assert harness.stopped_helpers == [(LEAD, "ses_h1"), (LEAD, "ses_h2")]
    assert sum("status=helper_abort_failed" in line for line in logged) == 1
    assert any(
        "status=helper_abort_failed helper_id=ses_h1" in line for line in logged
    ), logged
    assert client.aborted_sessions == ["ses_h2", LEAD], (
        "one helper's failed stop must not stop the rest of the abort"
    )


def test_abort_re_aborts_a_family_that_wakes_inside_the_stay_quiet_window(
    tmp_path: Path, monkeypatch
) -> None:
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.02)
    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_POLL_S", 0.001)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1"]
    client.messages_by_session["ses_h1"] = _finished_child()
    client.wait_script = [(False, "stalled"), (True, "idle")]
    # quiet-wait, then stay-quiet poll: quiet once, then the family re-busies;
    # after the second abort it stays quiet for the whole window.
    client.family_busy_script = [False, False, True, False]

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert client.aborted_sessions == ["ses_h1", LEAD, "ses_h1", LEAD], (
        "a re-awakened family is aborted again (helpers then lead)"
    )


def test_wait_family_quiet_gives_up_at_its_bound() -> None:
    class AlwaysBusy:
        poll_interval = 0.0

        def family_busy(self, lead_id: str, *, helper_ids=None) -> bool:
            return True

    assert _wait_family_quiet(AlwaysBusy(), LEAD, ["ses_h1"], timeout_s=0.03) is False


def test_abort_captures_and_kills_every_helpers_shells(
    tmp_path: Path, monkeypatch
) -> None:
    """Abort leaves OS processes alive: every helper's running shell — not
    only the lead's — is captured BEFORE the abort, quiet-cancelled and its
    pid killed after."""
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "FAMILY_ABORT_STAY_QUIET_S", 0.0)

    def _shell_job(job_id: str, shell_id: str) -> dict[str, Any]:
        return {
            "kind": "shell",
            "id": job_id,
            "shellID": shell_id,
            "status": "running",
            "command": "python -m http.server",
        }

    class _FamilyShellClient(_FakeServeClient):
        def __init__(self) -> None:
            super().__init__()
            self.jobs_by_session = {
                LEAD: [_shell_job("job_lead", "sh_lead")],
                "ses_h1": [_shell_job("job_h1", "sh_h1")],
                "ses_h2": [_shell_job("job_h2", "sh_h2")],
            }
            self.pids = {"sh_lead": 11, "sh_h1": 22, "sh_h2": 33}
            self.shell_read_sessions: list[str] = []

        def running_shell_jobs(self, session_id: str) -> list[dict[str, Any]]:
            self.shell_calls.append("jobs")
            self.shell_read_sessions.append(session_id)
            return [dict(job) for job in self.jobs_by_session.get(session_id, [])]

        def shell_pid(self, shell_id: str) -> int | None:
            self.shell_calls.append("pid")
            self.shell_pid_calls.append(shell_id)
            return self.pids.get(shell_id)

    runner = _make_runner(tmp_path)
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)
    client = _FamilyShellClient()
    # ses_h2 starts during the abort; discovery must include it too.
    client.children_ids = ["ses_h1", "ses_h2"]
    killed: list[int] = []

    runner._abort_family(
        client,
        LEAD,
        ["ses_h1"],
        harness=_AbortHarness(client, stop_one_helper=True),
        run_label="cell-abort-shells",
        phase="initial",
        kill_shell=killed.append,
    )

    assert client.aborted_sessions == ["ses_h1", "ses_h2", LEAD], (
        "every helper (including one discovered at abort time) is aborted "
        "before the lead"
    )
    assert client.shell_read_sessions == [LEAD, "ses_h1", "ses_h2"], (
        "the lead's and every helper's running jobs are read before the abort"
    )
    assert client.cancelled_jobs == ["job_lead", "job_h1", "job_h2"]
    assert client.shell_pid_calls == ["sh_lead", "sh_h1", "sh_h2"]
    assert killed == [11, 22, 33], "no helper shell process is left behind"
    assert any("status=family_stayed_quiet" in line for line in logged)


# ── 2b. helper background commands keep the turn open ────────────────────────
class _PerSessionShellClient(_FakeServeClient):
    """Running shells answered per session, scripted by poll."""

    def __init__(self, scripts: dict[str, list[list[dict[str, Any]]]]) -> None:
        super().__init__()
        self._scripts = {sid: list(script) for sid, script in scripts.items()}
        self.shell_read_sessions: list[str] = []

    def running_shell_jobs(self, session_id: str) -> list[dict[str, Any]]:
        self.shell_calls.append("jobs")
        self.shell_read_sessions.append(session_id)
        queue = self._scripts.get(session_id)
        if queue:
            return list(queue.pop(0))
        return []


def _settle_with_helpers(
    tmp_path: Path,
    monkeypatch,
    client: _FakeServeClient,
    helper_ids: list[str],
    **limits: float,
) -> tuple[str, list[int], list[str]]:
    import harness.adapters.challenge.serve as serve_mod

    limits = {
        "BACKGROUND_SETTLE_POLL_S": 0.001,
        "BACKGROUND_SETTLE_CONFIRM_S": 0.001,
        **limits,
    }
    for name, value in limits.items():
        monkeypatch.setattr(serve_mod, name, value)
    runner = _make_runner(tmp_path)
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)
    killed: list[int] = []
    outcome = runner._settle_turn_end(
        client,
        LEAD,
        helper_ids,
        run_label="cell-settle-h",
        phase="initial",
        kill_shell=killed.append,
    )
    return outcome, killed, logged


def test_a_helpers_background_command_keeps_the_turn_unsettled(
    tmp_path: Path, monkeypatch
) -> None:
    """The lead is quiet, the helper's own background command runs, then it
    ends and wakes the helper (which wakes the lead): the turn is not over."""
    helper_job = {
        "kind": "shell",
        "id": "job_h_bg",
        "shellID": "sh_h_bg",
        "status": "running",
        "command": "npm start",
    }
    client = _PerSessionShellClient({"ses_h1": [[helper_job], []]})
    client.children_ids = ["ses_h1"]
    # quiet, still quiet, then the helper's command ended and the family woke.
    client.family_busy_script = [False, False, True]

    outcome, killed, logged = _settle_with_helpers(
        tmp_path, monkeypatch, client, ["ses_h1"]
    )

    assert outcome == "re_busied"
    assert "ses_h1" in client.shell_read_sessions, (
        "the helper's own background command must be counted by the settle"
    )
    assert any("status=re_busied" in line for line in logged)
    assert killed == []


def test_a_helpers_persistent_server_is_cancelled_and_killed(
    tmp_path: Path, monkeypatch
) -> None:
    helper_job = {
        "kind": "shell",
        "id": "job_h_srv",
        "shellID": "sh_h_srv",
        "status": "running",
        "command": "npm start",
        "persistent": True,
    }
    client = _PerSessionShellClient({"ses_h1": [[helper_job]]})
    client.children_ids = ["ses_h1"]
    client.shell_pid_result = 55

    outcome, killed, logged = _settle_with_helpers(
        tmp_path, monkeypatch, client, ["ses_h1"]
    )

    assert outcome == "settled"
    assert client.cancelled_jobs == ["job_h_srv"]
    assert client.cancel_job_quiet_args == [True]
    assert client.shell_pid_calls == ["sh_h_srv"]
    assert killed == [55], "the helper's server shell pid is killed after quiet cancel"


# ── 3. helper records + lead_waiting ────────────────────────────────────────
def test_helper_records_carry_the_lead_session_and_each_state(
    tmp_path: Path,
) -> None:
    runner = _make_runner(tmp_path)
    runner._cell_seq = 4
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="run-h")
    heartbeat = _HeartbeatStub()
    runner._heartbeat = heartbeat

    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1", "ses_h2"]
    jobs = [
        _subagent_job("ses_h1", description="Audit the rules", status="running"),
        _subagent_job("ses_h2", description="Check the cube", status="completed"),
    ]
    client._jobs = lambda session_id, *, descendants=False: list(jobs)
    client.messages_by_session["ses_h1"] = [
        {
            "type": "assistant",
            "finish": "stop",
            "content": [],
            "tokens": {},
            "model": {"providerID": "local-llm-proxy", "id": "qwen3.6-35b-a3b-bench"},
        }
    ]
    client.messages_by_session["ses_h2"] = _finished_child()

    stats = _run(runner, client)

    assert stats.exit_code == 0
    rows = [row for row in _records(live_path) if row.get("kind") == "helper"]
    by_id = {row["helper_id"]: row for row in rows}
    assert set(by_id) == {"ses_h1", "ses_h2"}
    for row in rows:
        assert row["session_id"] == LEAD, "the helper's id never stands in for the lead"
        assert row["cell_seq"] == 4
        assert row["lead_waiting"] is True
    assert by_id["ses_h1"]["state"] == "working"
    assert by_id["ses_h1"]["name"] == "Audit the rules"
    assert by_id["ses_h1"]["agent"] == "general"
    assert by_id["ses_h1"]["round"] == 1
    assert by_id["ses_h1"]["model"] == "local-llm-proxy/qwen3.6-35b-a3b-bench"
    assert by_id["ses_h1"]["level"] == 1
    assert by_id["ses_h2"]["state"] == "finished"
    assert by_id["ses_h2"]["name"] == "Check the cube"
    assert by_id["ses_h2"].get("model") is None, "unknown model is dropped on the wire"
    assert by_id["ses_h2"]["level"] == 1
    assert heartbeat.lead_waiting_calls == [True]


def test_helper_records_carry_level_two_and_its_model(tmp_path: Path) -> None:
    class _TreeClient(_FakeServeClient):
        def __init__(self) -> None:
            super().__init__()
            self.tree = {LEAD: ["ses_h1"], "ses_h1": ["ses_h2"], "ses_h2": []}

        def children(self, session_id: str) -> list[str]:
            self.children_calls.append(session_id)
            return list(self.tree.get(session_id, []))

        def descendants(self, session_id: str) -> list[str]:
            found: list[str] = []
            seen = {session_id}
            queue = [session_id]
            while queue:
                parent = queue.pop(0)
                for child in self.tree.get(parent, []):
                    if child in seen:
                        continue
                    seen.add(child)
                    found.append(child)
                    queue.append(child)
            return found

    runner = _make_runner(tmp_path)
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="run-h")
    client = _TreeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1", "ses_h2"]
    client._jobs = lambda session_id, *, descendants=False: []
    client.messages_by_session["ses_h1"] = _finished_child()
    client.messages_by_session["ses_h2"] = [
        {
            "type": "assistant",
            "finish": "stop",
            "content": [],
            "tokens": {},
            "model": {"providerID": "local-llm-proxy", "id": "other-model"},
        }
    ]

    stats = _run(runner, client)

    assert stats.exit_code == 0
    rows = [row for row in _records(live_path) if row.get("kind") == "helper"]
    by_id = {row["helper_id"]: row for row in rows}
    assert by_id["ses_h1"]["level"] == 1
    assert by_id["ses_h1"].get("parent_id") is None
    assert by_id["ses_h2"]["level"] == 2
    assert by_id["ses_h2"]["parent_id"] == "ses_h1"
    assert by_id["ses_h2"]["model"] == "local-llm-proxy/other-model"


# ── 4. per-turn helper tokens ───────────────────────────────────────────────
def test_turn_tokens_carries_the_combined_helper_number(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="run-h")

    client = _FakeServeClient()
    client.metrics_result = {
        "turns": 4,
        "input_tokens": 100,
        "output_tokens": 50,
        "reasoning_tokens": 25,
        "cache_read_tokens": 80,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
    }
    client.children_ids = ["ses_h1", "ses_h2"]
    client.messages_by_session["ses_h1"] = _finished_child()
    client.messages_by_session["ses_h2"] = _finished_child()
    client.metrics_by_session["ses_h1"] = {
        "turns": 1,
        "input_tokens": 10,
        "output_tokens": 5,
        "reasoning_tokens": 2,
        "cache_read_tokens": 3,
        "cache_write_tokens": 4,
    }
    client.metrics_by_session["ses_h2"] = {
        "turns": 2,
        "input_tokens": 20,
        "output_tokens": 7,
        "reasoning_tokens": 1,
        "cache_read_tokens": 5,
        "cache_write_tokens": 0,
    }

    stats = _run(runner, client)

    assert stats.exit_code == 0
    (rec,) = [row for row in _records(live_path) if row.get("kind") == "turn.tokens"]
    # The lead's numbers are untouched.
    assert rec["delta"]["total"] == 255
    assert rec["cumulative"]["total"] == 255
    assert rec["helpers"] == {
        "turns": 3,
        "input_tokens": 30,
        "output_tokens": 12,
        "reasoning_tokens": 3,
        "cache_read_tokens": 8,
        "cache_write_tokens": 4,
        "total_tokens": 57,
    }


def test_helpers_turn_metrics_is_none_with_no_helpers() -> None:
    assert _helpers_turn_metrics(_FakeServeClient(), []) == (None, {})


def test_helpers_turn_metrics_keeps_the_flat_aggregate_and_yields_per_helper() -> None:
    client = _FakeServeClient()
    client.metrics_by_session["ses_h1"] = {
        "turns": 1,
        "input_tokens": 10,
        "output_tokens": 5,
        "reasoning_tokens": 2,
        "cache_read_tokens": 3,
        "cache_write_tokens": 4,
    }
    client.metrics_by_session["ses_h2"] = {
        "turns": 2,
        "input_tokens": 20,
        "output_tokens": 7,
        "reasoning_tokens": 1,
        "cache_read_tokens": 5,
        "cache_write_tokens": 0,
        "cost_usd": 0.25,
    }
    # A helper whose transcript cannot be read is skipped, never zero-recorded.
    client.metrics_error = ServeClientError("unreadable")

    totals, per_helper = _helpers_turn_metrics(client, ["ses_h1", "ses_h2", "ses_gone"])

    assert totals == {
        "turns": 3,
        "input_tokens": 30,
        "output_tokens": 12,
        "reasoning_tokens": 3,
        "cache_read_tokens": 8,
        "cache_write_tokens": 4,
        "total_tokens": 57,
    }
    assert per_helper == {
        "ses_h1": {
            "input": 10,
            "output": 5,
            "reasoning": 2,
            "cache_read": 3,
            "cache_write": 4,
            "turns": 1,
        },
        "ses_h2": {
            "input": 20,
            "output": 7,
            "reasoning": 1,
            "cache_read": 5,
            "cache_write": 0,
            "turns": 2,
            "cost_usd": 0.25,
        },
    }


def test_a_helpers_tokens_are_the_sum_of_its_calls_and_no_price_is_not_free() -> None:
    """The numbers of a real helper (Qwen on opencode 2.7.0): five calls, 9,472 input
    tokens together, 5,140 of them in the largest one."""
    client = _FakeServeClient()
    client.metrics_by_session["ses_h1"] = {
        "turns": 5,
        "input_tokens": 5_140,
        "output_tokens": 415,
        "reasoning_tokens": 159,
        "cache_read_tokens": 23_849,
        "cache_write_tokens": 0,
        "billed": {
            "input_tokens": 9_472,
            "output_tokens": 415,
            "reasoning_tokens": 159,
            "cache_read_tokens": 23_849,
            "cache_write_tokens": 0,
        },
        "cost_usd": 0.0,
    }
    totals, per_helper = _helpers_turn_metrics(client, ["ses_h1"])
    assert totals["input_tokens"] == per_helper["ses_h1"]["input"] == 9_472
    assert totals["turns"] == per_helper["ses_h1"]["turns"] == 5
    assert totals["total_tokens"] == 9_472 + 415 + 159 + 23_849
    assert "cost_usd" not in per_helper["ses_h1"]


def _stub_helper(
    helper_id: str, *, state: str = "finished", **usage: Any
) -> SimpleNamespace:
    return SimpleNamespace(
        id=helper_id,
        round=1,
        parent=None,
        name=f"helper {helper_id}",
        kind="general",
        model="deepseek/deepseek-v4.1-flash",
        level=1,
        state=state,
        started=1_700_000_000_000,
        ended=1_700_000_001_000,
        used=10,
        size=100,
        error=None,
        **usage,
    )


class _HarnessStub:
    def __init__(self, helpers: list[SimpleNamespace]) -> None:
        self._helpers = helpers

    def helpers(self, lead_id: str) -> list[SimpleNamespace]:
        return list(self._helpers)


def test_emit_helper_records_puts_per_helper_tokens_on_the_line(
    tmp_path: Path,
) -> None:
    live_path = tmp_path / "live.jsonl"
    live = LiveStream(live_path, run_id="run-h")
    client = _FakeServeClient()
    client.metrics_by_session["ses_h1"] = {
        "turns": 2,
        "input_tokens": 30,
        "output_tokens": 12,
        "reasoning_tokens": 3,
        "cache_read_tokens": 8,
        "cache_write_tokens": 4,
        "cost_usd": 0.125,
    }
    client.metrics_by_session["ses_h2"] = {
        "turns": 1,
        "input_tokens": 10,
        "output_tokens": 5,
        "reasoning_tokens": 2,
        "cache_read_tokens": 3,
        "cache_write_tokens": 0,
    }
    harness = _HarnessStub([_stub_helper("ses_h1"), _stub_helper("ses_h2")])

    _emit_helper_records(live, harness, LEAD, serve_client=client)

    rows = [row for row in _records(live_path) if row.get("kind") == "helper"]
    by_id = {row["helper_id"]: row for row in rows}
    assert set(by_id) == {"ses_h1", "ses_h2"}
    assert by_id["ses_h1"]["tokens"] == {
        "input": 30,
        "output": 12,
        "reasoning": 3,
        "cache_read": 8,
        "cache_write": 4,
        "turns": 2,
        "cost_usd": 0.125,
    }
    assert by_id["ses_h2"]["tokens"] == {
        "input": 10,
        "output": 5,
        "reasoning": 2,
        "cache_read": 3,
        "cache_write": 0,
        "turns": 1,
    }
    assert "cost_usd" not in by_id["ses_h2"]["tokens"], (
        "cost_usd rides only when the metrics carry a real number for it"
    )


def test_emit_helper_records_omits_tokens_when_metrics_unreadable(
    tmp_path: Path,
) -> None:
    live_path = tmp_path / "live.jsonl"
    live = LiveStream(live_path, run_id="run-h")
    client = _FakeServeClient()
    client.metrics_error = ServeClientError("transcript unreadable")
    harness = _HarnessStub([_stub_helper("ses_h1")])

    _emit_helper_records(live, harness, LEAD, serve_client=client)

    (row,) = [row for row in _records(live_path) if row.get("kind") == "helper"]
    assert row["helper_id"] == "ses_h1"
    assert "tokens" not in row, "unknown tokens are dropped, never written as zeros"


def test_emit_helper_records_falls_back_to_helper_usage_for_pi(
    tmp_path: Path,
) -> None:
    live_path = tmp_path / "live.jsonl"
    live = LiveStream(live_path, run_id="run-h")
    client = _FakeServeClient()
    # Pi cannot meter a helper transcript (helpers run --no-session): the
    # metrics read is an empty transcript's all-zero dict.
    client.metrics_by_session["call_1#0"] = {
        "turns": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
    }
    harness = _HarnessStub(
        [
            _stub_helper(
                "call_1#0",
                input=120,
                output=34,
                cache_read=8,
                cache_write=2,
                cost=0.0042,
                turns=3,
            )
        ]
    )

    _emit_helper_records(live, harness, LEAD, serve_client=client)

    (row,) = [row for row in _records(live_path) if row.get("kind") == "helper"]
    assert row["tokens"] == {
        "input": 120,
        "output": 34,
        "reasoning": None,
        "cache_read": 8,
        "cache_write": 2,
        "turns": 3,
        "cost_usd": 0.0042,
    }


def test_emit_helper_records_fallback_on_missing_metric_and_metric_wins_when_real(
    tmp_path: Path,
) -> None:
    live_path = tmp_path / "live.jsonl"
    live = LiveStream(live_path, run_id="run-h")
    client = _FakeServeClient()
    client.metrics_by_session["call_1#0"] = {
        "turns": 2,
        "input_tokens": 30,
        "output_tokens": 12,
        "reasoning_tokens": 3,
        "cache_read_tokens": 8,
        "cache_write_tokens": 4,
    }
    harness = _HarnessStub(
        [
            _stub_helper("call_1#0", input=999, output=999, turns=9),
            _stub_helper(
                "call_1#1", output=7, cache_read=1, cache_write=0, cost=0, turns=1
            ),
        ]
    )
    client.metrics_error = None
    # First helper: a real metric wins over its Helper fields.
    # Second helper: no metric key at all -> own fields, with cost 0 omitted.
    _emit_helper_records(live, harness, LEAD, serve_client=client)

    rows = {
        row["helper_id"]: row
        for row in _records(live_path)
        if row.get("kind") == "helper"
    }
    assert rows["call_1#0"]["tokens"] == {
        "input": 30,
        "output": 12,
        "reasoning": 3,
        "cache_read": 8,
        "cache_write": 4,
        "turns": 2,
    }
    assert rows["call_1#1"]["tokens"] == {
        "input": 0,
        "output": 7,
        "reasoning": None,
        "cache_read": 1,
        "cache_write": 0,
        "turns": 1,
    }
    assert "cost_usd" not in rows["call_1#1"]["tokens"]


# ── 4b. a helper's provider outage is not graded ────────────────────────────
def test_helper_provider_outage_is_recovered_not_graded(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    runner._provider_backoff = lambda seconds: None  # never sleep
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1"]
    client.messages_by_session["ses_h1"] = [
        {
            "type": "assistant",
            "finish": "error",
            "error": {
                "type": "UnknownError",
                "message": "login",
                "status": 401,
            },
            "content": [],
        }
    ]
    client.wait_script = [(True, "idle"), (True, "idle")]

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert stats.recovery_nudges == 1, (
        "a helper's 401 is the service's: fold into provider_unavailable and "
        "nudge/wait/re-drive instead of grading the turn"
    )
    assert len(client.sent_prompts) == 2, "the lead was re-driven once"
    assert any(
        a.get("reason") == REASON_PROVIDER_UNAVAILABLE for a in stats.turn_anomalies
    )


# ── 5. helpers off keeps the old shape ──────────────────────────────────────
def test_helpers_off_keeps_helper_records_and_turn_tokens_unchanged(
    tmp_path: Path,
) -> None:
    runner = _make_runner(tmp_path)
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="run-h")
    heartbeat = _HeartbeatStub()
    runner._heartbeat = heartbeat

    client = _FakeServeClient()
    client.metrics_result = _metrics(2, 10, 5)

    stats = _run(runner, client)

    assert stats.exit_code == 0
    rows = _records(live_path)
    assert [row for row in rows if row.get("kind") == "helper"] == []
    (turn,) = [row for row in rows if row.get("kind") == "turn.tokens"]
    assert "helpers" not in turn
    assert heartbeat.lead_waiting_calls == [None], (
        "with no helpers the heartbeat's lead_waiting stays unset"
    )
    assert client.family_busy_calls == [], "no family poll with helpers off"


def test_helpers_off_abort_is_the_single_lead_abort(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.wait_script = [(False, "stalled"), (True, "idle")]

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert client.aborted_sessions == [LEAD]
    assert client.family_busy_calls == []

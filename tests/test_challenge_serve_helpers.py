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
from typing import Any

from harness.adapters.challenge.serve import (
    _discover_helper_ids,
    _helpers_turn_metrics,
    _wait_family_quiet,
)
from harness.live_stream import LiveStream
from harness.serve_client import REASON_PROVIDER_UNAVAILABLE, ServeClientError
from tests._serve_drive_fakes import _FakeCell, _FakeServeClient, _make_runner, _metrics

LEAD = "ses_lead"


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


def _task_part(
    child_id: str,
    *,
    description: str,
    subagent_type: str = "general",
    status: str = "running",
    start: int = 1_700_000_000_000,
) -> dict[str, Any]:
    return {
        "type": "tool",
        "tool": "task",
        "state": {
            "status": status,
            "input": {
                "description": description,
                "prompt": "do it",
                "subagent_type": subagent_type,
            },
            "metadata": {"sessionId": child_id},
            "time": {"start": start},
        },
    }


def _finished_child() -> list[dict[str, Any]]:
    return [{"info": {"role": "assistant", "finish": "stop"}, "parts": []}]


def _run(runner, client, session_id: str = LEAD):
    return runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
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

    stats = _run(runner, client)

    assert stats.exit_code == 0
    assert client.aborted_sessions == ["ses_h1", "ses_h2", LEAD], (
        "every helper is aborted before the lead"
    )
    assert client.family_busy_calls == [
        (LEAD, ["ses_h1", "ses_h2"]),
        (LEAD, ["ses_h1", "ses_h2"]),
        (LEAD, ["ses_h1", "ses_h2"]),
    ], "after the abort the whole family is polled until quiet, then once to stay quiet"
    seq = client.call_sequence
    first_abort = seq.index("abort")
    assert seq[first_abort : first_abort + 4] == [
        "abort",
        "abort",
        "abort",
        "family_busy",
    ], "helpers, lead, then the family quiet poll"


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
    client._messages.append(
        {
            "info": {"role": "assistant"},
            "parts": [
                _task_part("ses_h1", description="Audit the rules", status="running"),
                _task_part("ses_h2", description="Check the cube", status="completed"),
            ],
        }
    )
    client.messages_by_session["ses_h1"] = _finished_child()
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
    assert by_id["ses_h2"]["state"] == "finished"
    assert by_id["ses_h2"]["name"] == "Check the cube"
    assert heartbeat.lead_waiting_calls == [True]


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
    assert _helpers_turn_metrics(_FakeServeClient(), []) is None


# ── 4b. a helper's provider outage is not graded ────────────────────────────
def test_helper_provider_outage_is_recovered_not_graded(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    runner._provider_backoff = lambda seconds: None  # never sleep
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    client.children_ids = ["ses_h1"]
    client.messages_by_session["ses_h1"] = [
        {
            "info": {
                "role": "assistant",
                "error": {
                    "name": "UnknownError",
                    "data": {"message": "login", "statusCode": 401},
                },
            },
            "parts": [{"type": "step-start"}],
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

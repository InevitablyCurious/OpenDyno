"""WO-WATCH-1E: hermetic unit tests for ChallengeRunner._run_opencode_serve.

No live server, no docker, no model. A fake ``ServeClient`` stub drives the
serve-drive path and the returned ``_OpencodeRunStats`` is asserted field by
field. ``active_cell`` is a lightweight stand-in exposing ``kill_worker_processes``
(the only ``DockerCell`` surface ``_run_opencode_serve`` touches).

WO-LI18 split scope: the core serve-drive contract (happy path, the wedge
endings, transport/truncation anomalies, metering truth) plus the
bench-session-title format. Shared fakes: tests/_serve_drive_fakes.py.

THE DRIVE HAS NO RUN-TIME BUDGET. A phase ends at idle, on the two-compaction
abort, or on a WEDGE SIGNAL — stalled / model-silent / loop-kill /
worker-died. No test here encodes a clock as an ending.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.adapters.challenge import (
    _MAX_SERVE_RECOVERY_NUDGES,
    _STALL_RECOVERY_NUDGE,
    TURN_TERMINAL_OBSERVATION_LOST,
    TURN_TERMINAL_STALLED,
    TURN_TERMINAL_TRANSPORT_ERROR,
    TURN_TERMINAL_TRUNCATED,
    ServeTransportError,
    bench_session_title,
)
from harness.model_card import Price
from harness.serve_client import ServeClientError
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)


def test_serve_drive_happy_path(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    runner.price = Price(input=1, output=10)
    client = _FakeServeClient()
    client.metrics_result = {
        "billed": {"input_tokens": 2_000, "output_tokens": 1_000},
        "turns": 4,
        "input_tokens": 100,
        "output_tokens": 50,
        "reasoning_tokens": 25,
        "provider_truncations": 0,
        "error_parts": 0,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_live_1",
        prompt="build the game",
        run_label="cell-1",
        phase="initial",
    )

    assert client.sent_prompts == [("ses_live_1", "build the game")]
    # The drive hands the waiter NO run-time bound: this phase ends on the
    # wait itself (IDLE), never on a clock. `timeout_s` survives only as a
    # handshake/utility knob on the client, so the drive never sets it.
    assert client.wait_timeout_s is None
    assert stats.exit_code == 0
    assert stats.killed_reason is None
    assert stats.session_id == "ses_live_1"
    assert stats.turns == 4
    assert stats.input_tokens == 100
    assert stats.output_tokens == 50
    assert stats.reasoning_tokens == 25
    # What the turn was billed for, at the price on the model card.
    assert stats.cost_usd == pytest.approx(0.012)
    assert stats.provider_truncations == 0
    assert stats.turn_anomalies == ()
    assert stats.resume_count == 0
    assert stats.unmetered_turns == 0
    assert stats.unmetered_turn_wall_s == 0.0
    assert stats.spend_limit_reached is False
    assert cell.kill_calls == 0


def test_serve_drive_stall_that_never_clears_ends_on_the_recovery_budget(
    tmp_path: Path,
) -> None:
    """A turn that wedges on EVERY re-drive ends on the recovery budget.

    There is no run-time budget on the drive any more, so the only thing that
    ends a permanently wedged phase is the recovery budget: a count of
    re-drives, never a clock. A stall is a recoverable wedge signal, so the
    drive aborts + fires the kill hook, nudges, and re-drives until that budget
    is spent — the same fail-closed shape an exhausted loop-kill burst takes.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    # Every wait ends the same way: the turn wedged. This is the client's
    # static no-progress fallback — there is no "timeout" ending left to fake.
    client.wait_result = False
    client.metrics_result = {
        "turns": 2,
        "input_tokens": 60,
        "output_tokens": 30,
        "reasoning_tokens": 10,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_stall_forever",
        prompt="p",
        run_label="cell-2",
        phase="initial",
    )

    budget = _MAX_SERVE_RECOVERY_NUDGES
    # WEDGE ENDING: STALLED, re-driven `budget` times, then the loop breaks.
    assert stats.recovery_nudges == budget
    assert [text for _, text in client.sent_prompts] == ["p"] + [
        _STALL_RECOVERY_NUDGE
    ] * budget
    # Every wedged turn was genuinely un-stuck (abort + kill hook) — including
    # the last one, which the spent budget refused to re-drive.
    assert len(client.aborted_sessions) == budget + 1
    assert cell.kill_calls == budget + 1
    # The budget is not a kill: the drive returns clean and the exhausting
    # turn stays UNRETRIED on the ledger — the visible seam, exactly as with
    # an exhausted loop-kill burst.
    assert stats.killed_reason is None
    assert stats.exit_code == 0
    assert len(stats.turn_anomalies) == budget + 1
    assert all(a["terminal"] == TURN_TERMINAL_STALLED for a in stats.turn_anomalies)
    assert all(a["retried"] is True for a in stats.turn_anomalies[:budget])
    assert stats.turn_anomalies[-1]["retried"] is False


def test_serve_drive_stalled_turn_recovers_with_stall_nudge(
    tmp_path: Path,
) -> None:
    """A wedged turn is RECOVERED, not killed: `turn_stalled` rides the nudge.

    WO-21 STALL-RECOVERY (operator ruling 2026-09-11): a stall is the harness's
    own watchdog saying one command stopped progressing — the same shape as a
    loop kill, so it rides the same recoverable path. The turn is un-stuck
    (abort + kill hook), carried as a `turn_stalled` anomaly with retried=True,
    and the drive re-drives with the stall nudge; killed_reason/exit_code stay
    clean. The old terminal behaviour ended the cell outright — that is what
    cost a live cell 40 minutes on 2026-08-24, with no verdict at all. A stall
    is a WEDGE SIGNAL, never a budget: the drive has no run-time bound, so the
    recoverable wedge and the clean idle after it are the whole ending.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    # Stall ONCE, then the nudged re-drive goes idle.
    client.wait_script = [(False, "stalled"), (True, "idle")]
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _metrics(5, 100, 40),  # stalled turn read (transcript clean — no signature)
        _metrics(8, 160, 70),  # post-nudge read (session-cumulative)
    ]
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_stalled",
        prompt="p",
        run_label="cell-stall",
        phase="initial",
    )

    # RECOVERED: clean exit, exactly one nudge, no guard abort.
    assert stats.killed_reason is None
    assert stats.exit_code == 0
    assert stats.recovery_nudges == 1
    assert stats.guard_aborted_turns == 0
    sent = [text for _, text in client.sent_prompts]
    assert sent == ["p", _STALL_RECOVERY_NUDGE]
    # The stall is carried as an anomaly record — never silent — and the record
    # is retry-linked, exactly like a recovered loop kill.
    assert len(stats.turn_anomalies) == 1
    record = stats.turn_anomalies[0]
    assert record["terminal"] == TURN_TERMINAL_STALLED
    assert record["reason"] == "tool_call_exceeded_stall_timeout"
    assert record["retried"] is True
    # The turn was genuinely un-stuck, not merely relabelled.
    assert cell.kill_calls == 1
    assert client.aborted_sessions == ["ses_stalled"]
    # And the drive actually asked for a stall bound.
    assert client.stall_timeout_s is not None
    assert client.stall_timeout_s > 0
    # WO-LOOPKILL-1: no worktree on the fake cell -> no marker dir -> the stall
    # recovery rides the watchdog alone; no marker was involved.
    assert client.loop_kill_marker_dir is None


def test_serve_drive_stall_is_not_scored_as_a_model_failure(tmp_path: Path) -> None:
    from harness.adapters.challenge import _HARNESS_LIMIT_REASONS

    assert "turn_stalled" in _HARNESS_LIMIT_REASONS


def test_serve_drive_abort_failure_does_not_block_stall_recovery(
    tmp_path: Path,
) -> None:
    """An abort failure is logged, never allowed to mask the ending.

    The ending here is the WEDGE SIGNAL — the turn stalled, so the drive must
    un-stick it (abort + kill hook). The abort POST itself failing is not an
    ending: the kill hook still runs, the stall still rides the recoverable
    path, and the nudged re-drive ends at idle.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    # Stall ONCE, then the nudged re-drive goes idle.
    client.wait_script = [(False, "stalled"), (True, "idle")]
    client.abort_error = ServeClientError("POST .../abort failed: boom")
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _metrics(1, 10, 5),  # stalled turn read
        _metrics(3, 40, 20),  # post-nudge read (session-cumulative)
    ]
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_stall_abortfail",
        prompt="p",
        run_label="cell-7",
        phase="initial",
    )

    # The abort WAS issued (and raised); the kill hook ran anyway, the stall
    # was classified and nudged, and the phase ended on IDLE — clean.
    assert client.aborted_sessions == ["ses_stall_abortfail"]
    assert cell.kill_calls == 1
    assert stats.recovery_nudges == 1
    assert stats.killed_reason is None
    assert stats.exit_code == 0


def test_serve_drive_send_error_returns_exit1_no_raise(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.send_error = ServeClientError("POST ... failed: boom")
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_senderr",
        prompt="p",
        run_label="cell-3",
        phase="initial",
    )

    assert stats.exit_code == 1
    assert stats.killed_reason is None
    assert stats.turns == 0
    assert stats.input_tokens == 0
    assert stats.output_tokens == 0
    assert stats.cost_usd == 0.0
    assert cell.kill_calls == 0


def test_serve_drive_never_busy_is_loud_exit1_not_clean_zero(tmp_path: Path) -> None:
    """A prompt the serve never picks up must NOT meter as a clean 0-turn ok.

    Regression guard for the 2026-08-09 void: the prompt POST is fire-and-forget
    and a bare wait_idle raced the serve's busy flag, returning a false idle
    in milliseconds — turns=0/input=0/output=0 while gates ran against a
    worktree the model was still writing. The drive must first confirm busy
    (wait_busy) and treat never-busy-with-empty-transcript as a loud exit 1.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.busy_result = False
    client.metrics_result = {
        "turns": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_neverbusy",
        prompt="p",
        run_label="cell-nb",
        phase="initial",
    )

    assert stats.exit_code == 1
    assert stats.killed_reason is None
    assert stats.turns == 0
    # Never went busy => the idle wait and the abort/kill path never ran.
    assert client.wait_timeout_s is None
    assert client.aborted_sessions == []
    assert cell.kill_calls == 0


def test_serve_drive_busy_window_raced_turn_is_metered_not_voided(
    tmp_path: Path,
) -> None:
    """A turn that completes entirely inside the busy-grace window is metered.

    If wait_busy never observes busy but the transcript already carries turns,
    the work is real — meter it, never void it.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.busy_result = False
    client.metrics_result = {
        "turns": 2,
        "input_tokens": 40,
        "output_tokens": 20,
        "reasoning_tokens": 5,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_raced",
        prompt="p",
        run_label="cell-race",
        phase="initial",
    )

    assert stats.exit_code == 0
    assert stats.killed_reason is None
    assert stats.turns == 2
    assert stats.input_tokens == 40
    assert stats.output_tokens == 20
    assert cell.kill_calls == 0


def test_serve_drive_truncation_produces_anomaly(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [
        {"step_finish": "length", "tokens": {"output": 15_000, "reasoning": 0}}
    ]
    client.metrics_result = {
        "turns": 3,
        "input_tokens": 90,
        "output_tokens": 40,
        "reasoning_tokens": 15,
        "cost_usd": 0.0,
        "provider_truncations": 1,
        "error_parts": 0,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_trunc",
        prompt="p",
        run_label="cell-4",
        phase="initial",
    )

    assert stats.exit_code == 0
    assert len(stats.turn_anomalies) == 1
    anomaly = stats.turn_anomalies[0]
    assert anomaly["terminal"] == TURN_TERMINAL_TRUNCATED
    assert anomaly["reason"] == "stream-incomplete"
    assert anomaly["session_id"] == "ses_trunc"
    assert anomaly["turn_index"] == 3
    assert anomaly["phase"] == "initial"
    assert anomaly["tool_uses"] == 0
    assert anomaly["file_writes"] == 0


def test_serve_drive_transport_error_produces_anomaly(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [{"error_part": "relay: stream boom"}]
    client.metrics_result = {
        "turns": 1,
        "input_tokens": 10,
        "output_tokens": 5,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 1,
    }
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_tperr",
        prompt="p",
        run_label="cell-5",
        phase="initial",
    )

    assert len(stats.turn_anomalies) == 1
    anomaly = stats.turn_anomalies[0]
    assert anomaly["terminal"] == TURN_TERMINAL_TRANSPORT_ERROR
    assert anomaly["reason"] == "error_event"


def test_serve_drive_baseline_metrics_error_aborts_never_degrades(
    tmp_path: Path,
) -> None:
    """A phase that cannot read its baseline ABORTS — it never falls back to
    reporting session-CUMULATIVE totals as its own.

    The old behaviour set ``baseline = None`` and carried on, so a phase that
    cost a few thousand tokens published the whole session's running total under
    its own name and nothing on the record said the number was a different kind
    of number. One transport, one metering discipline: an unmeterable phase is a
    failed cell, not a differently-metered one."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_error = ServeClientError("GET ... failed: boom")
    cell = _FakeCell()

    with pytest.raises(ServeTransportError) as excinfo:
        runner._run_opencode_serve(
            active_cell=cell,
            serve_client=client,
            session_id="ses_merr",
            prompt="p",
            run_label="cell-6",
            phase="initial",
        )

    assert "baseline" in str(excinfo.value)
    assert cell.kill_calls == 0


def test_serve_drive_lost_observation_is_recorded_never_silently_clean(
    tmp_path: Path,
) -> None:
    """D-SERVE-MESSAGE-500: a blind phase must declare itself, not read clean.

    When the transcript read fails past serve_client's transient retries, the
    classification window is empty — so ``classify_transport_anomaly`` returns
    (None, None) and, before this fix, the phase fell through recording NO
    anomaly at all. The cell then ran gates against a worktree nobody had
    observed and reported 43 "problems" as if they were a capability result
    (the 2026-08-11 void). The phase must instead carry an explicit
    observation_lost terminal so the cell is gated VOID-INSTRUMENT.
    """
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_error_after_baseline = ServeClientError(
        "GET /api/session/ses_x/message failed: HTTP Error 500: Internal Server Error"
    )
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_obs",
        prompt="p",
        run_label="cell-obs",
        phase="initial-chunk-4",
    )

    assert stats.exit_code == 1
    assert stats.observation_lost_turns == 1, "the blind phase must be counted"
    terminals = [a["terminal"] for a in stats.turn_anomalies]
    assert TURN_TERMINAL_OBSERVATION_LOST in terminals, (
        "a phase the harness could not observe must never look like a clean phase"
    )
    lost = next(
        a
        for a in stats.turn_anomalies
        if a["terminal"] == TURN_TERMINAL_OBSERVATION_LOST
    )
    assert lost["tokens_unmetered"] is True, "unobserved tokens are not metered truth"


def test_turn_end_with_no_background_shell_settles_immediately(
    tmp_path: Path,
) -> None:
    """The async turn-end rule is invisible when no background shell runs."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(2, 40, 20)
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_bg_none",
        prompt="p",
        run_label="cell-bg-none",
        phase="initial",
    )

    assert stats.exit_code == 0
    assert client.sent_prompts == [("ses_bg_none", "p")]
    assert client.call_sequence.count("wait_idle_detailed") == 1
    assert client.cancelled_jobs == []


def test_a_background_command_that_ends_re_waits_without_resending_the_prompt(
    tmp_path: Path, monkeypatch
) -> None:
    """2.7.0: a background command ENDING wakes the agent (synthetic
    <background-result> message), so the turn is NOT over. The drive waits
    again — and never re-sends the prompt or re-runs wait_busy."""
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "BACKGROUND_SETTLE_POLL_S", 0.001)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(3, 60, 30)
    job = {
        "kind": "shell",
        "id": "job_bg_ends",
        "shellID": "sh_bg_ends",
        "status": "running",
    }
    # First settle read sees the running shell; then the command ends and its
    # wake re-busies the family -> "re_busied".
    client.running_shell_jobs_script = [[job]]
    client.session_busy_script = [True]
    client.wait_script = [(True, "idle"), (True, "idle")]
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_bg_ends",
        prompt="p",
        run_label="cell-bg-ends",
        phase="initial",
    )

    assert stats.exit_code == 0
    assert len(client.sent_prompts) == 1, "a wake must not re-send the prompt"
    assert client.call_sequence.count("wait_idle_detailed") == 2
    assert client.call_sequence.count("wait_busy") == 1
    assert client.cancelled_jobs == []


def _settle(
    tmp_path: Path, monkeypatch, client: _FakeServeClient, **limits: float
) -> tuple[str, list[int], list[str]]:
    """Run the turn-end rule alone: its answer, what was killed, what was logged."""
    import harness.adapters.challenge.serve as serve_mod

    limits = {"BACKGROUND_SETTLE_POLL_S": 0.001, **limits}
    for name, value in limits.items():
        monkeypatch.setattr(serve_mod, name, value)
    runner = _make_runner(tmp_path)
    logged: list[str] = []
    monkeypatch.setattr(runner, "_progress", logged.append)
    killed: list[int] = []
    outcome = runner._settle_turn_end(
        client,
        "ses_settle",
        [],
        run_label="cell-settle",
        phase="initial",
        kill_shell=killed.append,
    )
    return outcome, killed, logged


def _command(**more: Any) -> dict[str, Any]:
    return {
        "kind": "shell",
        "id": "sh_1",
        "shellID": "sh_1",
        "status": "running",
        "command": "npm start",
        **more,
    }


def test_a_command_that_ended_between_the_two_looks_is_not_missed(
    tmp_path: Path, monkeypatch
) -> None:
    """The command is off the list and its result is already with the agent: the
    list alone would say the turn is over, and unfinished work would be graded."""
    client = _FakeServeClient()
    client.running_shell_jobs_script = [[]]
    client.session_busy_script = [True]
    assert _settle(tmp_path, monkeypatch, client)[0] == "re_busied"


def test_a_turn_is_over_only_after_a_second_quiet_look(
    tmp_path: Path, monkeypatch
) -> None:
    client = _FakeServeClient()
    client.session_busy_script = [False, True]
    assert _settle(tmp_path, monkeypatch, client)[0] == "re_busied"
    client.session_busy_script = [False, False]
    assert _settle(tmp_path, monkeypatch, client)[0] == "settled"


def test_a_command_that_still_writes_is_waited_for(tmp_path: Path, monkeypatch) -> None:
    """A long build that prints as it goes is no server: the silence counts from
    the last thing it wrote."""
    client = _FakeServeClient()
    client.running_shell_jobs_result = [_command()]
    client.shell_output_sizes = list(range(60))
    outcome, _, _ = _settle(
        tmp_path,
        monkeypatch,
        client,
        BACKGROUND_SERVER_SILENCE_S=0.05,
        BACKGROUND_SETTLE_POLL_S=0.003,
    )
    assert outcome == "settled"
    assert client.shell_calls.index("cancel") > 120, "ended while it was writing"
    assert len(client.shell_output_sizes) == 1


def test_a_server_that_never_stops_writing_is_ended_too(
    tmp_path: Path, monkeypatch
) -> None:
    client = _FakeServeClient()
    client.running_shell_jobs_result = [_command()]
    client.shell_output_sizes = list(range(100_000))
    outcome, _, _ = _settle(
        tmp_path, monkeypatch, client, BACKGROUND_WRITING_LIMIT_S=0.05
    )
    assert outcome == "settled"
    assert client.cancelled_jobs == ["sh_1"]


def test_a_server_the_agent_named_as_one_is_ended_at_once(
    tmp_path: Path, monkeypatch
) -> None:
    """``persistent: true`` says it: nobody waits for that command to end."""
    client = _FakeServeClient()
    client.running_shell_jobs_result = [_command(persistent=True)]
    outcome, _, _ = _settle(tmp_path, monkeypatch, client)
    assert outcome == "settled"
    assert client.cancelled_jobs == ["sh_1"]
    # Beside a command that may still end by itself, it stays until both are quiet.
    client = _FakeServeClient()
    client.running_shell_jobs_script = [
        [_command(persistent=True), _command(id="sh_2")]
    ]
    client.session_busy_script = [False, True]
    assert _settle(tmp_path, monkeypatch, client)[0] == "re_busied"
    assert client.cancelled_jobs == []


def test_a_server_is_cancelled_first_and_killed_after(
    tmp_path: Path, monkeypatch
) -> None:
    """A process that just dies wakes the agent. And its pid is asked before:
    after the cancel opencode doesn't know it any more."""
    client = _FakeServeClient()
    client.running_shell_jobs_result = [_command(persistent=True)]
    client.shell_pid_result = 77
    outcome, killed, logged = _settle(tmp_path, monkeypatch, client)
    assert outcome == "settled"
    assert killed == [77]
    assert [c for c in client.shell_calls if c in ("pid", "cancel")] == [
        "pid",
        "cancel",
    ]
    assert client.cancel_job_quiet_args == [True]
    assert any("status=server_cancelled" in line for line in logged)


def test_a_server_that_cannot_be_cancelled_is_left_alone(
    tmp_path: Path, monkeypatch
) -> None:
    client = _FakeServeClient()
    client.running_shell_jobs_result = [_command(persistent=True)]
    client.shell_pid_result = 77
    client.cancel_job_error = ServeClientError("503")
    outcome, killed, logged = _settle(tmp_path, monkeypatch, client)
    assert outcome == "settled"
    assert killed == [], "killing it would wake the agent while it is graded"
    assert client.cancelled_jobs == ["sh_1"] * 3
    assert any("status=server_left_running" in line for line in logged)


def test_an_opencode_that_cannot_be_asked_is_asked_again(
    tmp_path: Path, monkeypatch
) -> None:
    client = _FakeServeClient()
    client.shell_jobs_error = ServeClientError("no answer")
    outcome, _, logged = _settle(
        tmp_path, monkeypatch, client, BACKGROUND_UNREADABLE_S=0.05
    )
    assert outcome == "settled"
    assert client.shell_calls.count("jobs") > 3
    assert any("status=shell_probe_failed" in line for line in logged)


def test_a_background_server_is_quiet_cancelled_and_its_pid_killed(
    tmp_path: Path, monkeypatch
) -> None:
    """A background command that never ends (a server) is quiet-cancelled
    after BACKGROUND_SERVER_SILENCE_S (no wake) and its OS pid handed to the
    kill seam — without driving the agent again."""
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "BACKGROUND_SERVER_SILENCE_S", 0.02)
    monkeypatch.setattr(serve_mod, "BACKGROUND_SETTLE_POLL_S", 0.001)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(2, 40, 20)
    client.running_shell_jobs_result = [
        {
            "kind": "shell",
            "id": "job_srv_1",
            "shellID": "sh_srv_1",
            "status": "running",
            "command": "npm start",
        }
    ]
    client.shell_pid_result = 4321
    killed: list[int] = []
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_bg_server",
        prompt="p",
        run_label="cell-bg-server",
        phase="initial",
        kill_shell=killed.append,
    )

    assert stats.exit_code == 0
    assert client.cancelled_jobs == ["job_srv_1"]
    assert client.cancel_job_quiet_args == [True]
    assert client.shell_pid_calls == ["sh_srv_1"]
    assert killed == [4321]
    assert len(client.sent_prompts) == 1, "a server cancel must not re-drive"
    assert client.call_sequence.count("wait_idle_detailed") == 1


def test_a_raising_kill_shell_seam_never_masks_the_settle(
    tmp_path: Path, monkeypatch
) -> None:
    import harness.adapters.challenge.serve as serve_mod

    monkeypatch.setattr(serve_mod, "BACKGROUND_SERVER_SILENCE_S", 0.01)
    monkeypatch.setattr(serve_mod, "BACKGROUND_SETTLE_POLL_S", 0.001)
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(2, 40, 20)
    client.running_shell_jobs_result = [
        {
            "kind": "shell",
            "id": "job_srv_err",
            "shellID": "sh_srv_err",
            "status": "running",
        }
    ]
    client.shell_pid_result = 111
    cell = _FakeCell()

    def _boom(_pid: int) -> None:
        raise RuntimeError("host kill exploded")

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_bg_server_err",
        prompt="p",
        run_label="cell-bg-server-err",
        phase="initial",
        kill_shell=_boom,
    )

    assert stats.exit_code == 0
    assert client.cancelled_jobs == ["job_srv_err"]


def test_abort_cancels_a_running_shell_job_and_kills_its_pid(
    tmp_path: Path,
) -> None:
    """interrupt + quiet job-cancel leave the shell PROCESS alive: the abort
    path captures the running shell's pid BEFORE the abort, then cancels and
    kills it AFTER."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _metrics(1, 10, 5)
    job = {
        "kind": "shell",
        "id": "job_abort_1",
        "shellID": "sh_abort_1",
        "status": "running",
        "command": "python -m http.server",
    }
    # The first (and only needed) read is the abort capture; the settle after
    # the recovery re-drive sees no running shell.
    client.running_shell_jobs_script = [[job]]
    client.shell_pid_result = 9876
    client.wait_script = [(False, "stalled"), (True, "idle")]
    killed: list[int] = []
    cell = _FakeCell()

    stats = runner._run_opencode_serve(
        active_cell=cell,
        serve_client=client,
        session_id="ses_abort_shell",
        prompt="p",
        run_label="cell-abort-shell",
        phase="initial",
        kill_shell=killed.append,
    )

    assert stats.exit_code == 0
    assert client.aborted_sessions == ["ses_abort_shell"]
    assert client.cancelled_jobs == ["job_abort_1"]
    assert client.cancel_job_quiet_args == [True]
    assert killed == [9876]
    assert cell.kill_calls == 1


def test_bench_session_title_format_is_deterministic(tmp_path: Path) -> None:
    """WO-STRIP-2b: ``bench-<variant>-<cell_ts>``, identifiably."""
    assert bench_session_title("a", 1786777435) == "bench-a-1786777435"
    assert bench_session_title("b", 1786777435) == "bench-b-1786777435"

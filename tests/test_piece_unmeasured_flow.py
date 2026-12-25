"""The piece unmeasured-grade flow: golden, regrade, wait ×3, pause, release.

A piece grade that carries ``unmeasured`` entries and nothing plainly wrong to
tell is settled by "whose fault is it": grade our own golden game, regrade the
build, wait and restart after each troubled round, and pause the operator after
three troubled rounds. Releasing that pause grades again — the model is told
nothing and the cell is never void. The two instrument grades write under
``<run_dir>/instrument/`` with ``attempt=None``, so neither counts as a model
attempt nor drives the model. Every piece instrument-fault path (twice
ungradable, a ``[setup]`` alarm whose owners passed, and "the grader gave two
answers") pauses, then re-grades on release instead of voiding the cell.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge import ChallengeRunner
from harness.cumulative.run_artifacts import cell_void
from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    F37_CHECK,
    G01_CHECK,
    ScriptedAgent,
    ScriptedGrades,
    _fail,
    _Harness,
    _pack_factory,  # noqa: F401 - shared harness import, as hard cases does
    _pass,
    _piece_plan,
    _ungradable,
    _wire_cell,
    _write_and_commit,
)

#: A real `[setup]` step: its `[needs: F92]` owner is not in the problems, so
#: every owner passed and the step's failure is the grader's own alarm.
SETUP_PROBLEM = {
    "check": "[G25] REQ-AI-TURN — the computer plays its whole roll",
    "observed": "AssertionError: [setup] [needs: F92] the game refused every move it listed",
}

#: The unmeasured check's told line: F37's `offbottom` aspect.
UNMEASURED_PROBLEM = {
    "check": "[F37]",
    "observed": "[aspect: offbottom] the pieces run off the bottom",
}


def _told(record: dict[str, Any]) -> str:
    """The first-sighting line the model is told for one problem, no full stop."""
    return ChallengeRunner._told_label(record, pass_kind="first")[0].rstrip(".")


def _agent(*, change_piece: bool = True) -> ScriptedAgent:
    """Builds phase 1 and the piece: phase 2's build commits a file unless told
    to leave the tree unchanged (the "two answers" case)."""
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        (
            _write_and_commit("public/board.html", "<div>board</div>", "piece 1")
            if change_piece
            else None
        ),
    )
    return agent


def _unmeasured() -> dict[str, Any]:
    """A piece grade with `unmeasured` entries and nothing plainly wrong."""
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [],
        "failed_gates": [],
        "unmeasured": [dict(UNMEASURED_PROBLEM, aspect="offbottom")],
    }


def _setup_alarm_report() -> dict[str, Any]:
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [dict(SETUP_PROBLEM)],
        "failed_gates": [SETUP_PROBLEM["check"]],
    }


def _cell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *grades: Any,
    agent: ScriptedAgent | None = None,
    plan: list[Phase] | None = None,
    pause_raises: bool = False,
) -> tuple[_Harness, list[dict[str, Any]], list[float]]:
    """Wire the shared cell with a scripted grader, pause recorder and no-op wait."""
    pauses: list[dict[str, Any]] = []
    waits: list[float] = []
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=plan or _piece_plan(),
        agent=agent or _agent(),
        grades=ScriptedGrades().queue(*grades),
        record_pauses=True,
    )
    recorder = h.runner._run_operator_pause

    def pause(**asked: Any) -> float:
        pauses.append(asked)
        if pause_raises:
            raise KeyboardInterrupt
        return recorder(**asked)

    monkeypatch.setattr(h.runner, "_run_operator_pause", pause)
    monkeypatch.setattr(h.runner, "_wait_one_minute", lambda: waits.append(1.0))
    return h, pauses, waits


def _golden_dir(h: _Harness) -> Path:
    return (Path(h.runner.task_dir) / "golden").resolve()


# ── STEP 1: OUR SIDE IS CLEAN, SO THE REGRADE COUNTS ────────────────────────


def test_step_1_our_side_is_clean_so_the_regrade_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    agent.phase("feedback-2", _write_and_commit("public/board.html", "fixed", "fix"))
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),  # phase 1 backend
        _unmeasured(),  # phase 2 piece grade: unmeasured-only
        _pass(),  # golden: ours is clean
        _fail(F37_CHECK),  # regrade: clean, a real failure that counts
        _pass(),  # after feedback-2 repairs
        agent=agent,
    )

    result = h.run()

    assert pauses == [] and waits == [], "a clean golden grade never pauses or waits"
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "feedback-2"]
    assert _told({"check": F37_CHECK}) in h.agent.prompts_for("feedback-2")[0], (
        "the regrade's failure is the one told"
    )
    piece_rows = [r for r in result.attempt_reports if r.get("phase_index") == 2]
    assert [r["attempt"] for r in piece_rows] == [2, 3]
    assert piece_rows[0]["verdict"] == "FAIL"
    assert piece_rows[0]["failed_gates"] == [F37_CHECK], (
        "the piece's counted grade is the regrade's report, not the unmeasured one"
    )
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False


# ── STEP 2: THE REGRADE STILL UNMEASURED OR CLEAN ───────────────────────────


def test_step_2_regrade_still_unmeasured_is_told_like_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    agent.phase("feedback-2", _write_and_commit("public/board.html", "fixed", "fix"))
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),
        _pass(),  # golden: ours is clean
        _unmeasured(),  # regrade: STILL unmeasured-only
        _pass(),  # after feedback-2 repairs
        agent=agent,
    )

    result = h.run()

    assert pauses == [] and waits == []
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "feedback-2"]
    prompt = h.agent.prompts_for("feedback-2")[0]
    assert _told(UNMEASURED_PROBLEM) in prompt, (
        "the model is told the unmeasured check's own <gate>.<aspect> line"
    )
    piece_rows = [r for r in result.attempt_reports if r.get("phase_index") == 2]
    assert piece_rows[0]["n_problems"] == 1
    assert piece_rows[0]["failed_gates"] == ["[F37]"], (
        "the synthesized failure is counted on the attempt"
    )
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


def test_step_2_regrade_clean_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),
        _pass(),  # golden: ours is clean
        _pass(),  # regrade: clean -> counts
    )

    result = h.run()

    assert pauses == [] and waits == []
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "a clean regrade tells the model nothing"
    )
    assert [r["attempt"] for r in result.attempt_reports] == [1, 2]
    assert result.attempt_reports[-1]["verdict"] == "PASS"
    assert "good-1" in h.git_tags()
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── STEP 3: TROUBLED GOLDEN → WAIT, RESTART, 3 ROUNDS → OPERATOR PAUSE ──────


def test_step_3_three_troubled_rounds_wait_twice_then_pause_operator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),  # the piece grade that starts the flow
        _unmeasured(),  # golden round 1: troubled
        _unmeasured(),  # golden round 2: troubled
        _unmeasured(),  # golden round 3: troubled -> operator pause
        pause_raises=True,  # the operator stops the run during the pause
    )

    with pytest.raises(KeyboardInterrupt):
        h.run()

    assert len(waits) == 2, "one wait after each of the first two troubled rounds"
    assert len(pauses) == 1, f"exactly one operator pause expected: {pauses}"
    pause = pauses[0]
    assert pause["kind"] == "instrument-fault"
    assert pause["told_text"] is None
    why = str(pause.get("why"))
    assert "golden game" in why and "3 rounds" in why, f"a plain why is shown: {why!r}"
    assert "Traceback" not in why
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "the model is told nothing"
    )
    golden_calls = [c for c in h.grades.calls if c.get("attempt") is None]
    assert len(golden_calls) == 3
    assert all(Path(c["worktree"]) == _golden_dir(h) for c in golden_calls)


# ── STEP 4: RELEASE RE-GRADES, THE RUN CONTINUES, NEVER VOID ────────────────


def test_step_4_release_regrades_the_run_continues_and_never_voids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    agent.phase("feedback-2", _write_and_commit("public/board.html", "fixed", "fix"))
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),
        _unmeasured(),  # golden round 1
        _unmeasured(),  # golden round 2
        _unmeasured(),  # golden round 3 -> pause; release returns cleanly
        _pass(),  # golden round 4: clean
        _fail(F37_CHECK),  # regrade round 4: clean, tellable
        _pass(),  # after feedback-2 repairs
        agent=agent,
    )

    result = h.run()

    assert waits == [1.0, 1.0]
    assert len(pauses) == 1 and pauses[0]["kind"] == "instrument-fault"
    assert pauses[0]["told_text"] is None
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "feedback-2"]
    assert _told({"check": F37_CHECK}) in h.agent.prompts_for("feedback-2")[0], (
        "releasing the pause continues to a tellable grade"
    )
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.termination_reason != "instrument_fault"
    assert result.verdict == "PASS"


# ── EXTRA GRADES ARE NOT ATTEMPTS AND ARE NEVER SHOWN ───────────────────────


def test_extra_instrument_grades_are_not_attempts_and_never_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),
        _pass(),  # golden
        _pass(),  # regrade -> the one tellable grade
    )

    result = h.run()

    assert pauses == [] and waits == []
    # ScriptedGrades raises on an over-grade, so these four calls are the whole set.
    assert len(h.grades.calls) == 4
    extra = h.grades.calls[2:]
    assert len(extra) == 2
    assert [c.get("attempt") for c in extra] == [None, None], (
        "the golden and regrade probes never pretend to be numbered attempts"
    )
    instrument_dir = (h.run_dir / "instrument").resolve()
    for call in extra:
        assert Path(call["report_path"]).parent.resolve() == instrument_dir
    golden, regrade = extra
    assert Path(golden["worktree"]) == _golden_dir(h)
    assert Path(regrade["worktree"]) == h.worktree.resolve()
    # Two attempts only: phase 1 and the single tellable piece grade.
    assert [(r["phase_index"], r["attempt"]) for r in result.attempt_reports] == [
        (1, 1),
        (2, 2),
    ]
    # The extra grades never drove the model.
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"]
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── THE OTHER PIECE INSTRUMENT-FAULT PATHS RELEASE RE-GRADES ────────────────


def test_setup_alarm_on_a_piece_pauses_then_release_regrades_and_never_voids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _setup_alarm_report(),  # [setup] step failed while its needs passed
        _setup_alarm_report(),  # graded once more by itself: the same again
        _pass(),  # release re-grades and passes
    )

    result = h.run()

    assert waits == []
    assert len(pauses) == 1, f"the setup alarm pauses the operator: {pauses}"
    pause = pauses[0]
    assert pause["kind"] == "instrument-fault"
    assert pause["told_text"] is None
    assert "G25" in str(pause.get("why")), "the operator sees the alarmed step"
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "the model is told nothing"
    )
    assert [c.get("attempt") for c in h.grades.calls] == [1, 2, 3, 4]
    assert not [e for e in result.piece_events if e["type"] in {"rollback", "restore"}]
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.verdict == "PASS"


def test_two_answers_on_a_piece_pauses_then_release_regrades_and_never_voids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The piece's turn changes nothing, so the failure is on the very code that
    # passed the previous piece: the grader gave two answers.
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _fail(G01_CHECK),  # an old check fails on unchanged code
        _pass(),  # release re-grades and passes
        agent=_agent(change_piece=False),
    )

    result = h.run()

    assert waits == []
    assert len(pauses) == 1, f"two answers pauses the operator: {pauses}"
    pause = pauses[0]
    assert pause["kind"] == "instrument-fault"
    assert pause["told_text"] is None
    assert "two answers" in str(pause.get("why"))
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "the model is told nothing"
    )
    assert not [e for e in result.piece_events if e["type"] in {"rollback", "restore"}]
    assert [c.get("attempt") for c in h.grades.calls] == [1, 2, 3]
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.verdict == "PASS"


# ── GUARD: A NON-PIECE PHASE STILL VOIDS WHEN GRADING MEASURED NOTHING TWICE ─


def test_a_non_piece_phase_that_cannot_be_measured_twice_still_voids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plan = [Phase(1, "Layer 3", 3, "chunk-01.md", "SPEC 1", checks=("G01",))]
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    h, pauses, waits = _cell(
        tmp_path, monkeypatch, _ungradable(), _ungradable(), agent=agent, plan=plan
    )

    result = h.run()

    assert pauses == [] and waits == []
    assert result.termination_reason == "instrument_fault"
    assert result.attempts_to_green == "INSTRUMENT_FAULT"
    assert result.attempt_reports[-1]["instrument_fault"] is True
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is True


def test_checks_that_only_wait_on_an_unmeasured_one_do_not_hide_it() -> None:
    """The board never held still: P112 is unmeasured and every check that needed a
    still board fails with nothing but ``[needs: P112]``. Those waiters are dropped,
    so the grade is unmeasured-only and the whose-fault flow starts. A real finding
    beside them stays. (12-21: in a real run the waiters made the grade look plainly
    wrong, so the flow never started and the cell stopped on a grader alarm.)"""
    runner = ChallengeRunner.__new__(ChallengeRunner)
    waiter = lambda n: {
        "check": f"[P10{n}] a check",
        "expected": "gate passes",
        "observed": "Error: [needs: P112] the board never held still at 1280×800: the board kept moving for 12 s",
    }
    report = {
        "verdict": "FAIL",
        "problems": [waiter(3), waiter(4), waiter(6)],
        "failed_gates": ["[P103] a check", "[P104] a check", "[P106] a check"],
        "unmeasured": [
            {
                "check": "P112",
                "aspect": "still",
                "observed": "the board kept moving for 12 s",
            }
        ],
    }
    assert not runner._is_unmeasured_only(report)
    cleaned = runner._drop_unmeasured_waiters(report)
    assert cleaned["problems"] == [] and cleaned["failed_gates"] == []
    assert runner._is_unmeasured_only(cleaned)
    assert report["problems"], "the original report is untouched"

    # Down the chain: P108 waits on P103, which only waited on P112.
    chained = dict(
        report,
        problems=[
            *report["problems"],
            {
                "check": "[P108] the window",
                "expected": "gate passes",
                "observed": "[aspect: none] [needs: P103] nothing of the board shows",
            },
        ],
    )
    assert runner._is_unmeasured_only(runner._drop_unmeasured_waiters(chained))

    real = {
        "check": "[P109] the board's colour",
        "expected": "gate passes",
        "observed": "[aspect: colour] the board is #000000",
    }
    mixed = dict(
        report,
        problems=[*report["problems"], real],
        failed_gates=[*report["failed_gates"], real["check"]],
    )
    kept = runner._drop_unmeasured_waiters(mixed)
    assert kept["problems"] == [real] and kept["failed_gates"] == [real["check"]]
    assert not runner._is_unmeasured_only(kept)


def _out_of_time() -> dict[str, Any]:
    """A piece grade whose only unmeasured look ran out of time."""
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [
            {
                "check": "[P603] the pips",
                "observed": "[needs: P611] there was no time left to look at a game of ours",
            }
        ],
        "failed_gates": ["[P603] the pips"],
        "unmeasured": [
            {
                "check": "P611",
                "aspect": "time",
                "observed": "there was no time left to look at a game of ours",
            }
        ],
    }


def test_our_game_with_a_failed_check_is_a_troubled_round(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ours is fine only when it passes everything: a golden grade with a problem in
    it is this machine, never a reason to tell the model (12-21)."""
    failing_golden = {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [dict(UNMEASURED_PROBLEM)],
        "failed_gates": ["[F37]"],
    }
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _unmeasured(),
        failing_golden,
        failing_golden,
        failing_golden,
        pause_raises=True,
    )
    with pytest.raises(KeyboardInterrupt):
        h.run()
    assert len(waits) == 2 and len(pauses) == 1
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "the model is told nothing"
    )


def test_running_out_of_time_is_never_told(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Our game measures fine but the build keeps running out of time: that is this
    machine, so it waits, then pauses with a plain reason, and the model hears nothing."""
    h, pauses, waits = _cell(
        tmp_path,
        monkeypatch,
        _pass(),
        _out_of_time(),  # the piece grade that starts the flow
        _pass(),
        _out_of_time(),  # round 1: ours fine, the build out of time
        _pass(),
        _out_of_time(),  # round 2
        _pass(),
        _out_of_time(),  # round 3 -> operator pause
        pause_raises=True,
    )
    with pytest.raises(KeyboardInterrupt):
        h.run()
    assert len(waits) == 2 and len(pauses) == 1
    why = str(pauses[0].get("why"))
    assert "ran out of time" in why and "does not end" in why, why
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"], (
        "the model is told nothing"
    )


def test_time_entries_are_never_counted_as_failed() -> None:
    runner = ChallengeRunner.__new__(ChallengeRunner)
    report = _out_of_time()
    report["unmeasured"].append(
        {
            "check": "P112",
            "aspect": "still",
            "observed": "the board kept moving for 12 s",
        }
    )
    counted = runner._unmeasured_counted_as_failed(
        runner._drop_unmeasured_waiters(report)
    )
    assert [p["observed"] for p in counted["problems"]] == [
        "[aspect: still] the board kept moving for 12 s"
    ]

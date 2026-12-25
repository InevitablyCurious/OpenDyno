"""A fault in one of the grader's own steps never ends a run, and never reaches the model.

Run 1798213932 (2026-12-25) built its whole gameplay and was then thrown away: one
check's own step failed while the checks it named passed, and the harness raised. Thirty
true findings were waiting to be told. The operator the same day: the model has to be
able to build the product with nobody intervening. So an alarm is written down for the
operator, everything true is still told, and only a grade with NOTHING true left to tell
is graded again and then put to the operator, with the model's work kept.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _pass,
    _wire_cell,
    _write_only,
)

ALARM = {
    "check": "[F47] REQ-TURN — the turn waits for End Turn",
    "observed": "Error: [setup] [needs: F03] the grader could not read its own picture",
}
FOUND = {
    "check": "[F64] REQ-FASTFORWARD-SHOW — the Fast Forward button appears only in a race",
    "observed": "Error: [aspect: shown] no Fast Forward button showed in a race",
}
PLAN = [
    Phase(1, "Layer 3 — one", 3, "chunk-01.md", "SPEC 1"),
    Phase(2, "Layer 3 — two", 3, "chunk-02.md", "SPEC 2"),
]


def _report(*problems: dict[str, str]) -> dict[str, Any]:
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": list(problems),
        "failed_gates": [p["check"] for p in problems],
    }


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, grades: ScriptedGrades, rounds: int
) -> tuple[Any, Any]:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1", _write_only("public/app.js", "v1"))
    agent.phase("initial-chunk-2")
    for i in range(rounds):
        agent.phase(f"feedback-{i + 1}", _write_only("public/app.js", f"v{i + 2}"))
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=PLAN,
        agent=agent,
        grades=grades,
        record_pauses=True,
    )
    return h, h.run()


def test_an_alarm_beside_a_true_finding_tells_the_finding_and_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grades = ScriptedGrades().queue(_report(ALARM, FOUND), _pass(), _pass())
    h, result = _run(monkeypatch, tmp_path, grades, rounds=1)
    assert result.verdict == "PASS"
    assert h.pauses == []
    told = next(c["prompt"] for c in h.agent.calls if c["phase"].startswith("feedback"))
    assert "Fast Forward" in told
    assert "could not read its own picture" not in told
    assert result.attempt_reports[0]["grader_alarms"] == [ALARM["check"]]


def test_an_alarm_alone_is_graded_again_and_costs_the_model_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grades = ScriptedGrades().queue(_report(ALARM), _pass(), _pass())
    h, result = _run(monkeypatch, tmp_path, grades, rounds=0)
    assert result.verdict == "PASS"
    assert h.pauses == []
    assert not [p for p in h.agent.phases() if p.startswith("feedback")]
    # The grade that measured nothing of the model's is not one of its failures.
    assert result.attempts_to_green == 0
    assert result.attempt_reports[0]["instrument_fault"] is True


def test_an_alarm_alone_twice_asks_the_operator_and_keeps_the_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grades = ScriptedGrades().queue(_report(ALARM), _report(ALARM), _pass(), _pass())
    h, result = _run(monkeypatch, tmp_path, grades, rounds=0)
    assert h.pauses == [("instrument-fault", None)]
    assert result.verdict == "PASS"
    assert result.attempts_to_green == 0
    assert not [p for p in h.agent.phases() if p.startswith("feedback")]


def test_findings_that_all_wait_on_something_do_not_crash_either(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    waiting = {
        "check": "[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out",
        "observed": "never evaluated: the suite stopped before this check",
    }
    grades = ScriptedGrades().queue(_report(waiting), _pass(), _pass())
    h, result = _run(monkeypatch, tmp_path, grades, rounds=0)
    assert result.verdict == "PASS"
    assert h.pauses == []

""" "That fixed it" is said in the phase the fix was made in, never carried into a later one.

Jerry, 2026-12-24: "drop it". Run 1798026479 fixed a cube rule in phase 3 and passed
phases 4 to 9; phase 10's first failure then opened with "That fixed it" about the
cube, above the checkers. The round that passes a phase tells nothing, so the note
had nowhere to go but the next failure, however many phases later.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _pass,
    _wire_cell,
    _write_and_commit,
)

_A = "[G20] REQ-CUBE-STATE — redoubling when the cube is already yours"
_B = "[G13] REQ-TURN — End Turn accepted early"


def _fail(check: str, observed: str) -> dict:
    report = json.loads(json.dumps(_pass()))
    report.update(
        verdict="FAIL",
        problems=[{"check": check, "expected": "passes", "observed": observed}],
        failed_gates=[check],
    )
    return report


def _message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, same_phase: bool
) -> str:
    plan = [Phase(1, "Backend 1", None, "chunk-01.md", "SPEC 1", checks=["G20", "G13"])]
    steps = ["initial-chunk-1", "feedback-1", "feedback-2"]
    a = _fail(
        _A,
        "AssertionError: [aspect: redouble] the cube is worth 2 and the player owns it",
    )
    b = _fail(
        _B, "AssertionError: [aspect: endturn] End Turn takes your state to turn black"
    )
    grades = [a, b, _pass()]
    if not same_phase:
        plan.append(
            Phase(2, "Backend 2", None, "chunk-02.md", "SPEC 2", checks=["G20", "G13"])
        )
        steps = ["initial-chunk-1", "feedback-1", "initial-chunk-2", "feedback-3"]
        grades = [a, _pass(), b, _pass()]
    agent = ScriptedAgent()
    for i, step in enumerate(steps):
        agent.phase(step, _write_and_commit(f"src/round{i}.txt", str(i), f"round {i}"))
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=plan,
        agent=agent,
        grades=ScriptedGrades().queue(*grades),
    )
    h.run()
    told = agent.prompts_for(steps[-1])
    assert told, "the second failing round sent no message"
    return told[0]


def test_a_fix_is_acknowledged_in_its_own_phase(tmp_path, monkeypatch) -> None:
    assert "checks pass now" in _message(tmp_path, monkeypatch, same_phase=True)


def test_a_fix_from_an_earlier_phase_is_not_brought_up_again(
    tmp_path, monkeypatch
) -> None:
    message = _message(tmp_path, monkeypatch, same_phase=False)
    assert "End Turn" in message
    assert "checks pass now" not in message and "That fixed it" not in message

"""What worked last round and is broken now is told at once, whatever its stage.

The operator, 2026-12-25: "Yes, tell it". Run 1798229596 mended the end of the player's
turn (stage 10) and lost the code that rolls for the computer (stage 12) on the way. In
the player's order the model would have heard of it two stages later, with more built on
top. So a check that passed the round before joins the message under "These were working
last time, and they're broken now", and stays in it until it passes. Everything else
keeps the player's order. A board piece still answers a break by rolling back.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge.runner import ChallengeRunner
from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _pass,
    _wire_cell,
    _write_only,
)

TURN = {
    "check": "[F47] REQ-TURN — the turn waits for End Turn",
    "observed": "Error: [aspect: endsitself] My turn ended by itself",
}
COMPUTER = {
    "check": "[F62] REQ-PACING — the computer's turn is paced so its dice and moves can be followed",
    "observed": "Error: [aspect: turn] after End Turn the computer never moved",
}
LATER = {
    "check": "[F64] REQ-FASTFORWARD-SHOW — the Fast Forward button appears only in a race",
    "observed": "Error: [aspect: shown] no Fast Forward button showed in a race",
}
BROKEN_NOW = "These were working last time, and they're broken now:"
COMPUTER_LINE = "After my last move, the computer's turn"
PLAN = [
    Phase(1, "Layer 3 — one", 3, "chunk-01.md", "SPEC 1", checks=("F47", "F62", "F64"))
]


def _report(*problems: dict[str, str]) -> dict[str, Any]:
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": list(problems),
        "failed_gates": [p["check"] for p in problems],
    }


def _told(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *reports: dict[str, Any], **kw: Any
) -> list[str]:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1", _write_only("public/app.js", "v0"))
    for i in range(len(reports)):
        agent.phase(f"feedback-{i + 1}", _write_only("public/app.js", f"v{i + 1}"))
    grades = ScriptedGrades().queue(*reports, _pass())
    h = _wire_cell(tmp_path, monkeypatch, plan=PLAN, agent=agent, grades=grades, **kw)
    assert h.run().verdict == "PASS"
    return [c["prompt"] for c in h.agent.calls if c["phase"].startswith("feedback")]


def test_a_later_stage_that_broke_is_told_with_the_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first, second, third, fourth = _told(
        monkeypatch,
        tmp_path,
        _report(TURN, LATER),
        _report(TURN, LATER, COMPUTER),  # broke the computer's turn
        _report(TURN, LATER, COMPUTER),  # and didn't mend it
        _report(TURN, LATER),  # mended
    )
    assert (
        COMPUTER_LINE not in first
        and "Fast Forward" not in first.split("fastForwardBtn")[0]
    )
    assert BROKEN_NOW in second
    assert (
        second.index(BROKEN_NOW)
        < second.index(COMPUTER_LINE)
        < second.index("I'd played both my numbers")
    )
    # Not mended: told again, as still there, never as newly broken.
    assert "the computer's turn still never went through" in third
    assert BROKEN_NOW not in third
    # Mended: said so, and gone.
    assert COMPUTER_LINE in fourth.split("Before the list")[0]
    assert COMPUTER_LINE not in fourth.split("Before the list")[1]
    # What never worked keeps the player's order all the way.
    for prompt in (first, second, third, fourth):
        assert "no Fast Forward button showed" not in prompt


def test_another_fault_of_the_same_check_keeps_its_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The computer's turn broke and was mended; the same check now finds its dice wrong,
    # which never worked: that waits for its stage.
    dice = {
        **COMPUTER,
        "observed": "Error: [aspect: dice] [seen: no dice of its own came up at all] x",
    }
    _, second, third = _told(
        monkeypatch,
        tmp_path,
        _report(TURN),
        _report(TURN, COMPUTER),
        _report(TURN, dice),
    )
    assert COMPUTER_LINE in second
    assert "without showing me its dice first" not in third


def test_unchanged_code_broke_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1", _write_only("public/app.js", "v0"))
    agent.phase("feedback-1")
    agent.phase("feedback-2", _write_only("public/app.js", "v2"))
    grades = ScriptedGrades().queue(_report(TURN), _report(TURN, COMPUTER), _pass())
    h = _wire_cell(tmp_path, monkeypatch, plan=PLAN, agent=agent, grades=grades)
    h.run()
    second = h.agent.prompts_for("feedback-2")[0]
    assert COMPUTER_LINE not in second and BROKEN_NOW not in second


@pytest.mark.parametrize("carried", [True, False])
def test_a_restart_remembers_the_round_before_only_when_it_is_carried(
    tmp_path: Path, carried: bool
) -> None:
    runner = ChallengeRunner.__new__(ChallengeRunner)
    runner.resume_checkpoint = {"dir": str(tmp_path)}
    if carried:
        (tmp_path / "previous-round.json").write_text(
            json.dumps({**_report(TURN), "phase_index": 13, "state_hash": "a"}),
            encoding="utf-8",
        )
    before = runner._round_before_resume()
    if not carried:
        assert before is None
        return
    assert before == {
        "phase_index": 13,
        "state_hash": "a",
        "failed_gates": [TURN["check"]],
        "failing_aspects": {TURN["check"]: ["endsitself"]},
    }


def test_a_carried_round_that_says_too_little_is_refused(tmp_path: Path) -> None:
    runner = ChallengeRunner.__new__(ChallengeRunner)
    runner.resume_checkpoint = {"dir": str(tmp_path)}
    (tmp_path / "previous-round.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="failed_gates"):
        runner._round_before_resume()

"""A complaint with a name of its own is said to be fixed like any other.

A step several checks take on their way (``STEP.<aspect>``) and a refused debug route are
one complaint each, whichever check met them, so their ids are no check's and have no
stage. Run 1798234498 (2026-12-25) mended the tied opening it had been told of, and the
harness crashed placing "that fixed it" in the player's order: the first such complaint a
model had ever mended. Every step line there is goes through whole rounds here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge.feedback import load_feedback_overrides_from_failures
from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _pass,
    _wire_cell,
    _write_only,
)

REPO = Path(__file__).resolve().parents[1]
LINES = load_feedback_overrides_from_failures(REPO / "task/backgammon/prompts")
STEPS = sorted(k.split(".", 1)[1] for k in LINES if k.startswith("STEP."))
PLAN = [Phase(1, "Layer 3 — one", 3, "chunk-01.md", "SPEC 1")]
F47 = "[F47] REQ-TURN — the turn waits for End Turn"
F100 = "[F100] REQ-TURN — a half-played turn waits for End Turn too"
LATER = {
    "check": "[F64] REQ-FASTFORWARD-SHOW — the Fast Forward button appears only in a race",
    "observed": "Error: [aspect: shown] no Fast Forward button showed in a race",
}


def _step(check: str, aspect: str) -> dict[str, str]:
    return {"check": check, "observed": f"Error: [aspect: {aspect}] [seen: x y z] x"}


def _report(*problems: dict[str, str]) -> dict[str, Any]:
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": list(problems),
        "failed_gates": [p["check"] for p in problems],
    }


def _rounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *reports: dict[str, Any]
) -> list[str]:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1", _write_only("public/app.js", "v0"))
    for i in range(len(reports)):
        agent.phase(f"feedback-{i + 1}", _write_only("public/app.js", f"v{i + 1}"))
    grades = ScriptedGrades().queue(*reports, _pass())
    h = _wire_cell(tmp_path, monkeypatch, plan=PLAN, agent=agent, grades=grades)
    assert h.run().verdict == "PASS"
    return [c["prompt"] for c in h.agent.calls if c["phase"].startswith("feedback")]


def _says(aspect: str) -> str:
    """The line up to what was seen."""
    return LINES[f"STEP.{aspect}"]["first"].split("{seen", 1)[0].strip()


@pytest.mark.parametrize("aspect", STEPS)
def test_every_step_can_be_mended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, aspect: str
) -> None:
    first, second = _rounds(
        monkeypatch, tmp_path, _report(_step(F47, aspect), LATER), _report(LATER)
    )
    assert _says(aspect) in first
    fixed, _, rest = second.partition("Before the list")
    assert _says(aspect) in fixed
    assert _says(aspect) not in rest


def test_a_step_another_check_still_meets_is_not_mended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, second = _rounds(
        monkeypatch,
        tmp_path,
        _report(_step(F47, "nohints"), _step(F100, "nohints")),
        _report(_step(F47, "nohints")),
    )
    assert _says("nohints") not in second.partition("Before the list")[0]


def test_a_refused_route_can_be_mended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = {
        "check": F47,
        "observed": "Error: SETUP REFUSED: /api/debug/roll queued [6,5] and the roll came up [1,2]",
    }
    _, second = _rounds(monkeypatch, tmp_path, _report(refused, LATER), _report(LATER))
    assert "debug endpoint" in second.partition("Before the list")[0]

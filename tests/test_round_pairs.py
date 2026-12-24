"""Two rounds through the real runner: what the model is told the second time must be true.

WHY (12-23, run 1798000481): every grade was proven alone, but what the model hears
in round two depends on round one: "that fixed it", "still", "broken now". The
same refused setup met two different checks in two rounds, and the model was told
it was fixed and broken in one message. No test had fed two real grades in a row.

THE ORACLE NEEDS NO JUDGEMENT. A broken copy graded twice is the same code both
times, so round two can report nothing fixed and nothing newly broken: whatever it
says under those headings is false. The pairs come from real grades of the
mutation sweep's broken copies (tools/mutants --keep, run twice):

    ROUND_PAIRS_DIRS=<kept work_root of run 1>:<kept work_root of run 2> \\
        .venv/bin/python -m pytest -q -n 8 tests/test_round_pairs.py

Without the variable the test is skipped: it reads grades, it doesn't make them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from harness.prompt_pack import Phase, PromptPack
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _pass,
    _wire_cell,
    _write_and_commit,
)

REPO = Path(__file__).resolve().parents[1]
PROMPTS = REPO / "task" / "backgammon" / "prompts"
_DIRS = os.environ.get("ROUND_PAIRS_DIRS", "")
_FIXED = "checks pass now"
_BROKEN_NOW = "broken now"


def _pairs() -> list[tuple[str, Path, Path]]:
    if ":" not in _DIRS:
        return []
    first, second = (Path(p) for p in _DIRS.split(":", 1))
    out = []
    for report in sorted(first.glob("*-report.json")):
        twin = second / report.name
        if twin.is_file():
            out.append((report.name.removesuffix("-report.json"), report, twin))
    return out


def _phase_of(row_id: str) -> int:
    m = re.search(r"-p(\d)$", row_id)
    return int(m.group(1)) if m else 3


def _failing(report: dict[str, Any]) -> bool:
    return str(report.get("verdict")) != "PASS" and bool(report.get("problems"))


PAIRS = _pairs()


@pytest.mark.skipif(
    not PAIRS, reason="set ROUND_PAIRS_DIRS to two kept sweep work roots"
)
@pytest.mark.parametrize("row_id,first,second", PAIRS, ids=[p[0] for p in PAIRS])
def test_the_same_build_graded_twice_reports_nothing_fixed_or_newly_broken(
    row_id: str,
    first: Path,
    second: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    one = json.loads(first.read_text(encoding="utf-8"))
    two = json.loads(second.read_text(encoding="utf-8"))
    if not (_failing(one) and _failing(two)):
        pytest.skip("both grades must fail for a round-two message to exist")

    checks = PromptPack(PROMPTS).cumulative_checks(_phase_of(row_id))
    plan = [Phase(1, "Backend", None, "chunk-01.md", "SPEC 1", checks=checks)]
    agent = ScriptedAgent()
    for i, phase in enumerate(("initial-chunk-1", "feedback-1", "feedback-2")):
        agent.phase(phase, _write_and_commit(f"src/round{i}.txt", str(i), f"round {i}"))
    grades = ScriptedGrades().queue(one, two, _pass())
    h = _wire_cell(tmp_path, monkeypatch, plan=plan, agent=agent, grades=grades)
    h.run()

    told = agent.prompts_for("feedback-2")
    assert told, f"{row_id}: no round-two message was sent"
    message = told[0]
    wrong = [w for w in (_FIXED, _BROKEN_NOW) if w in message]
    assert not wrong, (
        f"{row_id}: the same code graded twice, and round two says {wrong}:\n{message[:1800]}"
    )


def test_the_pairs_tool_is_reachable() -> None:
    """The kept-report pairing never silently finds nothing when it is asked to run."""
    if ":" in _DIRS:
        assert PAIRS, f"ROUND_PAIRS_DIRS={_DIRS} holds no matching *-report.json pairs"
    assert (
        subprocess.run(
            ["git", "--version"], capture_output=True, check=False
        ).returncode
        == 0
    )

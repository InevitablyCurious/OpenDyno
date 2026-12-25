"""A step on the way to a check's subject says what it met, never the check's own line.

Many gameplay checks take the same steps before they reach what they judge: the
board is on the screen, a piece can be picked up, a hint comes, the computer's
offer shows. Until 2026-12-25 some 140 such steps named no aspect, so a step that
failed spoke its check's GENERAL line — about something the check never reached. A
page whose board was gone after a reload would have heard "When the game ends, it
doesn't tell me I won". Each names itself now, and one line per step,
``STEP.<aspect>`` (prompts/failures/STEP.*.md), serves every check that takes it.

What this file holds:

* every step in the source renders its own line, through the runner's own path,
  with what that place saw, for the first telling and the repeat;
* the same step met by two checks is one complaint, told once;
* no step in a gameplay check is left with only ``[needs: …]`` (it would speak its
  check's general line), beside the few that ARE their check's subject.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.adapters.challenge.feedback import load_feedback_overrides_from_failures
from harness.adapters.challenge.runner import ChallengeRunner

REPO = Path(__file__).resolve().parents[1]
FRONTEND = REPO / "grader/frontend"
LINES = load_feedback_overrides_from_failures(REPO / "task/backgammon/prompts")
STEPS = {k.split(".", 1)[1]: v for k, v in LINES.items() if k.startswith("STEP.")}

#: Steps that wait on another check AND are their own check's subject: the general
#: line is the true one.
_SUBJECTS = {
    "",  # the pop-up's title has no "win" in it (F46), read by its own matcher
    'the double offer showed internal math: "${offered}"',
    'the accept showed internal math: "${accepted}"',
    'the decline showed internal math: "${declined}"',
    'the ${id} element holds "${held}"',
    "no way to take the double after the reload",
    "no way to pass the double after the reload",
    "board never appeared at ${origin}",
    "points never rendered at ${origin}",
    "checkers never rendered at ${origin}",
    "${seenMarker(",
    "${(err as Error).message}",
    "board geometry never drew: no point renders a visible triangle within 5000ms (${showing} pieces showing)",
}

_MARKED = re.compile(r"[\"'`](\[aspect: ([a-z]+)\][^\n]*)")
_NEEDS_ONLY = re.compile(r"""(["'`])((?:\[needs: [^\]]*\]\s*)+)((?:(?!\1)[^\n])*)\1""")


def _source_lines() -> list[tuple[str, int, str]]:
    return [
        (path.name, i, line)
        for path in sorted(FRONTEND.glob("*.ts"))
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if not line.strip().startswith(("//", "*"))
    ]


def _places() -> list[tuple[str, str, str]]:
    """Every step in the source: where, its aspect, and the words it saw."""
    found = []
    for name, i, line in _source_lines():
        for m in _MARKED.finditer(line):
            if m.group(2) not in STEPS:
                continue
            seen = re.search(r'seenMarker\("((?:[^"\\]|\\.)*)"\)', m.group(1))
            words = seen.group(1).replace('\\"', '"') if seen else ""
            if not words and "seenMarker(" in m.group(1):
                words = "what this place saw"  # worked out as it runs
            found.append((f"{name}:{i}", m.group(2), words))
        for m in re.finditer(r'boardUp\(page, "([^"]+)"\)', line):
            found.append((f"{name}:{i}", "noboard", m.group(1)))
    return found


def _record(gate: str, aspect: str, words: str) -> dict[str, str]:
    seen = f"[seen: {words}] " if words else ""
    return {
        "check": f"[{gate}] REQ-X — a check on its way",
        "observed": f"Error: [aspect: {aspect}] {seen}the step failed\n\nexpect(received)",
    }


def test_the_scan_sees_the_steps() -> None:
    places = _places()
    assert len(places) > 100, "the scan is broken, or the steps lost their names"
    assert {a for _, a, _ in places} == set(STEPS), (
        "a STEP line no step speaks, or a step with no line"
    )


@pytest.mark.parametrize("pass_kind", ["first", "repeat"])
def test_every_step_is_told_in_its_own_words(pass_kind: str) -> None:
    for where, aspect, words in _places():
        line = STEPS[aspect][pass_kind]
        record = _record("F12", aspect, words)
        told = ChallengeRunner._build_feedback_prompt(
            problems=[record],
            repeat_complaints={ChallengeRunner._complaint_id(record)}
            if pass_kind == "repeat"
            else set(),
        )
        assert LINES["F12"]["first"] not in told and LINES["F12"]["repeat"] not in told
        assert line.split("{seen", 1)[0].strip() in told, (where, aspect)
        if "{seen" in line:
            assert words, f"{where}: [aspect: {aspect}] doesn't say what it saw"
            assert words in told, (where, words)


def test_the_same_step_met_by_two_checks_is_one_complaint() -> None:
    a, b = _record("F12", "noboard", "x"), _record("F56", "noboard", "x")
    assert ChallengeRunner._complaint_id(a) == ChallengeRunner._complaint_id(b)
    # A check's own aspect of the same name keeps its own line.
    own = next(k for k in LINES if k.count(".") == 1 and k.startswith("F"))
    gate, aspect = own.split(".")
    assert ChallengeRunner._aspect_line_key(own, aspect) == own


def test_no_gameplay_step_is_left_to_speak_its_checks_line() -> None:
    left = [
        f"{name}:{i} {m.group(0)[:120]}"
        for name, i, line in _source_lines()
        for m in _NEEDS_ONLY.finditer(line)
        if "[aspect:" not in line[: m.end()].rsplit(m.group(1), 2)[0][-200:]
        and m.group(3).strip() not in _SUBJECTS
    ]
    assert not left, "give the step a STEP aspect with what it saw:\n" + "\n".join(left)


def test_the_same_step_met_by_two_checks_is_said_once_in_a_message() -> None:
    # Each saw it on a piece of its own, so the two lines differ: told twice, they read
    # as two faults (run 1798213932's missing hints, met by F59 and F47).
    a = _record("F59", "nohints", "I clicked my piece on 13")
    b = _record("F47", "nohints", "I clicked every piece that could move")
    told = ChallengeRunner._build_feedback_prompt(problems=[a, b])
    assert told.count("no hint came for it") == 1
    assert "I clicked my piece on 13" in told

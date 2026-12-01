"""A line that says which parts are wrong names them in a player's words.

The operator, 2026-12-01, on F35.controls "Some of the buttons and game info aren't on
the right of the board, like I asked.": "if the buttons on the right are wrong we should
either tell them what is missing (more work on the grader side) or reference the build
spec". The layout check names the items it found out of place (`[parts: …]`, from its
own name map, grader/frontend/layout.spec.ts PLAYER_NAME), the line says them
(`{parts}`), and the brief's layout sentence comes back word for word (respec/F35.md).
"""

import re
from pathlib import Path

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.feedback import load_feedback_overrides_from_failures

REPO = Path(__file__).resolve().parents[1]
PROMPTS = REPO / "task" / "backgammon" / "prompts"
GRADER = REPO / "grader"
CONTROLS = "[F35] REQ-LAYOUT — board and controls placement"
TWO_OFF = (
    "Error: [aspect: controls] [brief] [parts: the difficulty setting and the New Game button] "
    "at 1280×800 not right of the board (it ends at x=1037): difficulty, newGameBtn\n\n"
    "expect(received).toEqual(expected)"
)


def test_the_line_names_the_parts_the_check_found() -> None:
    told = [{"check": CONTROLS, "observed": TWO_OFF}]
    prompt = ChallengeRunner._build_feedback_prompt(problems=told)
    assert (
        "I find the difficulty setting and the New Game button somewhere else on the page"
        in prompt
    )
    assert "{parts}" not in prompt and "[parts:" not in prompt
    assert "like I asked" not in prompt


def test_the_brief_comes_back_with_the_layout_lines() -> None:
    for observed in (
        TWO_OFF,
        "Error: [brief] at 1280×800 none of the buttons and game info is right of the board",
    ):
        respec = ChallengeRunner._respec_for(
            [{"check": CONTROLS, "observed": observed}]
        )
        assert len(respec) == 1
        assert "- The board should be on the left and fill the screen" in respec[0]
    # The left-edge measurement is the team's, and states the rough rule itself.
    leftedge = "Error: [aspect: leftedge] at 1280×800 the board starts at x=200, too far in from the left edge"
    assert (
        ChallengeRunner._respec_for([{"check": CONTROLS, "observed": leftedge}]) == []
    )


def test_pieces_drawn_early_hand_back_the_brief() -> None:
    told = [
        {
            "check": "[F91] REQ-RENDER — no pieces before the pieces layer",
            "observed": "Error: [brief] at layer 1 30 pieces are drawn on the board: expected 30 to be 0",
        }
    ]
    respec = ChallengeRunner._respec_for(told)
    assert len(respec) == 1 and "Draw NO pieces in this phase" in respec[0]


def test_the_parts_marker_never_reaches_a_measured_line() -> None:
    line = ChallengeRunner._fill_measured("Their measurements: {measured}.", TWO_OFF)
    assert line == (
        "Their measurements: at 1280×800 not right of the board (it ends at x=1037): "
        "difficulty, newGameBtn."
    )


def test_a_parts_marker_on_a_later_line_is_not_read() -> None:
    # Markers are read from the message alone (stages.finding_message): a code frame
    # showing a neighbouring assertion never names the parts.
    observed = "Error: [aspect: controls] at 1280×800 not right\n\n  > 12 | `[parts: the Roll button]`"
    assert (
        ChallengeRunner._fill_parts("I find {parts}.", observed)
        == "I find some of them."
    )


_TITLE = re.compile(r"""\b(?:test|it)\(\s*["'`]\[([A-Z]+[0-9]*)\]""")


def _assertions_with(gate: str, aspect: str) -> list[str]:
    """The source lines of `gate`'s test that carry `[aspect: <aspect>]`."""
    found: list[str] = []
    for path in GRADER.glob("frontend/*.spec.ts"):
        owner = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if m := _TITLE.search(line):
                owner = m.group(1)
            if owner == gate and f"[aspect: {aspect}]" in line:
                found.append(line)
    return found


def test_every_parts_line_has_a_check_that_names_the_parts() -> None:
    lines = load_feedback_overrides_from_failures(PROMPTS)
    keys = [
        k
        for k, v in lines.items()
        if "{parts}" in v["first"] or "{parts}" in v["repeat"]
    ]
    assert keys, "no line says {parts} — the scan is broken"
    for key in keys:
        gate, _, aspect = key.partition(".")
        assert aspect, f"{key}: a {{parts}} line belongs to one aspect"
        sources = _assertions_with(gate, aspect)
        assert sources, f"{key}: no assertion carries [aspect: {aspect}]"
        for src in sources:
            assert "partsMarker(" in src or "[parts:" in src, (
                f"{key}: its assertion names no parts, and the line would say 'some of them': {src.strip()}"
            )


def test_the_name_map_covers_every_item_the_layout_check_places() -> None:
    src = (GRADER / "frontend" / "layout.spec.ts").read_text(encoding="utf-8")
    right = re.search(r"const RIGHT_SIDE = \[(.*?)\];", src, re.DOTALL)
    names = re.search(
        r"const PLAYER_NAME: Record<string, string> = \{(.*?)\};", src, re.DOTALL
    )
    assert right and names
    placed = set(re.findall(r'"(\w+)"', right.group(1)))
    named = set(re.findall(r"^\s*(\w+):", names.group(1), re.MULTILINE))
    assert placed == named, (
        f"named but not placed {named - placed}; placed but not named {placed - named}"
    )

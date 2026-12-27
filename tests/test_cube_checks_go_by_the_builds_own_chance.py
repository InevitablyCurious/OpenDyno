"""The cube checks take their races from the build's own win chance, never from a list of ours.

chunk-02 leaves the win-chance formula open ("Any function with those properties is fine"), so where
the computer doubles, in pips, is the build's own. Run 1798355261's doubles from 76 pips ahead; our
longest race was 57, and it was told four times that its computer never offers.

Held here: every allowed chance on the list (grader/fixtures/win-chances.ts) is planted as a correct
computer in the AI, server and gameplay phases; and a check that waits for the computer's double gets
its race from lib/cube-parts.ts.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "tools" / "faults" / "catalogue"
CHANCES = dict(
    re.findall(
        r'^  (\w+): "(.*)",$',
        (ROOT / "grader/fixtures/win-chances.ts").read_text(encoding="utf-8"),
        re.M,
    )
)

#: Checks that name the computer's offer and need no race it is ahead in, each with why.
NEEDS_NO_RACE = {
    "F88": "steps past an offer; the opening is even",
    "F48": "steps past an offer after a no-move turn",
    "G12": "the cube functions themselves, one race from each part (onePerPart)",
    "G15": "a whole game, which answers whatever offer comes",
    "G20": "the player's double, at an even race: every allowed chance is 0.5 there",
    "G25": "steps past an offer to the computer's move",
    "G31": "the opening, before any double",
    "G32": "a stuck computer; answers an offer if one comes",
    "G33": "an even start, where no allowed chance is inside the window",
    "G40": "the shape of the answer, whatever it is",
    "G42": "the same answer twice, whatever it is",
}


def _rows(name: str) -> dict[str, dict]:
    rows = json.loads((CATALOGUE / f"{name}.json").read_text(encoding="utf-8"))
    return {row["id"]: row for row in rows}


def test_every_allowed_chance_is_planted_as_a_correct_computer() -> None:
    assert len(CHANCES) >= 9
    for catalogue, prefix in (
        ("ai", "AI"),
        ("server", "SERVER"),
        ("board-l3", "BOARD-L3"),
    ):
        rows = _rows(catalogue)
        for name, body in CHANCES.items():
            row = rows.get(f"{prefix}-CHANCE-{name.upper()}-PASS")
            assert row is not None, f"{catalogue}: no correct computer with {name}"
            assert row["expect"] == {"pass": True}
            planted = "".join(part["new"] for part in row["plant"]["replace"])
            assert f"return {body};" in planted, (
                f"{row['id']} plants another chance than the list's"
            )


def test_a_computer_that_is_right_in_its_own_way_is_graded_in_every_phase_that_meets_it() -> (
    None
):
    """A copy with another chance stood in the AI phase alone, and the server phase failed it."""
    phases = {
        "AI": _rows("ai"),
        "SERVER": _rows("server"),
        "BOARD-L3": _rows("board-l3"),
    }
    ways = {
        prefix: {
            row_id.removeprefix(f"{prefix}-")
            for row_id, row in rows.items()
            if re.match(rf"{prefix}-(?:CHANCE|STYLE)-", row_id)
            and row["expect"] == {"pass": True}
        }
        for prefix, rows in phases.items()
    }
    assert ways["AI"] == ways["SERVER"] == ways["BOARD-L3"]
    assert {way.split("-")[0] for way in ways["AI"]} == {"CHANCE", "STYLE"}


def test_broken_computers_are_planted_with_other_chances_than_ours() -> None:
    for catalogue, least in (("ai", 25), ("server", 16), ("board-l3", 3)):
        broken = [
            row
            for row in _rows(catalogue).values()
            if "-CHANCE-" in row["id"] and "told" in row["expect"]
        ]
        assert len(broken) >= least, f"{catalogue}: {len(broken)}"


def test_a_check_that_waits_for_the_computers_double_gets_its_race_from_the_parts() -> (
    None
):
    waits = re.compile(r"doubleOffered|nooffer|shouldAiDouble|double/respond")
    takes = re.compile(r"\b(?:offerRace|offerRaces|offeredRace)\(")
    loose = []
    for path in sorted((ROOT / "grader").glob("*end/**/*.ts")):
        if "node_modules" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for block in re.split(r"(?m)^(?=\s*(?:test|it)\()", text)[1:]:
            name = re.search(r"\[([A-Z]\d+)\]", block[:200])
            if name is None or not waits.search(block) or takes.search(block):
                continue
            if name[1] not in NEEDS_NO_RACE:
                loose.append(f"{path.name} [{name[1]}]")
    assert loose == [], (
        "these wait for the computer's double in a race of their own: take it from "
        "lib/cube-parts.ts, or say in NEEDS_NO_RACE why no race is needed"
    )

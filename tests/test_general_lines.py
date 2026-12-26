"""General lines: the whole picture for a part when it is wrong, details when it is close.

The operator, 2026-11-11/12. A part has one GENERAL line that states what it
should look like. It is told only while one of the part's BIG findings fails;
when only details are off, each finding tells its own line. And a general line
is never reported fixed while anything it covers still fails.

The four board groups (triangles, bar, off tray, pieces) were retired 12-17;
only the fastforward part remains.
"""

from __future__ import annotations

from pathlib import Path

from harness.adapters.challenge import ChallengeRunner as R
from harness.adapters.challenge import load_feedback_overrides_from_failures
from harness.adapters.challenge.feedback import TOLD_LINE_CAP, load_general_lines

PROMPTS = Path(__file__).resolve().parents[1] / "task" / "backgammon" / "prompts"
GENERAL = load_general_lines(PROMPTS)
FASTFORWARD = GENERAL["fastforward"]


def _problem(check: str, aspect: str | None = None) -> dict[str, str]:
    observed = f"Error: [aspect: {aspect}] x" if aspect else "Error: x"
    return {"check": check, "observed": observed}


# F65 (bare) is a big finding: when it fails, Fast Forward's whole picture is wrong.
BIG = _problem(
    "[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out to a win"
)
# The three below are non-big members: details told by their own lines when close.
BETWEEN = _problem(
    "[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out to a win",
    "between",
)
SIZE = _problem(
    "[F64] REQ-FASTFORWARD-SHOW — the Fast Forward button appears only in a race",
    "size",
)
POPUP = _problem(
    "[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out to a win",
    "popup",
)


def _list(problems: list[dict[str, str]], **kw: object) -> str:
    return R._build_feedback_prompt(problems=problems, **kw)


def test_every_part_is_complete_and_fits_the_delivery_cap() -> None:
    assert set(GENERAL) == {"fastforward"}
    for part, spec in GENERAL.items():
        assert spec["line"], part
        assert len(spec["line"]) <= TOLD_LINE_CAP, part
        assert spec["big"] <= spec["members"], (
            f"{part}: a big finding that isn't a member"
        )


def test_every_member_keeps_its_own_specific_line() -> None:
    # When the picture is close a member is told its own line, so it must have one.
    lines = load_feedback_overrides_from_failures(PROMPTS)
    for part, spec in GENERAL.items():
        missing = sorted(
            k
            for k in spec["members"]
            if k not in lines and k.split(".")[0] not in lines
        )
        assert not missing, f"{part}: no specific line for {missing}"


def test_a_part_whose_picture_is_wrong_is_told_once_as_its_general_line() -> None:
    msg = _list([BIG, BETWEEN, SIZE])
    assert msg.count(FASTFORWARD["line"]) == 1
    assert "The spec has Fast Forward play both sides" not in msg.replace(
        FASTFORWARD["line"], ""
    )


def test_a_part_that_is_close_is_told_its_details_not_the_general_line() -> None:
    msg = _list([BETWEEN])
    assert FASTFORWARD["line"] not in msg
    assert "The spec has Fast Forward play both sides" in msg


def test_a_general_line_is_never_fixed_while_its_part_still_fails() -> None:
    told = {"a": FASTFORWARD["line"], "b": FASTFORWARD["line"]}
    # One of its findings passes, another still fails: nothing is fixed.
    assert (
        R._build_pass_verdict(newly_passing=["a"], told=told, still_failing=["[F65] x"])
        == ""
    )
    # Everything it covers passes: now it is fixed, quoted whole.
    verdict = R._build_pass_verdict(
        newly_passing=["a", "b"], told=told, still_failing=["[F87] x"]
    )
    assert FASTFORWARD["line"] in verdict and "…" not in verdict


def test_a_big_finding_held_back_for_a_smaller_one_still_calls_the_general_line() -> (
    None
):
    # Told: timing between moves and button size. Found but held back ([needs: F65]):
    # Fast Forward plays the race out to a win. The picture is wrong, so the general
    # line.
    msg = _list([BETWEEN, SIZE], found=[BIG, BETWEEN, SIZE])
    assert msg.count(FASTFORWARD["line"]) == 1


def test_an_aspect_detail_is_told_with_the_operators_line() -> None:
    msg = _list([POPUP])
    assert FASTFORWARD["line"] not in msg
    assert "no end-of-game pop-up appeared" in msg


def test_a_part_told_before_gets_its_specific_lines_not_the_list_again() -> None:
    # the operator, 2026-11-13: the picture once, then the specifics.
    fresh = _list([BIG])
    assert FASTFORWARD["line"] in fresh
    again = _list([BIG], repeat_parts={"fastforward"})
    assert FASTFORWARD["line"] not in again
    assert "Fast Forward didn't carry the game through to the end for me." in again
    # Told as a repeat of its own line when that line was said before.
    still = _list(
        [BIG],
        repeat_parts={"fastforward"},
        repeat_complaints={R._complaint_id(BIG)},
    )
    assert "Again Fast Forward didn't carry the game through to the end." in still


def test_what_broke_is_told_by_its_own_line_never_as_the_whole_list() -> None:
    # Run 1798251350: a play-out that stopped early headed "these were working last
    # time, and they're broken now" as the list of all six Fast Forward rules.
    played = _problem(
        "[F65] REQ-FASTFORWARD-PLAYOUT — Fast Forward plays the race out to a win",
        "played",
    )
    msg = _list([played], regressions={played["check"]})
    broke = msg.split("they're broken now")[1]
    assert "a minute later the game still wasn't over" in broke
    assert FASTFORWARD["line"] not in msg
    assert msg.count("a minute later the game still wasn't over") == 1
    # An ordinary big finding still brings the list after its own line.
    assert FASTFORWARD["line"] in _list([played])

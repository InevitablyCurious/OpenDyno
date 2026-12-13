"""A told line is one a player, or the team putting the app into service, would say.

The operator, 2026-12-12, on the whole list of told lines: does a line cover a class or one
spot; if one spot, does the grader's own measurement write it; and what would a team that
integrates a delivered app never say. The review found hand-typed spots ("with a 3 and a 4
it let me play the 3"), repeats that kept a measurement to themselves ("some of the buttons
still overlap"), claims offering two faults at once ("reads another number, or already looks
owned"), and the grader's own talk ("the page checks were not measured"). Each test here
holds one of those kinds shut.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.adapters.challenge.constants import _GRADER_DIR
from harness.prompt_pack import default_pack
from tests.test_needs_only_steps import (
    _ASPECT_RE,
    _NEEDS_RE,
    _literals,
    _strip_comments,
)

LINES: dict[str, dict[str, str]] = json.loads(
    (_GRADER_DIR / "feedback.json").read_text(encoding="utf-8")
)["gates"]
FORMS = ("first", "repeat")
_SLOT = re.compile(r"\{(?:measured|seen|parts|position|seconds)")
_TITLE = re.compile(r"""\b(?:test|it)\(\s*["'`]\[([A-Z]+[0-9]+)\]""")

# ── A spot comes from the measurement, never from the keyboard ───────────────

_SPOT = re.compile(
    r"\b(?:points?|from|to|on)\s+(?:the\s+)?\d{1,2}\b|\b\d{1,2}-point\b|\b[1-6]-[1-6]\b"
    r"|\ba \d and a \d\b|\b\d{1,2}\s*(?:->|→)\s*\d{1,2}\b"
)
#: Numbers that are the rule itself, the same on every board, not one test's spot.
_RULE = re.compile(
    r"13 to 24|12 down to 1|past point 1\b|points? 1 and 24|24 for a 1 down to 19 for a 6"
    r"|1 for a 1 up to 6 for a 6|checkers on 24, 13 and 8"
    # The starting position, and which way each side travels.
    r"|white's 2 on point 24, 5 on 13, 3 on 8 and 5 on 6|2 on point 1, 5 on 12, 3 on 17 and 5 on 19"
    r"|from our point 24 around to our point 1|from point 1 up to point 24, bearing off past 24"
)


def _hand_typed_spot(text: str) -> bool:
    return bool(_SPOT.search(_RULE.sub("", text))) and not _SLOT.search(text)


def test_no_line_names_a_spot_by_hand() -> None:
    #: The spot IS the subject: the list of the app's own state, with its format.
    ruled = {"REQ-STATE/state.points"}
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if key not in ruled and _hand_typed_spot(LINES[key][form])
    ]
    assert not found, "a spot typed by hand is true of one test only:\n" + "\n".join(
        found
    )


def test_the_spot_scan_bites() -> None:
    assert _hand_typed_spot("I had a 3 and a 4 to play, and it let me play the 3.")
    assert _hand_typed_spot("The piece on point 6 won't move.")
    assert not _hand_typed_spot("{measured}. White comes off point 6 last.")
    assert not _hand_typed_spot(
        "I expect 13 to 24 running left to right along the top."
    )


# ── A repeat says what the check measured ────────────────────────────────────

#: Checks whose message builds a value the lines leave out, and why that is right.
VAGUE_ON_PURPOSE = {
    "F17.zero": "the line already says the score it read, zero-zero",
    "F20": "the line already says where the cube went, back to the middle",
    "F28.rows": "the rows' distance in pixels is no help past the rule it states",
    "F32.blend": "two colours the eye can't tell apart are no clearer as numbers",
    "F33": "the value belongs to a failed call, told by its own line",
    "F38": "each button not showing has its own line, by name",
    "F42.onecolour": "every neighbouring pair matches: the line already says all one colour",
    "F51": "the line names the 'Match score' line it saw",
    "F59": "the value belongs to a step before the one judged",
    "F61.match": "how bright each die reads is a measure, not what a player sees",
    "F65.doubled": "how many times it asked adds nothing to 'it asked'",
    "F67": "the line is the whole rule of the behaviour",
    "F67.carry": "the value only says whether the player had rolled",
    "F71": "the value belongs to its aspects, each with its own line",
    "F78.grey": "how far two dice stand out is a measure, not what a player sees",
    "F39.frozen": "the value is the browser's own error",
    "F88.tie": "how many ties it took adds nothing to the freeze",
    "F89.rollbutton": "the value only says at which moment of the opening",
    "F92": "the new dice add nothing to 'it let me roll again'",
    "F93.moved": "the milliseconds add nothing to 'before I'd touched them'",
    "F93.readable": "how far the numbers stand out is a measure, not what a player sees",
    "F47.oneatatime": "the line already says all the moves came back at once",
    "G20": "the value belongs to its own aspect, told by that line",
}


def _measuring_messages() -> dict[str, list[str]]:
    """Line key -> the messages its check builds with a value in them."""
    found: dict[str, list[str]] = {}
    for directory in ("frontend", "backend"):
        for path in sorted((_GRADER_DIR / directory).rglob("*.ts")):
            src = _strip_comments(path.read_text(encoding="utf-8"))
            marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
            for start, literal in _literals(src):
                gate = next((g for p, g in reversed(marks) if p < start), None)
                if gate is None or "${" not in literal or "[setup]" in literal:
                    continue
                for aspect in _ASPECT_RE.findall(literal):
                    found.setdefault(f"{gate}.{aspect}", []).append(literal)
    return found


def test_a_repeat_says_what_the_check_measured() -> None:
    silent = [
        key
        for key in _measuring_messages()
        if key in LINES
        and key not in VAGUE_ON_PURPOSE
        and not any(_SLOT.search(LINES[key][form]) for form in FORMS)
    ]
    assert not silent, (
        "the check measured it and the repeat keeps it to itself — say it through "
        "{measured} (team) or {seen|…} (player): " + ", ".join(sorted(silent))
    )


def test_the_vague_list_only_names_lines_that_exist_and_stay_vague() -> None:
    stale = [
        key
        for key in VAGUE_ON_PURPOSE
        if key not in LINES or any(_SLOT.search(LINES[key][form]) for form in FORMS)
    ]
    assert not stale, f"no longer vague, or gone: {stale}"


# ── What a team would never say ──────────────────────────────────────────────

#: Two faults offered as one claim: the reader can't tell which was seen.
_EITHER_OR = re.compile(r",? or (?:it|they|it's|they're|already|else)\b", re.IGNORECASE)
#: Our own words for the paper the model was given, and for the grader's workings.
_OUR_TALK = re.compile(
    r"\bbrief\b|\bbuild spec\b|\bbuild prompt\b|\bpre-?gate\b|\bgrader\b|\bharness\b"
    r"|\bnot measured\b|\bmeasured above\b|\bbudget\b|\btestids?\b|\baspect\b",
    re.IGNORECASE,
)


def _claim(text: str) -> str:
    """The part of a line that says what was seen, before what is expected."""
    return re.split(r"I expect|The rule|\{measured\}\. ", text)[0]


def test_no_line_claims_one_fault_or_another() -> None:
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if _EITHER_OR.search(_claim(LINES[key][form]))
    ]
    assert not found, "say the one fault that was seen:\n" + "\n".join(found)


def test_no_line_speaks_the_graders_own_words() -> None:
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if _OUR_TALK.search(LINES[key][form])
    ]
    assert not found, "\n".join(found)


def test_no_measurement_speaks_the_graders_own_words() -> None:
    """The words an assertion hands to {measured} are told as they stand."""
    found = []
    for key, messages in _measuring_messages().items():
        if key not in LINES or not any("{measured}" in LINES[key][f] for f in FORMS):
            continue
        for message in messages:
            spoken = re.sub(r"\[(?:aspect|needs|seen|setup|brief)[^\]]*\]", "", message)
            spoken = re.sub(r"\$\{[^}]*\}", "", spoken)
            if hit := _OUR_TALK.search(spoken):
                found.append(f"{key}: {hit.group(0)!r} in {spoken.strip()[:160]}")
    assert not found, "\n".join(found)


# ── A step waits only on a check its own phase grades ────────────────────────


def _phase_of(token: str) -> tuple[int, int] | None:
    """First and last backend phase that grades `token`; None for the board's checks."""
    at = [
        phase.index
        for phase in default_pack().phases()
        for check in phase.checks
        if check == token or f"[{token}]" in check
    ]
    return (min(at), max(at)) if at else None


def _late_waits(src: str) -> list[tuple[str, str, str]]:
    src = _strip_comments(src)
    marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
    out = []
    for start, literal in _literals(src):
        gate = next((g for p, g in reversed(marks) if p < start), None)
        own = _phase_of(gate) if gate else None
        if own is None or _ASPECT_RE.search(literal) or "[setup]" in literal:
            continue
        for match in _NEEDS_RE.finditer(literal):
            for token in match.group(1).split():
                graded = _phase_of(token)
                if graded is None or graded[0] > own[1]:
                    out.append((gate, token, literal[:100]))
    return out


def test_no_server_step_waits_on_a_check_graded_later() -> None:
    """Run 1797136252, 2026-12-12: the computer taking the player's double and leaving the
    game held waited on F50, a page check the server phase never grades. Nothing took the
    blame, so the check's general line was told, and it was false."""
    found = [
        f"{path.name}: [{gate}] waits on {token} — {text}"
        for path in sorted((_GRADER_DIR / "backend").rglob("*.ts"))
        for gate, token, text in _late_waits(path.read_text(encoding="utf-8"))
    ]
    assert not found, "give the step its own [aspect:]:\n" + "\n".join(found)


def test_the_late_wait_scan_bites() -> None:
    planted = 'it("[G20] x", () => { expect(a, "[needs: F50] the computer never answered").toBe(1); });'
    assert [(g, t) for g, t, _ in _late_waits(planted)] == [("G20", "F50")]
    own = planted.replace("[needs: F50]", "[aspect: waiting] [needs: F50]")
    assert _late_waits(own) == []

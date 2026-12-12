"""Class C07 — Lines that say more or less than was measured.

The rule this guard pins: a told line that DECLARES a fault ("wrong",
"incorrect", "broken", "not right", "doesn't work", "won't work") must also
CARRY what makes it right — the broken rule in words, the number or quantity
that was measured, a runtime measurement slot (``{measured}`` and its kin), or
a ``[brief]`` hand-back to the model. A line that says only "the move is
wrong" forces a second round and burns a run.

The real example: R-0368 (2026-12-08, commit 46a3c29). E06.barpips said only
"pip count of a position with a checker on the bar came out wrong" (it had
dropped the "25 pips"), the model swung 0 -> 26 -> 0 across attempts, and the
fix appended the rule and its number: "a checker on the bar counts 25 pips,
and a checker borne off counts nothing." The same class holds R-0326 (E04
"named neither the position nor the engine's answer") and R-0343 (G30 "named
neither the server path nor the measured roll").

The guard is STATIC: it reads ``task/backgammon/prompts/failures/*.md`` text
and nothing else — no harness import beyond the shared guard registry, no
grader run, no network, no subprocess. The population is DERIVED from the
source text, never hardcoded: every first and repeat line is tested for the
strong-claim word scan and then for any carrier of the fix.

The exception list holds today's 22 bare-wrong lines, listed by check id below
(``E01``, ``F06``, ``F29.place``, ``F34``, ``F39.moves``, ``F90``,
``G03.doublemoves``, ``G03.plainmoves``, ``G06.wrongpoint``, ``G27``, ``G31``,
``G49``, ``REQ-RENDER/checker``, ``REQ-RENDER/point``). It is an exception, not
a licence: because the population is derived, a line that gains a number, a
rule word or a brief becomes STALE and must be pruned from the list.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
FAILURES = REPO / "task/backgammon/prompts/failures"

_REQ_BASE = re.compile(r"^(REQ-[A-Z]+)-(.*)$")

#: A line that DECLARES a fault. Case-insensitive, word-anchored.
_CLAIM = re.compile(
    r"\bwrong\b|\bincorrect\b|\bbroken\b|\bnot right\b"
    r"|\bdoesn'?t work\b|\bwon'?t work\b",
    re.IGNORECASE,
)

#: A line that CARRIES the fix: a number, a measurement slot, a brief
#: hand-back, or a prescriptive/rule word. Case-insensitive.
_CARRIES = re.compile(
    r"\d|\{measured|\{seen|\{seconds|\{position|\{parts"
    r"|\[brief\]|\bbrief\b|word for word|\brespec\b"
    r"|expect|expected|should|must|has to|needs to|counts|means"
    r"|only when|only if|only from|only in|belongs|the rule"
    r"|never|always|each|either|both|is played|is shown|is drawn|is read"
    r"|comes back|keeps|returns|anticlockwise",
    re.IGNORECASE,
)


def _key_from_base(base: str) -> str:
    """Mirror ``feedback.py::_key_from_base``: ``REQ-X-y.z`` → ``REQ-X/y.z``.

    Every other base drops its first ``-``, so ``G-44.bigger`` → ``G44.bigger``.
    """
    match = _REQ_BASE.match(base)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    return base.replace("-", "", 1)


def _failure_lines(failures: Path) -> dict[str, dict[str, str]]:
    """`key -> {"first": …, "repeat": …}`, mirroring the told-line loader.

    ``<base>.md`` is the first line, ``<base>-repeat.md`` the repeat line, and a
    key missing either half is DROPPED (the loader refuses to half-load a line),
    so an absent key means "this check emits no line".
    """
    loaded: dict[str, dict[str, str]] = {}
    for path in sorted(failures.glob("*.md")):
        stem = path.stem
        is_repeat = stem.endswith("-repeat")
        base = stem[: -len("-repeat")] if is_repeat else stem
        text = path.read_text(encoding="utf-8").rstrip("\n")
        loaded.setdefault(_key_from_base(base), {})[
            "repeat" if is_repeat else "first"
        ] = text
    return {
        key: value
        for key, value in loaded.items()
        if value.get("first") and value.get("repeat")
    }


def _claim_keys(lines: dict[str, dict[str, str]]) -> list[str]:
    """Every `{key}:{kind}` line that declares a fault, both passes."""
    return [
        f"{key}:{kind}"
        for key in sorted(lines)
        for kind in ("first", "repeat")
        if _CLAIM.search(lines[key][kind])
    ]


def _offending_keys(lines: dict[str, dict[str, str]]) -> list[str]:
    """Every `{key}:{kind}` line that declares a fault but carries no fix."""
    return [
        f"{key}:{kind}"
        for key in sorted(lines)
        for kind in ("first", "repeat")
        if _CLAIM.search(lines[key][kind]) and not _CARRIES.search(lines[key][kind])
    ]


def _guard(lines: dict[str, dict[str, str]]) -> None:
    """Reject any bare-wrong line in `lines`; the guard proper, no list."""
    offenders = _offending_keys(lines)
    if offenders:
        raise GuardError(
            "C07: a line declares a fault but carries neither the rule nor the "
            "number nor a brief: " + ", ".join(offenders)
        )


def _check(lines: dict[str, dict[str, str]]) -> None:
    """Fail unless the bare-wrong lines on disk are EXACTLY the listed ones."""
    if not lines:
        raise GuardError(
            "C07: no told lines were loaded; an empty population checks nothing, "
            "so this guard would pass vacuously"
        )
    if not _claim_keys(lines):
        raise GuardError(
            "C07: the strong-claim scan found no line at all; a broken scan "
            "would pass vacuously"
        )
    EXCEPTIONS.verify(_offending_keys(lines))


def _lines_on_disk() -> dict[str, dict[str, str]]:
    return _failure_lines(FAILURES)


#: Today's 22 bare-wrong lines. Each one declares a fault in the strong-claim
#: scan and carries none of the fix's forms. The list only shrinks: a line that
#: gains a number, a rule word or a brief becomes STALE and must be pruned.
EXCEPTIONS = ExceptionList(
    "C07 told lines carry the fix",
    [
        entry(
            "E01:first",
            "says 'the count is wrong' without the number of moves a roll "
            "allows — the bare-wrong shape R-0368 fixed in E06.barpips.",
        ),
        entry(
            "E01:repeat",
            "says it 'gets the number of moves a roll allows wrong' without the "
            "number a roll allows.",
        ),
        entry(
            "F06:first",
            "says 'the pip numbers … are wrong' with no right pip count.",
        ),
        entry(
            "F29.place:first",
            "says the bar 'splits the board in the wrong place' without naming "
            "the middle.",
        ),
        entry(
            "F29.place:repeat",
            "says the bar 'still splits the board in the wrong place' without "
            "naming the middle.",
        ),
        entry(
            "F34:repeat",
            "says the cube 'still reads wrong' without the value or owner it "
            "should read.",
        ),
        entry(
            "F39.moves:first",
            "says 'the wrong number of moves' without the count a roll allows.",
        ),
        entry(
            "F39.moves:repeat",
            "says it 'still got the wrong number of moves' without the count.",
        ),
        entry(
            "F90:first",
            "says the game is 'left in a broken frozen state' without what "
            "should happen after the accept.",
        ),
        entry(
            "G03.doublemoves:first",
            "says 'the number it gives back is wrong' without 'four' for a double.",
        ),
        entry(
            "G03.doublemoves:repeat",
            "says 'the number is still wrong' without 'four' for a double.",
        ),
        entry(
            "G03.plainmoves:first",
            "says 'the number it gives back is wrong' without 'two' for two "
            "different numbers.",
        ),
        entry(
            "G03.plainmoves:repeat",
            "says 'the number is still wrong' without 'two' for two different numbers.",
        ),
        entry(
            "G06.wrongpoint:repeat",
            "says the bar entry is 'on the wrong point' without the open point "
            "it belongs on.",
        ),
        entry(
            "G27:first",
            "says 'the gamesPlayed count comes out wrong' without the count it "
            "should read.",
        ),
        entry(
            "G27:repeat",
            "says 'the gamesPlayed count still comes out wrong' without the "
            "count it should read.",
        ),
        entry(
            "G31:first",
            "says 'the opening roll doesn't work right' without what the "
            "opening roll should do.",
        ),
        entry(
            "G31:repeat",
            "says 'the opening roll still doesn't work right' without what it "
            "should do.",
        ),
        entry(
            "G49:repeat",
            "says 'handles a checker on the bar wrong: …' — the clauses after "
            "the colon name the fault, never the rule or number that makes it "
            "right.",
        ),
        entry(
            "REQ-RENDER/checker:first",
            "says 'an incorrect number of pieces' without 'fifteen each side'.",
        ),
        entry(
            "REQ-RENDER/checker:repeat",
            "says 'there is still an incorrect number of them' without "
            "'fifteen each side'.",
        ),
        entry(
            "REQ-RENDER/point:repeat",
            "says the board is 'still not right' without the 24 spaces a board has.",
        ),
    ],
)


def test_every_bare_wrong_line_carries_the_fix() -> None:
    """Every told line that declares a fault must carry the fix, or be listed."""
    _check(_lines_on_disk())


def test_the_claim_scan_finds_strong_claim_lines() -> None:
    """The derivation reads real lines; a scan that sees none checks nothing."""
    claims = _claim_keys(_lines_on_disk())
    assert claims, (
        "C07: the strong-claim scan matched no told line in "
        f"{FAILURES}; the word list or the loader is broken"
    )


def test_guard_rejects_a_line_that_only_says_it_is_wrong() -> None:
    """Bite (a): a line with the strong word and no rule/number/brief fails."""
    bad = {
        "ZZ9.fix": {
            "first": "the move is wrong.",
            "repeat": "the move is still wrong.",
        }
    }
    assert_bites(_guard, bad, match="ZZ9.fix:first")


def test_guard_accepts_a_line_that_carries_the_fix() -> None:
    """Bite (b): 'wrong' carried with the rule and the number is accepted."""
    good = {
        "ZZ9.fix": {
            "first": "the pip count came out wrong — a checker on the bar "
            "counts 25 pips.",
            "repeat": "the pip count still came out wrong — a checker on the "
            "bar counts 25 pips.",
        }
    }
    _guard(good)

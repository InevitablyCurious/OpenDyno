"""Class C07 — Lines that say more or less than was measured.

The dice rule has TWO halves, and a told line for it must state both: the game
plays BOTH numbers whenever both can be played, and plays the BIGGER one when
only one of them can. A line that states only one half leaves the model to
invent the other, and it swings between them instead of fixing the build.

The real example is R-0370 (2026-12-09, commit 7c18584): G44.bigger's repeat
told only "only the bigger one is a legal turn" three times unchanged, so the
model read the check as a partial-turn demand; the fix rewrote the repeat to
state the whole rule -- "it plays both numbers whenever both can be played; when
only one of them can be ... it plays the bigger one". R-0370 is itself
``repeat_of: R-0325`` (2026-12-01), which had already fixed the same swing in
F04.perdie / G41.bothdice / G41.missing, so the lesson was re-learned three
weeks later. R-0370's guard field is "none"; this file is that guard.

The rule this guard pins: a REPEAT about the two-number rule states both halves.
A key is about that rule when any of its lines states both halves, or when any of
its lines describes the turn the rule decides -- each number can be played, "but
not both" -- and says which of the two is played. The second test is what catches
the fault R-0370 fixed: that line never stated the both half, so a population
built only from lines that do would have let it through (proved 12-12 by putting
the old wording back). The population is DERIVED from the lines on disk. A line
states both halves when it names the bigger half ("the bigger one", "the smaller
number", ...) AND states the both half POSITIVELY -- "both" not preceded by a
negation, or "each number it can use" / "for each number" / "either order".
Negated "both" ("not both", "can't both be played") is the bigger half's own
trigger, not the both half.

The exception list holds today's repeats that state one half or none; an entry
goes STALE (failing here) the moment its line is reworded. G44.smaller ("when only
the smaller number can be used") and G47 (the both half, its own check) describe a
different turn and are pinned as NOT in the population.

The check is STATIC: it reads ``task/backgammon/prompts/failures/*.md`` through
the runtime loader, nothing else -- no harness run, no network, no subprocess.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
PROMPTS = REPO / "task/backgammon/prompts"

#: The bigger half: "the bigger one", "the smaller number", "the higher die".
_BIGGER_HALF = re.compile(
    r"\bthe\s+(?:bigger|smaller|larger|higher)\s+(?:one|number|die|dice)\b",
    re.IGNORECASE,
)
#: The both half, stated positively (unless a negation sits just before it).
_BOTH_WORD = re.compile(r"\bboth\b", re.IGNORECASE)
_NEGATION = re.compile(r"(?:not|no|neither|can'?t|cannot|never|without)", re.IGNORECASE)
_EACH_NUMBER = re.compile(r"each\s+(?:number|die)\s+it\s+can\s+use", re.IGNORECASE)
_FOR_EACH = re.compile(r"for\s+each\s+(?:number|die)\b", re.IGNORECASE)
_EITHER_ORDER = re.compile(r"either\s+order", re.IGNORECASE)
#: The turn the rule decides: each number can be played, but not both.
_NOT_BOTH = re.compile(r"\bnot\s+both\b", re.IGNORECASE)
#: How far before "both" a negation still makes it the bigger half's trigger.
_NEGATION_WINDOW = 20

#: Today's repeats that leave a half of the rule out, each open until reworded.
EXCEPTIONS = ExceptionList(
    "C07 two-halves rules state both halves",
    [
        entry("G05", "its first line states both halves, its repeat the bigger only"),
        entry(
            "G05.offered",
            "its first line states both halves, its repeat the bigger only",
        ),
        entry("G30", "its repeat states the bigger half only"),
        entry(
            "G30.easy",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry(
            "G30.easylist",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry(
            "G30.hard",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry(
            "G30.hardlist",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry(
            "G30.medium",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry(
            "G30.mediumlist",
            "its repeat names the smaller number played and never states the rule",
        ),
        entry("G44", "its repeat points at the rule and never states it"),
    ],
)


def _positive_both(text: str) -> bool:
    """True when the line states the both half as an expectation, positively.

    "not both" / "no play used both" is the bigger half's trigger, so a "both"
    whose preceding window carries a negation does not count; the three
    phrasings that state the both half without the word "both" always do.
    """
    if (
        _EACH_NUMBER.search(text)
        or _FOR_EACH.search(text)
        or _EITHER_ORDER.search(text)
    ):
        return True
    for match in _BOTH_WORD.finditer(text):
        window = text[max(0, match.start() - _NEGATION_WINDOW) : match.start()]
        if not _NEGATION.search(window):
            return True
    return False


def _states_both(text: str) -> bool:
    """True when a line states BOTH halves of the dice rule."""
    return bool(_BIGGER_HALF.search(text)) and _positive_both(text)


def _decides_between_them(text: str) -> bool:
    """True when a line is about a turn where either number plays, but not both."""
    return bool(_NOT_BOTH.search(text) and _BIGGER_HALF.search(text))


def _two_halves_keys(lines: dict[str, dict[str, str]]) -> set[str]:
    """Keys with ANY line about the two-number rule."""
    return {
        key
        for key, parts in lines.items()
        if any(
            _states_both(text) or _decides_between_them(text) for text in parts.values()
        )
    }


def _offenders(lines: dict[str, dict[str, str]]) -> list[str]:
    """Keys about the two-number rule whose repeat leaves a half of it out."""
    return sorted(
        key for key in _two_halves_keys(lines) if not _states_both(lines[key]["repeat"])
    )


def _check(
    lines: dict[str, dict[str, str]],
    exceptions: ExceptionList = EXCEPTIONS,
) -> None:
    """Fail unless the one-half repeats are EXACTLY the listed ones."""
    if not lines:
        raise GuardError(
            "C07: no told lines were loaded; an empty population checks nothing, "
            "so this guard would pass vacuously"
        )
    exceptions.verify(_offenders(lines))


def _lines_on_disk() -> dict[str, dict[str, str]]:
    """The runtime told-line source, through the loader the repair loop uses."""
    from harness.adapters.challenge.feedback import (
        load_feedback_overrides_from_failures,
    )

    return load_feedback_overrides_from_failures(PROMPTS)


def test_two_halves_repeats_state_both_halves() -> None:
    """Every repeat of a two-halves rule must state both halves, on disk."""
    _check(_lines_on_disk())


def test_other_turns_are_not_the_two_number_rule() -> None:
    """Lines about a different turn must not be swept into the population."""
    lines = _lines_on_disk()
    others = {"G44.smaller", "G47"}
    assert others <= lines.keys()
    assert not _two_halves_keys(lines) & others


def test_guard_rejects_the_line_that_cost_two_runs() -> None:
    """Bite: G44.bigger as it was told before R-0370, neither line stating both."""
    told = {
        "G44.bigger": {
            "first": (
                "Their checks of your engine: {measured} — each number can be played "
                "on its own here, but not both in the same turn — and then only the "
                "bigger one is a legal turn."
            ),
            "repeat": (
                "Your engine still gets this turn wrong: {measured} — each number can "
                "be played on its own here, but not both in the same turn, so only "
                "the bigger one is a legal turn."
            ),
        }
    }
    assert_bites(_check, told, match="G44.bigger")


def test_guard_rejects_a_repeat_that_keeps_only_the_bigger_half() -> None:
    """Bite (a): a two-halves first with a bigger-half-only repeat fails."""
    bad = {
        "ZZ9.both": {
            "first": (
                "Their checks again: it plays both numbers whenever both can be "
                "played; when only one of them can be it plays the bigger one."
            ),
            "repeat": "It still plays only the bigger one when that one can move.",
        }
    }
    assert_bites(_check, bad, match="ZZ9")


def test_guard_accepts_a_repeat_that_states_both_halves() -> None:
    """Bite (b): a repeat stating both halves passes the guard, no exception."""
    good = {
        "ZZ9.both": {
            "first": (
                "Their checks again: it plays both numbers whenever both can be "
                "played; when only one of them can be it plays the bigger one."
            ),
            "repeat": (
                "It still gets the turn wrong: it plays both numbers whenever "
                "both can be played, and the bigger one only when just one can."
            ),
        }
    }
    _check(good, ExceptionList("C07 bite proof", []))

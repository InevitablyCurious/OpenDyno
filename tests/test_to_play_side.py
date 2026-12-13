"""GUARD: a dice clause an engine check or a told line speaks must name its side.

Two surfaces are scanned, both statically — nothing here grades a build:

(i) every `*.ts` under `grader/backend/`: a dice clause written in the old
    side-unnamed form (`with …, and a 3 to play, your engine offers …`) does
    not say WHOSE dice those are, so the model is told a fault without being
    told which side has to move. The clause now lives in one shared helper that
    takes the side; this guard locks the tree to zero hand-written instances.

(ii) every `*.md` under `task/backgammon/prompts/failures/`: the told line a
    failure maps to. A dice clause in the side-unnamed order (`a 4 to play`,
    `a 3 and 5 to play`) is an offender unless `white`/`black` immediately
    precedes the article — a colour earlier in the sentence does not name whose
    dice those are. The house form (`white to play a 4`) reorders the clause so
    the article and die come after `to play`, and carries no such match at all.

The pattern is deliberately narrow so ordinary prose does not trip it: a count
(`2 to play`), a remaining-dice remark (`still to play`), an idiom (`no way to
play both numbers`), and the determinism form `with ${dice.join("-")} to play`
(no article before the die) all stay outside it. Comments are blanked
newline-preservingly before the scan, so a clause quoted in a `//` remark and
the line numbers of every real hit are both left honest.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.test_needs_only_steps import _strip_comments

_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _ROOT / "grader" / "backend"
_FAILURES_DIR = _ROOT / "task" / "backgammon" / "prompts" / "failures"

# A die: a literal digit, or a `${…}` interpolation standing for one.
_DIE = r"(?:\d+|\$\{[^}]*\})"

# The side-unnamed clause: `a 3 to play`, `a ${d} to play`,
# `a ${smaller} and ${higher} to play`, `a 5 and 3 to play`, `a 3 and a 5 to
# play`, `a 1-2 to play`. The article `a` is what keeps `2 to play` (a count),
# `still to play` (remaining dice) and `with ${dice} to play` (no article) out.
_SIDE_UNNAMED_CLAUSE = re.compile(
    rf"\ba\s+{_DIE}(?:\s*(?:and\s+(?:a\s+)?|-\s*){_DIE})?\s+to play\b"
)

# A told line's dice clause in the side-unnamed order: an article, then a die
# (or two, joined by `and` or a dash, optionally each with its article), then
# `to play` — `a 4 to play`, `a 3 and 5 to play`, `a 1-2 to play`, `a 2 and a
# 5 to play`, `an 8 to play`. The article is what keeps `2 to play` (a count),
# `still to play` (remaining dice) and `with 6-5 to play` (no article) out.
_TOLD_SIDE_UNNAMED_CLAUSE = re.compile(
    r"\b(?:an?)\s+\d+(?:\s*(?:and\s+(?:an?\s+)?|[-–]\s*)\d+)?\s+to\s+play\b",
    re.IGNORECASE,
)
# The side must sit immediately before the article (the house form reorders so
# the side leads the whole clause: `white to play a 4` has no `a 4 to play`).
_SIDE_BEFORE_ARTICLE = re.compile(r"(?:white|black)$", re.IGNORECASE)

Offender = tuple[str, int, str]


def side_unnamed_clauses(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every side-unnamed dice clause in one TS source, as (rel, line, snippet).

    Comments are stripped newline-preservingly first, so a clause quoted in a
    remark is not a hit and every reported line number is the file's own. Pure
    apart from the `rel` label, so the guard can be exercised on planted text.
    """
    offenders: list[Offender] = []
    for lineno, line in enumerate(_strip_comments(text).splitlines(), 1):
        for _match in _SIDE_UNNAMED_CLAUSE.finditer(line):
            offenders.append((rel, lineno, " ".join(line.split())))
    return offenders


def unnamed_dice_told_lines(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every told line whose dice clause names no side, as (rel, line, snippet).

    A dice clause in the side-unnamed order (`a 4 to play`) is an offender
    unless `white`/`black` sits immediately before the article. The house form
    (`white to play a 4`) reorders the clause so the article and die come after
    `to play`; it carries no such match, so any occurrence here is a fault —
    even when a colour appears elsewhere on the line.
    """
    offenders: list[Offender] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in _TOLD_SIDE_UNNAMED_CLAUSE.finditer(line):
            before = line[: match.start()].rstrip()
            if _SIDE_BEFORE_ARTICLE.search(before):
                continue  # the side immediately precedes the article — house form
            offenders.append((rel, lineno, " ".join(line.split())[:200]))
    return offenders


def _report(offenders: list[Offender], what: str, rule: str) -> str:
    return (
        f"{len(offenders)} {what}:\n"
        + "\n".join(f"  {rel}:{line}: {snippet}" for rel, line, snippet in offenders)
        + f"\n{rule}"
    )


def test_no_engine_check_speaks_a_die_without_its_side() -> None:
    offenders: list[Offender] = []
    for path in sorted(_BACKEND_DIR.rglob("*.ts")):
        rel = path.relative_to(_ROOT).as_posix()
        offenders.extend(
            side_unnamed_clauses(path.read_text(encoding="utf-8"), rel=rel)
        )
    assert not offenders, _report(
        offenders,
        "engine-check dice clause(s) name no side (the clause now lives in the "
        "shared side-taking helper)",
        "Name the side with the dice — `black to play a 3`, never `and a 3 to play`.",
    )


def test_no_told_failure_line_speaks_a_die_without_its_side() -> None:
    offenders: list[Offender] = []
    for path in sorted(_FAILURES_DIR.rglob("*.md")):
        rel = path.relative_to(_ROOT).as_posix()
        offenders.extend(
            unnamed_dice_told_lines(path.read_text(encoding="utf-8"), rel=rel)
        )
    assert not offenders, _report(
        offenders,
        "told line(s) carry a dice clause that does not name its side",
        "Name the side in the clause — `with white on 6 and 4 and white to play "
        "a 4`, never `a 4 to play` (a colour earlier in the sentence does not "
        "count).",
    )


def test_the_guard_scans_both_trees() -> None:
    # A scan that finds no files passes vacuously; pin that the trees exist.
    assert list(_BACKEND_DIR.rglob("*.ts")), f"no TS sources under {_BACKEND_DIR}"
    assert list(_FAILURES_DIR.rglob("*.md")), f"no told lines under {_FAILURES_DIR}"


def test_the_scanner_bites_and_ignores_the_fix_and_idioms() -> None:
    planted = (
        "with X, and a 3 to play, your engine offers the move 15 to 18\n"
        "with X, and black to play a 3, your engine offers the move 15 to 18\n"
        "one time it left 6 still to play\n"
        "no way to play both numbers\n"
        "with ${dice.join('-')} to play at ${difficulty}, it chose nothing\n"
        "// a remark: with X, and a 3 to play, your engine offers …\n"
        "const prefix = `with ${pos}, and a ${smaller} and ${higher} to play`;\n"
        "with white on 6 and 4 and a 4 to play, your engine offers the bear-off\n"
    )
    found = side_unnamed_clauses(planted)
    assert [(line, snippet) for _rel, line, snippet in found] == [
        (1, "with X, and a 3 to play, your engine offers the move 15 to 18"),
        (7, "const prefix = `with ${pos}, and a ${smaller} and ${higher} to play`;"),
        (8, "with white on 6 and 4 and a 4 to play, your engine offers the bear-off"),
    ]

    told = (
        "With white on 6 and 4 and a 4 to play, your engine still offers only the bear-off.\n"
        "With white on 6 and 4 and white to play a 4, your engine still offers only the bear-off.\n"
        "They ask your engine for the moves on 22 with a 3 to play.\n"
        "Nothing on the board was left to play.\n"
        "It found no move to play.\n"
        "With 6-5 to play, it chose nothing.\n"
    )
    told_found = unnamed_dice_told_lines(told)
    assert [(line, snippet) for _rel, line, snippet in told_found] == [
        (
            1,
            "With white on 6 and 4 and a 4 to play, your engine still offers only the bear-off.",
        ),
        (3, "They ask your engine for the moves on 22 with a 3 to play."),
    ]

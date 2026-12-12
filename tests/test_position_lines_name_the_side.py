"""GUARD: a position line names whose turn, and reads like a real game.

Two register classes, one rule. Lesson (ii) of the operator's nine: "a line
describing a position names whose turn it is, and the full position reads like
a real game." The register splits it in two: **C07** -- "Lines that say more or
less than was measured" (the clause must state exactly what the check measured,
WHOSE turn included) -- and **C08** -- "Forced/loaded/seeded state judged as if
played" (the position printed must be a whole board, never a fragment of one).

The cost, from `dev/reports/register-for-part-c/fixes.jsonl` since 2026-12-01:
**R-0374, 2026-12-09** -- "G44 described black's moves but never said black was
to play; the model set the board up for white, was loop-killed 3x, changed no
code" (run 1796863109 server attempt 15: the model asked "is the board state
description correct?" and stopped). Thirty-seven clauses said "a N to play" with
no side. `tests/test_to_play_side.py` closed that narrow article form; it says
so itself: the determinism frame and `a roll of X and Y` are NOT covered there.

Two properties are enforced here, both statically -- nothing grades a build,
nothing starts a server, nothing is imported from the grader.

(a) A position line names whose turn it is.

    Scan surface: every `*.ts` under `grader/backend/` (recursive) plus
    `grader/lib/harness.ts` -- the `.md` failure files never hold a board, the
    position arrives through a `{measured}` slot or the `[position: …]` marker
    inside a `.ts` check. A line RENDERS a position through one of four
    footprints: `describePosition(` (the renderer), `positionText(` (the
    determinism wrapper), `[position:` (the MOVE_REFUSED setup marker), and
    `the board was ${` (the G30 frame). A rendering line STATES whose move is at
    issue with `to play` or `a roll of`; the `[position:` marker carries no turn
    phrase at all, so it is judged on its own. A clause NAMES the side with
    `toPlay(`, `computer`, `${side}`, `${scene.side}`, `${scene.player}` or
    `${player}` -- never with `white`/`black`, which appear in the position
    variable names (`${blackPos}`) and in the rendered counts rather than in a
    turn clause. A gated line is keyed by the enclosing `it("[Gxx]` /
    `test("[Gxx]` bracket; the ungated `[position:` marker is keyed
    `MOVE_REFUSED`, and any ungated turn clause would be keyed `UNTAGGED` (so a
    new one can never ride an already-listed key).

    Comments are blanked newline-preservingly before the scan (the shared
    `_strip_comments`), so a clause quoted in a `//` remark is not a hit and
    every reported line number is the file's own. Template-literal text is
    preserved by that same helper -- it skips a literal rather than blanking it
    -- so `${describePosition(before)}` and `[position:` stay visible.

(b) The position reads like a real game.

    `describePosition` (`grader/lib/harness.ts:533-570`) must still render every
    part a real board has. The parts are derived from the renderer's own source
    markers: `on(true)` (white checkers), `on(false)` (black checkers),
    `on the bar` (the bar, when a checker is there) and `borne off` (the tray).
    A part that disappears from the source is reported as missing, so a
    refactor cannot quietly drop half the board the model is asked to judge.
    KNOWN GAP, deliberately not enforced: the cube. The renderer never emits it
    today, so enforcing it would fail the tree for a word the model is not
    promised; a cube clause is a separate decision, not a regression to catch.

Exception list (the 4 side-unnamed clauses that still exist, each excused by
its own one line reason, in `EXCEPTIONS` below):

  G42    the determinism frame `with ${dice.join('-')} to play` names the side
         only as "your computer" in G-42.md, never in the clause
  G43    the same determinism frame; the side is named only in G-43.md ("the
         computer's"), never in the clause
  G30    `a roll of X and Y` names the side only in G-30.*.md as "your
         computer", never in the clause
  MOVE_REFUSED  the `[position: …]` setup marker renders a full position with no
         side; a harness setup refusal, not a turn the model must reason about

A five-line proof, in memory, that each half bites is at the bottom of this
file: a side-unnamed determinism clause is REJECTED, a dropped black-checker
part is REJECTED with "black checkers" named, and the compliant forms are
ACCEPTED. The offenders stay offenders and are listed, never fixed.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry
from tests.test_needs_only_steps import _strip_comments

__all__ = [
    "EXCEPTIONS",
    "missing_position_parts",
    "side_unnamed_position_lines",
]

_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _ROOT / "grader" / "backend"
_HARNESS = _ROOT / "grader" / "lib" / "harness.ts"

# A line that RENDERS a position: the renderer, its determinism wrapper, the
# MOVE_REFUSED setup marker, or the G30 roll frame.
_POSITION_FOOTPRINT = re.compile(
    r"describePosition\(|positionText\(|\[position:|the board was \$\{"
)
# A clause that states whose move/roll is at issue.
_TURN_PHRASE = re.compile(r"\bto play\b|\ba roll of\b")
# A clause that NAMES the side playing it. `white`/`black` are deliberately
# absent: they name the position's variable or its rendered counts, not the turn.
_SIDE_NAMED = re.compile(
    r"toPlay\(|computer|\$\{side\}|\$\{scene\.side\}|\$\{scene\.player\}|\$\{player\}"
)
# The bracket gate whose `it`/`test` block encloses the line (forward pass).
_GATE = re.compile(r"\b(?:it|test)\(['\"]\[([A-Z]+[0-9]*)\]")

# (marker the renderer emits, the part a real game has) -- taken from
# `describePosition`'s own source, so the guard is tied to the renderer.
_POSITION_PARTS: tuple[tuple[str, str], ...] = (
    ("on(true)", "white checkers"),
    ("on(false)", "black checkers"),
    ("on the bar", "the bar"),
    ("borne off", "the tray"),
)

# (key, rel path, 1-based line, snippet)
Offender = tuple[str, str, int, str]

EXCEPTIONS = ExceptionList(
    "position lines that name no side",
    [
        entry(
            "G42",
            "the determinism frame `with ${dice.join('-')} to play` names the "
            "side only as 'your computer' in G-42.md, never in the clause",
        ),
        entry(
            "G43",
            "the same determinism frame; the side is named only in G-43.md "
            "('the computer's'), never in the clause",
        ),
        entry(
            "G30",
            "`a roll of X and Y` names the side only in G-30.*.md as 'your "
            "computer', never in the clause",
        ),
        entry(
            "MOVE_REFUSED",
            "the `[position: …]` setup marker renders a full position with no "
            "side; a harness setup refusal, not a turn the model must reason "
            "about",
        ),
    ],
)


def side_unnamed_position_lines(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every position clause that names no side, as (key, rel, line, snippet).

    Pure apart from the `rel` label, and a single forward pass so the bracket
    gate credited to a line is the one `it(`/`test(` header above it. Comments
    are stripped newline-preservingly first, so a quoted clause is not a hit and
    every line number is the file's own.
    """
    offenders: list[Offender] = []
    owner: str | None = None
    for lineno, line in enumerate(_strip_comments(text).splitlines(), 1):
        gate = _GATE.search(line)
        if gate:
            owner = gate.group(1)
        if not _POSITION_FOOTPRINT.search(line):
            continue
        marker_only = "[position:" in line
        if not marker_only and not _TURN_PHRASE.search(line):
            continue  # renders a position but states no turn: not this guard's
        if _SIDE_NAMED.search(line):
            continue  # the clause names who plays it
        if owner:
            key = owner
        elif marker_only:
            key = "MOVE_REFUSED"
        else:
            key = "UNTAGGED"  # ungated turn clause: never ride a listed key
        offenders.append((key, rel, lineno, " ".join(line.split())[:200]))
    return offenders


def missing_position_parts(source: str) -> list[str]:
    """The parts of a real game `source` no longer renders, by part name.

    Markers are read from comment-stripped text, so a part that is only
    mentioned in a remark counts as missing -- the renderer has to emit it.
    """
    code = _strip_comments(source)
    return [part for marker, part in _POSITION_PARTS if marker not in code]


def _offender_report(offenders: list[Offender]) -> str:
    return (
        f"{len(offenders)} position clause(s) name no side:\n"
        + "\n".join(
            f"  [{key}] {rel}:{line}: {snippet}"
            for key, rel, line, snippet in offenders
        )
        + "\nName the side in the clause -- `with ${blackPos}, and "
        "${toPlay('black', [3])}, ...`, never `on ${positionText(board)}, with "
        "${dice.join('-')} to play ...`. A new key here is a new failure: fix "
        "it, or declare it in EXCEPTIONS with a one-line reason."
    )


def _reject_side_unnamed(source: str) -> None:
    """The raising form of the side scan, for the bite proof."""
    offenders = side_unnamed_position_lines(source, rel="<planted>")
    if offenders:
        raise GuardError(_offender_report(offenders))


def _reject_missing_parts(source: str) -> None:
    """The raising form of the part scan, for the bite proof."""
    missing = missing_position_parts(source)
    if missing:
        raise GuardError(
            "describePosition no longer renders a real game: it is missing "
            + ", ".join(missing)
        )


def _scan_the_tree() -> list[Offender]:
    """Every side-unnamed position clause in the two scanned surfaces."""
    offenders: list[Offender] = []
    for path in sorted(_BACKEND_DIR.rglob("*.ts")):
        offenders.extend(
            side_unnamed_position_lines(
                path.read_text(encoding="utf-8"),
                rel=path.relative_to(_ROOT).as_posix(),
            )
        )
    offenders.extend(
        side_unnamed_position_lines(
            _HARNESS.read_text(encoding="utf-8"),
            rel=_HARNESS.relative_to(_ROOT).as_posix(),
        )
    )
    return offenders


def test_no_position_line_describes_a_turn_without_naming_the_side() -> None:
    offenders = _scan_the_tree()
    assert offenders, (
        "the scan found no position clause at all -- either the footprint "
        "regexes no longer see the tree or the surfaces moved"
    )
    # Set equality both ways: an unlisted key is a NEW failure, a listed key
    # that stopped failing is STALE and must be removed from EXCEPTIONS.
    EXCEPTIONS.verify({key for key, _rel, _line, _snippet in offenders})


def test_the_guard_scans_both_trees() -> None:
    # A scan that finds no files passes vacuously; pin that the trees exist.
    assert list(_BACKEND_DIR.rglob("*.ts")), f"no TS sources under {_BACKEND_DIR}"
    assert _HARNESS.is_file(), f"the renderer is not at {_HARNESS}"


def test_the_position_still_reads_like_a_real_game() -> None:
    missing = missing_position_parts(_HARNESS.read_text(encoding="utf-8"))
    assert not missing, (
        "describePosition no longer renders every part of a real game; missing: "
        + ", ".join(missing)
        + ". The model is asked to judge the position it prints, so white "
        "checkers, black checkers, the bar and the tray must all still render."
    )


def test_the_side_scanner_bites_and_accepts_the_fix() -> None:
    planted = (
        'it("[G42] REQ-DETERM — the computer answers the same question", '
        "() => {\n"
        "  expect(second, `on ${positionText(board)}, with ${dice.join('-')} "
        "to play at easy, it chose 6/8 twice`).toEqual(first);\n"
        "});\n"
    )
    found = side_unnamed_position_lines(planted)
    assert [(key, line) for key, _rel, line, _snippet in found] == [("G42", 2)]
    assert_bites(_reject_side_unnamed, planted, match="G42")

    # Positive controls: a clause that names the side, and one that renders a
    # position through the renderer while naming it, are both left alone.
    assert (
        side_unnamed_position_lines(
            "with ${blackPos}, and ${toPlay('black', [3])}, your engine offers "
            "the move 15 to 18"
        )
        == []
    )
    assert (
        side_unnamed_position_lines(
            "`[aspect: engine] with ${describePosition(startBoard)}, and "
            "${toPlay(player, dice)}, your engine offered ${moveText(move)} "
            "as a legal move`"
        )
        == []
    )


def test_the_part_scanner_bites_and_accepts_a_complete_renderer() -> None:
    # Black checkers dropped: the position would print half a board.
    assert_bites(
        _reject_missing_parts,
        "const parts = [list(on(true))];\n",
        match="black checkers",
    )

    complete = (
        "export function describePosition(s: any): string {\n"
        "  const parts = [list(on(true)), list(on(false))];\n"
        "  if (bar.white || bar.black) parts.push(`on the bar white 1, black 0`);\n"
        "  if (off.white || off.black) parts.push(`borne off white 0, black 1`);\n"
        "  return parts.join('; ');\n"
        "}\n"
    )
    assert missing_position_parts(complete) == []

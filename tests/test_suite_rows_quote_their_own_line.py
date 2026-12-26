"""Class C12 — Proof that goes stale — the line drifts from the assertion.

A fault-suite row states what the model must hear. ``expect.text.must`` holds
phrases that each have to be a SUBSTRING of the line the grader tells for the
check the row NAMES (``expect.told.check``, plus ``.aspect`` when present),
i.e. of ``task/backgammon/prompts/failures/<base>.md`` — the file the suite's
told-line loader reconstructs a key from. The rule this guard pins: every must
phrase must come FROM that line, in that line's own words.

Why it matters: the tempting repair for a red row is to paste the words the
grader actually emits. When the row names the wrong check — a real catalogue
defect — that repair makes the row agree with the BUG. The suite goes green,
stops detecting the fault, and the C12 lesson bites: proof goes stale, the line
drifts from the assertion. A stale row is worse than a red one: it is evidence
for a statement nobody checked.

The real example: ``ENGINE-XFUNC-CONSISTENCY`` names ``G44.bigger``, yet its must
phrase is ``pick right now`` — E10's phrase, from ``E-10.md``, which reaches the
told line through G44's ``{measured}`` slot. ``G-44.bigger.md`` never says it, so
a broken G44 line would still satisfy the row. Same seam on
``BOARD-L3-G41-EXTRA`` / ``ENGINE-XFUNC-DEADEND`` (``can't be played`` is
``F-48.dim.md``'s sentence) and ``BOARD-L3-G41-MISSING`` (``leave out`` is the
bare ``G-41.md`` line's).

The guard is STATIC: it reads the catalogue JSON, ``failures/*.md`` and
``grader/feedback.json`` text, nothing else — no harness import, no grader run,
no network, no subprocess. The population is derived from
``tools.faults.catalogue.load_all()`` at runtime (every row that names a told
check AND states ``text`` expectations: 121 rows / 108 distinct keys today),
never hardcoded. Base ``must`` phrases apply to BOTH the first and the repeat
line; ``text.first.must`` / ``text.repeat.must`` only to their own pass, exactly
as ``tools/faults/run.py::_text_ok`` does.

The exception list holds the mismatches. None is a true defect — each is
a structural seam where the must words legitimately travel by another route:

  * http-error infra template (6 rows). The row plants a route/path change, so
    the told line is the team's ``http_error`` template
    (``When they called {method} {path} … answered HTTP {code} …``,
    ``harness/adapters/challenge/feedback.py``), filled from the plant's method
    / path / 404 — not the named check's own failures line.
  * setup-refusal runtime template (2 rows). The row plants a roll that ignores
    the queued dice, so the told line is the team's ``setup_refusal_line``
    template (a SETUP REFUSED line built from the route's moment), not a
    ``failures/*.md`` line — the ``refusedroll`` aspect has no ``.md`` file.
  * general part line (3 rows). The check is a big part finding of the board, so
    the told line is ``task/backgammon/prompts/general/<part>.md``
    (``pieces.md`` for F02/F43, ``fastforward.md`` for F64), not the check's own
    failures line.
  * ``{measured}`` runtime slot (the rest). The must words are the plant's own
    values carried through the check's ``{measured}`` slot (the grader's
    observed finding), never literal text in the authored line.

Supporting test: the ``grader/feedback.json`` mirror of every population key
must stay byte-identical to its ``failures/*.md`` first/repeat pair, so the two
readers cannot disagree about which sentence a row is quoting.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
FAILURES = REPO / "task/backgammon/prompts/failures"
FEEDBACK = REPO / "grader/feedback.json"

#: Whitespace runs collapse to one space before matching (mirrors run.py).
_WS = re.compile(r"\s+")
_REQ_BASE = re.compile(r"^(REQ-[A-Z]+)-(.*)$")


def _phrase_in(line: str, phrase: str) -> bool:
    """Mirror ``tools/faults/run.py::_phrase_in``: word-edge anchored, casefolded.

    ``(?<!\\w)…(?!\\w)`` rather than ``\\b`` so anchors like ``/api/state`` and
    ``6->2`` match while ``hit`` never matches inside ``white``.
    """
    if not phrase:
        return True
    line = _WS.sub(" ", line).strip().casefold()
    phrase = _WS.sub(" ", phrase).strip().casefold()
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", line) is not None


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


def _row_key(row: dict) -> str | None:
    """The told-line KEY a row names, or None when it names no check.

    ``expect.told.check`` is a bare token (``G44``) or a conformance key
    (``REQ-TESTID/checker``); an optional ``expect.told.aspect`` appends
    (``G44.bigger``). A ``told: null`` row names nothing.
    """
    told = (row.get("expect") or {}).get("told")
    if not isinstance(told, dict):
        return None
    check = told.get("check")
    if not isinstance(check, str) or not check:
        return None
    aspect = told.get("aspect")
    return f"{check}.{aspect}" if aspect else check


def _row_must(text: dict) -> tuple[list[str], list[str]]:
    """`(first must, repeat must)` with base `must` merged into both passes."""
    base = list(text.get("must", []))
    first = base + list((text.get("first") or {}).get("must", []))
    repeat = base + list((text.get("repeat") or {}).get("must", []))
    return first, repeat


def _mismatches(
    rows: list[dict], lines: dict[str, dict[str, str]]
) -> list[tuple[str, str]]:
    """`(row id, why)` for every row whose must words are not from its own line.

    A row is a mismatch when it names a check with no line at all, or when any
    phrase it asserts is absent from the line(s) that phrase applies to.
    """
    found: list[tuple[str, str]] = []
    for row in rows:
        text = (row.get("expect") or {}).get("text")
        key = _row_key(row)
        if key is None or not text:
            continue
        # A step on a check's way is told by the step's own line (test_step_lines.py).
        told = lines.get(key) or lines.get(f"STEP.{key.rsplit('.', 1)[-1]}")
        if told is None:
            found.append((row["id"], f"{key}: the named check emits no line"))
            continue
        first, repeat = _row_must(text)
        missing = [
            f"missing {phrase!r} ({pass_kind})"
            for pass_kind, phrases in (("first", first), ("repeat", repeat))
            for phrase in phrases
            if not _phrase_in(told[pass_kind], phrase)
        ]
        if missing:
            found.append((row["id"], f"{key}: {'; '.join(missing)}"))
    return found


def _check(rows: list[dict], lines: dict[str, dict[str, str]]) -> None:
    """Fail unless the mismatching rows are EXACTLY the listed ones."""
    if not rows:
        raise GuardError(
            "C12: no catalogue rows were supplied; an empty population checks "
            "nothing, so this guard would pass vacuously"
        )
    EXCEPTIONS.verify(row_id for row_id, _why in _mismatches(rows, lines))


def _failure_lines_on_disk() -> dict[str, dict[str, str]]:
    return _failure_lines(FAILURES)


def _catalogue_rows() -> list[dict]:
    """Every catalogue row, validated by the suite's own loader."""
    from tools.faults.catalogue import load_all

    return load_all()


def _population_keys(rows: list[dict]) -> set[str]:
    """The told-line keys named by rows that assert something about words."""
    return {
        key
        for row in rows
        if (key := _row_key(row)) and (row.get("expect") or {}).get("text")
    }


#: Today's 43 mismatches. Every one is structural; none is a true defect. The
#: groups below are the seams described in the module docstring.
EXCEPTIONS = ExceptionList(
    "C12 suite rows quote their own line",
    [
        # ── http-error infra template: the told line is the template, filled
        #    from the plant's method/path/404, not the named check's line ─────
        entry(
            "SERVER-ROUTE-STATE",
            "route plant told by the http_error template (G16 never says "
            "'/api/state' or '404' itself).",
        ),
        entry(
            "SERVER-ROUTE-ROLL",
            "route plant told by the http_error template, keyed to the earliest "
            "gate that POSTs /api/roll, not debug.roll.error's own line.",
        ),
        entry(
            "SERVER-ROUTE-UNDO",
            "route plant told by the http_error template (G23 never says "
            "'/api/undo' or '404' itself).",
        ),
        entry(
            "SERVER-ROUTE-ENDTURN",
            "route plant told by the http_error template (G25 never says "
            "'/api/endturn' or '404' itself).",
        ),
        entry(
            "SERVER-ROUTE-AI",
            "route plant told by the http_error template (G31 never says "
            "'/api/ai' or '404' itself).",
        ),
        entry(
            "SERVER-DEBUG-ROLL",
            "route plant told by the http_error template; the debug roll route "
            "and its 404 arrive from the plant, not the authored line.",
        ),
        # ── setup-refusal runtime template: the told line is the
        #    setup_refusal_line template (a SETUP REFUSED line), built at run
        #    time from the refused route's moment, never a failures/*.md line ─
        entry(
            "SERVER-OPENING-IGNORES-QUEUE",
            "refusal told by the setup_refusal_line template (a SETUP REFUSED "
            "line), not a failures/*.md line.",
        ),
        entry(
            "SERVER-COMPUTER-ROLL-IGNORES-QUEUE",
            "refusal told by the setup_refusal_line template (a SETUP REFUSED "
            "line), not a failures/*.md line.",
        ),
        # ── general part line: a big board-part finding is told the part's
        #    general line (general/pieces.md, general/fastforward.md) ────────
        entry(
            "BOARD-L3-FF-NEVER",
            "big part finding: the told line is the general fastforward.md line "
            "('isn't working as intended'), not F64.shown's own line.",
        ),
        entry(
            "BOARD-L3-FF-KEEPS-ITS-WORD",
            "big part finding: the row reads the general fastforward.md line, told "
            "after F66.running's own line, and the own line on the repeat.",
        ),
        entry(
            "BOARD-L3-FF-STOPS-LATE-IN-THE-GAME",
            "big part finding: the row reads the general fastforward.md line, told "
            "after F65.played's own line, and the own line on the repeat.",
        ),
        # ── {measured} runtime slot: the words are the plant's own values,
        #    spliced in at run time, never literal in the authored line ──────
        entry(
            "AI-CUBE-OFFER-EASY",
            "{measured} slot: the offer's own wording rides the finding, not "
            "the G-12.md template.",
        ),
        entry(
            "AI-CUBE-OFFER-HARD",
            "{measured} slot: the offer's own wording rides the finding, not "
            "the G-12.md template.",
        ),
        entry(
            "AI-CUBE-TAKE-HARD",
            "{measured} slot: the take verdict's own wording rides the finding, "
            "not the G-12.md template.",
        ),
        entry(
            "AI-CUBE-TAKE-ALL",
            "{measured} slot: the take verdict's own wording rides the finding, "
            "not the G-12.md template.",
        ),
        entry(
            "AI-12-10-BAR",
            "{measured} slot: the position, side and bar entries ride G49's "
            "finding, not the authored G-49.entries.md text.",
        ),
        entry(
            "AI-G14-ENGINE-LINE",
            "{measured} slot: the engine's own offer and the chooser's pick "
            "ride the finding, not the G-14.engine.md template.",
        ),
        entry(
            "AI-G14-ENGINE-NAMES-SIDE",
            "{measured} slot: side, position and roll ride the finding, not "
            "the G-14.engine.md template.",
        ),
        entry(
            "BOARD-L3-OPENING-QUEUE",
            "{measured} slot: the queued numbers ride the finding, not the "
            "G-31.queue.md template.",
        ),
        entry(
            "BOARD-L3-G41-MISSING",
            "'leave out' is the bare G-41.md line's phrase, delivered through "
            "G41.missing's {measured} slot, not G-41.missing.md's own text.",
        ),
        entry(
            "BOARD-L3-G41-EXTRA",
            "'can't be played' is F-48.dim.md's sentence riding G41.extra's "
            "{measured} slot, not G-41.extra.md's own text.",
        ),
        entry(
            "BOARD-L3-G14-UNFINISHED",
            "{measured} slot: the game's own end/continue wording rides the "
            "finding, not the G-14.unfinished.md template.",
        ),
        entry(
            "ENGINE-DIR-BLACK",
            "{measured} slot: the side and the refused move ride the finding, "
            "not the G-45.black.md template.",
        ),
        entry(
            "ENGINE-OWNPOINT",
            "{measured} slot: the colour and the points tested ride the "
            "finding, not the G-46.white.md template.",
        ),
        entry(
            "ENGINE-BAR-BLACK",
            "{measured} slot: the side, roll and bar entries ride G49's "
            "finding, not the G-49.entries.md text.",
        ),
        entry(
            "ENGINE-BAR-WHITE",
            "{measured} slot: the side, roll and bar entries ride G49's "
            "finding, not the G-49.entries.md text.",
        ),
        entry(
            "ENGINE-BAR-DICE-DROP",
            "{measured} slot: the side, roll and offered entry ride G49's "
            "finding, not the G-49.entries.md text.",
        ),
        entry(
            "ENGINE-BAR-DICE-PLIES",
            "{measured} slot: no-way-in and the side/roll ride G49's finding, "
            "not the G-49.entries.md text.",
        ),
        entry(
            "ENGINE-SHUTOUT",
            "{measured} slot: the side, roll and bar entry ride G49's finding, "
            "not the G-49.entries.md text.",
        ),
        entry(
            "ENGINE-DICE-HIGHER",
            "{measured} slot: the side, roll and the offered move ride G44's "
            "finding, not the G-44.bigger.md template.",
        ),
        entry(
            "P7-P702-HIDDEN",
            "{seen} slot: how many of the pieces show rides the finding, not the "
            "P-702.hidden.md template.",
        ),
        entry(
            "P7-P702-HIDDEN-ROWS-ON-ONE-SPOT",
            "{seen} slot: the count and the two points on one spot ride the finding, "
            "not the P-702.hidden.md template.",
        ),
        entry(
            "ENGINE-BEAROFF-BIGGER-BOTH-NEARER",
            "{measured} slot: the roll and the two checkers ride the finding, not "
            "the G-08.md template; they tell this scene from the 5-and-3 one.",
        ),
        entry(
            "ENGINE-G53",
            "{measured} slot: what the engine said and what the rules give ride the "
            "finding, not the G-53.md template.",
        ),
        entry(
            "ENGINE-BEAROFF-EXACT",
            "{measured} slot: the refused bear-off and its position ride the "
            "finding, not the E-03.md template.",
        ),
        entry(
            "ENGINE-BEAROFF-OPTIONAL",
            "{measured} slot: the offered and the missing move ride the "
            "finding, not the E-03.optional.md template.",
        ),
        entry(
            "ENGINE-DICE-ORDER",
            "{measured} slot: the side, roll and the ordering verdict ride the "
            "finding, not the G-47.order.md template.",
        ),
        entry(
            "ENGINE-APPLYMOVE-BOOK",
            "{measured} slot: the played move rides G48's finding, not the "
            "G-48.plain.md template.",
        ),
        entry(
            "ENGINE-XFUNC-CONSISTENCY",
            "'pick right now' is E10's phrase (E-10.md) delivered through "
            "G44.bigger's {measured} slot, not G-44.bigger.md's own text.",
        ),
        entry(
            "ENGINE-XFUNC-DEADEND",
            "'can't be played' is F-48.dim.md's sentence riding "
            "E10.disagree's {measured} slot, not E-10.disagree.md's own text.",
        ),
        entry(
            "ENGINE-G49-PROBE-WORDING",
            "{measured} slot: the probe's side, roll and off tray ride G49's "
            "finding, not the G-49.entries.md text.",
        ),
        entry(
            "SERVER-TURN-STUCK-HUMAN",
            "{measured} slot: G-13.message.md is the slot alone, so every word "
            "comes from the plant's own finding.",
        ),
        entry(
            "SERVER-DOUBLE-NOROLL",
            "{measured} slot: the canDouble value rides the finding, not the "
            "G-21.offered.md template.",
        ),
        entry(
            "SERVER-DOUBLE-TAKE",
            "{measured} slot: the cube owner's field name rides the finding, "
            "not the G-20.owner.md template.",
        ),
        entry(
            "SERVER-DOUBLE-IGNORED",
            "{measured} slot: 'changed nothing' rides the finding, not the "
            "G-24.ignored.md text.",
        ),
        entry(
            "SERVER-G24-DROPPEDWIN",
            "{measured} slot: 'the finished game is classed as' is G24's own "
            "measured wrong-list wording for the win type, not the authored "
            "G-24.dropped.md text.",
        ),
        entry(
            "ENGINE-XFUNC-ALLSEQUENCES",
            "{measured} slot: the allSequences whole-turn list rides G44's "
            "finding, not the G-44.bigger.md template.",
        ),
        entry(
            "P3-P307-NARROW70",
            "{measured} slot: 'px wide' is P307's runtime measured finding "
            "('point N is X px wide and its column Y px', piece-3.spec.ts:125-126), "
            "not P-307.empty.md's text.",
        ),
        entry(
            "P3-P307-OFFMIDDLE",
            "{measured} slot: 'off the middle of its column' is P307's runtime "
            "measured finding ('point N is K px off the middle of its column', "
            "piece-3.spec.ts:128), not P-307.empty.md's text.",
        ),
    ],
)


def test_rows_quote_their_own_line() -> None:
    """Every row's must words must come from the line of the check it names."""
    _check(_catalogue_rows(), _failure_lines_on_disk())


def test_guard_rejects_a_row_quoting_another_checks_line() -> None:
    """Bite (a): a row whose words belong to a DIFFERENT check's line fails."""
    rows = [
        {
            "id": "SYNTH-WRONG-LINE",
            "expect": {
                "told": {"check": "G44", "aspect": "bigger", "stage": 10},
                "text": {"must": ["pick right now"]},
            },
        }
    ]
    lines = {
        "G44.bigger": {
            "first": "your engine offers the 2 (6 to 8) as a move to play.",
            "repeat": "your engine still offers the 2 (6 to 8) as a move.",
        },
        "E10": {
            "first": "the moves it offers to pick right now are wrong.",
            "repeat": "the moves it offers to pick right now are still wrong.",
        },
    }
    assert_bites(_check, rows, lines, match="SYNTH-WRONG-LINE")


def test_guard_rejects_a_row_naming_a_check_with_no_line() -> None:
    """Bite (b): a row naming a check that emits no line at all fails."""
    rows = [
        {
            "id": "SYNTH-NO-LINE",
            "expect": {
                "told": {"check": "ZZZ", "stage": 1},
                "text": {"must": ["anything at all"]},
            },
        }
    ]
    assert_bites(_check, rows, {}, match="SYNTH-NO-LINE")


def test_feedback_mirror_matches_failures() -> None:
    """The preflight mirror must quote the same sentence the runtime hears."""
    rows = _catalogue_rows()
    keys = _population_keys(rows)
    lines = _failure_lines_on_disk()
    gates = json.loads(FEEDBACK.read_text(encoding="utf-8"))["gates"]
    drift = [
        f"{key} ({pass_kind})"
        for key in sorted(keys)
        for pass_kind in ("first", "repeat")
        if lines.get(key, {}).get(pass_kind) != gates.get(key, {}).get(pass_kind)
    ]
    assert drift == [], (
        "grader/feedback.json disagrees with task/backgammon/prompts/failures "
        "for the keys a suite row quotes: " + ", ".join(drift)
    )

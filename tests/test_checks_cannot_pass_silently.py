"""GUARD: a grader check cannot pass a state it never examined (register C15).

Register class **C15** -- "a check that passes a state it never examined" -- has
five syntax shapes, each of which makes a grader check report PASS for a state
its own assertion never reached. None of them needs a running build to detect:
every one is a shape in the check's own source, so this guard is static -- no
server, no page, nothing imported from the grader.

Scan surface (recursive, UTF-8):

    ``grader/backend/**/*.test.ts``   (includes ``grader/backend/edge/``)
    ``grader/frontend/**/*.spec.ts``
    ``grader/meta/**/*.ts``

Comments are blanked newline-preservingly first (the shared ``_strip_comments``),
so a shape quoted in a ``//`` remark is not a hit and every reported line number
is the file's own; template-literal text is preserved by that same helper. Each
offender is keyed ``"<repo-relative path>:<1-based line>"`` -- the site, not a
check id, because these shapes are derived from syntax and one file carries
several of them.

The five shapes:

1. EARLY-RETURN GUARD -- ``if (...) return;`` or ``if (...) { return; }``. A bare
   ``return`` abandons every assertion below it for that case, so the check
   reports PASS for a case it never examined. A ``return <value>;`` is NOT this
   shape: a measurement helper returning ``null`` / ``[]`` / ``false`` is
   detector 4's business, not an abandoned assertion.

2. SWALLOWING CATCH -- a ``catch`` body that is empty, comment-only, or a single
   bare ``return;``. The failure is discarded before any assertion can read it.

3. LOOP OVER AN EMPTY COLLECTION -- ``for (... of [])`` / ``for (... in {})``: a
   loop body that never runs, so its assertions never evaluate. KNOWN LIMIT,
   deliberate: a loop over a function that *returns* ``[]`` (``for (const m of
   legalMoves(...))``) is the same fault but only semantically -- it needs the
   engine to answer -- so it is out of scope for a static scan and this shape is
   pinned at zero today.

4. PROBE RETURNS A DEFAULT ON FAILURE -- ``catch { return fallback; }`` /
   ``catch { return null; }`` / ``catch { return false; }``. The probe's failure
   becomes a value the check then judges as if it were a measurement. A bare
   ``catch { return; }`` is shape 2, not this one.

5. TIMEOUT YIELDS THE SAME VALUE AS SUCCESS -- a deadline-bounded settle loop,
   ``while (Date.now() < ...)`` or ``for (... = Date.now() + ...; Date.now() <
   ...)``. When the loop's last observation is what the check returns or asserts,
   expiring the deadline is indistinguishable from settling.

Each shape carries its own ``ExceptionList`` below, one ``entry(key, reason)``
per site the detector finds TODAY. Set equality runs both ways: a site that is
not listed is a NEW failure and fails this guard; a listed site the detector no
longer finds is STALE and must be deleted. The reasons say what the consuming
assertion does with the swallowed value -- several listed sites are benign
because a throw can only make the check fail, and the entries that are genuine
offenders ("a throw yields ``[]`` and the negative assertion still passes") say
so in their own line. Today's offenders stay offenders and are listed, never
fixed.

A five-line proof, in memory, that each detector bites is at the bottom of this
file: one planted shape per detector is REJECTED, and each detector leaves a
compliant neighbour ACCEPTED.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry
from tests.test_needs_only_steps import _strip_comments

__all__ = [
    "EXCEPTIONS_1",
    "EXCEPTIONS_2",
    "EXCEPTIONS_3",
    "EXCEPTIONS_4",
    "EXCEPTIONS_5",
    "detect_1_early_return",
    "detect_2_swallowing_catch",
    "detect_3_literal_empty_loop",
    "detect_4_default_on_failure",
    "detect_5_deadline_loop",
]

_ROOT = Path(__file__).resolve().parent.parent

# (tree, glob) -- the three surfaces, scanned recursively.
_TREES: tuple[tuple[str, str], ...] = (
    ("grader/backend", "*.test.ts"),
    ("grader/frontend", "*.spec.ts"),
    ("grader/meta", "*.ts"),
)

# Shape 1: a `return` with NO value behind an `if`. `return <value>;` cannot
# match: the bare-return pattern needs `;` straight after `return`.
_RETURN_IF = (
    re.compile(r"if\s*\(.+\)\s*return\s*;"),
    re.compile(r"if\s*\(.+\)\s*\{\s*return\s*;?\s*\}"),
)

# Shape 2: a silent catch -- empty, comment-only, or one bare `return;`. The
# comment alternation is kept honest even though comments are stripped first.
_CATCH_SILENT = (
    re.compile(r"catch\s*(?:\([^)]*\))?\s*\{\s*(?://[^\n]*\n?\s*)*\}"),
    re.compile(r"catch\s*(?:\([^)]*\))?\s*\{\s*return\s*;\s*\}"),
)

# Shape 3: a loop over a literal empty collection.
_EMPTY_LOOP = (
    re.compile(r"for\s*\([^)]*\b(?:of|in)\s*\[\s*\]\s*\)"),
    re.compile(r"for\s*\([^)]*\bin\s*\{\s*\}\s*\)"),
)

# Shape 4: a catch whose first statement hands back a non-empty default value.
_CATCH_RETURNS_VALUE = re.compile(
    r"catch\s*(?:\([^)]*\))?\s*\{\s*return\s+[^;\s][^;]*;", re.DOTALL
)

# Shape 5: a deadline-bounded settle loop.
_DEADLINE_LOOP = (
    re.compile(r"while\s*\(\s*Date\.now\(\)\s*<"),
    re.compile(r"for\s*\([^)]*Date\.now\(\)\s*\+[^)]*;\s*[^)]*Date\.now\(\)\s*<"),
)

# The check or named function a line sits in: the last one opened above it.
_OWNER = re.compile(
    r"^\s*(?:it|test)\w*\(\s*[\"'`]\[?([\w/.-]+)"
    r"|^\s*(?:export )?(?:async )?function (\w+)"
    r"|^\s*(?:export )?const (\w+) = (?:async )?(?:<[^>]*>\s*)?\(",
)

# (key, rel path, 1-based line, snippet)
Offender = tuple[str, str, int, str]


def _keyed(code: str, rel: str, hits: list[tuple[int, str]]) -> list[Offender]:
    """The hits as offenders, each keyed by WHERE IT LIVES -- its file, the check
    or function around it and its own code -- never by its line number: an edit
    higher up the file moves every line and none of the sites."""
    owners = []
    owner = "top"
    for line in code.splitlines():
        if match := _OWNER.match(line):
            owner = next(group for group in match.groups() if group)
        owners.append(owner)
    seen: dict[str, int] = {}
    offenders: list[Offender] = []
    for lineno, snippet in sorted(hits):
        base = f"{rel} {owners[lineno - 1]}: {snippet[:70]}"
        seen[base] = seen.get(base, 0) + 1
        key = base if seen[base] == 1 else f"{base} #{seen[base]}"
        offenders.append((key, rel, lineno, snippet))
    return offenders


def _line_hits(
    text: str, patterns: tuple[re.Pattern[str], ...], *, rel: str
) -> list[Offender]:
    """Every line matching one of `patterns`, one offender per line."""
    code = _strip_comments(text)
    hits = [
        (lineno, " ".join(line.split())[:200])
        for lineno, line in enumerate(code.splitlines(), 1)
        if any(pattern.search(line) for pattern in patterns)
    ]
    return _keyed(code, rel, hits)


def _block_hits(
    text: str, patterns: tuple[re.Pattern[str], ...], *, rel: str
) -> list[Offender]:
    """Every block matching one of `patterns`, one offender per match."""
    code = _strip_comments(text)
    hits = [
        (code.count("\n", 0, match.start()) + 1, " ".join(match.group().split())[:200])
        for pattern in patterns
        for match in pattern.finditer(code)
    ]
    return _keyed(code, rel, hits)


def detect_1_early_return(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every `if (...) return;` (or same-line block) that abandons an assertion."""
    return _line_hits(text, _RETURN_IF, rel=rel)


def detect_2_swallowing_catch(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every catch whose body is empty, comment-only, or a bare `return;`."""
    return _block_hits(text, _CATCH_SILENT, rel=rel)


def detect_3_literal_empty_loop(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every loop over a literal empty collection -- a body that never runs."""
    return _line_hits(text, _EMPTY_LOOP, rel=rel)


def detect_4_default_on_failure(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every catch that returns a non-empty default value instead of failing."""
    return _block_hits(text, (_CATCH_RETURNS_VALUE,), rel=rel)


def detect_5_deadline_loop(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every deadline-bounded settle loop, where expiry can read as success."""
    return _line_hits(text, _DEADLINE_LOOP, rel=rel)


# ── Exception lists: one per shape, every site the detector finds today ──────

EXCEPTIONS_1 = ExceptionList(
    "checks that abandon an assertion behind an `if`",
    [
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return;",
            "G48: an unoffered move asserts nothing for that case -- a pass, never "
            "a fail (documented deliberate, grader/INFO.md HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #2",
            "G48 (hit): an unoffered move asserts nothing for that case -- a pass, "
            "never a fail (documented deliberate, HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #3",
            "G48 (hit, black): an unoffered move asserts nothing for that case -- a "
            "pass, never a fail (documented deliberate, HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #4",
            "G48 (bar): an unoffered move asserts nothing for that case -- a pass, "
            "never a fail (documented deliberate, HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #5",
            "G48 (bar, black): an unoffered move asserts nothing for that case -- a "
            "pass, never a fail (documented deliberate, HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #6",
            "G48 (bearoff): an unoffered move asserts nothing for that case -- a "
            "pass, never a fail (documented deliberate, HW-precondition-if-guard)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #7",
            "G48 (bearoff, black): an unoffered move asserts nothing for that case "
            "-- a pass, never a fail (documented deliberate)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts apply: if (clone === null) return; #8",
            "G48 (bearoff, black): an unoffered move asserts nothing for that case "
            "-- a pass, never a fail (documented deliberate)",
        ),
        entry(
            "grader/backend/gates-13-16.test.ts moveUsingThree: if (!moveUsingThree) return;",
            "G13: the assertion directly above already failed, so the early return "
            "is only the type narrowing -- no assertion is abandoned",
        ),
        entry(
            "grader/frontend/core.spec.ts revealHints: if (shown) return;",
            "revealHints: the helper's own loop exit once hints showed; the throw "
            "after the loop is the failure, so nothing is abandoned",
        ),
        entry(
            "grader/frontend/core.spec.ts pastBy: if (await pastBy(4_000)) return;",
            "the page had already rolled past the tie by itself: a success "
            "short-circuit, and the press-and-assert pair below runs otherwise",
        ),
        entry(
            "grader/frontend/core.spec.ts tick: if (!w.__pace.on) return;",
            "recordFrames' tick: the page cleared `__pace.on`, so the recorder "
            "stops -- a loop exit, not an abandoned assertion",
        ),
        entry(
            "grader/frontend/core.spec.ts playUntilTurnOver: if (playedOut(s)) return;",
            "playUntilTurnOver: the turn is already over, so there is nothing left "
            "to click -- a helper loop exit",
        ),
        entry(
            "grader/frontend/core.spec.ts tick: if (busy || stopped) return;",
            "the F48 turn watch's re-entry guard: a tick landing while the last "
            "request is in flight is skipped; the 50 ms interval still runs",
        ),
        entry(
            "grader/frontend/core.spec.ts playersOf: if (carried) return;",
            "the poll already saw the pieces move after Pause: a success "
            "short-circuit before the 'stopped at the turn end' assertion",
        ),
        entry(
            "grader/meta/checker-finder.test.ts putPixel: if (x < 0 || y < 0 || x >= width || y >= height) return;",
            "paintPixel clips a pixel outside the buffer; the rectangle helper's "
            "loops stay in bounds, so the clipping return abandons nothing",
        ),
    ],
)

EXCEPTIONS_2 = ExceptionList(
    "checks with a catch that swallows the failure",
    [
        entry(
            "grader/backend/gates-13-16.test.ts waitForExitWithTimeout: catch { }",
            "best-effort SIGKILL of the timed-out child; the resolved `timedOut` "
            "result is what the gate reads, and the catch cannot hide it",
        ),
        entry(
            "grader/backend/gates-13-16.test.ts G16: catch { }",
            "the DEBUG-seam health poll retries a fetch until the server is "
            "healthy; the `if (!healthy) throw` after the loop is the failure, so "
            "the catch cannot hide it",
        ),
        entry(
            "grader/backend/gates-13-16.test.ts postUnknown: catch { }",
            "best-effort SIGKILL of the debug-off server in a `finally`; the "
            "assertions above already ran (owner label is postUnknown because the "
            "helper's `const ... = async (` opener sits above the finally)",
        ),
        entry(
            "grader/backend/gates-13-16.test.ts postUnknown: catch { } #2",
            "best-effort SIGKILL of the second server in a `finally`; the "
            "assertions above already ran (owner label is postUnknown because the "
            "helper's `const ... = async (` opener sits above the finally)",
        ),
        entry(
            "grader/backend/gates-14-30.test.ts waitForExitWithTimeout: catch { }",
            "best-effort SIGKILL of the timed-out child; the resolved `timedOut` "
            "result is what the gate reads",
        ),
        entry(
            "grader/backend/server-path-integrity.test.ts G24: catch {}",
            "G24: a throw drops the race from `wouldDouble` and the check ends on "
            "`expect(wouldDouble).toEqual([])` -- a negative assertion that an "
            "empty list passes (OFFENDER: the offer is judged never lost)",
        ),
        entry(
            "grader/frontend/core.spec.ts on13: catch { }",
            "the helper's throw is swallowed on purpose so the marked "
            "`[needs: REQ-HINT/hint]` poll below is the assertion that fails",
        ),
        entry(
            "grader/frontend/core.spec.ts F60: catch { }",
            "a click that raised is retried (a player would click again); the "
            "poll after the loop is the assertion",
        ),
        entry(
            "grader/frontend/core.spec.ts state: catch { }",
            "a poll that missed is not the turn passing: `changed` stays null and "
            "the assertion deliberately allows null (`=== null ||`), because the "
            "watch cannot say the turn passed early",
        ),
        entry(
            "grader/frontend/whole-game.spec.ts parseDriverJson: catch { }",
            "a stdout line that is not JSON is skipped while scanning backwards; a "
            "null result fails the driver assertion later",
        ),
        entry(
            "grader/meta/free-port.test.ts startDummy: catch { }",
            "the dummy listener is already gone, so there is nothing to stop; the "
            "throw below reports the real failure",
        ),
        entry(
            "grader/meta/free-port.test.ts stopDummy: catch { return; }",
            "stopDummy returns when the pid is already gone; there is nothing to "
            "wait for and no verdict to read",
        ),
    ],
)

EXCEPTIONS_3 = ExceptionList(
    "checks looping over a literal empty collection",
    [],
)

EXCEPTIONS_4 = ExceptionList(
    "probes that return a default value on failure",
    [
        entry(
            "grader/backend/edge/edge-gates.test.ts safe: catch { return fallback;",
            "E10: a throw yields [] and `extra` is `.toBe(0)` on it, a vacuous "
            "line; the sibling `missing` line then names every reference move and "
            "fails the check",
        ),
        entry(
            "grader/backend/edge/edge-gates.test.ts safe: catch { return fallback; #2",
            "G53: a throwing/wrong-shape candidate answer is compared to the "
            "reference (same / !==), so the fallback ([] or null) fails the "
            "comparison, never silently passes",
        ),
        entry(
            'grader/backend/edge/edge-gates.test.ts show: catch { return "<unrenderable>";',
            "G53: show only renders the measured text for the told line; a "
            "JSON.stringify throw yields a literal '<unrenderable>' placeholder "
            "that never appears in the comparison verdict.",
        ),
        entry(
            "grader/backend/gates-09-12.test.ts cubeOffer: catch (err) { return { threw: err instanceof Error ? err.message : Str",
            "G12: a throw is recorded as {threw}, whose `action` and `reasoning` "
            "fail the `.toBe`/typeof assertions, and the failure message names the "
            "throw.",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback;",
            "G17 blocked: a throw yields [] and "
            "`blackBlocked.some(...).toBe(false)` passes on it (OFFENDER: the "
            "negative assertion still passes on a probe that never answered)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #2",
            "G17 hit: the fallback feeds `.some(...).toBe(true)` and the "
            "cloneBoard / applyMove positives, so a throw fails them",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #3",
            "G45: the same block's `.some(...).toBe(true)` fails on a throw, though "
            "the 'offers no move 15 to 18' line above it passes vacuously",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #4",
            "G46: both consumers are `.some(...).toBe(true)`, so a throw fails them",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #5",
            "G06: the entry lists are compared with `toEqual`, so a throw's [] "
            "fails the comparison",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #6",
            "G44 bigger: a throw yields [] and `[].every(...)` is vacuously true, "
            "so the 'only the bigger is offered' line cannot fail on a list never "
            "read (the sibling length / count lines do fail)",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #7",
            "G47: `mp` is asserted `toBe(2)` and `lm` / `seqs` via "
            "`.some(...).toBe(true)`, so a throw fails them",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #8",
            "G48 apply: an `applyMove` throw is swallowed and the clone stays "
            "unplayed, so the +1 / -1 bookkeeping counts fail on it",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #9",
            "G50: `lm.length > 0` and `mp > 0` are both positive, so a throw fails "
            "them",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts safe: catch { return fallback; #10",
            "G49: the exact entry set and the ply count are compared, so a throw's "
            "[] and -1 fail both",
        ),
        entry(
            "grader/backend/gates-01-08.test.ts cap: catch (e) { return { value: undefined, threw: (e as Error)?.message ??",
            "cap records the throw in `threw` and hands back value undefined; its "
            "consuming assertion is `threw === null && ...`, so a throw can only "
            "fail the check, never read as a pass.",
        ),
        entry(
            'grader/backend/gates-01-08.test.ts show: catch { return "<unrenderable>";',
            "show only renders the measured text for the told line; a JSON.stringify "
            "throw yields a literal '<unrenderable>' placeholder that never appears "
            "in the shape verdict, which judges `value`, not the rendered string.",
        ),
        entry(
            "grader/backend/server-path-integrity.test.ts engineDoubles: catch { return false;",
            "G35: a throw only narrows the candidate ladder and selects the 'never "
            'offered\' wording; the same `.toBe("doubleOffered")` still fails',
        ),
        entry(
            "grader/backend/server-path-integrity.test.ts endTurnToOffer: catch { return null;",
            "G35: a throw yields null, that race is skipped, and a run in which "
            "every race threw reaches the end of the test with nothing asserted "
            "(OFFENDER: a pass with nothing measured)",
        ),
        entry(
            "grader/frontend/core.spec.ts waitForHints: catch { return false;",
            "waitForHints: a probe that raised is read as 'no hints'; the helper "
            "then tries the next from-point and throws if none showed",
        ),
        entry(
            "grader/meta/free-port.test.ts alive: catch { return false;",
            "alive(): a failed signal-0 probe is read as gone; for this test's own "
            "child that is ESRCH, and the caller asserts the boolean it gets",
        ),
    ],
)

EXCEPTIONS_5 = ExceptionList(
    "deadline settle loops where expiry reads as success",
    [
        entry(
            "grader/frontend/core.spec.ts waitForEarlyHintsStable: while (Date.now() < deadline) {",
            "waitForEarlyHintsStable returns `last` when the deadline expires, so a "
            "count that never held still is reported as the stable count "
            "(OFFENDER: a timeout is indistinguishable from a settled read)",
        ),
        entry(
            "grader/frontend/core.spec.ts changedWithin: for (const end = Date.now() + ms; Date.now() < end; ) {",
            "changedWithin returns false on expiry, a distinct verdict the caller "
            "names",
        ),
        entry(
            "grader/frontend/core.spec.ts pastBy: for (const end = Date.now() + ms; Date.now() < end; ) {",
            'pastBy: a timeout returns false, and the `not.toBe("still")` '
            "assertion after it fails on that",
        ),
        entry(
            'grader/frontend/core.spec.ts F88: for (const deadline = Date.now() + 15_000; seen !== "settled" && Date.',
            "the piecesSettled wait leaves `seen` at its last read, and the "
            '`not.toBe("still")` assertion fails on it',
        ),
        entry(
            "grader/frontend/core.spec.ts restingDice: while (Date.now() < deadline) {",
            "restingDice returns the last count when the deadline expires, so a "
            "pair never seen to rest is counted as the resting pair (OFFENDER)",
        ),
        entry(
            "grader/frontend/core.spec.ts likeBlack: for (const end = Date.now() + 3_000; Date.now() < end; ) {",
            "the played-die wait leaves `playedADie` false on expiry, and the step "
            "then defers to F03 / F45 rather than judging the dice",
        ),
        entry(
            "grader/frontend/core.spec.ts likeBlack: while (Date.now() < deadline) {",
            "the stability window's expiry is dropped: the assertion re-reads the "
            "dice either way, so a mid-fade read cannot be told from a settled one "
            "(OFFENDER)",
        ),
        entry(
            'grader/frontend/core.spec.ts watchComputerTurn: for (const deadline = Date.now() + 15_000; seen !== "settled" && Date.',
            "the same piecesSettled wait; `seen` is returned and the caller names "
            "it in its own assertion",
        ),
        entry(
            "grader/frontend/core.spec.ts F72: while (Date.now() < deadline && !sawBlack) {",
            "F72: an expired deadline leaves `sawBlack` false, which is this "
            "check's PASS verdict, so a page that never answered passes "
            "(OFFENDER)",
        ),
        entry(
            "grader/frontend/doubles.spec.ts landedDice: while (Date.now() < deadline) {",
            "landedDice counts the dice after the deadline, so a tumble still "
            "animating is counted as the landed pair (OFFENDER)",
        ),
        entry(
            "grader/meta/free-port.test.ts startDummy: while (Date.now() < deadline) {",
            "startDummy throws when the deadline expires, so a dummy that never "
            "came up cannot read as success",
        ),
        entry(
            "grader/meta/free-port.test.ts stopDummy: while (Date.now() < deadline && alive(pid)) await sleep(25);",
            "stopDummy's wait is cleanup: an expired deadline leaves a lingering "
            "pid for the `finally`, and no verdict is read from it",
        ),
        entry(
            "grader/meta/free-port.test.ts waitGone: while (Date.now() < deadline) {",
            "waitGone returns the final liveness as a boolean, a distinct verdict "
            "its caller asserts",
        ),
        entry(
            "grader/meta/runner-kill.test.ts a: while (Date.now() < grace) {",
            "an expired deadline leaves `alive` true, and the "
            "`expect(alive).toBe(false)` fails on it",
        ),
        entry(
            "grader/backend/gates-13-16.test.ts G16: while (Date.now() < deadline) {",
            "the DEBUG-seam health poll throws when the deadline expires "
            "(`if (!healthy) throw` after the loop), so expiry is never read as "
            "success",
        ),
    ],
)


def _offender_report(what: str, offenders: list[Offender]) -> str:
    return (
        f"{len(offenders)} {what}:\n"
        + "\n".join(f"  {key}: {snippet}" for key, _rel, _line, snippet in offenders)
        + "\nA new site is a new failure: make the check fail loudly on the state "
        "it cannot judge, or declare the site in the matching EXCEPTIONS list with "
        "a one-line reason saying what its consuming assertion does."
    )


def _reject_1(source: str) -> None:
    """The raising form of the early-return scan, for the bite proof."""
    offenders = detect_1_early_return(source, rel="<planted>")
    if offenders:
        raise GuardError(
            _offender_report("check(s) abandon an assertion behind an `if`", offenders)
        )


def _reject_2(source: str) -> None:
    """The raising form of the swallowing-catch scan, for the bite proof."""
    offenders = detect_2_swallowing_catch(source, rel="<planted>")
    if offenders:
        raise GuardError(
            _offender_report("check(s) swallow a failure in a catch", offenders)
        )


def _reject_3(source: str) -> None:
    """The raising form of the literal-empty-loop scan, for the bite proof."""
    offenders = detect_3_literal_empty_loop(source, rel="<planted>")
    if offenders:
        raise GuardError(
            _offender_report("check(s) loop over a literal empty collection", offenders)
        )


def _reject_4(source: str) -> None:
    """The raising form of the default-on-failure scan, for the bite proof."""
    offenders = detect_4_default_on_failure(source, rel="<planted>")
    if offenders:
        raise GuardError(
            _offender_report("probe(s) return a default value on failure", offenders)
        )


def _reject_5(source: str) -> None:
    """The raising form of the deadline-loop scan, for the bite proof."""
    offenders = detect_5_deadline_loop(source, rel="<planted>")
    if offenders:
        raise GuardError(
            _offender_report(
                "deadline settle loop(s) that expiry reads as success", offenders
            )
        )


def _scan(detect: Callable[..., list[Offender]]) -> list[Offender]:
    """Every offender the detector finds across the three scanned trees."""
    offenders: list[Offender] = []
    for tree, pattern in _TREES:
        for path in sorted((_ROOT / tree).rglob(pattern)):
            offenders.extend(
                detect(
                    path.read_text(encoding="utf-8"),
                    rel=path.relative_to(_ROOT).as_posix(),
                )
            )
    return offenders


def test_no_check_abandons_an_assertion_behind_an_if() -> None:
    offenders = _scan(detect_1_early_return)
    assert offenders, (
        "the scan found no `if (...) return;` at all -- either the shape regexes "
        "no longer see the tree or the surfaces moved"
    )
    EXCEPTIONS_1.verify({key for key, _rel, _line, _snippet in offenders})


def test_no_check_swallows_a_failure_in_a_catch() -> None:
    offenders = _scan(detect_2_swallowing_catch)
    assert offenders, (
        "the scan found no silent catch at all -- either the catch regexes no "
        "longer see the tree or the surfaces moved"
    )
    EXCEPTIONS_2.verify({key for key, _rel, _line, _snippet in offenders})


def test_no_check_loops_over_a_literal_empty_collection() -> None:
    # Pinned at zero today: a loop over a literal `[]` / `{}` never runs, so every
    # assertion inside it is dead. The scan is asserted to have covered the trees
    # by test_the_guard_scans_the_three_trees.
    offenders = _scan(detect_3_literal_empty_loop)
    assert not offenders, _offender_report(
        "check(s) loop over a literal empty collection", offenders
    )
    EXCEPTIONS_3.verify({key for key, _rel, _line, _snippet in offenders})


def test_no_probe_returns_a_default_value_on_failure() -> None:
    offenders = _scan(detect_4_default_on_failure)
    assert offenders, (
        "the scan found no `catch { return <default>; }` at all -- either the "
        "regex no longer sees the tree or the surfaces moved"
    )
    EXCEPTIONS_4.verify({key for key, _rel, _line, _snippet in offenders})


def test_no_deadline_loop_reads_expiry_as_success() -> None:
    offenders = _scan(detect_5_deadline_loop)
    assert offenders, (
        "the scan found no deadline-bounded settle loop at all -- either the "
        "regexes no longer see the tree or the surfaces moved"
    )
    EXCEPTIONS_5.verify({key for key, _rel, _line, _snippet in offenders})


def test_the_guard_scans_the_three_trees() -> None:
    # A scan that finds no files passes vacuously; pin that the trees exist.
    for tree, pattern in _TREES:
        found = sorted((_ROOT / tree).rglob(pattern))
        assert found, f"no {pattern} sources under {_ROOT / tree}"


def test_the_five_detectors_bite() -> None:
    # 1. An `if` that abandons the assertion below it.
    planted_1 = (
        'it("[F99] x", () => { if (!offerShown) return; expect(a).toBe(b); });\n'
    )
    assert [
        line for _key, _rel, line, _snippet in detect_1_early_return(planted_1)
    ] == [1]
    assert_bites(_reject_1, planted_1, match="offerShown")
    assert detect_1_early_return('if (!ready) throw new Error("x");\n') == []

    # 2. A catch that swallows the failure (comment-only body).
    planted_2 = "try { risky(); } catch { /* swallowed */ }\n"
    assert [
        line for _key, _rel, line, _snippet in detect_2_swallowing_catch(planted_2)
    ] == [1]
    assert_bites(_reject_2, planted_2, match="catch")
    assert (
        detect_2_swallowing_catch("try { risky(); } catch (e) { threw = e; }\n") == []
    )

    # 3. A loop over a literal empty collection: a body that never runs.
    planted_3 = "for (const x of []) { expect(x).toBe(1); }\n"
    assert [
        line for _key, _rel, line, _snippet in detect_3_literal_empty_loop(planted_3)
    ] == [1]
    assert_bites(_reject_3, planted_3, match="of []")
    assert (
        detect_3_literal_empty_loop(
            "for (const x of moves) { expect(x).toBeTruthy(); }\n"
        )
        == []
    )

    # 4. A probe that hands back a default value instead of failing.
    planted_4 = "try { return f(); } catch { return 0; }\n"
    assert [
        line for _key, _rel, line, _snippet in detect_4_default_on_failure(planted_4)
    ] == [1]
    assert_bites(_reject_4, planted_4, match="return 0;")
    assert (
        detect_4_default_on_failure("try { return f(); } catch { throw err; }\n") == []
    )

    # 5. A deadline loop whose expiry cannot be told from success.
    planted_5 = "while (Date.now() < deadline) { await sleep(10); }\nreturn last;\n"
    assert [
        line for _key, _rel, line, _snippet in detect_5_deadline_loop(planted_5)
    ] == [1]
    assert_bites(_reject_5, planted_5, match="Date.now() <")
    # This detector flags the LOOP, so the positive control is a non-loop line:
    # the same deadline arithmetic outside a loop is not a settle loop.
    assert detect_5_deadline_loop("const deadline = Date.now() + 5_000;\n") == []

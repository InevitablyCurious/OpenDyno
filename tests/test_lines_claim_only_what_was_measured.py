"""Class C07 — "Lines that say more or less than was measured".

Judged against dev/reports/register-for-part-c/classes.json. The adjacent class
is C19 "Uninstrumented proof" — a line claiming a measurement with no producer
behind it; C07 is the same over-claim applied to WHICH surface was measured: a
line may not name a surface its check's own code never reads.

The rule, one sentence: a told line names a surface only when the check's code
reads that surface.

Real past examples (dev/reports/register-for-part-c/fixes.jsonl, since
2026-12-01):

  * R-0339 (2026-12-02): G08.exact said "your server's move list" while G08
    asks the engine directly (the server is a stub at phase 1). The line now
    reads "your engine's move list" (G-08.exact.md).
  * R-0313 (2026-12-01): F35.controls invented "Some of the buttons…" from a
    measurement that did not include every button. It now says only what the
    check saw, through the `{seen|…}` slot — tests/test_told_seen.py guards that
    mechanism; THIS file is the generalized R-0339 part-naming guard for every
    check.

The mistake recurs whenever a NEW check is added: its line gets written from
the check's name and intent, not from what the check's code reads.

THREE SURFACES, declared once in SURFACES below: "engine" (the build's rules/AI
code, read in process via loadEngine), "server" (the running server's /api,
read over the wire) and "page" (the rendered page, read through Playwright).
Measured surfaces are derived from `grader/frontend/*.spec.ts` and
`grader/backend/**/*.test.ts`; claimed surfaces are read from the told lines in
`task/backgammon/prompts/failures/*.md`. A line may claim only the surfaces its
own check's blocks read.

The guard is STATIC: it reads text only — no harness import, no network, no
grader run, no subprocess.

EXCEPTIONS below is EMPTY today (0 entries), and that is the true state: both
named examples are already fixed — G-08.exact.md says "your engine's move list"
and F-35.controls.md says only "I find {seen|some of them} somewhere else on
the page" — so no told line names a surface its check never reads. An exemption
is declared only through `entry(key, reason)`, with a reason that is true;
naming a surface a check does not read is the defect this file exists to catch,
so the list stays empty.

FAILURE PATHS reuse the repo's `[aspect: …]` marker scheme, never a second
enumeration. The EXISTENCE half — one line per failure point — is enforced by
tests/test_player_stages.py; THIS file adds the TRUTHFULNESS half: the line for
a failure path may only name a surface its check reads (and every aspect a
check names in its own test body has its first AND repeat line, so each path
has a line to judge).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
GRADER = REPO / "grader"
FAILURES = REPO / "task" / "backgammon" / "prompts" / "failures"

#: The three surfaces, each with the one-line reason it is a surface at all.
SURFACES: dict[str, str] = {
    "engine": "the build's own rules code (src/game.ts, src/ai.ts), read in "
    "process via loadEngine — `game.`/`ai.` calls",
    "server": "the running server's HTTP API (/api/*), read over the wire — "
    "`api()`/`fetch()`/`page.request.post` and the state/move helpers",
    "page": "the rendered page in the browser — Playwright locators, "
    "screenshots, drawn-board readers (everything the browser shows)",
}

#: The words a told line uses to NAME a surface. Chosen to be unambiguous in a
#: told line, not exhaustive:
#:   engine -> "engine"                     server -> "server", "API"
#:   page   -> "screen", "reload", "click", "browser"
#: DELIBERATELY EXCLUDED, because each names something else in this corpus:
#:   * "page"   — G-29.md "no page at all" is an HTTP/HTML page read over the
#:                server (measured: server), not the browser.
#:   * "window" — G-12.md "inside its window" is a betting window.
#:   * "board"/"checker"/"piece"/"dice"/"die"/"point"/"button"/"control"/
#:     "hint"   — they name the OBJECT being judged, not the reading surface.
#: The three page words never appear in any backend G-*/E-* line (verified).
CLAIM: dict[str, re.Pattern[str]] = {
    "engine": re.compile(r"\bengine\b", re.IGNORECASE),
    "server": re.compile(r"\bserver\b|\bAPI\b", re.IGNORECASE),
    "page": re.compile(r"\bscreen\b|\breload\b|\bclick\b|\bbrowser\b", re.IGNORECASE),
}

#: A graded test block's title, read the way every marker guard in this repo
#: reads it.
_TITLE = re.compile(r"""\b(?:test|it)\(\s*["'`]\[([A-Z]+[0-9]*)\]""")
#: An in-process engine read.
_ENGINE_READ = re.compile(r"\bgame\.|\bai\.|loadEngine\(")
#: A direct server read: an HTTP call, the /api path, or a state/move call.
_SERVER_READ = re.compile(
    r"page\.request\.post|fetch\(|\bapi\(|/api/|startServer\(|getState\("
    r"|debugSetState\(|debugRoll\(|seedRolled\(|playMoveThroughServer\("
)
#: A named function or const-arrow definition (`function f(` / `const f = (`).
_FUNCTION = re.compile(
    r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
    r"|\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\("
)
#: How far past a definition's opener to look for an HTTP read. Over-approximate
#: on purpose: a false "server helper" may only ADD the server surface, never
#: remove a claim the check really does read.
_HELPER_WINDOW = 800
#: A failure path's own marker: the repo's `[aspect: x]` scheme.
_MARKER = re.compile(r"\[aspect: ([^\]]+)\]")
_KEY_RE = re.compile(r"^(REQ-[A-Z]+)-(.*)$")

#: No line over-claims a surface today. A future exemption is declared here as
#: `entry("<key>[<kind>] names <surface>", "<why the line is true anyway>")`, so
#: its reason is validated at import (guard_registry refuses a blank one).
_KNOWN_TRUE: tuple[tuple[str, object], ...] = ()
EXCEPTIONS = ExceptionList(
    "lines-claim-only-what-was-measured",
    [entry(key, reason) for key, reason in _KNOWN_TRUE],
)


def _string_end(src: str, i: int) -> int:
    """Index just past the string literal starting at `i` (template-aware)."""
    quote, j, n = src[i], i + 1, len(src)
    while j < n and src[j] != quote:
        if src[j] == "\\":
            j += 2
            continue
        if quote == "`" and src.startswith("${", j):
            depth, j = 1, j + 2
            while j < n and depth:
                depth += {"{": 1, "}": -1}.get(src[j], 0)
                j += 1
            continue
        j += 1
    return j + 1


def _call_end(code: str, open_paren: int) -> int:
    """Index just past the call whose `(` sits at `open_paren`."""
    depth, i = 0, open_paren
    while i < len(code):
        if code[i] in "\"'`":
            i = _string_end(code, i)
            continue
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[i], 0)
        if depth == 0:
            return i + 1
        i += 1
    raise AssertionError(f"unbalanced test call at offset {open_paren}")


def _blank_comments(src: str) -> str:
    """Blank `//` and `/* */` comments, keeping offsets.

    A quote inside a comment must not be read as a string opener, and a marker
    inside a comment is not a claim the code makes (unlike the raw-line scan in
    tests/test_told_seen.py, this one is body-shaped, so comments are blanked).
    """
    out, i, n = list(src), 0, len(src)
    while i < n:
        if src[i] in "\"'`":
            i = _string_end(src, i)
        elif src.startswith("//", i):
            end = src.find("\n", i)
            end = n if end < 0 else end
            out[i:end] = " " * (end - i)
            i = end
        elif src.startswith("/*", i):
            end = src.find("*/", i)
            end = n if end < 0 else end + 2
            out[i:end] = " " * (end - i)
            i = end
        else:
            i += 1
    return "".join(out)


def _grader_sources() -> list[tuple[Path, bool]]:
    """(file, is_frontend) for every graded check file, frontend first."""
    frontend = sorted(GRADER.glob("frontend/*.spec.ts"))
    backend = sorted((GRADER / "backend").rglob("*.test.ts"))
    return [(path, True) for path in frontend] + [(path, False) for path in backend]


def _test_spans(blanked: str) -> list[tuple[str, int, int]]:
    """(token, start, end) for every `test("[TOKEN]` block in blanked code."""
    spans = []
    for match in _TITLE.finditer(blanked):
        open_paren = blanked.index("(", match.start())
        spans.append((match.group(1), match.start(), _call_end(blanked, open_paren)))
    return spans


@cache
def _server_helpers() -> frozenset[str]:
    """Names whose definitions talk HTTP: the helper a browser check calls.

    Scanned once over every graded source. The window after a definition's
    opener is a body clue, not a parse — a name that does not call HTTP but
    sits near one only costs an over-approximation.
    """
    names: set[str] = set()
    for path, _ in _grader_sources():
        code = path.read_text(encoding="utf-8")
        for match in _FUNCTION.finditer(code):
            name = match.group(1) or match.group(2)
            window = code[match.end() : match.end() + _HELPER_WINDOW]
            if "/api/" in window or "page.request.post" in window or "fetch(" in window:
                names.add(name)
    return frozenset(names)


@cache
def _measured_surfaces() -> dict[str, frozenset[str]]:
    """token -> the surfaces its own test blocks actually read.

    "page" for any block in a frontend spec; "engine" for an in-process engine
    read; "server" for a direct HTTP/state call or a call to a server helper.
    """
    helpers = _server_helpers()
    helper_call = (
        re.compile("|".join(rf"\b{re.escape(name)}\s*\(" for name in helpers))
        if helpers
        else None
    )
    surfaces: dict[str, set[str]] = {}
    for path, is_frontend in _grader_sources():
        code = _blank_comments(path.read_text(encoding="utf-8"))
        for token, start, end in _test_spans(code):
            body = code[start:end]
            found = surfaces.setdefault(token, set())
            if is_frontend:
                found.add("page")
            if _ENGINE_READ.search(body):
                found.add("engine")
            if _SERVER_READ.search(body) or (
                helper_call is not None and helper_call.search(body)
            ):
                found.add("server")
    return {token: frozenset(found) for token, found in surfaces.items()}


def _key_from_base(base: str) -> str:
    """Mirror feedback.py::_key_from_base: failures filename base -> gate key.

    `REQ-<PHASE>-<rest>` becomes `<PHASE>/<rest>`; a bracket token simply loses
    its one separator (`G-08.exact` -> `G08.exact`).
    """
    match = _KEY_RE.match(base)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    return base.replace("-", "", 1)


@cache
def _failure_lines() -> tuple[tuple[str, str, str], ...]:
    """(key, "first"|"repeat", text) for every failures/*.md told line."""
    found = []
    for path in sorted(FAILURES.glob("*.md")):
        stem = path.stem
        is_repeat = stem.endswith("-repeat")
        base = stem[: -len("-repeat")] if is_repeat else stem
        found.append(
            (
                _key_from_base(base),
                "repeat" if is_repeat else "first",
                path.read_text(encoding="utf-8").rstrip("\n"),
            )
        )
    return tuple(found)


def _claimed(text: str) -> set[str]:
    """The surfaces the words of one told line NAME."""
    return {surface for surface, word in CLAIM.items() if word.search(text)}


def _violations(
    lines: Iterable[tuple[str, str, str]],
    measured: Mapping[str, frozenset[str]],
) -> list[str]:
    """Every line that names a surface its check does not read.

    Keys whose token is not a bracket check (REQ-* keys, slugs) have no measured
    entry and are skipped: the surface map only speaks for `[TOKEN]` checks.
    """
    found = []
    for key, kind, text in lines:
        surfaces = measured.get(key.split(".")[0])
        if surfaces is None:
            continue
        for surface in _claimed(text) - surfaces:
            found.append(f"{key}[{kind}] names {surface}")
    return sorted(found)


def _guard(
    lines: Iterable[tuple[str, str, str]],
    measured: Mapping[str, frozenset[str]],
) -> None:
    """Raise unless every offending line is a declared exception (none today)."""
    if not measured:
        raise GuardError(
            "C07: the grader scan found no [TOKEN] checks — an empty population "
            "checks nothing, so this guard would pass vacuously"
        )
    EXCEPTIONS.verify(_violations(lines, measured))


def _aspect_keys() -> set[str]:
    """`token.aspect` for every aspect a check names in its OWN test body."""
    keys: set[str] = set()
    for path, _ in _grader_sources():
        code = _blank_comments(path.read_text(encoding="utf-8"))
        for token, start, end in _test_spans(code):
            for marker in _MARKER.finditer(code, start, end):
                keys.add(f"{token}.{marker.group(1)}")
    return keys


def test_no_told_line_names_a_surface_its_check_does_not_read() -> None:
    """Every failures line claims only surfaces its check's blocks read."""
    _guard(_failure_lines(), _measured_surfaces())


def test_the_guard_flags_a_line_naming_an_unread_surface() -> None:
    """Bite proof (C15): a guard nobody has watched fail is not a guard.

    G08 reads the engine only, so a line claiming the server is a C07 over-claim
    and must be named; the same sentence saying "engine" must pass.
    """
    measured = {"G08": frozenset({"engine"})}
    liar = (
        "Their checks: with checkers on the 5 and the 3 point, your server's "
        "move list offered the 5 for the piece on 3."
    )
    truth = liar.replace("server's", "engine's")
    error = assert_bites(
        _guard,
        [("G08.exact", "first", liar)],
        measured,
        match="G08.exact[first] names server",
    )
    assert isinstance(error, GuardError)
    # The truthful line claims only what G08 reads: no violation, no raise.
    assert _violations([("G08.exact", "first", truth)], measured) == []
    _guard([("G08.exact", "first", truth)], measured)


def test_every_surface_word_is_used_on_both_sides() -> None:
    """A declared surface no check reads, or no line claims, is dead: fail."""
    assert set(CLAIM) == set(SURFACES), "CLAIM and SURFACES must name the same terms"
    read = {s for surfaces in _measured_surfaces().values() for s in surfaces}
    claimed = {s for _, _, text in _failure_lines() for s in _claimed(text)}
    for surface in SURFACES:
        assert surface in read, (
            f"{surface!r} is declared but no measured check reads it: dead term"
        )
        assert surface in claimed, (
            f"{surface!r} is declared but no told line claims it: dead term"
        )


def test_every_aspect_marker_in_a_check_has_its_own_first_and_repeat_line() -> None:
    """Both halves of every failure path exist, so the cross-check can judge it.

    tests/test_player_stages.py pins the existence half (`<token>.<aspect>` has
    a line); this reads the same title spans and pins that BOTH the first and
    the repeat exist, so each named path has a line the surface check above can
    hold to its measurement.
    """
    kinds: dict[str, set[str]] = {}
    for key, kind, _ in _failure_lines():
        kinds.setdefault(key, set()).add(kind)
    # A step many checks take on the way has one line for all of them, STEP.<aspect>
    # (tests/test_step_lines.py).
    missing = sorted(
        k
        for k in _aspect_keys()
        if kinds.get(k) != {"first", "repeat"}
        and kinds.get(f"STEP.{k.rsplit('.', 1)[-1]}") != {"first", "repeat"}
    )
    assert missing == [], (
        "an aspect named in a check's own test body needs its <token>.<aspect> "
        "first AND repeat line: " + ", ".join(missing)
    )

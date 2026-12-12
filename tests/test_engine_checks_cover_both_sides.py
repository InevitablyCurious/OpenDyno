"""Class C17 — Coverage gap and C13 — Golden-shaped check: an engine rule check
that only ever puts one colour on the board grades one colour's version of the
rule, so a white/black asymmetry in the engine is never told.

The rule this guard pins: every engine rule check must exercise BOTH white and
black, or sit in an explicit exception list with a reason. A check that runs
white alone is a coverage gap for black, and the gap is exactly where an engine
asymmetry survives a green engine phase.

The real example is R-0372 (2026-12-09, commit 360bd6b): applyMove decremented
points[from] for both sides, so a black move ADDED a black checker on the point
it left and a hit dropped the blot. No engine check covered applyMove for black
-- G07 was white only, G17.black checked the bar only -- so the model heard G44
and swung three rounds on the wrong rule. Its sibling R-0371 (2026-12-09,
commit 8ecd423) is the same class: an inventory found 19 of 32 rule x side cells
unchecked or white-only, which is why the gaps kept arriving one per run.

The population is DERIVED, never hardcoded: every `looks:"code"` check in
grader/checks.json whose `it("[TOKEN] ...")` blocks, concatenated across
grader/backend/**/*.test.ts, call a game-engine RULE function (singleMoves,
legalMovesNow, maxPlies, allSequences, applyMove, pipCount, checkWin, allInHome,
isRace). A check that calls a rule function only as an input to an AI, cube,
server or determinism answer is not an engine rule check and is named in
_NOT_ENGINE_RULE with its reason; a stale exclusion fails loudly.

Side coverage is derived from each check's own body, never from its name: a side
is put to play when the body names it in a side position -- a rule function's
player argument, a scene `side:` field, a side-loop literal, a toPlay(...) call,
a `const side = "..." as const`, or a player assigned/compared to it. A bare
field name (`bar.black`, `bar: { black: 1 }`) is not a side position; it is a
count.

The exception list holds today's six single-sided engine rule checks, all
white-only, each with the reason its black twin was never written: G07 (bar
entry), G18 (opening direction), G19 (bearing off from the bar), G10 (win
classification), E01 (maxPlies), E08 (allSequences). A new single-sided check
fails here as NEW; a listed check that gains its black twin fails as STALE.

Today's gross counts: 27 engine rule checks found, 21 both-sided, 6 exceptions.

The check is STATIC: it reads grader/checks.json and the backend .test.ts files,
nothing else -- no harness run, no network, no subprocess. Structural and
contract checks (G16, G29, G40, E09), the opening-position check (G01) and the
strength half of G14 use setup helpers (startingPoints, createGame, opponent,
cloneBoard), not a rule function; G14 enters the population through its
legality/board block. Server-driven cube and turn checks are out of scope
because their human=white / AI=black split is a product contract, not a
white/black rule symmetry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
CHECKS_JSON = REPO / "grader/checks.json"
BACKEND = REPO / "grader/backend"

#: The engine's rule surface: what a rule check exercises for one colour.
_RULE_FUNCTIONS = (
    "singleMoves",
    "legalMovesNow",
    "maxPlies",
    "allSequences",
    "applyMove",
    "pipCount",
    "checkWin",
    "allInHome",
    "isRace",
)
_RULE_NAMES = "|".join(_RULE_FUNCTIONS)

#: A call to any rule function -- what makes a check part of the population.
_RULE_CALL = re.compile(r"game\.(?:" + _RULE_NAMES + r")\(")

#: The title token that names a check, e.g. [G02] or [E10].
_TOKEN = re.compile(r"\[([A-Z]+\d+)\]")
_IT_START = re.compile(r'\bit\(\s*"')

#: A quoted side in a side position. A bare field name is unquoted, so
#: `bar.black` and `bar: { black: 1 }` never match.
_SIDE = r'"(white|black)"'
_SIDE_PATTERNS = (
    # the player argument of a rule call: game.<fn>(<board>, "white", ...)
    re.compile(r"game\.(?:" + _RULE_NAMES + r")\([^,]+,\s*" + _SIDE),
    # a scene-object field: { side: "black", ... } (a type union is not a scene)
    re.compile(r"\bside\s*:\s*" + _SIDE + r"(?!\s*\|)"),
    # a side-loop literal: ["white", "black"]
    re.compile(r"\[\s*" + _SIDE + r"\s*,\s*" + _SIDE + r"\s*\]"),
    # a side put to play through the shared helper
    re.compile(r"\btoPlay\(\s*" + _SIDE),
    # a side constant: const side = "black" as const
    re.compile(r"\bside\s*=\s*" + _SIDE + r"\s*as\s+const"),
    # a player assigned or compared to a side
    re.compile(r"\bplayer\s*(?:={2,3}|:\s*Player\s*=)\s*" + _SIDE),
)

#: Code checks that call a rule function as an input to a non-rule answer.
#: Each is a code check but not an engine RULE check, so it is out of scope for
#: the both-colours rule. "Derive, never hardcode" applies to the population
#: source (the `looks:"code"` set); this map is the explicit, audited exclusion
#: the directive asks for, and a stale entry fails in _engine_rule_checks().
_NOT_ENGINE_RULE = {
    "G12": (
        "cube decision: pipCount only feeds its win-chance arithmetic; the rule "
        "under test is the cube answer, not the count."
    ),
    "G30": (
        "server path: the rule calls compute the expected move, and the subject "
        "is the computer's play through /api/ai, not an engine rule function."
    ),
    "G40": (
        "contract/arity check: its allInHome calls judge the named function's "
        "signature and answer word, not the rule (structural, like G16/G29/E09)."
    ),
    "G42": (
        "determinism: the rule calls sample positions; the subject is that the "
        "same question asked twice gets the same answer."
    ),
}

#: Today's six single-sided engine rule checks. All are white-only; each keeps
#: its reason until the black twin is written, and goes STALE here the moment
#: it is.
EXCEPTIONS = ExceptionList(
    "C17 every engine rule check exercises both colours",
    [
        entry(
            "G07",
            "bar entry is exercised only for white; black's bar entry has no "
            "twin (R-0372: applyMove bookkeeping was black-untested).",
        ),
        entry(
            "G18",
            "opening-direction check by design -- white always opens, so the "
            "die-6 opening move list is generated only for white.",
        ),
        entry(
            "G19",
            "only white is placed on the bar; the black bar case has no twin.",
        ),
        entry(
            "G10",
            "win classification (single/gammon/backgammon/early) is seeded only "
            "for white as winner; black-win classification is exercised only "
            "cross-file in G14 self-play.",
        ),
        entry(
            "E01",
            "maxPlies double/non-double counting is colour-symmetric, but only "
            "white is put to play; no black twin.",
        ),
        entry(
            "E08",
            "allSequences enumeration is generated only for white; the mirrored "
            "black twin was not written.",
        ),
    ],
)


def _code_check_ids() -> set[str]:
    """The `looks:"code"` check ids from checks.json."""
    data = json.loads(CHECKS_JSON.read_text(encoding="utf-8"))
    return {
        check_id
        for check_id, record in data["checks"].items()
        if record.get("looks") == "code"
    }


def _it_blocks(text: str) -> list[str]:
    """Every `it("...` site's text, cut at the next site (or end of file)."""
    starts = [match.start() for match in _IT_START.finditer(text)]
    return [
        text[start : starts[index + 1] if index + 1 < len(starts) else len(text)]
        for index, start in enumerate(starts)
    ]


def _check_sources() -> dict[str, str]:
    """Each code check's body text, all its `it` blocks concatenated."""
    code_ids = _code_check_ids()
    pieces: dict[str, list[str]] = {}
    for path in sorted(BACKEND.rglob("*.test.ts")):
        for block in _it_blocks(path.read_text(encoding="utf-8")):
            token = _TOKEN.search(block[:200])
            if token and token.group(1) in code_ids:
                pieces.setdefault(token.group(1), []).append(block)
    return {check_id: "\n".join(parts) for check_id, parts in pieces.items()}


def _engine_rule_checks() -> list[str]:
    """The engine rule checks' sources: rule-calling code checks, exclusions off."""
    rule_calling = {
        check_id: source
        for check_id, source in _check_sources().items()
        if _RULE_CALL.search(source)
    }
    stale = sorted(set(_NOT_ENGINE_RULE) - set(rule_calling))
    if stale:
        raise GuardError(
            "C17: _NOT_ENGINE_RULE lists "
            + ", ".join(stale)
            + " but they no longer call a rule function; remove the stale "
            "exclusion"
        )
    return [
        rule_calling[check_id]
        for check_id in sorted(rule_calling)
        if check_id not in _NOT_ENGINE_RULE
    ]


def _sides(source: str) -> frozenset[str]:
    """The sides this check's body puts to play."""
    found: set[str] = set()
    for pattern in _SIDE_PATTERNS:
        for match in pattern.finditer(source):
            found.update(
                group for group in match.groups() if group in ("white", "black")
            )
    return frozenset(found)


def _check_key(source: str) -> str:
    """The [TOKEN] that names a check."""
    token = _TOKEN.search(source[:200])
    if token is None:
        raise GuardError("C17: a check source carries no [TOKEN] to name it")
    return token.group(1)


def _single_sided(checks: list[str]) -> set[str]:
    """Checks that put exactly one side to play."""
    return {_check_key(source) for source in checks if len(_sides(source)) == 1}


def _check(checks: list[str], exceptions: ExceptionList = EXCEPTIONS) -> None:
    """Fail unless the single-sided checks are EXACTLY the listed ones."""
    population = list(checks)
    if not population:
        raise GuardError(
            "C17: no engine rule checks were found; an empty population grades "
            "nothing, so this guard would pass vacuously (C15)"
        )
    exceptions.verify(_single_sided(population))


def test_every_engine_rule_check_exercises_both_colours() -> None:
    """Every engine rule check must run both white and black, or be listed."""
    _check(_engine_rule_checks())


def test_guard_rejects_a_white_only_engine_rule_check() -> None:
    """Bite: a synthetic rule check that runs white alone is a NEW failure."""
    synthetic = (
        'it("[ZZ9] synthetic", () => {\n'
        '  const moves = game.singleMoves(board, "white", 3);\n'
        "  expect(moves.some((m) => m.from === 15 && m.to === 12)).toBe(true);\n"
        "});"
    )
    assert_bites(_check, [synthetic], EXCEPTIONS, match="ZZ9")


def test_guard_accepts_a_both_sided_engine_rule_check() -> None:
    """Control: a synthetic rule check that runs both sides passes."""
    both = (
        'it("[ZZ9] synthetic", () => {\n'
        '  const moves = game.singleMoves(board, "white", 3);\n'
        '  const blackMoves = game.singleMoves(blackBoard, "black", 3);\n'
        "  expect(moves.length + blackMoves.length).toBeGreaterThan(0);\n"
        "});"
    )
    _check([both], ExceptionList("C17 positive control", []))

"""Class C13 — Golden-shaped check (a golden-only extra asserted as the contract)
and C02 — Relative measure against a broken reference (a model surface judged by
another model surface).

The rule this guard pins: no code check judges one part of the model's code by
another part of the model's code when the reference game -- or an independent
constant -- can be the judge. A check that compares the model's AI output
against the model's own server output, or its render against its own state,
agrees with itself when both halves are wrong together. The reference rules
engine (``golden.*``, ``grader/fixtures/golden-game.ts``) exists so the grader
need not trust the model twice.

The real example is R-0352 (2026-12-04, commit 85e643f): G43 asserted
``Array.isArray(first.aiMoves)`` -- a golden-only route extra the spec never
promises -- so the check graded an answer key the build was never asked to
produce. Contrast R-0339 (commit 9afd3b8): G08 asked the engine directly
instead of comparing the build's own list to itself.

The pinned rule: the SUSPECT set derived from the check sources must equal the
exception list exactly (set equality both ways, through ``ExceptionList.verify``),
so a new model-vs-model comparison fails here until it is declared with a
reason, and a listed check that stops comparing two model surfaces goes STALE
and must be removed. The REFERENCE and STRUCTURAL sets are pinned the same way,
and an empty population raises a vacuity ``GuardError`` (register C15).

The population is DERIVED, never hardcoded: ``grader/checks.json`` is parsed and
every entry with ``looks: "code"`` is taken (57 today). For each id, all
``it("...[TOKEN]...", ...)`` blocks across ``grader/backend/**/*.test.ts``
(seven files, ``edge/`` included) are located with
``it\\(\\s*"[^[]*\\[([A-Z]+[0-9]*)\\]`` and their bodies (from the ``it(`` line
to the next ``it(`` line, or EOF) are concatenated as that check's source text.

The reference entry point is ``golden.`` -- the reference fixture
``grader/fixtures/golden-game.ts``, imported by ``gates-14-30.test.ts`` and
``edge/edge-gates.test.ts``. A check may reach it through a helper in its own
file (G14 does, through ``replayAndAssertLegal``), so for that one
question the body of every helper the check calls is read too.

Each source is classified into four buckets. REFERENCE calls ``golden.``
(directly or through the golden-backed replay helper). STRUCTURAL is a pure
contract/arity/protocol probe, never a move/state verdict: ``shouldAiAccept.length``
(arity), HTTP ``res.status`` / ``content-type`` / ``headers.get``, the
``startServer`` boot-and-port shape, or the clone-isolation deep-copy contract.
SUSPECT compares two model-derived surfaces with no independent constant or
reference on either side: determinism in ``determinism.test.ts``, hard-vs-easy
self-play, a replayed-board equality, win-probability-mediated take/offer, an
order-only monotonicity probe, the debug-route parity, or a snapshot comparison
whose object is a stored model state. GOOD is the default: a model surface
asserted against a hardcoded spec literal. G14 is genuinely mixed -- golden-
judged legality plus model-vs-model board equality and strength -- so it is kept
in both REFERENCE and SUSPECT.

The exception list holds the eleven checks whose verdict compares two
model-derived surfaces today, each with its own reason why the reference game
cannot judge it there: G12 (the spec grades the AI's offer/take against its own
win-probability estimate), G14 (mixed: golden legality, model-vs-model board
equality and strength), G21 (no-mutation self-consistency), G22 (win-probability
monotonicity), G23 (undo restores against the model's own snapshot), G25 ("black
moved" as a delta from the model's own snapshot), G27 (gamesPlayed counter
monotonic), G35 (debug-route parity between two model paths), G37 (hit-undo
restores against the model's own snapshot), G42 and G43 (determinism, the same
call twice compared to itself).

The check is STATIC: it reads ``grader/checks.json`` and the TypeScript test
text, nothing else -- no harness run, no network, no subprocess. The "cannot
classify statically" list is EMPTY: every one of the 57 code checks is
classified by these markers today. One known limit of the snapshot rule: a
``.length``/``.size`` count comparison and an inline ``blackOf(...)`` board delta
are not treated as stored snapshots (they are not a direct state read, a
``*Before``-named pre-state, or a board rebuilt from a state read), which keeps
E08's dedup count and G24's inline board delta out while G21/G23/G25/G27/G37
stay in.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
CHECKS_JSON = REPO / "grader/checks.json"
BACKEND = REPO / "grader/backend"

#: One `it("[TOKEN] ...")` header (a reused token can own several blocks).
_TOKEN = re.compile(r'it\(\s*"[^[]*\[([A-Z]+[0-9]*)\]')

#: The reference fixture's namespace.
_REFERENCE = re.compile(r"\bgolden\.")
#: A helper declared in the check's own file: it may be where the reference is asked.
_HELPER = re.compile(r"^( *)(?:async )?function (\w+)\(", re.MULTILINE)

#: The determinism file's two checks compare the model's call to the model's call.
_DETERMINISM_FILE = "determinism.test.ts"

#: Self-play (G14 strength) and board replay (G14 board equality).
_SELF_PLAY = ("hardWins", "easyWins")
_BOARD_REPLAY = (".toEqual(replayed", "replayed.board")

#: Win-probability mediation (G12) and order-only monotonicity (G22).
_WP_MEDIATION = ("expectedTakeAction(", "expectedOfferAction(")
_MONOTONICITY = "isNonDecreasing("

#: Debug-route parity (G35): the played path compared to the seeded path.
_PARITY = re.compile(r"\bendTurnToOffer\(")

#: A stored model state: the server/debug reads and the AI's own answer.
_MODEL_READ = re.compile(
    r"\b(\w+)\s*=\s*(?:await\s+)?"
    r"(?:api\(|getState\(|debugRollVerified\(|debugSetState\(|seedRolled\(|ai\.)"
)

#: A `*Before`-named pre-state stores the model's earlier state.
_PRE_STATE = re.compile(r"\b(\w*Before)\s*=\s*([^;]*);")
_PRE_STATE_SURFACE = re.compile(
    r"(?:api\(|getState\(|blackOf\(|whiteOf\(|debug|ai\.|game\.)"
)

#: A board snapshot rebuilt from a stored state read (G23's `beforeBoard`).
_BOARD_LITERAL = re.compile(r"\b(\w+)\s*=\s*\{([^;]{0,800})")

#: An assertion whose object is a bare model-derived value (or `value.field`).
_ASSERT_OBJECT = re.compile(
    r"\.(?:not\.)?(?:toEqual|toBe|toBeGreaterThan|toBeLessThanOrEqual)"
    r"\(\s*([A-Za-z_$][\w$]*)"
)

#: STRUCTURAL markers: arity, HTTP protocol, boot/port shape, clone isolation.
_ARITY = "shouldAiAccept.length"
_HTTP = ("res.status", "content-type", ".headers.get(")
_BOOT = "startServer("
_BOOT_SHAPE = ("points.length", ".code")
_CLONE_ISOLATION = re.compile(
    r"const\s+(\w+)\s*=\s*game\.cloneBoard\(\s*(\w+)\s*\)[\s\S]*?"
    r"\1\.(?:points|bar|off)[\s\S]*?expect\(\s*\2\.(?:points|bar|off)"
)


@dataclass(frozen=True)
class _Check:
    """One code check: its id, its concatenated source, the files that carry it."""

    id: str
    source: str
    files: tuple[str, ...] = ()
    helpers: str = ""


def _helpers(text: str, block: str) -> str:
    """The bodies of the file's own helpers a check calls: a check asks the
    reference through a helper only when the helper's own code does."""
    bodies = []
    for match in _HELPER.finditer(text):
        indent, name = match.groups()
        if re.search(rf"\b{name}\(", block):
            end = text.index(f"\n{indent}}}", match.start())
            bodies.append(text[match.start() : end])
    return "\n".join(bodies)


def _load_checks() -> list[_Check]:
    """Derive every `looks: "code"` check and its `it(...)` source text."""
    data = json.loads(CHECKS_JSON.read_text(encoding="utf-8"))
    code_ids = sorted(
        key for key, value in data["checks"].items() if value.get("looks") == "code"
    )
    blocks: dict[str, list[tuple[str, str]]] = {}
    helpers: dict[str, str] = {}
    for path in sorted(BACKEND.rglob("*.test.ts")):
        text = path.read_text(encoding="utf-8")
        starts = [(match.start(), match.group(1)) for match in _TOKEN.finditer(text)]
        for index, (position, token) in enumerate(starts):
            end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
            block = text[position:end]
            blocks.setdefault(token, []).append((path.name, block))
            helpers[token] = helpers.get(token, "") + _helpers(text, block)

    checks: list[_Check] = []
    for check_id in code_ids:
        found = blocks.get(check_id)
        if not found:
            raise GuardError(
                f"C13/C02: code check {check_id} names no it([…]) block; the "
                "population this guard derives is incomplete"
            )
        checks.append(
            _Check(
                check_id,
                "\n".join(source for _name, source in found),
                tuple(sorted({name for name, _source in found})),
                helpers[check_id],
            )
        )
    return checks


def _as_check(item: _Check | str) -> _Check:
    """Accept a derived check or a raw synthetic source, keyed by its token."""
    if isinstance(item, _Check):
        return item
    match = _TOKEN.search(item)
    if match is None:
        raise GuardError(f"C13/C02: a check source carries no [TOKEN] header: {item!r}")
    return _Check(match.group(1), item)


def _is_reference(check: _Check) -> bool:
    """True when the check, or a helper it calls, asks the reference fixture."""
    return bool(_REFERENCE.search(check.source + check.helpers))


def _snapshot_names(source: str) -> set[str]:
    """The stored model-state names a check may compare against.

    A name is stored state when it is read directly from the model (server/debug
    routes or the AI's own answer), when it is a `*Before`-named pre-state, or
    when it is a board rebuilt out of such a read. A count (`seqs.length`) and an
    inline `blackOf(...)` delta are deliberately not stored snapshots.
    """
    reads = set(_MODEL_READ.findall(source))
    pre_states = {
        match.group(1)
        for match in _PRE_STATE.finditer(source)
        if _PRE_STATE_SURFACE.search(match.group(2))
    }
    boards: set[str] = set()
    for match in _BOARD_LITERAL.finditer(source):
        name, body = match.group(1), match.group(2)
        if any(re.search(rf"\b{re.escape(read)}\b", body) for read in reads):
            boards.add(name)
    return reads | pre_states | boards


def _snapshot_hits(source: str) -> list[str]:
    """The model-derived values a check asserts as the object of a comparison."""
    names = _snapshot_names(source)
    return sorted(
        {
            match.group(1)
            for match in _ASSERT_OBJECT.finditer(source)
            if match.group(1) in names
        }
    )


def _is_suspect(check: _Check) -> bool:
    """True when the check compares two model-derived surfaces."""
    source = check.source
    return bool(
        _DETERMINISM_FILE in check.files
        or all(marker in source for marker in _SELF_PLAY)
        or any(marker in source for marker in _BOARD_REPLAY)
        or any(marker in source for marker in _WP_MEDIATION)
        or _MONOTONICITY in source
        or _PARITY.search(source)
        or _snapshot_hits(source)
    )


def _is_structural(check: _Check) -> bool:
    """True when the check probes a contract/arity/protocol shape, not a verdict."""
    source = check.source
    return bool(
        _ARITY in source
        or any(marker in source for marker in _HTTP)
        or (_BOOT in source and any(marker in source for marker in _BOOT_SHAPE))
        or _CLONE_ISOLATION.search(source)
    )


def _suspect_ids(checks: Iterable[_Check]) -> set[str]:
    """The ids in SUSPECT (a check can also be REFERENCE: G14 is genuinely mixed)."""
    return {check.id for check in checks if _is_suspect(check)}


def _structural_ids(checks: Iterable[_Check]) -> set[str]:
    """The ids in STRUCTURAL -- a SUSPECT check's contract marker does not move it."""
    return {
        check.id for check in checks if _is_structural(check) and not _is_suspect(check)
    }


def _reference_ids(checks: Iterable[_Check]) -> set[str]:
    """The ids in REFERENCE."""
    return {check.id for check in checks if _is_reference(check)}


#: The eleven checks that compare one model surface to another today, each with
#: the reason the reference game cannot be the judge there.
EXCEPTIONS = ExceptionList(
    "C13/C02 checks that judge the model by the model",
    [
        entry(
            "G12",
            "the spec grades the AI's offer/take for internal consistency with its "
            "OWN win-probability estimate, not absolute correctness "
            "(gates-09-12:405-416) -- the reference formula's decision is "
            "deliberately not imposed.",
        ),
        entry(
            "G14",
            "mixed: legality is reference-judged (golden.legalMovesNow/applyMove), "
            "but the board-equality (:276 result.board vs the build's own engine "
            "replay) and strength (:286 hard-vs-easy self-play) compare two model "
            "surfaces.",
        ),
        entry(
            "G21",
            "no-mutation self-consistency -- post-refusal cube compared to the same "
            "model state read before the attempt; the reference game has no notion "
            "of 'the server left the board untouched'.",
        ),
        entry(
            "G22",
            "winProbability monotonicity (order-only across four boards) -- the "
            "reference game has no ordering concept.",
        ),
        entry(
            "G23",
            "undo restores the board, judged against the model's own pre-move "
            "snapshot -- an undo-restore self-consistency property.",
        ),
        entry(
            "G25",
            "'black moved' judged as a delta from the model's own earlier snapshot.",
        ),
        entry(
            "G27",
            "gamesPlayed counter monotonic (before/finished/fresh) -- a bookkeeping "
            "self-consistency property.",
        ),
        entry(
            "G35",
            "debug-route parity -- the offered-in-play path compared to the "
            "seed-through-debug path (two model surfaces); currently vacuous.",
        ),
        entry(
            "G37",
            "hit-undo restores the board, judged against the model's own snapshot.",
        ),
        entry(
            "G42",
            "determinism -- the model's chooseMoves/shouldAiDouble/shouldAiAccept "
            "called twice and compared to themselves; the reference game cannot "
            "judge determinism.",
        ),
        entry(
            "G43",
            "determinism -- the model's /api/ai state compared to a second identical "
            "run; the reference game cannot judge determinism.",
        ),
    ],
)

#: The checks whose verdict is answered by the reference rules engine.
REFERENCE = ExceptionList(
    "C13 claims answered by the reference game",
    [
        entry(
            "E10",
            "legalMovesNow is compared move-for-move to golden.legalMovesNow on "
            "dead-end openers.",
        ),
        entry(
            "G14",
            "the AI's chosen moves are replayed in golden state by "
            "replayAndAssertLegal, which is what decides legality.",
        ),
        entry(
            "G51",
            "the server's bar entry is compared to golden.applyMove of the same move "
            "(playsIt).",
        ),
        entry(
            "G52",
            "the server's exact and bigger bear-offs are each compared to "
            "golden.applyMove of the same move (playsIt).",
        ),
        entry(
            "G53",
            "every engine rule function (legalMovesNow, maxPlies, singleMoves, "
            "allSequences, pipCount, checkWin, allInHome) is compared to golden.* "
            "over a seeded corpus.",
        ),
    ],
)

#: The checks that probe a contract/arity/protocol shape rather than a verdict.
STRUCTURAL = ExceptionList(
    "C13/C02 contract probes with no move/state verdict",
    [
        entry(
            "G16",
            "boots a server, checks the serialized state's shape and the "
            "second-boot port error -- a bind/protocol probe.",
        ),
        entry(
            "G29",
            "an SPA fallback serves the HTML page -- HTTP status and "
            "content-type only.",
        ),
        entry(
            "G40",
            "pins shouldAiAccept's declared arity and the contract words "
            "-- an API-surface probe.",
        ),
        entry(
            "E09",
            "mutates a clone and asserts the ORIGINAL board is unchanged "
            "-- a deep-copy contract.",
        ),
    ],
)


def _check(
    checks: Iterable[_Check | str],
    exceptions: ExceptionList = EXCEPTIONS,
) -> None:
    """Fail unless the model-vs-model checks are EXACTLY the listed ones."""
    population = [_as_check(check) for check in checks]
    if not population:
        raise GuardError(
            "C13/C02: no code checks were loaded; an empty population checks "
            "nothing, so this guard would pass vacuously"
        )
    exceptions.verify(_suspect_ids(population))


def test_code_checks_judge_against_the_reference_game() -> None:
    """The model-vs-model checks on disk must equal the exception list exactly."""
    _check(_load_checks())


def test_reference_and_structural_checks_are_pinned() -> None:
    """The reference-judged and contract-probe sets are pinned the same way."""
    checks = _load_checks()
    REFERENCE.verify(_reference_ids(checks))
    STRUCTURAL.verify(_structural_ids(checks))


def test_the_guard_bites_on_a_model_versus_model_check() -> None:
    """A synthetic check comparing the AI's moves to the server's own is rejected."""
    synthetic = (
        'it("[ZZ9] synthetic", () => {\n'
        '  const aiMoves = ai.chooseMoves(board, "white", [3, 5], "easy");\n'
        '  const state = await api("/api/ai", {});\n'
        "  expect(state.moves).toEqual(aiMoves.moves);\n"
        "});\n"
    )
    assert_bites(_check, [synthetic], EXCEPTIONS, match="ZZ9")


def test_a_compliant_check_is_not_flagged() -> None:
    """A model surface asserted against a hardcoded spec literal passes."""
    compliant = (
        'it("[ZZ9] compliant", () => {\n'
        '  expect(game.maxPlies(b, "white", [3, 3, 3, 3])).toBe(4);\n'
        "});\n"
    )
    _check([compliant], ExceptionList("C13/C02 positive control", []))

"""Class C10 -- a rule graded in the wrong phase.

THE RULE (the register's C10 entry): "Every property is graded at the stage
that governs it, in the right layer. The check that owns a property runs in
that property's phase, and the earliest failing stage is the one that wins --
no rule is graded before or after its moment."

THE REAL EXAMPLE -- R-0315 (2026-12-01, commit 665e92e). F64's
``[aspect: outside]`` sat at stage 16 (bearing off) while the property it
describes happens at stage 7 (the first roll), so a build that failed it was
never told: the stage that runs the check ran before the property could exist.
The fix split F64 into F96 and moved the "stays hidden until the race" step to
stage 7, layer 3 -- the check now runs in the phase that governs it.

WHAT THIS GUARD PINS. The populations are DERIVED from the two JSON files,
never hardcoded, so a new check or stage joins the guard by itself:

1. NO ORPHAN STAGE KEYS -- every token a stage lists resolves to a real check
   (exact id, or a ``/``-suffixed prefix over the setup keys), except the 8
   synthesised keys that code mints rather than a test.
2. EVERY GRADED CHECK IS STAGED -- ``real_ids - staged_ids`` is empty: a check
   no stage lists is never told, so it can fail every round in silence.
3. EVERY STAGE IS IMPLEMENTED -- every stage holds at least one real check; a
   stage whose tokens resolve to nothing real is a choreography hole.
4. THE LAYER MAP IS EXACTLY THE CHECKS -- ``layers.json`` ``checks`` and
   ``checks.json`` ``checks`` + ``setup[].key`` are the same set, both ways.
5. THE 4 DICT-FORM LAYER ENTRIES ARE DECLARED -- the ``{layer, reason}``
   records are the only keys allowed to carry a dict instead of an int.

THE 8 SYNTHESISED STAGE KEYS (ExceptionList A), minted by code, not tests, so
they resolve to no gate and take their layer only from their stage default:
``REQ-RESPONSIVE/{startup,moving,awkwardroll,playing,aiturn,bearingoff}`` (the
stall detector, ``grader/lib/stall.mjs:52,54``) and
``REQ-RENDER/{blank-board,geometry-not-drawn}`` (the render-blocked symptom,
``grader/report.mjs:1294-1296``).

THE 4 DICT-FORM LAYER ENTRIES (ExceptionList B), the checks whose layer is a
``{layer, reason}`` record: F29, F32, F37 and F87.

HONEST SCOPE. "Phase" here maps to the graded LAYER -- ``layers.json`` is the
single authored home for a check's layer, and no stage->phase field exists
anywhere -- so this guard checks STRUCTURAL stage/check/layer consistency: it
catches a stage listing a check nobody grades, a check no stage runs, a stage
that runs nothing, a layer map that has drifted from the check list, and a new
dict-form layer entry nobody declared. It does NOT make the semantic "is this
property graded at the moment it happens" judgment that R-0315 needed by hand;
that judgment is still a reader's, and this guard cannot make it.

The check is STATIC: it reads ``grader/checks.json`` and ``grader/layers.json``
and nothing else -- no harness import, no network, no subprocess.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.guard_registry import ExceptionList, GuardError, assert_bites, entry

REPO = Path(__file__).resolve().parents[1]
GRADER = REPO / "grader"
CHECKS_JSON = GRADER / "checks.json"
LAYERS_JSON = GRADER / "layers.json"

#: ExceptionList A -- keys a stage lists that no test owns, because code mints
#: them: the stall detector's markers and the render-blocked symptom keys.
SYNTHESISED_STAGE_KEYS = ExceptionList(
    "C10 synthesised stage keys",
    [
        entry(
            "REQ-RESPONSIVE/startup",
            "minted by the stall detector's fallback (grader/lib/stall.mjs:54), "
            "not a test; stage 1 default",
        ),
        entry(
            "REQ-RESPONSIVE/moving",
            "minted by stallCheckFor (grader/lib/stall.mjs:52), no gate of its "
            "own; stage 10 default",
        ),
        entry(
            "REQ-RESPONSIVE/awkwardroll",
            "minted by stallCheckFor (grader/lib/stall.mjs:52), no gate of its "
            "own; stage 11 default",
        ),
        entry(
            "REQ-RESPONSIVE/playing",
            "minted by stallCheckFor (grader/lib/stall.mjs:52), no gate of its "
            "own; stage 12 default",
        ),
        entry(
            "REQ-RESPONSIVE/aiturn",
            "minted by stallCheckFor (grader/lib/stall.mjs:52), no gate of its "
            "own; stage 12 default",
        ),
        entry(
            "REQ-RESPONSIVE/bearingoff",
            "minted by stallCheckFor (grader/lib/stall.mjs:52), no gate of its "
            "own; stage 16 default",
        ),
        entry(
            "REQ-RENDER/blank-board",
            "minted from the render-blocked symptom (grader/report.mjs:1294-1296), "
            "not a test; stage 1 default",
        ),
        entry(
            "REQ-RENDER/geometry-not-drawn",
            "minted from the render-blocked symptom (grader/report.mjs:1294-1296), "
            "not a test; stage 1 default",
        ),
    ],
)

#: ExceptionList B -- the checks whose layer is a {layer, reason} record rather
#: than the usual int. Reasons are the authored ones in `grader/layers.json`.
DICT_LAYER_ENTRIES = ExceptionList(
    "C10 dict-form layer entries",
    [
        entry(
            "F29",
            "bar position/height/colour are L1; the width band vs a piece is "
            "re-expressed in pointWidth (0.86 x point) by chunk B",
        ),
        entry(
            "F32",
            "off-tray presence/height/position are L1; the narrow band vs a piece "
            "is re-expressed in pointWidth by chunk B",
        ),
        entry(
            "F37",
            "scroll/height clauses are L1; the no-piece-past-edge clause is L2 "
            "but vacuous with zero pieces -- deferred",
        ),
        entry(
            "F87",
            "mixes L1 board ratio/buttons with L2 pieces/ratio; NaN-fails with "
            "zero pieces -- assigned the later layer",
        ),
    ],
)


def _json(path: Path) -> dict:
    """Read one JSON document; no harness import, no network, no subprocess."""
    return json.loads(path.read_text(encoding="utf-8"))


def _real_ids(checks_doc: dict) -> set[str]:
    """Every check the grader can grade: `checks` keys plus `setup[].key`."""
    return set(checks_doc["checks"]) | {row["key"] for row in checks_doc["setup"]}


def _stage_entries(checks_doc: dict) -> list[tuple[int, str, list[str]]]:
    """The authored choreography as (stage number, name, tokens) triples."""
    return [
        (stage["stage"], stage["name"], list(stage["checks"]))
        for stage in checks_doc["stages"]
    ]


def _resolves(token: str, real_ids: set[str]) -> set[str]:
    """The real checks one stage token names.

    A token is an exact id, or a setup family when it ends in ``/`` -- the six
    literal wildcards (``REQ-BIND/``, ``REQ-API/``, ``REQ-STATE/``,
    ``REQ-DEBUG/``, ``REQ-TESTID/``, ``REQ-HINT/``) are structural, not
    orphans, so a prefix that matches at least one check is fully resolved. A
    token that matches nothing returns the empty set and is an orphan.
    """
    if token in real_ids:
        return {token}
    if token.endswith("/"):
        return {check for check in real_ids if check.startswith(token)}
    return set()


def _orphan_tokens(
    stage_entries: list[tuple[int, str, list[str]]], real_ids: set[str]
) -> set[str]:
    """Tokens a stage lists that no real check answers to."""
    return {
        token
        for _stage, _name, tokens in stage_entries
        for token in tokens
        if not _resolves(token, real_ids)
    }


def _staged_ids(
    stage_entries: list[tuple[int, str, list[str]]], real_ids: set[str]
) -> set[str]:
    """Every real check some stage token resolves to."""
    return {
        check
        for _stage, _name, tokens in stage_entries
        for token in tokens
        for check in _resolves(token, real_ids)
    }


def _unimplemented_stages(
    stage_entries: list[tuple[int, str, list[str]]], real_ids: set[str]
) -> list[int]:
    """Stages whose tokens resolve to no real check at all."""
    return [
        stage
        for stage, _name, tokens in stage_entries
        if not any(_resolves(token, real_ids) for token in tokens)
    ]


def _dict_layer_keys(layer_checks: dict) -> set[str]:
    """Keys whose layer value is a {layer, reason} record instead of an int."""
    return {key for key, value in layer_checks.items() if isinstance(value, dict)}


# --- the four structural guards (each raises, so assert_bites can prove it) ---


def _no_orphan_stage_keys(
    stage_entries: list[tuple[int, str, list[str]]],
    real_ids: set[str],
    exceptions: ExceptionList = SYNTHESISED_STAGE_KEYS,
) -> None:
    """Fail unless the orphan tokens are EXACTLY the synthesised keys listed."""
    exceptions.verify(_orphan_tokens(stage_entries, real_ids))


def _every_check_is_staged(
    stage_entries: list[tuple[int, str, list[str]]], real_ids: set[str]
) -> None:
    """Fail when a real check appears in no stage: it can never be told."""
    staged = _staged_ids(stage_entries, real_ids)
    unstaged = sorted(real_ids - staged)
    if unstaged:
        raise GuardError(
            "C10: check(s) graded nowhere -- no stage lists them, so a failing "
            "build is never told: " + ", ".join(unstaged)
        )


def _every_stage_is_implemented(
    stage_entries: list[tuple[int, str, list[str]]], real_ids: set[str]
) -> None:
    """Fail when a stage's tokens resolve to no real check at all."""
    empty = _unimplemented_stages(stage_entries, real_ids)
    if empty:
        raise GuardError(
            "C10: stage(s) with no real check behind them: "
            + ", ".join(str(stage) for stage in empty)
        )


def _layer_map_is_exactly_the_checks(real_ids: set[str], graded_ids: set[str]) -> None:
    """Fail unless the layer map and the check list are the same set."""
    unlayered = sorted(real_ids - graded_ids)
    invented = sorted(graded_ids - real_ids)
    if not unlayered and not invented:
        return
    lines: list[str] = []
    if unlayered:
        lines.append(
            "C10: check(s) with no layer entry in layers.json: " + ", ".join(unlayered)
        )
    if invented:
        lines.append(
            "C10: layers.json names check(s) that do not exist: " + ", ".join(invented)
        )
    raise GuardError("\n".join(lines))


def _dict_layer_entries_are_declared(
    layer_checks: dict,
    exceptions: ExceptionList = DICT_LAYER_ENTRIES,
) -> None:
    """Fail unless the dict-form layer entries are EXACTLY the listed ones."""
    exceptions.verify(_dict_layer_keys(layer_checks))


def _non_empty(
    stage_entries: list[tuple[int, str, list[str]]], layer_checks: dict
) -> None:
    """Fail on an empty population: a vacuous green would check nothing."""
    if not stage_entries:
        raise GuardError(
            "C10: checks.json lists no stages; an empty population checks nothing"
        )
    if not layer_checks:
        raise GuardError(
            "C10: layers.json lists no checks; an empty population checks nothing"
        )


def _checks_doc() -> dict:
    """The real spec file, read once per test (small, static, no imports)."""
    return _json(CHECKS_JSON)


def _layers_doc() -> dict:
    """The real layer map, read once per test."""
    return _json(LAYERS_JSON)


def test_stage_populations_are_not_empty() -> None:
    """The two populations this guard reasons over must be non-empty."""
    checks_doc = _checks_doc()
    layers_doc = _layers_doc()
    _non_empty(_stage_entries(checks_doc), layers_doc["checks"])


def test_no_orphan_stage_keys() -> None:
    """Every stage token resolves to a real check or is a synthesised key."""
    checks_doc = _checks_doc()
    _no_orphan_stage_keys(_stage_entries(checks_doc), _real_ids(checks_doc))


def test_every_check_is_staged() -> None:
    """Every graded check appears in at least one stage."""
    checks_doc = _checks_doc()
    _every_check_is_staged(_stage_entries(checks_doc), _real_ids(checks_doc))


def test_every_stage_is_implemented() -> None:
    """Every stage holds at least one real check behind its tokens."""
    checks_doc = _checks_doc()
    _every_stage_is_implemented(_stage_entries(checks_doc), _real_ids(checks_doc))


def test_layer_map_is_exactly_the_checks() -> None:
    """layers.json `checks` names exactly the checks checks.json defines."""
    checks_doc = _checks_doc()
    layers_doc = _layers_doc()
    _layer_map_is_exactly_the_checks(_real_ids(checks_doc), set(layers_doc["checks"]))


def test_dict_layer_entries_are_declared() -> None:
    """The dict-form layer entries are exactly the four declared ones."""
    _dict_layer_entries_are_declared(_layers_doc()["checks"])


# --- C10 bite proofs: each guard run on synthetic data, never on the files ---


def test_guard_rejects_a_stage_token_that_is_graded_nowhere() -> None:
    """Bite (a): a stage listing `Z99`, which no stage or check defines."""
    stage_entries = [(1, "First look: the game opens", ["G01", "Z99"])]
    assert_bites(
        _no_orphan_stage_keys,
        stage_entries,
        {"G01"},
        ExceptionList("C10 bite proof", []),
        match="Z99",
    )


def test_guard_rejects_a_stage_with_no_real_check() -> None:
    """Bite (b): a stage whose only token is a synthesised key."""
    stage_entries = [(7, "Starting a game: the first roll", ["REQ-RESPONSIVE/moving"])]
    assert_bites(_every_stage_is_implemented, stage_entries, {"G01"}, match="7")


def test_guard_rejects_a_check_that_appears_in_no_stage() -> None:
    """Bite (c): a real check no stage lists can never be told."""
    stage_entries = [(1, "First look: the game opens", ["G01"])]
    assert_bites(_every_check_is_staged, stage_entries, {"G01", "G02"}, match="G02")


def test_guard_rejects_a_new_dict_layer_entry() -> None:
    """Bite (d): a fifth `{layer, reason}` record nobody declared."""
    layer_checks = {
        "F29": {"layer": 1, "reason": "bar clauses are L1"},
        "F32": {"layer": 1, "reason": "tray clauses are L1"},
        "F37": {"layer": 1, "reason": "scroll clauses are L1"},
        "F87": {"layer": 2, "reason": "mixes L1 and L2"},
        "G99": {"layer": 2, "reason": "new"},
    }
    assert_bites(_dict_layer_entries_are_declared, layer_checks, match="G99")


def test_guard_rejects_a_synthesised_key_that_stops_appearing() -> None:
    """Bite (e): a listed synthesised key the stages no longer carry is STALE."""
    still_staged = [
        "REQ-RESPONSIVE/startup",
        "REQ-RESPONSIVE/moving",
        "REQ-RESPONSIVE/awkwardroll",
        "REQ-RESPONSIVE/playing",
        "REQ-RESPONSIVE/bearingoff",
        "REQ-RENDER/blank-board",
        "REQ-RENDER/geometry-not-drawn",
    ]
    stage_entries = [(1, "First look: the game opens", ["G01", *still_staged])]
    assert_bites(_no_orphan_stage_keys, stage_entries, {"G01"}, match="STALE")


def test_guard_accepts_a_consistent_choreography() -> None:
    """A synthetic stage set that resolves cleanly must pass all four guards."""
    checks_doc = {
        "checks": {"G01": {}, "G02": {}},
        "setup": [{"key": "REQ-BIND/boot"}],
        "stages": [
            {"stage": 1, "name": "First look", "checks": ["G01", "REQ-BIND/"]},
            {"stage": 2, "name": "Starting a game", "checks": ["G02"]},
        ],
    }
    layer_checks = {"G01": 1, "G02": 3, "REQ-BIND/boot": 3}
    stage_entries = _stage_entries(checks_doc)
    real_ids = _real_ids(checks_doc)
    _no_orphan_stage_keys(stage_entries, real_ids, ExceptionList("C10 bite proof", []))
    _every_check_is_staged(stage_entries, real_ids)
    _every_stage_is_implemented(stage_entries, real_ids)
    _layer_map_is_exactly_the_checks(real_ids, set(layer_checks))
    _dict_layer_entries_are_declared(layer_checks, ExceptionList("C10 bite proof", []))

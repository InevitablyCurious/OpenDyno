"""PLAYER VIEW TELLS WITH THE SCOPE THE GRADER GRADED.

The grader keeps a check in scope by checks-set membership OR layer, plus `{x}`
template coverage for conformance keys (grader/report.mjs ``keyCovered`` and
``checkInScope``). ``player_view`` used to filter by layer alone, so a pass that
names a LATER-layer check in its checks set still had that finding silently
dropped — run 1796403007's pieces pass (layer 2) failed REQ-STATE/state.lastRoll,
G42 and G43 (all layer 3, all in the pass's checks set), and every one was
dropped, so the cell raised "GRADER ALARM … unevaluated=[]". These tests pin the
fix: a checks-named finding stays tellable, template coverage is mirrored, a
roster SLUG in the set covers its trailing bracket token (the eight gates the
phase plan names only by slug — G03, E03, G10, G12, G13, G14, G24, G35), a
no-checks pass and a truly out-of-scope finding behave exactly as before, and a
layer-drop is now recorded so the alarm can name it.
"""

from __future__ import annotations

from harness.adapters.challenge.constants import _GRADER_DIR
from harness.adapters.challenge.stages import (
    _checks_cover,
    load_layers,
    load_stages,
    player_view,
)

LAYERS = load_layers(_GRADER_DIR / "layers.json")
STAGES = load_stages(_GRADER_DIR / "checks.json")

_INFRA = lambda c: False

# The three findings from run 1796403007's crashed pieces pass (layer 2), all
# layer 3, all recorded with expected/observed, all in the pass's checks set.
LASTROLL = {
    "check": "conformance:REQ-STATE/state.lastRoll — state carries lastRoll as "
    "null before the first roll and the last roll's owner and its dice after a roll",
    "expected": "null before the first roll, or the last roll's owner and its dice after a roll",
    "observed": [],
}
G42 = {
    "check": "[G42] REQ-DETERM — the computer answers the same question the same way",
    "observed": "AssertionError: nondeterministic",
}
G43 = {
    "check": "[G43] REQ-DETERM — the computer's server turn answers the same way twice",
    "observed": "AssertionError: nondeterministic",
}

# G03 is one of the eight gates the phase plan names ONLY by full roster slug
# (never by a bare token), all of them layer 3. Copied verbatim from
# task/backgammon/prompts/phase-plan.json (phases 1-3).
G03 = {
    "check": "[G03] REQ-DICE — dice → moves",
    "observed": "AssertionError: expected 2 dice",
}

G03_SLUG = (
    "backend/gates-01-08.test.ts::Backgammon backend gates 01-08 > [G03] "
    "REQ-DICE — dice → moves"
)
G03_SERVER_SLUG = (
    "backend/server-path-integrity.test.ts::Backgammon backend server-path "
    "integrity > [G03] REQ-DICE — a real doubles roll through /api/roll yields "
    "four dice"
)
# A chained slug whose describe block carries G11 and whose test carries G35:
# only the TRAILING token names the gate this entry reports.
_G35_CHAIN_SLUG = (
    "backend/gates-09-12.test.ts::[G11] REQ-CUBE-STATE — doubling-cube STATE "
    "machine (via server) > [G35] REQ-DEBUG-STATE — a seeded turn can double "
    "like a played one"
)


def test_checks_set_keeps_a_named_later_layer_gate_tellable() -> None:
    # G42 is layer 3; a layer-2 pass that names it in its checks set graded it,
    # so its finding must stay tellable — not dropped by the layer filter.
    assert LAYERS.layer_of(G42["check"], STAGES) == 3
    view = player_view(
        [G42], STAGES, is_infra=_INFRA, layer=2, layer_map=LAYERS, checks=("G42",)
    )
    assert [p["check"] for p in view.visible] == [G42["check"]]
    assert view.dropped_by_layer == []


def test_template_checks_cover_a_conformance_key() -> None:
    # REQ-STATE/state.lastRoll is named only by the REQ-STATE/state.{x} template
    # in the checks set. The mirror of grader keyCovered must match it (exact OR {x}).
    assert LAYERS.layer_of(LASTROLL["check"], STAGES) == 3
    view = player_view(
        [LASTROLL],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=("REQ-STATE/state.{x}",),
    )
    assert [p["check"] for p in view.visible] == [LASTROLL["check"]]
    assert view.dropped_by_layer == []


def test_checks_set_scopes_the_crash_report_back_into_view() -> None:
    # The full crashed pass: lastRoll (stage 1) is visible, G42/G43 (stage 12) are
    # withheld as later stage — NOT dropped, and not told in the pieces pass.
    checks = ("G42", "G43", "REQ-STATE/state.{x}")
    view = player_view(
        [LASTROLL, G42, G43],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=checks,
    )
    assert [p["check"] for p in view.visible] == [LASTROLL["check"]]
    assert set(view.withheld) == {G42["check"], G43["check"]}
    assert view.dropped_by_layer == []


def test_a_plain_layer_pass_with_no_checks_is_unchanged() -> None:
    # No checks set: the layer filter alone decides, exactly as before — a layer-3
    # finding is dropped (and now recorded, so the alarm can name it).
    view = player_view(
        [G42],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
    )
    assert view.visible == []
    assert view.withheld == []
    assert view.dropped_by_layer == [G42["check"]]


def test_a_finding_outside_layer_and_checks_is_dropped_and_recorded() -> None:
    # G05 is layer 3 and named by no checks entry here: it stays dropped, never
    # visible, never withheld — but the drop is recorded for diagnosability.
    g05 = {"check": "[G05] REQ-ROLL — roll", "observed": "Error: x"}
    view = player_view(
        [g05],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=("G42", "REQ-STATE/state.{x}"),
    )
    assert view.visible == []
    assert view.withheld == []
    assert view.dropped_by_layer == [g05["check"]]


def test_alarm_precondition_names_what_was_dropped() -> None:
    # The GRADER ALARM fires when visible is empty. The dropped checks are now
    # carried on PlayerView.dropped_by_layer so the alarm can say what and why,
    # instead of `unevaluated=[]`.
    view = player_view(
        [G42, G43],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
    )
    assert not view.visible
    assert view.dropped_by_layer == [G42["check"], G43["check"]]


def test_a_roster_slug_in_the_checks_set_covers_its_token_finding() -> None:
    # The phase plan names G03 ONLY by full roster slug, never by a bare token.
    # A layer-2 pass carrying that slug still graded `[G03] …` (layer 3), so the
    # finding must be kept — the residual hole the token-exact match left open.
    assert LAYERS.layer_of(G03["check"], STAGES) == 3
    view = player_view(
        [G03],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=(G03_SLUG,),
    )
    assert [p["check"] for p in view.visible] == [G03["check"]]
    assert view.dropped_by_layer == []


def test_a_slug_for_another_test_of_a_reused_token_still_covers_it() -> None:
    # G03 names two different tests; the pass's set carries the server-path one
    # while the finding is the dice→moves one. Coverage is by TOKEN: over-covering
    # within a token is acceptable, under-covering aborts the cell.
    assert LAYERS.layer_of(G03["check"], STAGES) == 3
    view = player_view(
        [G03],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=(G03_SERVER_SLUG,),
    )
    assert [p["check"] for p in view.visible] == [G03["check"]]
    assert view.dropped_by_layer == []


def test_a_bare_token_in_the_set_covers_a_slug_finding() -> None:
    # Findings never carry a slug today (report.mjs emits `[TOKEN] …`), but the
    # predicate must not drop one if a future shape does: the slug's trailing
    # bracket token names G03, which the set carries bare.
    assert _checks_cover(G03_SLUG, ("G03",)) is True
    # The TRAILING token names the gate, never an earlier one in the chain.
    assert _checks_cover(G03_SERVER_SLUG, ("G03",)) is True
    assert _checks_cover(_G35_CHAIN_SLUG, ("G35",)) is True
    assert _checks_cover(_G35_CHAIN_SLUG, ("G11",)) is False
    assert _checks_cover(_G35_CHAIN_SLUG, (G03_SLUG,)) is False


def test_a_token_finding_absent_from_both_layer_and_set_is_still_dropped() -> None:
    # G03 is layer 3, and neither a G03 slug nor a bare G03 is in the set: the
    # layer filter still drops it, and the drop is still recorded.
    assert LAYERS.layer_of(G03["check"], STAGES) == 3
    view = player_view(
        [G03],
        STAGES,
        is_infra=_INFRA,
        layer=2,
        layer_map=LAYERS,
        checks=("G42", "REQ-STATE/state.{x}"),
    )
    assert view.visible == []
    assert view.withheld == []
    assert view.dropped_by_layer == [G03["check"]]

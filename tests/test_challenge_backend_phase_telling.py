"""The backend phase tells in the team's voice alone; a layer round is unchanged.

`_build_feedback_prompt` / `_build_pass_verdict` take `backend_phase: bool`
(chosen once, by `_is_backend_phase(phase_index, layer)`): plan phases 1-3 are the
backend phases (engine, AI, server), the player never plays there, and the
software team speaks alone under a header naming only what that phase checked.

What this file pins, and why each part matters:

* a backend round carries NO player marker at all — not the opener, not the
  first/repeat header, not the "Also, …" team opener, not the laptop / page
  measurements / "while playing the game" prose. A player sentence at a phase
  the player never played is a report of a playthrough that did not happen.
* a layer round is BYTE-UNCHANGED: the golden below is the whole message, so any
  drift in the player opener, the first-round header, the P603 told line or the
  constraints block fails here rather than at a live run.
* the fixed-problems verdicts use the team's openers at a backend phase, and the
  backend regression opener never appears beside the player's.
* a check whose per-check routing is the tester's (the `REQ-BIND/boot` boot
  finding is the only one at a server phase) is FOLDED into the team, never
  dropped and never told with a player opener.

The constants themselves are pack text, loaded from
`task/backgammon/prompts/repair/*.md`; this file pins the SHAPE and the
per-phase choice, and the P603 line as the one delivered literal.
"""

from __future__ import annotations

import pytest

from harness.adapters.challenge import ChallengeRunner as R
from harness.adapters.challenge.constants import (
    _CONSTRAINTS,
    _EXCUSE_ELIMINATOR,
    _FEEDBACK_HEADER_FIRST,
    _FIXED_OPENER_MANY_BACKEND,
    _FIXED_OPENER_ONE_BACKEND,
    _REGRESSION_HEADER,
    _TEAM_HEADER,
    _TEAM_HEADER_AI,
    _TEAM_HEADER_ALONE,
    _TEAM_HEADER_ENGINE,
    _TEAM_HEADER_SERVER,
    _TEAM_REGRESSION_HEADER,
)

# REAL check strings with real feedback overrides — the single-system contract
# hard-fails on synthetic labels, so every problem below is a live one.
E02 = "[E02] REQ-BEAROFF-HIGHEST — overshoot bears off only from the highest occupied point"  # team
G17 = "[G17] REQ-MOVES — legal-move generation (hits)"  # team
PIP = "[P603] REQ-PIPS — the pip counts on screen are the API's"  # tester (a page finding)
BOOT = "REQ-BIND/boot — server boots and listens on :8002 with /health ok"  # tester

E02_PROBLEM = {
    "check": E02,
    "expected": "bears off only from the highest occupied point",
    "observed": "bears off from any occupied point",
}
G17_PROBLEM = {
    "check": G17,
    "expected": "exactly the move 8->6",
    "observed": "no moves offered",
}
PIP_PROBLEM = {
    "check": PIP,
    "expected": "present",
    "observed": 'Error: [aspect: sync] [seen: mine reads "160" where the game counts 167] missing',
}
BOOT_PROBLEM = {"check": BOOT, "expected": "listening", "observed": "threw"}

# The P603.sync first sighting as delivered (task/backgammon/prompts/failures/P-603.sync.md).
P603_TOLD_FIRST = (
    "The pip numbers on screen don't match the game's own count: mine reads "
    '"160" where the game counts 167. I expect both to read what the game counts.'
)


@pytest.mark.parametrize(
    ("phase_index", "header"),
    [(1, _TEAM_HEADER_ENGINE), (2, _TEAM_HEADER_AI), (3, _TEAM_HEADER_SERVER)],
)
def test_backend_round_has_no_player_voice_and_per_phase_header(
    phase_index: int, header: str
) -> None:
    """A backend phase speaks in the team's voice only, under its OWN header.

    `problems` holds a team-channel finding (E02 looks at the engine's code), so
    every player marker here would come from the composition itself — the
    excuse eliminator, the first-round header, the "Also, …" team opener, or the
    player prose inside them. None of them belongs at a phase the player never
    played, and the header must name only what this phase's checks covered:
    engine at 1, AI at 2, server at 3.
    """
    msg = R._build_feedback_prompt(
        problems=[E02_PROBLEM],
        repeat_complaints=set(),
        backend_phase=True,
        phase_index=phase_index,
    )

    for marker in (
        "Before the list",
        "Nothing jumped out",
        "I play",
        "laptop",
        "measurements of the page",
        "Also, my software team",
        "while playing the game",
        _EXCUSE_ELIMINATOR,
        _FEEDBACK_HEADER_FIRST,
        _TEAM_HEADER,
        _TEAM_HEADER_ALONE,
    ):
        assert marker not in msg, f"player marker at a backend phase: {marker!r}"

    assert header in msg
    # One phase, one header: the other two phases' headers never ride along.
    for other in (_TEAM_HEADER_ENGINE, _TEAM_HEADER_AI, _TEAM_HEADER_SERVER):
        if other != header:
            assert other not in msg, f"another phase's header leaked: {other!r}"


def test_layer_round_is_unchanged_golden() -> None:
    """A layer-phase round is BYTE-UNCHANGED — the whole message, pinned.

    A page finding (P603 looks at the rendered page) is told by the tester: the
    excuse eliminator, a blank line, the first-round header, a blank line, the
    numbered P603 first sighting, a blank line, the constraints block. No
    `backend_phase`, no `phase_index`, so the layer path is exercised exactly as
    the runner drives it for a layered frontend phase.
    """
    msg = R._build_feedback_prompt(problems=[PIP_PROBLEM], repeat_complaints=set())
    expected = (
        _EXCUSE_ELIMINATOR
        + "\n\n"
        + _FEEDBACK_HEADER_FIRST
        + "\n\n"
        + "1) "
        + P603_TOLD_FIRST
        + "\n\n"
        + _CONSTRAINTS
    )
    assert msg == expected


def test_backend_pass_verdict_is_team_voice() -> None:
    """One fixed complaint at a backend phase is the team's, not "That fixed it".

    `told` is what the model was FIRST told for the check (the runner records
    it); the verdict quotes it back under the team's opener. The player's
    "That fixed it" and "I mentioned" belong to a playthrough nobody made here.
    """
    line = (
        "They ask your engine about bearing off with a number that doesn't match "
        "a checker's point, and its answer breaks the bearing-off rules."
    )
    verdict = R._build_pass_verdict(
        newly_passing=[line], told={line: line}, still_failing=(), backend_phase=True
    )
    assert verdict.startswith(_FIXED_OPENER_ONE_BACKEND)
    assert "That fixed it" not in verdict
    assert "I mentioned" not in verdict


def test_backend_pass_verdict_many_is_team_voice() -> None:
    """Several fixed complaints use the team's plural opener, never the player's."""
    one = (
        "They ask your engine about bearing off with a number that doesn't match "
        "a checker's point, and its answer breaks the bearing-off rules."
    )
    two = (
        "They ask your engine for moves onto a point the other side holds with a "
        "single checker, and it doesn't offer the hit."
    )
    verdict = R._build_pass_verdict(
        newly_passing=[one, two],
        told={one: one, two: two},
        still_failing=(),
        backend_phase=True,
    )
    assert verdict.startswith(_FIXED_OPENER_MANY_BACKEND)
    assert "That fixed it" not in verdict


def test_backend_regression_uses_team_voice_only() -> None:
    """A backend regression heads the team's list under the team's own opener.

    The regressed check is the exact raw string the runner adds to `regressions`
    (`_regressed_checks`); the ordinary G17 finding stays in the team's ordinary
    list under the per-phase header. The player's regression opener describes a
    player who saw working behaviour and no longer does — nobody did here.
    """
    msg = R._build_feedback_prompt(
        problems=[E02_PROBLEM, G17_PROBLEM],
        repeat_complaints=set(),
        regressions={E02},
        backend_phase=True,
        phase_index=1,
    )
    assert _TEAM_REGRESSION_HEADER in msg
    assert _REGRESSION_HEADER not in msg


def test_backend_folds_a_tester_channel_finding_into_the_team() -> None:
    """A tester-channel check at a backend phase is folded in, never dropped.

    The boot check routes "tester" by per-check routing (`REQ-BIND/boot` is in
    `_TESTER_CONF_EXACT`), but at a server phase the player never opens the app.
    The finding must still be told — under the server phase's team header, in
    the numbered list — and never with the player's opener.
    """
    msg = R._build_feedback_prompt(
        problems=[BOOT_PROBLEM],
        repeat_complaints=set(),
        backend_phase=True,
        phase_index=3,
    )
    assert "Before the list" not in msg
    assert _TEAM_HEADER_SERVER in msg
    assert "1)" in msg

"""Pure troubleshoot-message composers: order, wording, gating and the roll-back rule.

No model, no runner: every composer in ``harness.adapters.challenge.messages`` is
a plain function over strings and a fake phase object, so these tests pin the
exact message order a roll-back or restore re-hands, the one conformance block
closing every troubleshooting message, and the unchanged roll-back decision.
"""

from __future__ import annotations

from types import SimpleNamespace

from harness.adapters.challenge.messages import (
    NAMING_RULES,
    NON_ROLLBACK_WORK,
    ROLLBACK_WORK,
    conformance,
    naming_rules_for,
    non_rollback_message,
    restore_message,
    rollback_causing_problems,
    rollback_message,
    troubleshooting_method,
)
from harness.prompt_pack import default_pack

PHASE_SIX_LINE = (
    "You are working on phase 6: The 24 points. Work only on what this phase asks for."
)


def test_rollback_message_order() -> None:
    measured = "the board is 40px too narrow"
    own_spec = "## Phase 6: The 24 points\n\nSPEC BODY"
    # A current-phase problem sentence handed in as a SEPARATE input: the
    # composer uses only what it is given and never invents problem-speak.
    planted_problem = "the 24 points are the wrong size"

    msg = rollback_message(
        measured=measured,
        last_good="good-2",
        own_spec=own_spec,
        phase_index=6,
        phase_name="The 24 points",
        constraints="KEEP-LIST",
        naming_rules="NAMING",
        commit="COMMIT LINE",
    )

    opening = (
        default_pack()
        .text("pieces/rollback.md")
        .replace("{what was measured}", measured)
        .replace("{last good}", "good-2")
    )
    assert msg.startswith(opening)
    order = [opening, own_spec, PHASE_SIX_LINE, "KEEP-LIST", "NAMING", "COMMIT LINE"]
    positions = [msg.index(piece) for piece in order]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(positions)
    assert planted_problem not in msg


def test_restore_message_shape() -> None:
    pack = default_pack()
    measured = "the board is 40px too narrow"
    own_spec = "## Phase 6: The 24 points\n\nSPEC BODY"

    msg = restore_message(
        measured=measured,
        restored=pack.text("pieces/restored.md"),
        own_spec=own_spec,
        phase_index=6,
        phase_name="The 24 points",
        constraints="KEEP-LIST",
        naming_rules="NAMING",
        commit="COMMIT LINE",
    )

    assert "The last good build is back in place." in msg
    assert "That broke something that was working: " in msg
    assert "Roll back to the commit tagged" not in msg
    assert msg.endswith("COMMIT LINE")
    opening = (
        f"That broke something that was working: {measured}. "
        "The last good build is back in place."
    )
    order = [opening, own_spec, PHASE_SIX_LINE, "COMMIT LINE"]
    positions = [msg.index(piece) for piece in order]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(positions)


def test_non_rollback_message() -> None:
    constraints = "KEEP-LIST"
    msg = non_rollback_message(
        problem_speak="PROBLEM SPEAK\n\n" + constraints,
        phase_index=6,
        phase_name="The 24 points",
        constraints=constraints,
        naming_rules="NAMING",
    )

    assert "PROBLEM SPEAK" in msg
    assert msg.count(constraints) == 1
    assert PHASE_SIX_LINE in msg
    assert "NAMING" in msg
    assert "## Phase" not in msg
    assert "Roll back to the commit tagged" not in msg


def test_conformance_phase_line_every_phase_backend_included() -> None:
    assert conformance(1, "Backend 1 — engine", "KEEP", "").startswith(
        "You are working on phase 1: Backend 1 — engine. "
        "Work only on what this phase asks for."
    )
    assert conformance(14, "Wire and verify", "KEEP", "NAMING").startswith(
        "You are working on phase 14: Wire and verify. "
        "Work only on what this phase asks for."
    )


def test_naming_rules_phase_gated() -> None:
    five = naming_rules_for(5)
    assert "data-point" not in five
    assert "data-color" not in five
    assert "data-point" in naming_rules_for(6)
    assert "data-color" not in naming_rules_for(9)
    ten = naming_rules_for(10)
    assert "data-color" in ten and "data-loc" in ten
    thirteen = naming_rules_for(13)
    assert "data-owner" in thirteen and "fastForwardBtn" in thirteen
    four = naming_rules_for(4)
    assert "checker" in four and "die" in four
    assert "point" not in four
    all_rules = naming_rules_for(None)
    assert all_rules.splitlines() == [sentence for _, sentence in NAMING_RULES]
    assert len(NAMING_RULES) == 9
    assert len(all_rules.splitlines()) == 9


def test_phase_spec_is_only_that_phase() -> None:
    pack = default_pack()
    spec = pack.phase_spec(6)
    phase_six = pack.phase(6)

    assert "## Phase 6: The 24 points" in spec
    assert "data-point" in spec
    assert phase_six.text in spec
    assert "## Phase 5: Bar and off tray" not in spec
    assert "## Phase 7: The points' colours" not in spec
    assert pack.phase(5).text not in spec
    assert pack.phase(7).text not in spec
    assert "off-tray" not in spec
    # Phase 6 now names its one temporary colour ("Draw all 24 in #D9A066 for
    # now. The next piece gives them their two colours."), so "colour" is no
    # longer phase-7-only. Guard the phase-7 colour content specifically.
    assert "#8A4B2A" not in spec
    label = f"## Phase {phase_six.index}: {phase_six.name}"
    assert spec.startswith(label + "\n\n")
    assert label in pack.spec_through(6)


def test_rollback_decision_unchanged() -> None:
    def check_id(check: str) -> str:
        return check

    judged = {"G01", "G02"}
    first_phase_of_check = {"G01": 1, "G02": 6}
    phase_six = SimpleNamespace(rollback="ask", index=6)

    older = [{"check": "G01"}]
    assert (
        rollback_causing_problems(
            phase_six, older, judged, first_phase_of_check, check_id
        )
        == older
    )
    assert (
        troubleshooting_method(phase_six, older, judged, first_phase_of_check, check_id)
        == ROLLBACK_WORK
    )

    same_phase = [{"check": "G02"}]
    assert (
        rollback_causing_problems(
            phase_six, same_phase, judged, first_phase_of_check, check_id
        )
        == []
    )
    assert (
        troubleshooting_method(
            phase_six, same_phase, judged, first_phase_of_check, check_id
        )
        == NON_ROLLBACK_WORK
    )

    assert (
        rollback_causing_problems(
            phase_six, older, set(), first_phase_of_check, check_id
        )
        == []
    )
    assert (
        troubleshooting_method(phase_six, older, set(), first_phase_of_check, check_id)
        == NON_ROLLBACK_WORK
    )

    backend = SimpleNamespace(rollback=None, index=3)
    assert (
        rollback_causing_problems(
            backend, older, judged, first_phase_of_check, check_id
        )
        == []
    )
    assert (
        troubleshooting_method(backend, older, judged, first_phase_of_check, check_id)
        == NON_ROLLBACK_WORK
    )

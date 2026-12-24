"""A told complaint is reported fixed only when the grade proves it is gone.

A test stops at its first failing assertion. When a check still fails, a
complaint the model was told is gone only if every way the check fails now is
asked AFTER every ask of the told complaint, outside any loop they share (run
1793479392 round 3: the collision was fixed, the check failed on uneven pieces
asked after it, and the model never heard its fix worked).
"""

from __future__ import annotations

from harness.adapters.challenge.constants import _GRADER_DIR
from harness.adapters.challenge.stages import (
    aspect_order,
    asked_after,
    told_complaints_fixed,
)

ORDER = aspect_order(_GRADER_DIR)
F66 = "[F66] REQ-FASTFORWARD-PAUSE — Pause stops Fast Forward and it carries on"
F10 = "[F10] REQ-BAR — bar re-entry visual"
F88 = "[F88] REQ-OPENING — the computer plays when it wins the opening"
F84 = "[F84] REQ-HINT — a roll alone draws no hints"


def test_an_aspect_asked_later_in_its_own_loop_proves_the_earlier_one() -> None:
    assert asked_after(ORDER, "F10", "onbar", "rollbutton")
    assert not asked_after(ORDER, "F10", "rollbutton", "onbar")


def test_an_aspect_asked_twice_is_proved_only_after_its_last_ask() -> None:
    # G03 asks "doublemoves" more than once, with "plainmoves" between two of
    # those asks: plainmoves does not come after doublemoves' last ask.
    assert not asked_after(ORDER, "G03", "plainmoves", "doublemoves")
    # F66 asks "running" twice — as Fast Forward starts and again after Pause —
    # and asks "turnend" last: turnend is asked after the last running ask.
    assert asked_after(ORDER, "F66", "turnend", "running")
    assert not asked_after(ORDER, "F66", "running", "turnend")


def test_aspects_asked_piece_by_piece_in_one_loop_prove_nothing_about_each_other() -> (
    None
):
    assert not asked_after(ORDER, "F88", "tiemoved", "tie")
    assert not asked_after(ORDER, "F88", "tie", "tiemoved")
    assert asked_after(ORDER, "F88", "stuck", "tie")


def test_comments_naming_an_aspect_are_not_asks() -> None:
    # F84's comment "(was F04's [aspect: early])" sits above the real ask.
    early = ORDER["F84"]["early"]
    assert len(early) == 1


def test_a_passing_check_fixes_every_complaint_told_for_it() -> None:
    told = [(F66, "label")]
    assert told_complaints_fixed(told, [], ORDER) == told


def test_a_check_failing_later_fixes_the_told_complaint() -> None:
    told = [(F66, "gone")]
    assert told_complaints_fixed(told, [(F66, "label")], ORDER) == told


def test_a_check_failing_earlier_or_the_same_way_fixes_nothing() -> None:
    assert told_complaints_fixed([(F66, "label")], [(F66, "gone")], ORDER) == []
    assert told_complaints_fixed([(F66, "label")], [(F66, "label")], ORDER) == []


def test_one_earlier_failure_among_several_keeps_the_complaint_open() -> None:
    assert (
        told_complaints_fixed(
            [(F66, "paused")], [(F66, "label"), (F66, "turnend")], ORDER
        )
        == []
    )


def test_a_general_line_or_an_unaspected_failure_is_never_called_fixed_while_failing() -> (
    None
):
    assert told_complaints_fixed([(F66, None)], [(F66, "paused")], ORDER) == []
    assert told_complaints_fixed([(F66, "paused")], [(F66, None)], ORDER) == []


def test_a_loop_shared_with_the_told_complaint_keeps_it_open() -> None:
    assert told_complaints_fixed([(F88, "tie")], [(F88, "tiemoved")], ORDER) == []
    assert told_complaints_fixed([(F88, "tie")], [(F88, "stuck")], ORDER) == [
        (F88, "tie")
    ]


def test_a_sibling_check_of_the_same_gate_keeps_its_line_open() -> None:
    # Run 1793662415 round 3: one G12 check passed while another G12 check still
    # told the same line; the model heard it fixed and still broken at once.
    accepts = (
        "[G12] REQ-CUBE-AI — accepts near-even cube offers across all difficulties"
    )
    window = "[G12] REQ-CUBE-AI — offers only inside hard window, never when blocked/easy/too-good"
    assert told_complaints_fixed([(accepts, None)], [(window, None)], ORDER) == []
    assert told_complaints_fixed([(accepts, None)], [(F66, None)], ORDER) == [
        (accepts, None)
    ]


def test_a_refused_route_met_by_another_check_is_not_fixed() -> None:
    # WO-SETUP-REFUSED-IDENTITY: one refused route is one complaint whatever
    # check met it. G20's refusal is not fixed while G11 still refuses the route.
    told = [
        (
            "[G20] REQ-CUBE-STATE — accepted human double doubles cube and transfers ownership to the taker",
            "refusedroll",
        )
    ]
    other = [
        (
            "[G11] REQ-CUBE-STATE — doubling-cube STATE machine (via server)",
            "refusedroll",
        )
    ]
    assert told_complaints_fixed(told, other, ORDER) == []
    # Once no check refuses the route any more, it is fixed.
    assert told_complaints_fixed(told, [], ORDER) == told


def test_a_turn_that_never_passes_does_not_fix_its_pause() -> None:
    # Run 1798127108: told "the turn passes straight away", the model stopped the
    # turn passing at all. A turn that never passes has no pause to measure, so
    # the pause is asked after the pass and is not called fixed.
    f48 = "[F48] REQ-TURN — a no-move roll passes by itself"
    assert told_complaints_fixed([(f48, "pause")], [(f48, "nopass")], ORDER) == []
    # The other way round the pass was seen: the turn passed, only too soon.
    assert told_complaints_fixed([(f48, "nopass")], [(f48, "pause")], ORDER) == [
        (f48, "nopass")
    ]

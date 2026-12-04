"""A repair round that changed no code is not told so.

The note ("You didn't change any code since my last message.") is self-evident
to the model and is never sent. The unchanged-code predicate stays because it
still gates the regression opener: a complaint that was fixed and then came
back on byte-identical code is a regression, never "still there".
"""

from __future__ import annotations

from harness.adapters.challenge.constants import _LOOP_RECOVERY_NUDGE
from harness.adapters.challenge.runner import _code_unchanged_since_last_round


def test_identical_hashes_mean_the_code_did_not_change() -> None:
    assert _code_unchanged_since_last_round([{"state_hash": "a"}, {"state_hash": "a"}])


def test_a_changed_hash_or_a_first_round_is_not_unchanged() -> None:
    assert not _code_unchanged_since_last_round(
        [{"state_hash": "a"}, {"state_hash": "b"}]
    )
    assert not _code_unchanged_since_last_round([{"state_hash": "a"}])


def test_an_unknown_hash_never_counts_as_unchanged() -> None:
    assert not _code_unchanged_since_last_round(
        [{"state_hash": None}, {"state_hash": None}]
    )
    assert not _code_unchanged_since_last_round([{}, {"state_hash": "a"}])


def test_the_recovery_nudge_text() -> None:
    assert _LOOP_RECOVERY_NUDGE.strip() == (
        "You started going in circles there and repeating yourself, so I stopped it. "
        # Not "continue where you left off": after a real loop that is an
        # instruction to resume it — run 1790202713 answered 21 nudges by
        # re-reading the same board, with no edit and no tool call.
        "Try another way."
    )

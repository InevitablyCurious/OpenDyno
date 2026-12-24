"""A step that ran out of time saw nothing, so it says nothing.

Run 1798121201: the later-roll dice check waited 15 s for a roll the computer never
made. Playwright's bare TimeoutError fell to the check's general line, and the model
was about to be told its dice were the wrong colours; they were right.
"""

from __future__ import annotations

from harness.adapters.challenge.stages import is_unevaluated

_BARE = 'TimeoutError: page.waitForResponse: Timeout 15000ms exceeded while waiting for event "response"'


def _problem(observed: str) -> dict:
    return {"check": "[F97] REQ-DICE-COLOUR — later rolls", "observed": observed}


def test_a_bare_step_timeout_is_not_told() -> None:
    assert is_unevaluated(_problem(_BARE))
    assert is_unevaluated(
        _problem("TimeoutError: locator.click: Timeout 5000ms exceeded.\n  at x")
    )


def test_a_step_with_its_own_words_still_speaks() -> None:
    named = "Error: [aspect: frozen] after the computer took the double, Roll never came back"
    assert not is_unevaluated(_problem(named))
    assert not is_unevaluated(_problem(_BARE + " [aspect: frozen]"))
    assert not is_unevaluated(_problem("AssertionError: expected 1 to be 2"))

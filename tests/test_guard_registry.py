"""The registry guard: an exception list may only shrink, and only with reasons.

Each guard ships the grader failures still outstanding as an explicit list so
the default `pytest` run stays green. That is only honest while the list says
why every key is exempt, fails on a key nobody declared, and fails on a key
whose fault is fixed. This module proves the shared machinery in
`tests/guard_registry.py` does exactly that -- the piece the other guards
import, so the rule lives in one audited place instead of seven copies.

Every broken input below is built in memory (a set, a list, a lambda): no real
list is edited and no fixture file is written.
"""

from __future__ import annotations

import pytest

from tests.guard_registry import (
    ExceptionList,
    GuardError,
    ShrinkOnlyList,
    assert_bites,
    entry,
)


@pytest.mark.parametrize("bad_reason", [None, "", "   ", "\n\t "])
def test_a_blank_reason_is_refused_both_ways(bad_reason: object) -> None:
    """Party 1: an entry with no reason cannot be declared, nor constructed."""
    with pytest.raises(GuardError) as caught:
        entry("C01/unexplained", bad_reason)
    assert "non-blank reason" in str(caught.value)

    with pytest.raises(GuardError) as caught:
        ExceptionList("C01 list", [("C01/unexplained", bad_reason)])
    assert "non-blank reason" in str(caught.value)


def test_a_new_unlisted_failure_is_reported() -> None:
    """Party 2: an observed key nobody declared fails, and is named."""
    guard = ExceptionList("C01 list", [entry("C01/known", "still failing")])
    with pytest.raises(GuardError) as caught:
        guard.verify({"C01/known", "C01/brand_new"})
    message = str(caught.value)
    assert "NEW failure" in message
    assert "C01/brand_new" in message
    assert "STALE" not in message
    assert guard.verify({"C01/known"}) is None


def test_a_stale_entry_fails_and_names_itself() -> None:
    """Party 3: a listed key that stopped failing fails, and names itself."""
    guard = ExceptionList("C01 list", [entry("C01/fixed", "was failing when listed")])
    with pytest.raises(GuardError) as caught:
        guard.verify(set())
    message = str(caught.value)
    assert "STALE" in message
    assert "must be removed" in message
    assert "C01/fixed" in message
    assert "NEW failure" not in message
    assert guard.verify({"C01/fixed"}) is None


def test_new_and_stale_are_reported_in_one_exception() -> None:
    """Both classes together: the run must not hide the second half."""
    guard = ExceptionList("C01 list", [entry("C01/fixed", "was failing")])
    with pytest.raises(GuardError) as caught:
        guard.verify({"C01/brand_new"})
    message = str(caught.value)
    assert "NEW failure" in message
    assert "STALE" in message
    assert "C01/brand_new" in message
    assert "C01/fixed" in message


@pytest.mark.parametrize(
    "currently_missing",
    [
        {"C02/still_no_row"},  # C02/no_row gained its row
        set(),  # the whole block disappeared
    ],
)
def test_a_key_that_stops_missing_must_be_deleted(
    currently_missing: set[str],
) -> None:
    """Party 4a: a pinned key no longer missing must be deleted, by name."""
    guard = ShrinkOnlyList(
        "C02 gap list",
        ["C02/no_row", "C02/still_no_row"],
        "older than the suite",
    )
    with pytest.raises(GuardError) as caught:
        guard.verify(currently_missing)
    message = str(caught.value)
    assert "delete" in message
    assert "C02/no_row" in message


def test_a_key_without_a_row_is_never_appended_to_the_list() -> None:
    """Party 4b: a new gap must be given a row, not pinned to the list."""
    guard = ShrinkOnlyList("C02 gap list", ["C02/no_row"], "older than the suite")
    with pytest.raises(GuardError) as caught:
        guard.verify({"C02/no_row", "C02/new_aspect"})
    message = str(caught.value)
    assert "C02/new_aspect" in message
    assert "give each a row" in message
    assert "delete" not in message
    assert guard.verify({"C02/no_row"}) is None


def test_a_blank_shared_reason_is_refused() -> None:
    """The generated variant still needs one real reason for its block."""
    with pytest.raises(GuardError) as caught:
        ShrinkOnlyList("C02 gap list", ["C02/no_row"], "  ")
    assert "non-blank reason" in str(caught.value)


@pytest.mark.parametrize("match", [None, "boom on C01/x"])
def test_assert_bites_returns_the_exception_on_a_real_bite(
    match: str | None,
) -> None:
    """Party 5a: a guard that raises is proven, and the exception comes back."""

    def guard(key: str) -> None:
        raise GuardError(f"boom on {key}")

    error = assert_bites(guard, "C01/x", match=match)
    assert isinstance(error, GuardError)
    assert "boom on C01/x" in str(error)


def test_assert_bites_fails_when_the_guard_does_not_bite() -> None:
    """Party 5b: a guard that stays silent, or raises the wrong thing, fails."""

    def guard(key: str) -> None:
        raise GuardError(f"boom on {key}")

    with pytest.raises(AssertionError) as caught:
        assert_bites(lambda key: None, "C01/x")
    assert "did not raise" in str(caught.value)

    with pytest.raises(AssertionError) as caught:
        assert_bites(guard, "C01/x", match="something else entirely")
    assert "does not contain" in str(caught.value)

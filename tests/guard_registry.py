"""The shared guard registry: one audited way to hold an exception list.

A guard that tolerates a known failure ships it as an explicit list, so the
default test run stays green while the failure stays open. This module is that
list machinery, once: guards import it instead of each re-inventing how a list
is read and which half of it is allowed to drift. It knows nothing about the
project it serves -- keys are opaque strings and reasons are prose, and no
domain concept is named here.

Three properties are enforced here rather than hoped for in each guard:

1. Every entry carries a NON-BLANK reason, validated when the list is built, so
   an unexplained exemption fails at collection time instead of on demand.
2. A key that fails but is not listed is a NEW failure and fails the guard: a
   silent addition is impossible, someone must declare it with `entry`.
3. A listed key that no longer fails is STALE and fails the guard until it is
   removed: a list may only ever shrink, never quietly outlive the failure it
   was written to excuse.

The hand-maintained variant is `ExceptionList`; the generated gap-list variant
(keys computed from data, one shared reason for the block) is `ShrinkOnlyList`.
`assert_bites` is the one-line bite proof: a guard that cannot be shown to fail
on a broken input is not yet a guard.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

__all__ = [
    "ExceptionList",
    "GuardError",
    "ShrinkOnlyList",
    "assert_bites",
    "entry",
]


class GuardError(AssertionError):
    """A guard failure. An AssertionError, so pytest reports it as one."""


def _checked_reason(reason: object) -> str:
    """Return `reason` if it is a non-blank string, else raise `GuardError`."""
    if not isinstance(reason, str) or not reason.strip():
        raise GuardError(
            "an exception-list entry needs a non-blank reason explaining why it "
            f"is still exempt; got {reason!r}"
        )
    return reason


def entry(key: str, reason: object) -> tuple[str, str]:
    """Declare one (key, reason) entry, validating the reason now.

    This is the only way to add a key to `ExceptionList`: a blank or missing
    reason is refused here, at construction/collection time.
    """
    return key, _checked_reason(reason)


class ExceptionList:
    """A hand-maintained list of known failures, each with its own reason.

    `entries` is an iterable of (key, reason) pairs; every reason is validated
    eagerly in the constructor, so a careless entry fails the whole suite at
    import rather than on the one run that happens to hit it.
    """

    def __init__(self, name: str, entries: Iterable[tuple[str, object]]) -> None:
        self.name = name
        self._entries: dict[str, str] = {}
        for key, reason in entries:
            checked = _checked_reason(reason)
            if key in self._entries:
                raise GuardError(f"{name}: {key!r} is listed twice")
            self._entries[key] = checked

    def verify(self, observed: Iterable[str]) -> None:
        """Fail unless the observed keys and the listed keys are the same set.

        An observed key that is not listed is a NEW failure; a listed key that
        is not observed is STALE and must be removed. Both are reported in one
        exception, never first-only, so a run does not hide the second half.
        """
        seen = set(observed)
        listed = set(self._entries)
        new = sorted(seen - listed)
        stale = sorted(listed - seen)
        if not new and not stale:
            return
        lines: list[str] = []
        if new:
            lines.append(
                f"{self.name}: NEW failure(s), observed but not listed: "
                + ", ".join(new)
                + " -- fix them, or declare each with entry(key, reason)"
            )
        if stale:
            lines.append(
                f"{self.name}: STALE entr{'y' if len(stale) == 1 else 'ies'}, "
                "listed but no longer observed -- they must be removed: "
                + ", ".join(stale)
            )
        raise GuardError("\n".join(lines))


class ShrinkOnlyList:
    """A generated gap list: keys with no row yet, under one shared reason.

    `generated` is computed from the data (keys with no row planted today), not
    hand-maintained, so a new check or aspect appears in it by itself. The list
    may only shrink: a new key must be given a row rather than pinned, and a
    pinned key that stops missing must be deleted.
    """

    def __init__(
        self, name: str, generated: Iterable[str], shared_reason: object
    ) -> None:
        self.name = name
        self.shared_reason = _checked_reason(shared_reason)
        self._pinned = frozenset(generated)

    def verify(self, currently_missing: Iterable[str]) -> None:
        """Fail unless the still-missing keys and the pinned keys match exactly.

        A pinned key no longer in `currently_missing` gained its row (or
        disappeared) and must be deleted; a still-missing key that is not pinned
        is a new check or aspect without a row and must be given one.
        """
        missing = set(currently_missing)
        pinned = set(self._pinned)
        covered = sorted(pinned - missing)
        unrowded = sorted(missing - pinned)
        if not covered and not unrowded:
            return
        lines: list[str] = []
        if covered:
            lines.append(
                f"{self.name}: {len(covered)} pinned key(s) gained a row or "
                "disappeared -- delete exactly these keys: " + ", ".join(covered)
            )
        if unrowded:
            lines.append(
                f"{self.name}: {len(unrowded)} key(s) still have no row and are "
                "not pinned -- give each a row, never add it to the list "
                "(the list only shrinks): " + ", ".join(unrowded)
            )
        raise GuardError("\n".join(lines))


def assert_bites(
    guard: Callable[..., object], *args: object, match: str | None = None
) -> Exception:
    """Run `guard(*args)` and return the exception it raised: prove it bites.

    `match`, when given, must be a substring of the raised message. A guard that
    does not raise is not a guard, and one that raises the wrong thing is not
    the guard that was meant.
    """
    try:
        guard(*args)
    except Exception as error:
        message = str(error)
        if match is not None and match not in message:
            raise AssertionError(
                f"guard raised {message!r}, which does not contain {match!r}"
            ) from error
        return error
    raise AssertionError(f"guard did not raise on {args!r}: it does not bite")

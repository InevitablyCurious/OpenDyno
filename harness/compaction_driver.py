"""Harness-agnostic driver for the compaction rule.

The contract (``harness.harness_contract``) says what a harness can do; the rule
(``harness.compaction_rule``) says when the context fill is over the line. This
module owns the two caller-side decisions: when to look / how to compare
(:func:`compact_if_needed`), and what a compaction failure means (:func:`compact_with_retry`:
retry once, never more).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from harness.compaction_rule import should_compact
from harness.harness_contract import HarnessAdapter

NOT_NEEDED = "not_needed"


@dataclass(frozen=True)
class CompactionOutcome:
    status: str  # "completed" | "nothing_to_compact" | "failed" | "not_needed"
    attempts: int  # number of compact() calls (0 when not_needed)
    reason: str
    used_before: int | None


def _attempt(harness: HarnessAdapter, session: str) -> tuple[str, str, int | None]:
    """Run one compact() and reduce either a result or a raised error to fields."""
    try:
        result = harness.compact(session)
    except Exception as exc:  # noqa: BLE001 - a raised transport error is a failed attempt
        return "failed", str(exc) or type(exc).__name__, None
    return result.status, result.reason, result.used_before


def compact_with_retry(harness: HarnessAdapter, session: str) -> CompactionOutcome:
    """One compact(); a real failure is retried exactly once.

    ``completed`` and ``nothing_to_compact`` are both terminal-success: a
    nothing-to-compact no-op is never a failure and is never retried.
    """
    status, reason, used_before = _attempt(harness, session)
    if status in ("completed", "nothing_to_compact"):
        return CompactionOutcome(status, 1, reason, used_before)
    status, reason, used_before = _attempt(harness, session)
    return CompactionOutcome(status, 2, reason, used_before)


def _not_needed_reason(used: int | None, size: int | None, line: int | None) -> str:
    if line is None:
        return "compaction is off"
    if used is None or size is None or used <= 0 or size <= 0:
        return "context size unknown"
    return "below the compaction line"


def compact_if_needed(
    harness: HarnessAdapter, session: str, line: int | None, *, new_phase: bool = False
) -> CompactionOutcome:
    """The send-point check: read context(), compact for a new phase or over ``line``."""
    context = harness.context(session)
    if not should_compact(context.used, context.size, line, new_phase=new_phase):
        return CompactionOutcome(
            NOT_NEEDED,
            0,
            _not_needed_reason(context.used, context.size, line),
            context.used,
        )
    outcome = compact_with_retry(harness, session)
    # The size it was compacted from, not what a second attempt found.
    return replace(outcome, used_before=context.used)

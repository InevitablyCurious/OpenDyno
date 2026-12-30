"""When to compact: before a new build phase, and above one line in between.

A new build phase always starts compacted. Inside a phase (a problem to fix, a step
handed over again, a roll-back) the agent keeps what it has tried until the context is
over the line: one whole-number percentage (1–99), or off for never.

Harness-agnostic on purpose: this module speaks only in token counts and a
percentage line, never in a harness's own field, message or event names. Task 2
formalizes the adapter contract that consumes :func:`should_compact`; until
then the rule lives here alone so the Python runner and the JS control plane
(through ``scripts/bench_compact_setting.py``) resolve the same flag.
"""

from __future__ import annotations

OFF = "off"
DEFAULT_PCT = 70
MIN_PCT = 1
MAX_PCT = 99

_BAD_LINE = "BENCH_COMPACT_ABOVE={value} is not allowed — a whole number 1–99 or 'off'"


def parse_compaction_line(value: str) -> int | None:
    """Parse a PROVIDED compaction value (never ``None``: callers check unset first).

    ``"off"`` means no compaction. A whole number 1–99 is that percentage of the
    context window. Anything else — blank, a percentage sign, a float, a boolean,
    a retired mode name — raises ``ValueError`` naming the bad value.
    """
    if value == OFF:
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        pct = int(value)
        if MIN_PCT <= pct <= MAX_PCT:
            return pct
    raise ValueError(_BAD_LINE.format(value=value))


def should_compact(
    used: int | None, size: int | None, line: int | None, *, new_phase: bool = False
) -> bool:
    """True when the next message opens a new build phase, or the context is over the line.

    ``line is None`` (off) never compacts, a new phase included. An unknown or
    non-positive ``used`` is never compacted — there is nothing to summarize, as
    in a run's first message. Inside a phase compact only when strictly MORE than
    ``line`` percent of ``size`` is used: exactly at the line does not compact, one
    token over does.
    """
    if line is None or used is None or used <= 0:
        return False
    if new_phase:
        return True
    if size is None or size <= 0:
        return False
    return used * 100 > line * size


def line_text(line: int | None, size: int) -> str:
    """The durable value string: ``"off"`` or ``"new phases, and above 70% of 262144"``."""
    if line is None:
        return OFF
    return f"new phases, and above {line}% of {size}"


def line_tokens(line: int, size: int) -> int:
    """The token count at the line (integer floor of ``line`` percent of ``size``)."""
    return line * size // 100

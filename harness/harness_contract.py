"""The harness-agnostic contract for the compaction rule.

One adapter per harness states what it is and what it can do (``HarnessStatement``),
and exposes a small set of operations (``HarnessAdapter``). The compaction rule never
reads a harness's own message shapes or field names; it only asks this contract.

``check_capabilities`` says whether a harness statement can carry the rule on (a
percentage) or off (``pct is None``), and refuses a run before it starts when a
required capability is missing.
"""

from dataclasses import dataclass
from typing import Protocol

from harness.compaction_rule import line_tokens

# constants for self_compaction
SELF_REPORTED = "reported"
SELF_NEVER = "never"
SELF_UNREPORTED = "unreported"


@dataclass(frozen=True)
class HarnessStatement:
    name: str  # e.g. "opencode"
    version: str  # from the RUNNING harness, not our build file
    reports_size: bool  # can give context()
    can_compact: bool  # can do compact()
    self_compaction: str  # "reported" | "never" | "unreported"
    self_compacts_at: int | None = None  # its own line in tokens, or None


@dataclass(frozen=True)
class Ended:
    status: str  # "finished" | "error" | "aborted"
    text: str = ""  # error text (last turn only)


@dataclass(frozen=True)
class Context:
    used: int | None  # None = unknown
    size: int | None  # full window; None = unknown


@dataclass(frozen=True)
class SelfCompaction:
    """One compaction the harness made by itself, as the harness recorded it."""

    size_before: int | None = None  # tokens in the context when it began
    duration_ms: int | None = None  # None = the harness doesn't say


class TurnSizeMissing(RuntimeError):
    """A FINISHED turn whose size the harness did not give: the contract is broken.

    Raised by ``context()``. Not the same as unknown (``used is None``), which is
    normal right after a compaction, in a new session or after an aborted turn.
    """


@dataclass(frozen=True)
class CompactResult:
    status: str  # "completed" | "failed"
    reason: str = ""
    used_before: int | None = None


# typing.Protocol — structural, no ABC inheritance needed.
class HarnessAdapter(Protocol):
    statement: HarnessStatement

    def open(self, title: str) -> str: ...
    def send(self, session: str, text: str) -> None: ...
    def state(self, session: str) -> str: ...  # "busy" | "idle"
    def ended(self, session: str) -> Ended: ...
    def context(self, session: str) -> Context: ...
    # ONE attempt only. Whatever the result, the session is idle afterwards.
    def compact(self, session: str) -> CompactResult: ...
    # Completed, unasked ones, oldest first. Only grows; never one we asked for.
    def self_compactions(self, session: str) -> list[SelfCompaction]: ...
    def abort(self, session: str) -> None: ...


@dataclass(frozen=True)
class CapabilityProblem:
    item: str  # the missing capability/item name
    message: str  # human message incl. what to do


@dataclass(frozen=True)
class CapabilityVerdict:
    blocked: bool
    refusals: list[CapabilityProblem]  # hard blocks (by name)
    warnings: list[CapabilityProblem]  # soft notes; run still proceeds


def check_capabilities(
    stmt: HarnessStatement, *, pct: int | None, size: int | None
) -> CapabilityVerdict:
    """Check a harness statement against what the rule needs with ``pct`` on or off.

    ``pct is None`` means the rule is off. A whole-number percentage 1–99 means the
    rule is on: ``context``, ``compact``, ``self_compactions`` and (unless the harness
    never self-compacts) ``self_compacts_at`` must be known, and the rule's own line
    must stay below the harness's own self-compaction line.
    """
    refusals: list[CapabilityProblem] = []
    warnings: list[CapabilityProblem] = []

    if pct is None:
        # Rule off: context and self_compactions are optional, compact is not needed.
        if not stmt.reports_size:
            warnings.append(
                CapabilityProblem(
                    item="context",
                    message=(
                        f"{stmt.name} does not report its context size; "
                        "the start screen says not reported"
                    ),
                )
            )
        if stmt.self_compaction not in (SELF_REPORTED, SELF_NEVER):
            warnings.append(
                CapabilityProblem(
                    item="self_compactions",
                    message=(
                        'the "two self-compactions before one grade" stop can\'t work '
                        f"because {stmt.name} does not report its own compactions"
                    ),
                )
            )
        return CapabilityVerdict(
            blocked=bool(refusals), refusals=refusals, warnings=warnings
        )

    # Rule on: every required capability must be present, or the run is refused.
    if not stmt.reports_size:
        refusals.append(
            CapabilityProblem(
                item="context",
                message=(
                    f"{stmt.name} does not report its context size, which the rule needs"
                ),
            )
        )
    if not stmt.can_compact:
        refusals.append(
            CapabilityProblem(
                item="compact",
                message=(
                    f"{stmt.name} cannot compact its session, which the rule needs; "
                    "set BENCH_COMPACT_ABOVE=off to run this harness"
                ),
            )
        )
    if stmt.self_compaction == SELF_UNREPORTED:
        refusals.append(
            CapabilityProblem(
                item="self_compactions",
                message=(
                    f"{stmt.name} does not report its own compactions, so the rule "
                    "can't count the harness's own compactions"
                ),
            )
        )
    elif stmt.self_compaction == SELF_REPORTED and (
        stmt.self_compacts_at is None or stmt.self_compacts_at <= 0
    ):
        refusals.append(
            CapabilityProblem(
                item="self_compacts_at",
                message=(
                    f"{stmt.name} reports its own compactions but gives no positive "
                    "self_compacts_at line to stay below"
                ),
            )
        )

    if (
        stmt.self_compaction != SELF_NEVER
        and isinstance(size, int)
        and size > 0
        and isinstance(stmt.self_compacts_at, int)
        and stmt.self_compacts_at > 0
    ):
        tokens = line_tokens(pct, size)
        if tokens >= stmt.self_compacts_at:
            refusals.append(
                CapabilityProblem(
                    item="self_compacts_at",
                    message=(
                        f"the compaction line {pct}% of {size} "
                        f"({tokens} tokens) is at or above the harness's own "
                        f"self-compaction line of {stmt.self_compacts_at:,} tokens "
                        "— the harness would always act first; "
                        "lower BENCH_COMPACT_ABOVE"
                    ),
                )
            )

    return CapabilityVerdict(
        blocked=bool(refusals), refusals=refusals, warnings=warnings
    )

"""The harness-agnostic contract for the compaction rule and helpers.

One adapter per harness states what it is and what it can do (``HarnessStatement``),
and exposes a small set of operations (``HarnessAdapter``). The compaction rule never
reads a harness's own message shapes or field names; it only asks this contract.

``check_capabilities`` says whether a harness statement can carry the rule on (a
percentage) or off (``pct is None``), and refuses a run before it starts when a
required capability is missing.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from harness.compaction_rule import line_tokens
from harness.helpers_setting import HelpersAtOnce

# constants for self_compaction
SELF_REPORTED = "reported"
SELF_NEVER = "never"
SELF_UNREPORTED = "unreported"

# constants for a helper's state
HELPER_WORKING = "working"
HELPER_FINISHED = "finished"
HELPER_ERROR = "error"
HELPER_ABORTED = "aborted"
HELPER_UNKNOWN = "unknown"

# helper working kinds (Change 1)
HELPER_KIND_LEAD_WAITS = "lead-waits"  # helpers finish inside the lead's turn
HELPER_KIND_BACKGROUND = "background"  # helpers may outlive the lead's turn


@dataclass(frozen=True)
class HarnessStatement:
    name: str  # e.g. "opencode"
    version: str  # from the RUNNING harness, not our build file
    reports_size: bool  # can give context()
    can_compact: bool  # can do compact()
    self_compaction: str  # "reported" | "never" | "unreported"
    self_compacts_at: int | None = None  # its own line in tokens, or None
    helpers: str = "none"  # "none" | "joined" | "detached"
    helpers_at_once: int | None = None  # most that work at once; None = no limit known
    helper_context: str = "none"  # "live" | "at_end" | "none"
    helper_view: str = "none"  # "screen" | "text" | "none"
    helper_kind: str = HELPER_KIND_LEAD_WAITS  # "lead-waits" | "background"
    helper_levels: int | None = (
        None  # how many levels of helpers allowed/knowable; None = unknown
    )
    allowed_models: tuple[str, ...] | None = (
        None  # models the lead+helpers may use; None = unknown/unrestricted
    )
    # ── capability flags (all defaulted; appended after the original 13) ──
    screen: str = "unknown"  # "screen" | "text" | "none" | "unknown"
    stop_one_helper: bool = False  # can stop one helper without stopping the lead
    helper_admission: str = "none"  # "gate" | "internal" | "none"
    background_job_accounting: bool = False  # counts a helper's background jobs
    session_export: str = "none"  # "database" | "jsonl" | "directory" | "none"
    event_stream: bool = False  # emits a live event stream (SSE or RPC events)
    usage_reporting: str = "none"  # "reported" | "partial" | "none"


@dataclass(frozen=True)
class Helper:
    """One helper (sub-agent) a lead started, as the harness gave it (D2)."""

    id: str  # the harness's own id; made by the adapter if it has none
    round: int  # 1, 2, ... — the same helper can get work again
    parent: str | None  # who started it; None = the lead
    name: str  # its task in a few words: one line, 60 chars at most
    kind: str | None  # the harness's word for the type of helper
    state: str  # "working" | "finished" | "error" | "aborted" | "unknown"
    started: int | None = None  # Unix ms
    ended: int | None = None  # None while it works
    used: int | None = None  # newest completed request; None = unknown
    size: int | None = None  # full window; None = unknown
    moved: int | None = None  # its last sign of life, Unix ms
    error: str | None = None  # why it failed
    level: int = 1  # 1 = the lead's direct helper, 2 = a helper's helper, ...
    model: str | None = (
        None  # the model that answered its newest request, as the harness reported it; None = unknown
    )
    input: int | None = None  # tokens in, summed across the helper's requests
    output: int | None = None  # tokens out, summed
    reasoning: int | None = None  # thinking tokens, summed (a subset of output)
    cache_read: int | None = None  # cached input tokens, summed
    cache_write: int | None = None  # cache-write tokens, summed
    cost: float | None = None  # USD, summed (None when unknown)
    turns: int | None = None  # how many model requests answered it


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
    status: str  # "completed" | "failed" | "nothing_to_compact"
    reason: str = ""
    used_before: int | None = None


@dataclass(frozen=True)
class SessionUsage:
    """Cumulative usage for one session (lead-only). All fields optional."""

    input: int | None = None
    output: int | None = None
    reasoning: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    turns: int | None = None
    cost: float | None = None
    model: str | None = None


@dataclass(frozen=True)
class SessionMetrics:
    """Delta/current metrics for one session (lead-only). Same shape as usage."""

    input: int | None = None
    output: int | None = None
    reasoning: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    turns: int | None = None
    cost: float | None = None
    model: str | None = None


@dataclass(frozen=True)
class EventRecord:
    """One neutral board event, independent of any harness's own shape.

    The fields match one ``agent-events.jsonl`` row (``control/events.mjs::
    mapEvent``'s BoardEvent); ``context`` carries the ``{sent, used}`` step
    context on ``session.step.ended``. ``seq`` is assigned by the writer.
    """

    id: str
    kind: str
    type: str
    at: int
    session_id: str | None = None
    tool: str | None = None
    file: str | None = None
    name: str | None = None
    detail: str | None = None
    text: str | None = None
    truncated: bool = False
    context: dict | None = None


# typing.Protocol — structural, no ABC inheritance needed.
class HarnessClient(Protocol):
    """The live-drive surface the runner's drive loop needs, for ANY harness.

    opencode's ``ServeClient`` (``harness/serve_client.py``) is the reference
    implementation and structurally satisfies every member here unchanged;
    Pi's drive client implements the same surface (its ``set_read_retry_observer``
    is a no-op, while opencode's forwards to the ``serve_client`` module function).
    """

    poll_interval: float
    base_url: str

    def create_session(
        self, title: str | None = None, agent: str | None = None
    ) -> str: ...
    def resume_session(self, session_id: str) -> str:
        """Resume an existing session (Hermes only; other harnesses do not implement it)."""
        ...

    def send_prompt(self, session_id: str, prompt: str) -> None: ...
    def interrupt(self, session_id: str) -> None: ...
    def abort(self, session_id: str) -> None: ...
    def get_messages(self, session_id: str) -> list: ...
    def metrics(self, session_id: str, *, since: int | None = None) -> dict: ...
    def spend_usage(self, session_id: str) -> list[tuple[str | None, dict[str, int]]]:
        """Token lines for live spend metering: the lead then every helper.

        Each line is ``(model, tokens)``: ``model`` is the card to bill the line
        at (``None`` = the lead's/run's own card), and ``tokens`` carries the
        same five keys :func:`harness.serve_transport.billed_tokens` yields:
        ``input_tokens``, ``output_tokens``, ``reasoning_tokens``,
        ``cache_read_tokens``, ``cache_write_tokens``.
        """
        ...

    def descendants(self, session_id: str) -> list[str]: ...
    def running_helpers(self, session_id: str) -> list[str]: ...
    def session_busy(self, session_id: str) -> bool: ...
    def family_busy(
        self, lead_id: str, *, helper_ids: list[str] | None = None
    ) -> bool: ...
    def running_shell_jobs(self, session_id: str) -> list[dict]: ...
    def shell_pid(self, shell_id: str) -> int | None: ...
    def shell_output_size(self, shell_id: str) -> int | None: ...
    def cancel_job(self, job_id: str, *, quiet: bool = True) -> None: ...
    def at_this_moment(self, known=None) -> "HarnessClient": ...
    def wait_busy(
        self,
        session_id: str,
        *,
        timeout_s: float = 60.0,
        since: int | None = None,
    ) -> bool: ...
    def wait_idle_detailed(self, session_id: str, **kwargs) -> tuple[bool, str]: ...
    def guard_killed_compactions_since(
        self, session_id: str, watermark: int
    ) -> int: ...
    def wait_for_mcp(self, **kwargs) -> None: ...
    def providers(self) -> list: ...
    def health(self) -> dict: ...
    def set_read_retry_observer(self, cb) -> None: ...
    def close(self) -> None: ...


# typing.Protocol — structural, no ABC inheritance needed.
class HarnessAdapter(Protocol):
    statement: HarnessStatement

    # The cell-start handshake asks these two before the first brief. They read
    # the RUNNING harness (zero model tokens, no session) and return None when
    # they cannot be read — never a silent fallback. Optional on the protocol
    # only because a harness with no live serve (a pure driver) may leave them
    # out; the runner requires them on any real harness it drives.
    def version_probe(self) -> str | None: ...
    def window_probe(self) -> int | None: ...

    def open(self, title: str) -> str: ...
    def send(self, session: str, text: str) -> None: ...
    # "busy" | "idle" | "waiting". idle = the lead, EVERY helper at every level
    # below it, and anything waiting to wake the lead are quiet. waiting = the lead
    # itself does nothing now while helpers work (lead_waiting is true), for BOTH
    # joined and background helpers. waiting counts as busy everywhere.
    def state(self, session: str) -> str: ...
    # LEAD-ONLY: always about the lead alone.
    def ended(self, session: str) -> Ended: ...
    # LEAD-ONLY: always about the lead alone; its used never includes a sub-agent.
    def context(self, session: str) -> Context: ...
    # ONE attempt only. Whatever the result, the session is idle afterwards.
    def compact(self, session: str) -> CompactResult: ...
    # LEAD-ONLY: completed, unasked ones, oldest first. Only grows; never one we
    # asked for, and a helper's self-compaction never appears in the lead's list.
    def self_compactions(self, session: str) -> list[SelfCompaction]: ...
    # The whole list of this session's helpers across ALL levels, oldest first.
    # Only grows; can be asked at any time. Each Helper carries level, parent,
    # round and model.
    def helpers(self, session: str) -> list[Helper]: ...
    # OPTIONAL: only this helper stops; the lead is told and goes on. A harness
    # that cannot stop one helper alone leaves it unimplemented; the caller checks.
    def stop_helper(self, session: str, id: str) -> None: ...
    # afterwards nobody in the family (every level) works, nothing wakes the lead
    # later, and it STAYS quiet — the caller verifies quiet over an observation window.
    def abort(self, session: str) -> None: ...

    # ── billing / live-drive surface (optional-ish; None when n/a) ──────────
    # LEAD-ONLY: cumulative usage for the session.
    def usage(self, session: str) -> SessionUsage: ...
    # LEAD-ONLY: current/delta metrics for the session.
    def session_metrics(self, session: str) -> SessionMetrics: ...
    # Raw messages; opencode delegates to ServeClient.get_messages.
    def transcript(self, session: str) -> list: ...
    # The on-disk record the bill is derived from; None if not applicable.
    def session_record_path(self) -> Path | None: ...
    # One of "screen" | "text" | "none"; opencode "screen", pi "none".
    def screen(self) -> str: ...
    # The drive client this adapter owns; None for statement-only instances.
    def client(self) -> HarnessClient | None: ...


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
    stmt: HarnessStatement,
    *,
    pct: int | None,
    size: int | None,
    helpers: HelpersAtOnce | None = None,
) -> CapabilityVerdict:
    """Check a harness statement against what the rule needs with ``pct`` on or off.

    ``pct is None`` means the rule is off. A whole-number percentage 1–99 means the
    rule is on: ``context``, ``compact``, ``self_compactions`` and (unless the harness
    never self-compacts) ``self_compacts_at`` must be known, and the rule's own line
    must stay below the harness's own self-compaction line.

    ``helpers is None`` means helpers are off. A whole number 1–8 or "unlimited" means
    they are on: the statement's helper fields must carry it (D7), or the run is refused.
    Background (detached) helpers are no longer refused here; proving them is the
    versions-registry's job, a later concern.
    """
    refusals: list[CapabilityProblem] = []
    warnings: list[CapabilityProblem] = []

    if helpers is not None:
        if stmt.helpers == "none":
            refusals.append(
                CapabilityProblem(
                    item="helpers",
                    message=(
                        "this harness has no helpers — set BENCH_HELPERS=off to run it"
                    ),
                )
            )
        # "unlimited" means the harness's own limit (its cap, when it has one),
        # never a refusal; only a whole number above the cap is refused by name.
        if (
            isinstance(helpers, int)
            and stmt.helpers_at_once is not None
            and helpers > stmt.helpers_at_once
        ):
            refusals.append(
                CapabilityProblem(
                    item="helpers",
                    message=(
                        f"{stmt.name} allows at most {stmt.helpers_at_once} helpers "
                        f"at once, and the start asks for {helpers}"
                    ),
                )
            )
        if stmt.helper_context in ("at_end", "none"):
            warnings.append(
                CapabilityProblem(
                    item="helper_context",
                    message=(
                        "helpers' context is not reported live; "
                        "the start screen says not reported"
                    ),
                )
            )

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
        if stmt.can_compact:
            # Pi case: manual RPC compaction (can_compact=True) lets OpenDyno
            # compact at its own threshold; the harness's own silent compactions
            # cannot be detected, so unaccounted context drops are recorded
            # honestly and the "two self-compactions before one grade" stop is
            # skipped (warning only, not a refusal).
            warnings.append(
                CapabilityProblem(
                    item="self_compactions",
                    message=(
                        f"{stmt.name} has manual compaction (can_compact=True), so "
                        "OpenDyno compacts at its own threshold; its own silent "
                        "compaction cannot be detected, so unaccounted context "
                        'drops are recorded honestly and the "two self-compactions '
                        'before one grade" stop cannot count them'
                    ),
                )
            )
        else:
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

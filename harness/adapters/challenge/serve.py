"""Serve-drive methods for the challenge runner.

Extracted VERBATIM from harness/adapters/challenge/__init__.py
(WO-LI15-I3A STAGE 3A) into a role mixin: ChallengeRunner inherits
ServeMixin, so every self./cls. cross-call resolves through the MRO
with zero call-site changes. This module must not import from the
package __init__ at module level -- the package __init__ imports this
module.

SEAM NOTES. The drive client arrives as the harness-agnostic ``HarnessClient``
and the adapter as ``HarnessAdapter``; the concrete opencode classes are never
constructed here. The tests' package-attr patches (challenge_mod.ServeClient /
challenge_mod.DockerCell) target runtime reads that stayed in the G0/G1 base
and the harness factory; the drive consumes the client INSTANCE and the
active_cell passed in, never the patched classes. Every other name below (the .constants nudges /
turn-terminal reasons, the serve_client reasons and
classifiers, LOOP_KILL_MARKER_DIRNAME, _build_truncation_evidence,
_provider_backoff_seconds, _OpencodeRunStats)
is not monkeypatched anywhere, so importing them directly is correct
-- same rationale as transport.py's serve_client imports and
grading.py's grader_run imports.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness.adapters.harness_factory import (
    DEFAULT_HARNESS,
    harness_factory_for,
)
from harness.compaction_driver import NOT_NEEDED, compact_if_needed
from harness.context_budget import (
    CONTEXT_EXHAUSTED,
    context_exhausted,
    context_limit_tokens,
    latest_context_tokens,
    max_context_tokens,
    model_limits,
    output_cap,
)
from harness.harness_contract import (
    HELPER_WORKING,
    HarnessAdapter,
    HarnessClient,
    TurnSizeMissing,
)
from harness.harness_versions import harness_version
from harness.helpers_gate import HelperGate
from harness.helpers_setting import UNLIMITED, HelpersAtOnce
from harness.helpers_watch import HelperWatch
from harness.tool_dirs import note_tool_dirs
from harness.serve_client import (
    COMPACTIONS_BEFORE_GRADE_WAIT_REASON,
    INSTRUMENT_FAULT,
    LOOP_KILL_WAIT_REASON,
    REASON_LOOP_GUARD,
    REASON_MODEL_SILENT,
    REASON_PROVIDER_UNAVAILABLE,
    RECOVERABLE_STREAM_DEATH_REASONS,
    TERMINAL_GUARD_ABORT,
    TERMINAL_TRANSPORT_ERROR,
    SPEND_LIMIT_WAIT_REASON,
    WORKER_DIED,
    ServeClientError,
    classify_transport_anomaly,
    set_read_retry_observer,
)
from harness.serve_transport import (
    is_service_refusal,
    last_assistant_message,
    message_generation_tokens,
)

from ..docker_worker import LOOP_KILL_MARKER_DIRNAME, DockerCell
from .constants import (
    _FINALIZE_RECOVERY_NUDGE,
    _LOOP_RECOVERY_NUDGE,
    _MAX_SERVE_RECOVERY_NUDGES,
    _MAX_UNBUILT_HANDOVERS,
    _PROVIDER_RECOVERY_NUDGE,
    _STALL_RECOVERY_NUDGE,
    _UNBUILT_NUDGE,
    DEFAULT_TURN_STALL_TIMEOUT_S,
    REASON_OBSERVATION_LOST,
    REASON_TOOL_CALL_TIMEOUT,
    SERVICE_WAIT_LIMIT_S,
    TRUNCATION_EVIDENCE_FILENAME,
    TURN_TERMINAL_CAP_CUTOFF,
    TURN_TERMINAL_GUARD_ABORT,
    TURN_TERMINAL_OBSERVATION_LOST,
    TURN_TERMINAL_STALLED,
    TURN_TERMINAL_TRANSPORT_ERROR,
    TURN_TERMINAL_TRUNCATED,
)
from .exceptions import CompactionFailureError, ServeTransportError
from .models import _OpencodeRunStats
from .token_metrics import (
    compute_delta,
    has_token_data,
    metrics_to_cumulative,
    spent,
)
from .transport import _build_truncation_evidence, _provider_backoff_seconds

# How long the family abort waits for the lead and every helper to go quiet.
FAMILY_ABORT_QUIET_TIMEOUT_S = 10.0
# How long the family must STAY quiet after an abort before it counts as
# stopped (a helper finishing or a new wake-up re-busies the family in between),
# and how often that window is polled. Bounded overall by the quiet timeout.
FAMILY_ABORT_STAY_QUIET_S = 2.0
FAMILY_ABORT_STAY_QUIET_POLL_S = 0.2

# 2.7.0 TURN-END RULE (_settle_turn_end). A command the agent left in the
# background outlives its turn: one that ENDS wakes the agent with a synthetic
# `<background-result>` message (the turn goes on), one that NEVER ends is a
# server. Nothing written for this long, with nobody else at work: a server.
BACKGROUND_SERVER_SILENCE_S = 120.0
# A server may keep writing (a log line per tick): no longer than this after the
# agent has fallen quiet.
BACKGROUND_WRITING_LIMIT_S = 600.0
# How often that is looked at, and the second look before a turn counts as over.
BACKGROUND_SETTLE_POLL_S = 0.5
BACKGROUND_SETTLE_CONFIRM_S = 0.3
# opencode can't be asked what is running for this long: go on without knowing.
BACKGROUND_UNREADABLE_S = 60.0
# How often a server is ended before it is left alone.
BACKGROUND_END_TRIES = 3

# The helper token categories summed into the per-turn ``helpers`` number.
_HELPER_METRIC_KEYS = (
    "turns",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)

# Where the persistent `opencode serve` writes its log INSIDE the worker cell
# (docker_worker.DockerCell.start_serve: `--print-logs >/tmp/opencode-serve.log`).
# The setup MCP wait reads it to learn each server's tool count.
SERVE_LOG_CONTAINER_PATH = "/tmp/opencode-serve.log"
# The project directory inside the cell.
CONTAINER_WORKTREE = "/work"
# How long the FIRST message of a session waits for the setup's MCP servers.
MCP_WAIT_TIMEOUT_S = 60.0


def _serve_log_reader(active_cell: Any) -> Callable[[], str]:
    """Reads the log of the cell's ``opencode serve``: how many tools a server of the
    setup offers is said nowhere else."""

    def read() -> str:
        done = subprocess.run(
            active_cell.exec_argv(["cat", SERVE_LOG_CONTAINER_PATH]),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return done.stdout or ""

    return read


def _shell_id_of(job: dict[str, Any]) -> str | None:
    """The id opencode's shell doors know a background command by."""
    shell_id = job.get("shellID") or job.get("id")
    return shell_id if isinstance(shell_id, str) and shell_id else None


def _discover_helper_ids(serve_client: Any, session_id: str) -> list[str]:
    """The lead's current helpers at EVERY level; ``[]`` when it has none.

    Uses :meth:`descendants` (helpers of helpers are part of the family too).
    A failed read must never fail the drive: with no ids the wait stays the
    single-session wait it was before helpers existed.
    """
    try:
        children = serve_client.descendants(session_id)
    except ServeClientError:
        return []
    return [
        sid
        for sid in dict.fromkeys(children or ())
        if isinstance(sid, str) and sid and sid != session_id
    ]


def _connection_lost(serve_client: Any) -> bool:
    """True when the client's own transport has ended.

    A harness whose session rides one stdio RPC stream (Pi) answers this True
    once that stream breaks; a client with no such transport (opencode's HTTP
    serve) has no probe and is never a lost connection here.
    """
    probe = getattr(serve_client, "connection_lost", None)
    if not callable(probe):
        return False
    try:
        return bool(probe())
    except Exception:  # noqa: BLE001 - a failed probe is not proof of a loss
        return False


def _merge_helper_ids(existing: list[str], discovered: list[str]) -> list[str]:
    """Union helper ids in first-seen order: discovery is continuous.

    A helper can start at ANY moment during a turn (helpers are detached and
    the lead starts them after the prompt), so every read is newly discovered
    and merged onto what was already seen. A transient/failed read returns an
    empty discovery and never forgets an id already known.
    """
    merged = [
        sid for sid in dict.fromkeys(existing or ()) if isinstance(sid, str) and sid
    ]
    for sid in discovered or ():
        if isinstance(sid, str) and sid and sid not in merged:
            merged.append(sid)
    return merged


def _job_key(job: dict[str, Any]) -> tuple[Any, Any]:
    """A background job's identity for de-duplicating family reads."""
    return (job.get("id"), _shell_id_of(job))


def _family_running_shell_jobs(
    serve_client: Any, session_id: str, helper_ids: list[str]
) -> list[dict[str, Any]]:
    """Every running background shell job of the lead AND each of its helpers.

    The lead's own read already asks with ``descendants=true``, but a helper's
    own background command is also read at the helper itself so a helper shell
    is never lost to the lead's job view. Duplicates are kept once, in
    first-seen order. A read failure raises to the caller, which decides
    whether an unreadable family is still busy.
    """
    jobs: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    targets = [session_id, *dict.fromkeys(helper_ids or ())]
    for target in targets:
        if not isinstance(target, str) or not target:
            continue
        for job in serve_client.running_shell_jobs(target):
            if not isinstance(job, dict):
                continue
            key = _job_key(job)
            if key != (None, None):
                if key in seen:
                    continue
                seen.add(key)
            jobs.append(job)
    return jobs


def _helper_tokens_record(metrics: Any) -> dict[str, Any] | None:
    """One helper's own ``tokens`` object from its cumulative metrics read.

    The ``tokens`` field on a ``helper`` live line: the five token kinds, each a
    sum over all its calls, plus ``turns``. ``cost_usd`` rides along only when the
    harness put a price on it itself; opencode says 0 when it knows no price, and
    that is "not known", never "free". ``None`` when the read produced no dict
    (unavailable -> the field is dropped by ``emit``, never written as zeros).
    """
    if not isinstance(metrics, dict):
        return None
    counts = spent(metrics)
    tokens: dict[str, Any] = {
        "input": int(counts.get("input_tokens", 0) or 0),
        "output": int(counts.get("output_tokens", 0) or 0),
        "reasoning": int(counts.get("reasoning_tokens", 0) or 0),
        "cache_read": int(counts.get("cache_read_tokens", 0) or 0),
        "cache_write": int(counts.get("cache_write_tokens", 0) or 0),
        "turns": int(metrics.get("turns", 0) or 0),
    }
    cost = metrics.get("cost_usd")
    if (
        isinstance(cost, (int, float))
        and not isinstance(cost, bool)
        and math.isfinite(cost)
        and cost > 0
    ):
        tokens["cost_usd"] = float(cost)
    return tokens


def _metric_has_usage(metrics: Any) -> bool:
    """Whether a per-helper metrics read carries any real usage.

    An empty Pi transcript still yields a dict of zeros from
    ``extract_transcript_metrics``, which says nothing about the helper's work
    and is treated the same as a missing read.
    """
    if not isinstance(metrics, dict):
        return False
    counts = spent(metrics)
    if any(
        int(counts.get(key, 0) or 0) > 0
        for key in (
            "input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
        )
    ):
        return True
    if int(metrics.get("turns", 0) or 0) > 0:
        return True
    cost = metrics.get("cost_usd")
    return (
        isinstance(cost, (int, float))
        and not isinstance(cost, bool)
        and math.isfinite(cost)
        and cost > 0
    )


def _helper_own_tokens(helper: Any) -> dict[str, Any] | None:
    """One helper's ``tokens`` record from the ``Helper``'s OWN usage fields.

    Fallback for a harness whose drive client cannot meter a helper (Pi runs
    helpers ``--no-session``; their usage lives on the ``Helper`` fields).
    ``None`` when the harness filled none of them (opencode leaves them all
    None), so an all-unknown dict is never emitted.
    """
    values = (
        getattr(helper, "input", None),
        getattr(helper, "output", None),
        getattr(helper, "cache_read", None),
        getattr(helper, "cache_write", None),
        getattr(helper, "turns", None),
        getattr(helper, "cost", None),
    )
    if all(value is None for value in values):
        return None
    tokens: dict[str, Any] = {
        "input": int(getattr(helper, "input", None) or 0),
        "output": int(getattr(helper, "output", None) or 0),
        # Pi reports no separate reasoning tokens.
        "reasoning": None,
        "cache_read": int(getattr(helper, "cache_read", None) or 0),
        "cache_write": int(getattr(helper, "cache_write", None) or 0),
        "turns": int(getattr(helper, "turns", None) or 0),
    }
    cost = getattr(helper, "cost", None)
    if (
        isinstance(cost, (int, float))
        and not isinstance(cost, bool)
        and math.isfinite(cost)
        and cost > 0
    ):
        tokens["cost_usd"] = float(cost)
    return tokens


def _emit_helper_records(
    live: Any,
    harness: Any,
    lead_id: str,
    *,
    serve_client: Any = None,
    heartbeat: Any = None,
    cell_seq: int | None = None,
    tokens_by_helper: dict[str, dict[str, Any]] | None = None,
    told: dict[str, tuple[dict[str, Any], bool | None]] | None = None,
    over: Callable[[], bool] = lambda: False,
) -> bool:
    """Write one whole-truth ``helper`` line per helper and set lead_waiting.

    Called after every wait return (idle or a non-idle terminal), and while a turn
    goes on by its :class:`HelperWatch`. The watch hands in ``told``, what each helper's
    last line said, so one that hasn't changed gets no line; and ``over``, asked before
    every line, so nothing is said once the turn has ended. The helper's
    id is NEVER ``session_id``: that key is always the LEAD's session id, the
    helper's own id lives in ``helper_id``. A failed read is swallowed -- a
    record must never fail the drive.

    ``tokens`` carries the helper's own transcript metrics
    (:func:`_helper_tokens_record`) when they are known, and is absent when
    not. When the drive client cannot meter a helper (missing, unreadable, or
    an empty zero read), the ``Helper``'s own usage fields are used instead
    (:func:`_helper_own_tokens`) -- Pi's helpers run ``--no-session``.
    ``tokens_by_helper`` lets the caller hand in the per-helper map it
    already read for the turn so the same helper is not metered twice; when it
    is absent (or None) the map is read here.

    ``lead_waiting`` is True while a helper works and the lead itself is not
    busy. With no helpers the behaviour is exactly as before helpers existed:
    no line is written and the heartbeat's ``lead_waiting`` stays unset.
    """
    try:
        helpers = list(harness.helpers(lead_id))
    except Exception:  # noqa: BLE001 - a record read must never fail the drive.
        helpers = []
    working = any(h.state == HELPER_WORKING for h in helpers)
    lead_busy = False
    if working and serve_client is not None:
        try:
            lead_busy = bool(serve_client.session_busy(lead_id))
        except ServeClientError:
            # Cannot tell the lead is quiet -> do not claim it is waiting.
            lead_busy = True
    lead_waiting = working and not lead_busy
    if live is not None:
        if tokens_by_helper is None and serve_client is not None and helpers:
            _, tokens_by_helper = _helpers_turn_metrics(
                serve_client, [h.id for h in helpers]
            )
        for h in helpers:
            tokens = (tokens_by_helper or {}).get(h.id)
            if not _metric_has_usage(tokens):
                # No usable per-helper metric (missing, unreadable, or an empty
                # zero read): use the Helper's own usage fields when the
                # harness populated them (Pi); opencode leaves them None so
                # its tokens_by_helper path is unchanged.
                own = _helper_own_tokens(h)
                if own is not None:
                    tokens = own
            line = {
                "cell_seq": cell_seq,
                "session_id": lead_id,
                "helper_id": h.id,
                "round": h.round,
                "parent_id": h.parent,
                "name": h.name,
                "agent": h.kind,
                "model": h.model,
                "level": h.level,
                "state": h.state,
                "started_at": h.started,
                "ended_at": h.ended,
                "used": h.used,
                "size": h.size,
                "tokens": tokens,
                "error": h.error,
            }
            if over():
                return lead_waiting
            if told is not None:
                # Whether the lead waits matters to those at work; for one that has
                # ended it is no news.
                news = (line, lead_waiting if h.state == HELPER_WORKING else None)
                if told.get(h.id) == news:
                    continue
                told[h.id] = news
            live.emit("helper", **line, lead_waiting=lead_waiting)
    if heartbeat is not None and not over():
        # None (unset) with no helpers keeps the old beat shape; False says
        # the family is quiet once helpers exist.
        heartbeat.set_lead_waiting(lead_waiting if helpers else None)
    return lead_waiting


def _helpers_turn_metrics(
    serve_client: Any, helper_ids: list[str]
) -> tuple[dict[str, int] | None, dict[str, dict[str, Any]]]:
    """Combined transcript metrics of the lead's helpers, plus each helper's own.

    Returns ``(totals, per_helper)``. ``totals`` is the combined sum carried as
    the second helper number on ``turn.tokens`` (None when no helper transcript
    is readable); ``per_helper`` maps each readable helper id to its own
    ``tokens`` record for the ``helper`` live line. Each helper's own
    cumulative read is summed once; the lead's delta arithmetic is untouched.
    A helper whose transcript cannot be read is skipped, never counted as
    zero, and is absent from both results.
    """
    ids = [sid for sid in dict.fromkeys(helper_ids or ()) if sid]
    if not ids:
        return None, {}
    totals = {key: 0 for key in _HELPER_METRIC_KEYS}
    per_helper: dict[str, dict[str, Any]] = {}
    seen = 0
    for helper_id in ids:
        try:
            metrics = serve_client.metrics(helper_id)
        except ServeClientError:
            continue
        if not isinstance(metrics, dict):
            continue
        seen += 1
        counts = {**spent(metrics), "turns": metrics.get("turns")}
        for key in _HELPER_METRIC_KEYS:
            totals[key] += int(counts.get(key, 0) or 0)
        tokens = _helper_tokens_record(metrics)
        if tokens is not None:
            per_helper[helper_id] = tokens
    if not seen:
        return None, {}
    totals["total_tokens"] = sum(
        totals[key]
        for key in (
            "input_tokens",
            "output_tokens",
            "reasoning_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
        )
    )
    return totals, per_helper


def _wait_family_quiet(
    serve_client: Any,
    lead_id: str,
    helper_ids: list[str],
    *,
    timeout_s: float = FAMILY_ABORT_QUIET_TIMEOUT_S,
) -> bool:
    """Poll ``family_busy`` until the lead and every helper are quiet.

    Bounded by ``timeout_s``; a failed probe reads as busy (keep waiting),
    never as quiet. Returns True when quiet, False when the bound ran out.
    """
    deadline = time.monotonic() + timeout_s
    interval = float(getattr(serve_client, "poll_interval", 0.0) or 0.0)
    sleep_s = min(max(interval, 0.01), 0.5)
    while True:
        try:
            busy = serve_client.family_busy(lead_id, helper_ids=helper_ids)
        except ServeClientError:
            busy = True
        if not busy:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(sleep_s)


def _helper_service_refusal(
    serve_client: Any,
    helper_ids: list[str],
    watermarks: dict[str, int],
) -> str | None:
    """First helper whose NEW transcript records a service refusal, else None.

    CHANGE-1 STEP 2a (WIRED): a helper's provider outage is the service's, not
    the model's, and must never be graded as a clean pass. Walks each helper's
    messages via the ``serve_client.get_messages`` seam (the same observation
    read the lead's metrics uses) and tests each recorded ``error.status``
    (opencode 2.7.0's flat message error shape) with :func:`is_service_refusal`
    — a status >= 400 that is not the request's own fault. ``watermarks`` is the
    per-helper message index already classified, so a refusal that was
    recovered (wait for service, re-drive) is never classified again on the
    next turn or phase; it advances past every message read. A helper whose
    transcript cannot be read decides nothing: it is skipped, never a refusal
    and never a clean result.

    DEFERRED TO STEP 2b: per-helper outage accounting/backoff and a
    helper-side re-drive. This only folds a helper refusal into the LEAD's
    existing provider-unavailable recovery (provider nudge, wait for service,
    re-drive).
    """
    for helper_id in helper_ids:
        try:
            messages = serve_client.get_messages(helper_id)
        except ServeClientError:
            continue
        start = int(watermarks.get(helper_id, 0) or 0)
        window = messages[start:]
        watermarks[helper_id] = max(start, len(messages))
        for msg in window:
            err = msg.get("error") if isinstance(msg, dict) else None
            status = err.get("status") if isinstance(err, dict) else None
            if is_service_refusal(status):
                return helper_id
    return None


def _helpers_cap(runner: Any) -> HelpersAtOnce | None:
    """How many of the runner's helpers may work at once, or None when they are off.

    ``ChallengeRunner`` stores the resolved ``BENCH_HELPERS`` on ``self._helpers``
    (None = off). Only "unlimited" or a positive whole number starts the permission
    gate; helpers-off drives are untouched.
    """
    cap = getattr(runner, "_helpers", None)
    if cap == UNLIMITED:
        return UNLIMITED
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        return None
    return cap


def _start_helper_gate(
    runner: Any,
    serve_client: Any,
    session_id: str,
    *,
    run_label: str,
    phase: str,
) -> tuple[threading.Event, threading.Thread] | None:
    """Start the helper permission-gate daemon for one family wait.

    Its rounds answer queued ``task`` asks (``permission.task="ask"``) while a
    helper place is free, so helpers beyond the cap wait their turn instead of
    all starting at once. Returns the stop event + thread so the caller stops
    and joins it in a ``finally`` after the wait; with helpers off nothing is
    started and None is returned.
    """
    cap = _helpers_cap(runner)
    if cap is None:
        return None
    gate = HelperGate(
        serve_client,
        cap,
        session_id,
        log=lambda line: runner._progress(
            f"PROGRESS run_label={run_label} step=helper-gate phase={phase} {line}"
        ),
    )
    stop_event = threading.Event()
    thread = threading.Thread(
        target=gate.run,
        args=(stop_event,),
        name="helper-gate",
        daemon=True,
    )
    thread.start()
    return stop_event, thread


def _default_harness_for(runner: Any, client: Any) -> HarnessAdapter:
    """Build the adapter for the runner's selected harness over ``client``."""
    name = getattr(runner, "_harness_name", None) or DEFAULT_HARNESS
    version = getattr(runner, "_harness_version", None) or harness_version(name)
    return harness_factory_for(name, model=runner.model, version=version)(client)


def _harness_at(
    runner: Any,
    client: Any,
    *,
    harness: HarnessAdapter | None,
    harness_factory: Callable[[Any], HarnessAdapter] | None,
) -> HarnessAdapter:
    """The adapter over one client snapshot; the passed harness is the fallback.

    The factory is preferred so a snapshot client's memoized transcripts back
    the adapter's reads; with no factory the drive's own harness is returned.
    """
    if harness_factory is not None:
        return harness_factory(client)
    if harness is not None:
        return harness
    return _default_harness_for(runner, client)


def _watch_helpers(
    runner: Any,
    serve_client: Any,
    session_id: str,
    *,
    harness: HarnessAdapter | None = None,
    harness_factory: Callable[[Any], HarnessAdapter] | None = None,
) -> HelperWatch | None:
    """Keep track of the helpers for as long as one turn is waited for.

    None with helpers off: then there is nobody to look for, and nothing is asked.
    """
    if _helpers_cap(runner) is None:
        return None
    told = runner.__dict__.setdefault("_helpers_told", {})
    # A helper that has ended says nothing new: its transcript is read once and kept.
    ended: dict[str, list] = runner.__dict__.setdefault("_helpers_ended", {})

    def tell(over: Callable[[], bool]) -> None:
        for sid in watch.working():
            ended.pop(sid, None)
        once = serve_client.at_this_moment(ended)
        _emit_helper_records(
            getattr(runner, "_live", None),
            _harness_at(runner, once, harness=harness, harness_factory=harness_factory),
            session_id,
            serve_client=once,
            heartbeat=getattr(runner, "_heartbeat", None),
            cell_seq=getattr(runner, "_cell_seq", None),
            told=told,
            over=over,
        )
        for sid, (line, _waiting) in told.items():
            if line["state"] != HELPER_WORKING and sid not in ended:
                ended[sid] = once.get_messages(sid)

    def look() -> tuple[list[str], bool]:
        working = serve_client.running_helpers(session_id)
        return working, bool(working) and not serve_client.session_busy(session_id)

    watch = HelperWatch(look, tell)
    return watch.start()


def _stop_helper_gate(handle: tuple[threading.Event, threading.Thread] | None) -> None:
    """Signal the gate thread to stop and join it (bounded)."""
    if handle is None:
        return
    stop_event, thread = handle
    stop_event.set()
    thread.join(timeout=2.0)


class ServeMixin:
    def _wait_for_the_setup(
        self,
        active_cell: Any,
        serve_client: Any,
        *,
        run_label: str,
        before: frozenset[str],
    ) -> None:
        """Hold the run until the setup's tool servers are up.

        opencode sends a message without waiting for them, and an agent without its
        tools goes on as if it had none. One that doesn't come up, or offers nothing,
        ends the run with its name (:meth:`ServeClient.wait_for_mcp`). What the tools
        have written into the project by then, beside what was there ``before``, is
        theirs: noted here, ahead of the first message and of the first save.
        """
        serve_client.wait_for_mcp(
            location_directory=CONTAINER_WORKTREE,
            timeout_s=MCP_WAIT_TIMEOUT_S,
            log_reader=_serve_log_reader(active_cell),
        )
        theirs = note_tool_dirs(Path(active_cell.config.worktree), before=before)
        self._progress(
            f"PROGRESS run_label={run_label} step=setup-ready "
            f"tool_dirs={','.join(sorted(theirs)) or 'none'}"
        )

    def _run_serve(
        self,
        *,
        active_cell: DockerCell,
        client: HarnessClient,
        harness: HarnessAdapter | None = None,
        harness_factory: Callable[[Any], HarnessAdapter] | None = None,
        session_id: str,
        prompt: str,
        run_label: str,
        phase: str,
        phase_label: dict[str, Any] | None = None,
        prior_cost_usd: float = 0.0,
        kill_hook: Callable[[], None] | None = None,
        kill_shell: Callable[[int], None] | None = None,
        attempt: int | None = None,
        compaction_watermark: int | None = None,
        new_phase: bool = False,
    ) -> _OpencodeRunStats:
        """Drive ONE scoring attempt through the persistent harness serve.

        WO-WATCH-1F serve-drive path: enqueue the prompt via
        ``POST /api/session/{sid}/prompt``, wait for the session to go idle
        (job -> inbox -> active busy model), then meter from the persisted
        transcript ``GET /api/session/{sid}/message`` via :func:`client.metrics`.
        The harness's OWN timeout path MAY call ``POST /api/session/{sid}/interrupt``
        on ITS OWN session to stop serve-side generation; the never-abort rule
        applies ONLY to the founder's passive viewer, never to the harness's
        own timeout path. The harness never kills the serve itself (the
        per-attempt kill hook is serve-PID-scoped and survives by design).

        This path does NOT re-raise transport failures: a send error returns an
        ``_OpencodeRunStats`` with ``exit_code=1`` so the caller's budget/gating
        logic decides. ``session_id`` here is the serve-side session id
        (persisted on the serve).

        WO-LOOPREC-1: a relay loop-guard kill (``relay_loop_detected`` in the
        persisted assistant ``info.error``) is classified ``guard_abort`` and
        re-driven with the anti-repetition nudge. WO-FINALIZE-REC-1: a relay
        finalize-watchdog kill is classified
        ``transport_error/stream_finalize_timeout`` and re-driven with the
        resume nudge. Both recoveries are BOUNDED by
        ``_MAX_SERVE_RECOVERY_NUDGES`` and fail closed on exhaustion exactly
        like a non-recoverable terminal (the anomaly stays unretried, the
        drive ends). A killed turn never reads as completed work because it
        is subtracted from ``turns`` (scoring), not because the phase is
        failed; its tokens stay metered.

        IN-DRIVE COMPACTIONS GATE: when ``compaction_watermark`` is set
        (feedback rounds only), it is handed to ``wait_idle_detailed``, which
        counts completed compactions since it ON ITS OWN POLL TICKS -- so a
        model that never goes idle is covered too -- and returns the
        ``compactions_before_grade`` reason at the second. The drive maps that
        reason onto ``compactions_since_grade=2`` and ends; the count has no
        other source.
        """
        if kill_hook is None:
            kill_hook = active_cell.kill_worker_processes

        harness = _harness_at(
            self, client, harness=harness, harness_factory=harness_factory
        )

        # ── THE SPEND LIMIT ─────────────────────────────────────────────────
        #
        # A run that has cost what it may gets no new message, not even a clean-up.
        if self._spend_limit_reached(client, session_id):
            self._tell_spend_limit(
                run_label=run_label, phase=phase, session_id=session_id
            )
            return _OpencodeRunStats(
                input_tokens=0,
                output_tokens=0,
                reasoning_tokens=0,
                turns=0,
                session_id=session_id,
                killed_reason=None,
                exit_code=0,
                cost_usd=0.0,
                spend_limit_reached=True,
            )

        # ── THE ONE COMPACTION CHECK, AT THE SEND POINT ─────────────────────
        #
        # Before any message goes out, the rule asks the harness how full the
        # context is, and compacts for a new build phase or above the line
        # (harness/compaction_driver.py). Off: nothing is asked and nothing is done.
        context_window = model_limits(self.model)["context"]
        self._compact_before_send(
            harness,
            session_id,
            run_label=run_label,
            active_cell=active_cell,
            phase_label=phase_label,
            new_phase=new_phase,
        )

        # THE PHASE OPENS HERE, and this is the one place every scoring attempt
        # passes through. Build chunks and feedback/troubleshoot rounds both
        # arrive at this method carrying their phase name, so a single re-emit
        # here keeps the board's phase spine lit for the whole run instead of
        # only where a chunk happens to close.
        #
        # `phase.start` means "a phase OPENED" -- it is published BEFORE this
        # attempt's prompt goes out, so a reader knows what the cell is about to
        # do rather than what it just finished. The heartbeat carries the same
        # phase (Heartbeat.set_phase) so every beat that follows says which
        # phase the cell is doing; before this site re-emitted, every heartbeat
        # record omitted its documented `phase` field entirely.
        #
        # NOT AT A COMPACTION BOUNDARY: a harness compaction fires inside the
        # send point of a drive (:meth:`_compact_before_send`), never at the
        # point a build chunk CLOSES; emitting there would name the chunk that
        # just ended (one-chunk lag), and a feedback round has no separate
        # harness compaction boundary at all -- the phases that make up most of
        # a run would never emit, leaving the board to fall back on a lagging
        # scrape of the log.
        #
        # BOTH SPELLINGS RIDE THE EVENT. ``phase`` is the drive-phase string a
        # dashboard regexes; ``phase_label`` is the structured identity from
        # :func:`harness.prompt_pack.phase_label`, flattened in unchanged so the
        # event and every following heartbeat carry the same four keys.
        live = getattr(self, "_live", None)
        if live is not None:
            live.emit(
                "phase.start",
                cell_seq=getattr(self, "_cell_seq", None),
                phase=str(phase),
                phase_total=getattr(self, "_phase_total", None),
                context_window=context_window,
                **(phase_label or {}),
            )
        heartbeat = getattr(self, "_heartbeat", None)
        if heartbeat is not None:
            heartbeat.set_phase(str(phase), label=phase_label)

        # Surface every transient observation-read retry on the progress
        # stream. A retry nobody can see is indistinguishable from a serve that
        # never faulted, and a rising retry rate is the leading indicator of
        # D-SERVE-MESSAGE-500 degrading underneath a run that still looks green.
        set_read_retry_observer(
            lambda what, attempt, exc: self._progress(
                f"PROGRESS run_label={run_label} step=serve-read-retry "
                f"phase={phase} what={what} attempt={attempt} detail={exc}"
            )
        )

        # WO-WATCH-1E per-attempt evidence correlation id + start timestamp.
        # The evidence file path is
        # derived from the cell's worktree when available (real DockerCell);
        # otherwise it falls back to the system temp dir so the serve-drive
        # path stays hermetic (the only DockerCell surface it depends on is
        # ``kill_worker_processes``) without polluting the source tree.
        attempt_id = f"{run_label}-{phase}-{uuid.uuid4().hex[:12]}"
        ts_start_epoch_ms = int(time.time() * 1000)
        try:
            cell_worktree = Path(active_cell.config.worktree).expanduser().resolve()
        except (AttributeError, TypeError):
            cell_worktree = None
        evidence_dir = (
            cell_worktree.parent
            if cell_worktree is not None
            else Path(tempfile.gettempdir())
        )
        evidence_path = evidence_dir / TRUNCATION_EVIDENCE_FILENAME

        # WO-LOOPKILL-1: loop-kill marker fast-path dir. The egress sidecar's
        # guard writes loop-kill-<sid>.json here the moment it kills a looping
        # request (docker_worker mounts the SAME dir into the sidecar), so the
        # idle waiter can end a wedged turn in seconds instead of riding out
        # the stall bound. Derivation matches docker_worker exactly:
        # <worktree>.parent (the run dir) / LOOP_KILL_MARKER_DIRNAME. With no
        # worktree (hermetic-test fallback) there is no container and no marker
        # writer, so the check stays OFF (None) rather than pointing at the
        # shared temp dir where a stray marker could false-positive. A missing
        # dir is fine — the reader tolerates it.
        loop_kill_marker_dir = (
            str(cell_worktree.parent / LOOP_KILL_MARKER_DIRNAME)
            if cell_worktree is not None
            else None
        )

        # Phase baseline for per-phase delta metering: serve transcript metrics
        # are session-CUMULATIVE, so a phase's true cost is the delta against
        # this snapshot. Without deltas, every phase after the first
        # double-counts session totals, and a fully-dead phase (stream
        # dropped, assistant message discarded) masquerades as success with
        # stale cumulative numbers (2026-08-09 feedback-phase void).
        #
        # A FAILED BASELINE READ IS AN ABORT, NOT A DEGRADATION. It used to set
        # `baseline = None` and let the phase report SESSION-CUMULATIVE totals as
        # its own: a feedback phase that cost 3k tokens would publish the whole
        # session's running total instead, and nothing on the record said so.
        # That is a corrupted measurement wearing the shape of a good one — worse
        # than a missing phase, which at least reads as missing.
        try:
            baseline = client.metrics(session_id)
        except ServeClientError as exc:
            self._progress(
                f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                f"status=abort reason=baseline_metrics_error detail={exc}"
            )
            raise ServeTransportError(
                f"could not read the phase baseline for {phase} ({exc}) — this "
                "phase cannot be metered honestly, and publishing cumulative "
                "session totals in its place would be a false measurement"
            ) from exc

        # Classification watermark (2026-08-10 live-cell defect): a guard- or
        # finalize-killed message keeps its info.error in the transcript
        # FOREVER, and extract_transcript_metrics surfaces it in error_texts on
        # every cumulative read. Classifying on the cumulative read re-trips
        # the SAME kill after a successful recovery — the live chunk-2 drive
        # recovered and finished its work, and was still classified
        # guard_abort twice more, which under the then-current nudge budget
        # exhausted it and voided the cell (the WO-NUDGE-INF-1 era removed
        # the exhaustion kill; WO-COMPACTION-RESTORE C5A re-added a bounded
        # one — but a stale re-classification would still burn recovery
        # budget on a kill that already recovered). The
        # classification surface is therefore WINDOWED to messages at/after
        # this watermark, and the watermark advances past each classified kill
        # before the recovery nudge re-drives. Metering deltas above are
        # unaffected (they diff cumulative reads).
        try:
            class_watermark = len(client.get_messages(session_id))
        except ServeClientError:
            class_watermark = 0

        # WO-CUTOFF: phase-start message count for the context-peak read.
        # Unlike class_watermark this NEVER advances — the peak must span the
        # whole phase, including any recovery re-drives.
        context_peak_watermark = class_watermark

        # CHANGE-1 STEP 2a: per-helper message index already scanned for a
        # helper-side provider refusal (:func:`_helper_service_refusal`). Kept
        # on the runner like ``_token_prev`` so it spans turns and phases: a
        # helper refusal already recovered is never re-classified.
        helper_outage_watermarks: dict[str, int] = self.__dict__.setdefault(
            "_helper_outage_watermarks", {}
        )

        # WO-LOOPREC-1/FINALIZE-REC-1 transport recovery: a guard-killed or
        # finalize-killed turn is metered (its tokens burned) but must NOT read
        # as completed work. When the terminal classification is recoverable,
        # mark the anomaly retried and re-drive the phase — anti-repetition
        # nudge for a guard kill (never the original prompt: the same prompt
        # into the same context is the loop's fuel), resume nudge for a finalize
        # kill.
        # BOUNDED (WO-COMPACTION-RESTORE C5A): recovery re-drives at most
        # _MAX_SERVE_RECOVERY_NUDGES times per phase, then fails closed the
        # SAME way a non-recoverable terminal does — the anomaly stays
        # unretried, the loop breaks, the drive ends. The measurement
        # protection is unchanged: every recovered turn is subtracted from
        # scoring turns below, so no number of nudges can inflate
        # turns/phases, while the tokens they burn stay fully metered. (The
        # WO-NUDGE-INF-1 unbounded era ended with the 2026-09-02
        # compaction-looping incident, which rode this loop to 126+ recovery
        # events with no exit.)
        recovery_nudges = 0
        provider_outages = 0
        # WO-LOOPKILL-1: count of turns in THIS drive ended by a fresh loop-kill
        # marker (wait_reason == LOOP_KILL_WAIT_REASON). The sidecar kills the
        # request mid-turn, so the transcript may carry NO loop signature and
        # the transcript-driven guard_aborted_turns delta cannot see these
        # kills; the count is carried separately and added to the guard-aborted
        # delta for the scoring exclusion below.
        loop_killed_turns = 0
        # The size at which this session is out of room — opencode's own
        # compaction line (harness/context_budget.py). A model with no declared
        # limit raises here rather than running unguarded.
        context_limit = context_limit_tokens(
            self.model, output_token_max=getattr(self, "max_output_tokens", None)
        )
        # WO-CUTOFF: the effective per-response output cap. The model's full
        # context window was read at the send point above.
        cap = output_cap(getattr(self, "max_output_tokens", None))
        context_hit = False
        context_size = 0
        # In-drive compactions-before-grade: completed compactions since the
        # grade watermark. Set to the threshold (2) ONLY when the wait reports
        # the ``compactions_before_grade`` reason; 0 otherwise. The WAIT owns the
        # count (it covers a model that never goes idle); this variable only
        # carries the verdict onto the stats. >= 2 ends the drive.
        compactions_seen = 0
        # WORKER DIED: asked only when the serve stops answering. A cell with no
        # liveness check (a test fake) never reports a death.
        worker_state = getattr(active_cell, "worker_state", None)
        worker_exit: dict[str, Any] | None = None

        def _worker_alive() -> bool:
            nonlocal worker_exit
            if worker_state is None:
                return True
            state = worker_state()
            if not state.get("running", True):
                worker_exit = state
                return False
            return True

        prompt_to_send = prompt
        turn_anomaly_list: list[dict[str, Any]] = []
        killed_reason: str | None = None
        exit_code = 0
        # Set when the transcript read fails past client's transient
        # retries: the harness has lost its window onto the session, so the
        # phase carries no trustworthy measurement (D-SERVE-MESSAGE-500).
        observation_lost = False
        # Set when the run has cost its limit: this drive ends, and the run with it.
        spend_stop = False
        # Where the session stands; the end of every turn reads it again.
        m: dict[str, Any] = dict(baseline)
        while True:
            # The clean-up above and every turn that is sent again cost money too.
            if self._spend_limit_reached(client, session_id):
                spend_stop, idle, wait_reason = True, False, SPEND_LIMIT_WAIT_REASON
                self._tell_spend_limit(
                    run_label=run_label, phase=phase, session_id=session_id
                )
                break
            # 1) Enqueue the prompt asynchronously. Counted first: a turn that is
            #    over before it is looked at is known by what it left behind.
            try:
                messages_before = len(client.get_messages(session_id))
            except ServeClientError:
                messages_before = None
            try:
                client.send_prompt(session_id, prompt_to_send)
            except ServeClientError as exc:
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=send_error detail={exc}"
                )
                return _OpencodeRunStats(
                    input_tokens=0,
                    output_tokens=0,
                    reasoning_tokens=0,
                    turns=0,
                    session_id=session_id,
                    killed_reason=None,
                    exit_code=1,
                    cost_usd=0.0,
                    turn_anomalies=tuple(turn_anomaly_list),
                    recovery_nudges=recovery_nudges,
                )

            # 2) Confirm the serve actually picked the prompt up (busy), THEN wait
            #    for completion (busy->idle). The prompt POST is fire-and-forget: a
            #    bare wait_idle races the serve's busy flag and returns a false
            #    idle in milliseconds, metering turns=0 while gates run against a
            #    worktree the model is still writing (2026-08-09 void cell).
            #    A never-busy send is a loud transport failure (exit 1), never a
            #    clean zero-turn "ok" — unless the transcript already shows turns
            #    (a turn that raced past the busy window is metered, not voided).
            busy_grace_s = 60.0
            went_busy = client.wait_busy(
                session_id, timeout_s=busy_grace_s, since=messages_before
            )
            # RESEARCH-HELPERS E step 2: the FAMILY wait. Discover the lead's
            # helpers ONCE for this turn; with helpers off (no children) this
            # is ``[]`` and every call below is the single-session one it was.
            helper_ids = _discover_helper_ids(client, session_id)
            killed_reason = None
            exit_code = 0
            loop_killed_this_turn = False
            stalled_this_turn = False
            silent_this_turn = False
            if not went_busy:
                if _connection_lost(client):
                    # The harness's own transport (Pi's RPC stdio stream) broke
                    # before the turn was ever observed: nothing can be read or
                    # driven, so end the phase as an instrument fault rather
                    # than a generic never_busy exit.
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "instrument_fault",
                            level="error",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={"phase": phase, "step": "wait_busy"},
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=serve-drive "
                        f"phase={phase} status=instrument_fault step=wait_busy "
                        f"session_id={session_id}"
                    )
                    return _OpencodeRunStats(
                        input_tokens=0,
                        output_tokens=0,
                        reasoning_tokens=0,
                        turns=0,
                        session_id=session_id,
                        killed_reason=INSTRUMENT_FAULT,
                        exit_code=1,
                        cost_usd=0.0,
                        turn_anomalies=tuple(turn_anomaly_list),
                        recovery_nudges=recovery_nudges,
                    )
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=never_busy grace_s={busy_grace_s:.0f} session_id={session_id}"
                )
                try:
                    early = client.metrics(session_id)
                except ServeClientError:
                    early = None
                dead = True
                if early:
                    # `baseline` is never None now — a failed baseline read
                    # aborts the phase above rather than degrading it.
                    dead = (
                        int(early.get("turns") or 0) - int(baseline.get("turns") or 0)
                        <= 0
                        and int(early.get("output_tokens") or 0)
                        - int(baseline.get("output_tokens") or 0)
                        <= 0
                    )
                if dead:
                    return _OpencodeRunStats(
                        input_tokens=0,
                        output_tokens=0,
                        reasoning_tokens=0,
                        turns=0,
                        session_id=session_id,
                        killed_reason=None,
                        exit_code=1,
                        cost_usd=0.0,
                        turn_anomalies=tuple(turn_anomaly_list),
                        recovery_nudges=recovery_nudges,
                    )
                # The turn completed inside the busy-grace window; fall through to
                # the normal metering path with idle already reached.
                idle = True
                wait_reason = "idle"
            else:
                # The serve-side generation may continue briefly after idle
                # returns; do NOT wait further.
                # WO-LOOPKILL-1: the freshness bound for the marker fast path —
                # only a marker written at/after this instant (epoch ms) counts,
                # so a stale marker from an earlier turn can never kill this one.
                turn_start_ts_ms = int(time.time() * 1000)
                # HELPER CONCURRENCY GATE (permission.task="ask"): with helpers
                # on and a positive cap, a daemon admits queued helper asks up
                # to the cap for the whole family wait and is stopped in the
                # finally. Waiting helpers are never a stall: the family wait
                # already counts helper progress (stall classification is
                # unchanged).
                gate_handle = _start_helper_gate(
                    self,
                    client,
                    session_id,
                    run_label=run_label,
                    phase=phase,
                )
                helper_watch = _watch_helpers(
                    self,
                    client,
                    session_id,
                    harness=harness,
                    harness_factory=harness_factory,
                )
                try:
                    while True:
                        # Everybody who has helped so far; the watch names the ones
                        # that start while the wait goes on.
                        helper_ids = _merge_helper_ids(
                            helper_ids,
                            _discover_helper_ids(client, session_id),
                        )
                        idle, wait_reason = client.wait_idle_detailed(
                            session_id,
                            stall_timeout_s=DEFAULT_TURN_STALL_TIMEOUT_S,
                            loop_kill_marker_dir=loop_kill_marker_dir,
                            turn_start_ts_ms=turn_start_ts_ms,
                            worker_alive=_worker_alive,
                            # Feedback rounds arm the compactions-before-grade rule; the
                            # chunked build leaves it None, so a build's own compaction
                            # is never counted (feedback-only BY CONSTRUCTION).
                            compaction_watermark=compaction_watermark,
                            # Whole-family wait: idle means lead AND helpers quiet, and
                            # family progress/deltas keep a lead waiting on a helper
                            # from being called stalled.
                            helper_ids=helper_ids,
                            find_helpers=(
                                None if helper_watch is None else helper_watch.working
                            ),
                            spend_limit_reached=(
                                None
                                if self.spend_limit_usd is None
                                else lambda: self._spend_limit_reached(
                                    client, session_id
                                )
                            ),
                        )
                        # A helper may also have started while the wait ran:
                        # refresh before the turn-end settle / abort / records
                        # decide what the family is.
                        helper_ids = _merge_helper_ids(
                            helper_ids,
                            _discover_helper_ids(client, session_id),
                        )
                        # 2.7.0 TURN-END RULE (background commands). A background
                        # command outlives the lead's turn; one that ENDS wakes
                        # the agent with a synthetic background-result message,
                        # so the family re-busies and this turn is NOT over. The
                        # settle loop decides: "settled" = turn done, "re_busied"
                        # = a command ended and woke the agent — WAIT AGAIN
                        # without re-sending the prompt (and without wait_busy).
                        if idle and wait_reason == "idle":
                            if (
                                self._settle_turn_end(
                                    client,
                                    session_id,
                                    helper_ids,
                                    run_label=run_label,
                                    phase=phase,
                                    kill_shell=kill_shell,
                                )
                                == "re_busied"
                            ):
                                continue
                        break
                finally:
                    _stop_helper_gate(gate_handle)
                    if helper_watch is not None:
                        helper_watch.stop()
                # Recorded before the two-compactions stop below, so they are on
                # record even when that ends the turn.
                self._record_self_compactions(
                    harness, session_id, run_label=run_label, phase=phase
                )
            # ── HELPER RECORDS + LEAD_WAITING ──────────────────────────────
            #
            # After every wait return -- an idle release or any non-idle
            # terminal -- write one whole-truth line per helper and tell the
            # heartbeat whether the lead is waiting. The lead's session id is
            # `session_id`; a helper's own id never stands in for it.
            once = client.at_this_moment()
            helper_ids = _merge_helper_ids(
                helper_ids, _discover_helper_ids(once, session_id)
            )
            # Per-helper tokens and the combined helper number come from ONE
            # metrics pass per turn: each helper line carries its own read and
            # `turn.tokens.helpers` below reuses the same sum.
            helpers_metrics: dict[str, int] | None = None
            helper_tokens: dict[str, dict[str, Any]] = {}
            if live is not None:
                helpers_metrics, helper_tokens = _helpers_turn_metrics(once, helper_ids)
            _emit_helper_records(
                live,
                _harness_at(
                    self, once, harness=harness, harness_factory=harness_factory
                ),
                session_id,
                serve_client=once,
                heartbeat=heartbeat,
                cell_seq=getattr(self, "_cell_seq", None),
                tokens_by_helper=helper_tokens,
            )
            # ── TWO COMPACTIONS BEFORE A GRADE ENDS THE CELL (IN-DRIVE) ─────
            #
            # The wait counted two completed compactions since the grade
            # watermark, either while the session stayed BUSY (never idle — the
            # hole this closes) or on the idle transition. Carry the threshold
            # count and end the drive: the runner reads
            # `compactions_since_grade >= 2` and maps it to the
            # compactions_before_grade terminal (verdict FAIL, reason, notice,
            # progress line) EXACTLY once — that block is unchanged.
            #
            # THIS MUST SIT BEFORE `if not idle:`. The reason is returned with
            # idle=False, so without this branch the drive falls into the
            # non-idle arm below, which treats a threshold the wait SIGNALLED as
            # a wedged turn, and aborts + kill-hooks a worker that did nothing
            # wrong. The wait SIGNALS, this drive MAPS, the runner DECIDES.
            if wait_reason == COMPACTIONS_BEFORE_GRADE_WAIT_REASON:
                compactions_seen = 2
                break
            if not idle:
                # WO-LOOPKILL-1: a fresh loop-kill marker ended the wait. The
                # turn is wedged exactly like a stall and gets un-stuck the same
                # way (abort + kill hook below), but the kill is the loop
                # guard's: the marker is proof of a kill whose signature may
                # never reach the transcript, so the turn is classified
                # downstream as a RECOVERABLE guard-abort (forced at the
                # classifier) instead of the UNRECOVERABLE turn_stalled.
                # killed_reason/exit_code stay clean so the recovery gate passes.
                loop_killed_this_turn = wait_reason == LOOP_KILL_WAIT_REASON
                stalled_this_turn = wait_reason == "stalled"
                # The bound fired with no command running: the model server
                # sent nothing. Ended the same way as a stall, classified as ours.
                silent_this_turn = wait_reason == REASON_MODEL_SILENT
                if wait_reason == INSTRUMENT_FAULT:
                    # The harness's own transport (Pi's RPC stdio stream)
                    # broke mid-turn: the session can no longer be observed or
                    # driven, so there is nothing to abort or kill. Say so and
                    # end the phase; the runner ends the cell.
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "instrument_fault",
                            level="error",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={"phase": phase, "wait_reason": wait_reason},
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=instrument-fault "
                        f"phase={phase} wait_reason={wait_reason} "
                        f"session_id={session_id}"
                    )
                    return _OpencodeRunStats(
                        input_tokens=0,
                        output_tokens=0,
                        reasoning_tokens=0,
                        turns=0,
                        session_id=session_id,
                        killed_reason=INSTRUMENT_FAULT,
                        exit_code=1,
                        cost_usd=0.0,
                        turn_anomalies=tuple(turn_anomaly_list),
                        recovery_nudges=recovery_nudges,
                    )
                if wait_reason == WORKER_DIED:
                    # Nothing to abort or kill: the container is gone. Say so
                    # and end the phase; the runner ends the cell.
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "worker_died",
                            level="error",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={"phase": phase, **(worker_exit or {})},
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=worker-died phase={phase} "
                        f"exit_code={(worker_exit or {}).get('exit_code')} "
                        f"detail={(worker_exit or {}).get('detail')} session_id={session_id}"
                    )
                    return _OpencodeRunStats(
                        input_tokens=0,
                        output_tokens=0,
                        reasoning_tokens=0,
                        turns=0,
                        session_id=session_id,
                        killed_reason=WORKER_DIED,
                        exit_code=1,
                        cost_usd=0.0,
                        turn_anomalies=tuple(turn_anomaly_list),
                        recovery_nudges=recovery_nudges,
                    )
                if loop_killed_this_turn:
                    loop_killed_turns += 1
                # else: stalled_this_turn. WO-21 STALL-RECOVERY (operator ruling
                # 2026-09-11): a stalled turn now rides the SAME recoverable path
                # as a loop kill — killed_reason/exit_code stay clean so the
                # recovery gate passes; the classifier forces TURN_TERMINAL_STALLED
                # below and the stall is counted from its anomaly record.
                # WO-WATCH-1F: genuinely stop serve-side generation before teardown.
                # An abort failure is logged but must NOT mask the timeout outcome.
                # FAMILY ABORT (RESEARCH-HELPERS E step 2): stop each helper,
                # then the lead, then wait (bounded) for the family to be quiet.
                # Re-discover first: a helper that started while the wait ran
                # (or just before the stall) is part of the family to stop too.
                helper_ids = _merge_helper_ids(
                    helper_ids,
                    _discover_helper_ids(client, session_id),
                )
                self._abort_family(
                    client,
                    session_id,
                    helper_ids,
                    harness=harness,
                    run_label=run_label,
                    phase=phase,
                    kill_shell=kill_shell,
                )
                try:
                    kill_hook()
                except Exception as exc:  # noqa: BLE001 - never mask the timeout outcome.
                    self._progress(
                        f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                        f"status=kill_hook_error detail={exc}"
                    )
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status={'loop_killed' if loop_killed_this_turn else ('turn_stalled' if stalled_this_turn else (REASON_MODEL_SILENT if silent_this_turn else wait_reason))} "
                    f"wait_reason={wait_reason} "
                    f"stall_timeout_s={DEFAULT_TURN_STALL_TIMEOUT_S:.0f} "
                    f"session_id={session_id}"
                )

            # 3) Pull metrics from the persisted transcript.
            try:
                m = client.metrics(session_id)
                m_window = client.metrics(session_id, since=class_watermark)
            except ServeClientError as exc:
                # OBSERVATION LOST (D-SERVE-MESSAGE-500). client already
                # retried this read through every transient fault, so reaching
                # here means the harness can no longer see the session at all.
                #
                # This is NOT a capability result and must never be scored as
                # one: the classification window is empty, so the recovery
                # classifier below is blind by construction (it reads only
                # error_texts/provider_truncations/cap_cutoffs/error_parts/
                # info_errors) and would
                # report "no anomaly" for a session that may still be running.
                # That blindness is exactly what voided the 2026-08-11 cell.
                #
                # Record it as a first-class terminal so run_artifacts can gate
                # the cell VOID-INSTRUMENT instead of letting gates run against
                # a half-written worktree and report a false capability FAIL.
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=observation_lost detail={exc}"
                )
                observation_lost = True
                # Baseline is always present (a failed baseline read aborts the
                # phase), so a lost observation reports a ZERO delta against it
                # rather than inventing an empty metrics dict.
                m = dict(baseline)
                m_window = {}
                if exit_code == 0:
                    exit_code = 1

            # WO-LIVE-02: the turn finished and its session-cumulative metrics
            # are in hand. Publish THIS turn's spend -- the delta against the
            # previous completed turn of the same session -- so the board can
            # draw a realtime token bar from the record instead of scraping a
            # log. `_token_prev` survives the retry loop (and later phases that
            # reuse the session) because it keyed on session_id, not on `self`.
            #
            # OBSERVATION-LOST IS NOT A TURN. That arm fabricates `m` from the
            # phase baseline, so emitting from it would publish a fake zero
            # delta; an unobservable read emits NOTHING rather than zeros.
            if not observation_lost and has_token_data(m):
                live = getattr(self, "_live", None)
                if live is not None:
                    cur = metrics_to_cumulative(m)
                    token_prev = getattr(self, "_token_prev", None)
                    if token_prev is None:
                        token_prev = {}
                        self._token_prev = token_prev
                    prev = token_prev.get(session_id)
                    # A SECOND number for the helpers: each helper's own
                    # transcript metrics summed (RESEARCH-HELPERS E step 6).
                    # Cumulative, so the lead's delta arithmetic and
                    # `_token_prev` bookkeeping are untouched; None (dropped by
                    # emit) with helpers off keeps the old record shape. The
                    # read was already made above for the helper lines, so the
                    # same snapshot feeds both (no second metrics pass).
                    label = phase_label or {}
                    live.emit(
                        "turn.tokens",
                        cell_seq=getattr(self, "_cell_seq", None),
                        phase_index=label.get("phase_index"),
                        phase_name=label.get("phase_name"),
                        phase_kind=label.get("phase_kind"),
                        delta=compute_delta(prev, cur),
                        cumulative=cur,
                        helpers=helpers_metrics,
                    )
                    token_prev[session_id] = cur

            if observation_lost:
                # The classifier cannot see anything (m_window is empty), so
                # record the lost-observation terminal explicitly rather than
                # letting the blind classifier report a clean phase.
                turn_anomaly_list.append(
                    {
                        "phase": str(phase),
                        "turn_index": int(m.get("turns", 0) or 0),
                        "terminal": TURN_TERMINAL_OBSERVATION_LOST,
                        "reason": REASON_OBSERVATION_LOST,
                        "tool_uses": 0,
                        "file_writes": 0,
                        "input_tokens": int(m.get("input_tokens", 0) or 0),
                        "output_tokens": int(m.get("output_tokens", 0) or 0),
                        "reasoning_tokens": int(m.get("reasoning_tokens", 0) or 0),
                        "cost_usd": float(m.get("cost_usd", 0.0) or 0.0),
                        "tokens_unmetered": True,
                        "wall_seconds": None,
                        "retried": False,
                        "retry_kind": None,
                        "session_id": session_id,
                    }
                )
                break

            # ── THE SPEND LIMIT ─────────────────────────────────────────────
            #
            # The run cost its limit in the middle of this turn, so it was stopped
            # like a stall. Its tokens are counted above; nothing follows it.
            if wait_reason == SPEND_LIMIT_WAIT_REASON:
                spend_stop = True
                self._tell_spend_limit(
                    run_label=run_label, phase=phase, session_id=session_id
                )
                break

            # ── CONTEXT EXHAUSTED: STOP, NEVER NUDGE ────────────────────────
            #
            # Checked on every turn end, before any recovery classification: a
            # session out of room cannot be nudged back into room, and an
            # overflowed request would otherwise read as a transport error and
            # be re-driven into the same wall.
            #
            # THE OVERFLOW-ONLY RESIDUAL. A session that compacts when it needs
            # to never reaches this check — the compact rewrites the window
            # and the turn continues. This is what is left for a context too
            # large to compact at all: the provider's own ContextOverflowError,
            # which no nudge and no compact can clear.
            try:
                context_hit, context_size = context_exhausted(
                    client.get_messages(session_id), context_limit
                )
            except ServeClientError:
                context_hit = False
            if context_hit:
                killed_reason = CONTEXT_EXHAUSTED
                if not context_size:
                    try:
                        context_size = latest_context_tokens(
                            client.get_messages(session_id)
                        )
                    except ServeClientError:
                        context_size = 0
                live = getattr(self, "_live", None)
                if live is not None:
                    live.notice(
                        "harness",
                        "context_exhausted",
                        level="error",
                        cell_seq=getattr(self, "_cell_seq", None),
                        session_id=session_id,
                        detail={
                            "phase": phase,
                            "context_tokens": context_size,
                            "limit_tokens": context_limit,
                        },
                    )
                self._progress(
                    f"PROGRESS run_label={run_label} step=context-exhausted "
                    f"phase={phase} context_tokens={context_size} "
                    f"limit_tokens={context_limit} session_id={session_id}"
                )
                break

            # ── FAIL-FAST: compaction is loop-killing ──────────────────────
            #
            # When self-compaction is armed, the HARNESS drives the compact
            # at the send point (:meth:`_compact_before_send`). If the relay's
            # loop guard kills a compaction, opencode AUTO-RETRIES it
            # (compaction_restores) — a self-sustaining storm. The harness must
            # NOT nudge around it: a recovery nudge does not fire a compaction
            # and only feeds another turn into the storm, and nudging around
            # opencode's retry loop is exactly the 2026-09-03 10-minute hang
            # (run 1788451466: compact-1 ok, compact-2 relay_loop_detected xN,
            # nudged to the budget).
            #
            # DISJOINT FROM THE BUILD-TURN NUDGE: this branch keys on
            # ``agent=compaction`` kills only, and runs BEFORE
            # classify_transport_anomaly. A build-turn guard abort
            # (``agent=build``) never matches here and reaches the nudge path
            # below unchanged.
            if client.guard_killed_compactions_since(session_id, class_watermark) > 0:
                self._progress(
                    f"PROGRESS run_label={run_label} step=compaction-loop-kill "
                    f"phase={phase} session_id={session_id} action=abort"
                )
                exit_code = 1
                killed_reason = "compaction_loop_killed"
                turn_anomaly_list.append(
                    {
                        "phase": str(phase),
                        "turn_index": int(m.get("turns", 0) or 0),
                        "terminal": "compaction_loop_killed",
                        "reason": REASON_LOOP_GUARD,
                        "tool_uses": 0,
                        "file_writes": 0,
                        "input_tokens": int(m.get("input_tokens", 0) or 0),
                        "output_tokens": int(m.get("output_tokens", 0) or 0),
                        "reasoning_tokens": int(m.get("reasoning_tokens", 0) or 0),
                        "cost_usd": float(m.get("cost_usd", 0.0) or 0.0),
                        "tokens_unmetered": False,
                        "wall_seconds": None,
                        "retried": False,
                        "retry_kind": None,
                        "session_id": session_id,
                    }
                )
                break

            terminal, reason = classify_transport_anomaly(m_window)
            # CHANGE-1 STEP 2a: a helper's provider refusal is the service's,
            # not the model's — fold it into the same provider_unavailable
            # outcome the lead classifier produces so the recovery branch
            # below nudges, waits for service and re-drives instead of grading.
            helper_outage_id = _helper_service_refusal(
                client, helper_ids, helper_outage_watermarks
            )
            if helper_outage_id is not None:
                self._progress(
                    f"PROGRESS run_label={run_label} step=helper-provider-outage "
                    f"phase={phase} helper_id={helper_outage_id} "
                    f"session_id={session_id}"
                )
                if terminal is None:
                    terminal, reason = (
                        TERMINAL_TRANSPORT_ERROR,
                        REASON_PROVIDER_UNAVAILABLE,
                    )
            if loop_killed_this_turn:
                # WO-LOOPKILL-1: the marker IS the kill evidence. The sidecar
                # killed the request mid-turn, so the relay's loop signature
                # may never have reached the transcript and the classifier
                # can legitimately find nothing. Force the guard-abort terminal
                # so the turn rides the EXISTING recoverable path (anomaly
                # record, evidence line, nudge, watermark advance, re-drive)
                # exactly like a transcript-visible loop kill.
                terminal, reason = TERMINAL_GUARD_ABORT, REASON_LOOP_GUARD
            elif stalled_this_turn:
                # WO-21 STALL-RECOVERY: mirror the loop-kill force. The stall
                # watchdog is proof the turn wedged, but the transcript carries no
                # signature, so force the stall terminal to ride the existing
                # recoverable path (anomaly record, nudge, watermark, re-drive).
                terminal, reason = TURN_TERMINAL_STALLED, REASON_TOOL_CALL_TIMEOUT
            elif silent_this_turn:
                # Ours, not the model's (operator, 2026-09-24): recovered like a
                # provider outage, with its nudge — never "that command ran".
                terminal, reason = TERMINAL_TRANSPORT_ERROR, REASON_MODEL_SILENT
            if terminal is not None:
                if terminal == "truncated":
                    mapped_terminal = TURN_TERMINAL_TRUNCATED
                elif terminal == TERMINAL_GUARD_ABORT:
                    mapped_terminal = TURN_TERMINAL_GUARD_ABORT
                elif terminal == "transport_error":
                    mapped_terminal = TURN_TERMINAL_TRANSPORT_ERROR
                else:
                    mapped_terminal = terminal
                # ── CAP CUT-OFF (WO-CUTOFF): "length" at OUR output cap ──────
                # A turn that ends finish_reason=length AT/above our own cap is
                # not a provider truncation: it is the model running into the
                # fixed per-response limit. Detected here, BEFORE the anomaly
                # record is built, so the record's terminal reads "cap_cutoff".
                is_cap_cutoff = False
                cap_cutoff_output = 0
                cap_cutoff_reasoning = 0
                if (
                    mapped_terminal == TURN_TERMINAL_TRUNCATED
                    and m.get("last_finish") == "length"
                ):
                    # Fail loud: an unread session would score the cut
                    # response as 0 tokens, i.e. a provider truncation, and
                    # void a cell over our own cap — the exact error this
                    # classification exists to remove.
                    try:
                        _cap_msgs = client.get_messages(session_id)
                    except ServeClientError as exc:
                        raise ServeTransportError(
                            f"could not read session {session_id} to classify a length "
                            f"finish as a cap cut-off: {exc}"
                        ) from exc
                    _cap_last = last_assistant_message(_cap_msgs)
                    cap_cutoff_output, cap_cutoff_reasoning = message_generation_tokens(
                        _cap_last
                    )
                    if cap_cutoff_output + cap_cutoff_reasoning >= cap:
                        is_cap_cutoff = True
                if is_cap_cutoff:
                    mapped_terminal = TURN_TERMINAL_CAP_CUTOFF
                anomaly_record: dict[str, Any] = {
                    "phase": str(phase),
                    "turn_index": int(m.get("turns", 0)),
                    "terminal": str(mapped_terminal),
                    "reason": str(reason or ""),
                    # The step-finish reason this turn ACTUALLY ended on. The
                    # truncated class is wider here than in
                    # TRUNCATED_STEP_FINISH_REASONS — client counts
                    # `length` as a truncation and this file does not — so the
                    # raw reason has to travel for a consumer to tell an output
                    # cap from a dead stream. It already rode into the evidence
                    # file below; it just never rode into the record.
                    "finish_reason": m.get("last_finish"),
                    "tool_uses": 0,
                    "file_writes": 0,
                    "input_tokens": int(m.get("input_tokens", 0) or 0),
                    "output_tokens": int(m.get("output_tokens", 0) or 0),
                    "reasoning_tokens": int(m.get("reasoning_tokens", 0) or 0),
                    "cost_usd": float(m.get("cost_usd", 0.0) or 0.0),
                    "tokens_unmetered": False,
                    "wall_seconds": None,
                    "retried": False,
                    "retry_kind": None,
                    "session_id": session_id,
                }
                turn_anomaly_list.append(anomaly_record)
                self._write_truncation_evidence(
                    record=_build_truncation_evidence(
                        attempt_id=attempt_id,
                        run_label=run_label,
                        phase=phase,
                        terminal=mapped_terminal,
                        reason=str(reason or ""),
                        ts_start_epoch_ms=ts_start_epoch_ms,
                        ts_end_epoch_ms=int(time.time() * 1000),
                        wall_seconds=None,
                        session_id=session_id,
                        received_bytes=None,
                        received_lines=None,
                        last_event_type=None,
                        last_event_ts=None,
                        finish_reason=m.get("last_finish"),
                        output_tokens_received=int(m.get("output_tokens", 0) or 0),
                        input_tokens_received=int(m.get("input_tokens", 0) or 0),
                        reasoning_tokens_received=int(
                            m.get("reasoning_tokens", 0) or 0
                        ),
                        truncations_seen=int(m.get("provider_truncations", 0) or 0)
                        + int(m.get("cap_cutoffs", 0) or 0),
                    ),
                    evidence_path=evidence_path,
                )
                # ── CAP CUT-OFF: STAND BACK ─────────────────────────────────
                # opencode 2.7.0 self-continues a length-at-cap answer by itself
                # (a synthetic message, same turn) and ends the turn as FAILED
                # after the third cut. The harness does NOT nudge a cap cut-off:
                # it stands back, grades the turn as a normal capability FAIL
                # (never voided, never an outage), and ends the drive. This
                # block always breaks, so a cap cut-off never reaches the
                # shared `recoverable` set. The board sees how many cuts the
                # turn took from the classification window's cap_cutoffs count.
                if is_cap_cutoff:
                    cut_offs = int(m_window.get("cap_cutoffs", 0) or 0)
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "length_cutoff",
                            level="error",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={
                                "phase": phase,
                                "attempt": attempt,
                                "cut_offs": cut_offs,
                                "output_tokens": cap_cutoff_output,
                                "reasoning_tokens": cap_cutoff_reasoning,
                                "cap": cap,
                            },
                        )
                    break
                # The provider said it was unavailable, or sent nothing at all.
                is_provider_outage = (
                    mapped_terminal == TURN_TERMINAL_TRANSPORT_ERROR
                    and str(reason or "")
                    in (REASON_PROVIDER_UNAVAILABLE, REASON_MODEL_SILENT)
                )
                # RELAY STREAM DEATH — both of the relay's shapes, one class,
                # one recovery (the resume nudge). The reason recorded on the
                # anomaly stays the precise one that fired.
                is_stream_death = (
                    mapped_terminal == TURN_TERMINAL_TRANSPORT_ERROR
                    and str(reason or "") in RECOVERABLE_STREAM_DEATH_REASONS
                )
                # THE RECOVERY SET — closed (four members, 2026-09-11). Three are
                # upstream terminals raised by the proxy (guard_abort,
                # provider_outage, stream_death). The fourth, turn_stalled, is the
                # harness's own stall watchdog — a terminal the harness raises over
                # a turn the model wedged, not prose the model wrote. Operator
                # ruling: nudging a stall is "model behaviour, not a void
                # classifier", the same precedent that already admitted guard_abort.
                # Nothing derived from what the model WROTE (its prose) is
                # recoverable, and nothing of that kind may be added here.
                recoverable = (
                    mapped_terminal == TURN_TERMINAL_GUARD_ABORT
                    or mapped_terminal == TURN_TERMINAL_STALLED
                    or is_provider_outage
                    or is_stream_death
                )
                if (
                    recoverable
                    and killed_reason is None
                    and exit_code == 0
                    and recovery_nudges < _MAX_SERVE_RECOVERY_NUDGES
                ):
                    anomaly_record["retried"] = True
                    anomaly_record["retry_kind"] = "harness_resume"
                    recovery_nudges += 1
                    # ── THE EVENT THAT VOIDS CELLS, SAID OUT LOUD ───────────
                    #
                    # Each of these is a TRUNCATED TURN, and `_truncation_signal`
                    # needs only one: a non-green terminal attempt with
                    # `truncated_turns > 0` is dropped from the scored set as an
                    # instrument failure. Ten of these — every one of them a
                    # loop-guard fire later certified FALSE — voided a cell that
                    # had run 3h08m, passed five verdict passes and published
                    # 265 gate verdicts.
                    #
                    # Until now the only trace was a PROGRESS line on stdout,
                    # emitted TWICE (once structured, once bare) and recoverable
                    # only by regex-deduping the log downstream. The board's
                    # loop-guard tile could show the count; nothing could show
                    # WHICH turns, in WHICH phase, or that the cell was quietly
                    # accumulating the thing that would disqualify it.
                    #
                    # `warn`, not `error`: the harness is recovering as designed
                    # and the run continues. Whether this one costs the cell is
                    # not knowable here — it depends on the terminal attempt's
                    # verdict, minutes away and decided elsewhere — so the level
                    # describes the event, never its eventual cost.
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "turn_truncated_retried",
                            level="warn",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={
                                "phase": phase,
                                "terminal": mapped_terminal,
                                "nudge": recovery_nudges,
                                "budget_remaining": (
                                    _MAX_SERVE_RECOVERY_NUDGES - recovery_nudges
                                ),
                            },
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=transport-recovery "
                        f"phase={phase} terminal={mapped_terminal} action=nudge "
                        f"nudge={recovery_nudges} "
                        f"budget_remaining={_MAX_SERVE_RECOVERY_NUDGES - recovery_nudges} "
                        f"session_id={session_id}"
                    )
                    if mapped_terminal == TURN_TERMINAL_GUARD_ABORT:
                        prompt_to_send = _LOOP_RECOVERY_NUDGE
                    elif mapped_terminal == TURN_TERMINAL_STALLED:
                        prompt_to_send = _STALL_RECOVERY_NUDGE
                    elif is_provider_outage:
                        prompt_to_send = _PROVIDER_RECOVERY_NUDGE
                        # Hold off until it takes a request again. Re-prompting a
                        # provider that just said it was unavailable only spends
                        # another turn to hear the same thing.
                        provider_outages += 1
                        backoff_s = _provider_backoff_seconds(provider_outages)
                        self._progress(
                            f"PROGRESS run_label={run_label} step=transport-recovery "
                            f"phase={phase} terminal={mapped_terminal} "
                            f"reason={reason} "
                            f"outage={provider_outages} backoff_s={backoff_s:.0f} "
                            f"session_id={session_id}"
                        )
                        self._wait_for_service(
                            active_cell,
                            first_wait_s=backoff_s,
                            session_id=session_id,
                            run_label=run_label,
                            phase_label=phase_label,
                        )
                    else:
                        prompt_to_send = _FINALIZE_RECOVERY_NUDGE
                    # Advance the classification window PAST the kill just
                    # classified: the persisted error never leaves the
                    # transcript, so without this the post-nudge read
                    # re-classifies the same kill (see the watermark note
                    # at phase baseline). A failed probe keeps the old
                    # watermark — a stuck window re-trips LOUD, never
                    # silently clean.
                    try:
                        class_watermark = len(client.get_messages(session_id))
                    except ServeClientError:
                        pass
                    # ── RE-DRIVE. No compaction is involved here. ─────────
                    #
                    # The harness used to probe the transcript for "has this
                    # chunk already compacted?" and hold or release the phase
                    # sentinel accordingly — the sentinel being what told the
                    # worker plugin when to compact. The plugin is gone: the
                    # harness fires its own compact at the send point, when
                    # the end-of-turn fill is over the line (see
                    # :meth:`_compact_before_send`). A recovery re-drive is
                    # therefore just another turn into the same session;
                    # whether it lands before or after the line changes
                    # nothing about this re-drive, and there is nothing here
                    # to hold.
                    continue
                if recoverable and killed_reason is None and exit_code == 0:
                    # BUDGET EXHAUSTED (WO-COMPACTION-RESTORE C5A). The kill is
                    # still classified recoverable, but the drive stops
                    # re-driving: it falls through to the SAME outcome a
                    # NON-recoverable terminal gets — the anomaly stays
                    # unretried, the loop breaks below, the drive ends, and the
                    # unretried anomaly climbs the cell ledger. Fail-closed: a
                    # kill that repeats past the budget is a storm, and the
                    # 2026-09-02 compaction-looping incident (126+ recovery
                    # events) is what an unbounded storm costs.
                    # THE STORM LIMIT. The kill is still classified recoverable
                    # but the drive stops re-driving, so this turn stays
                    # unretried and climbs the cell ledger. `error`: unlike a
                    # nudge, nothing here recovers, and the 2026-09-02 compaction
                    # incident (126+ recovery events) is what the unbounded
                    # version costs.
                    live = getattr(self, "_live", None)
                    if live is not None:
                        live.notice(
                            "harness",
                            "recovery_budget_exhausted",
                            level="error",
                            cell_seq=getattr(self, "_cell_seq", None),
                            session_id=session_id,
                            detail={
                                "phase": phase,
                                "terminal": mapped_terminal,
                                "nudges": recovery_nudges,
                                "budget": _MAX_SERVE_RECOVERY_NUDGES,
                            },
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=transport-recovery "
                        f"phase={phase} terminal={mapped_terminal} "
                        f"action=budget_exhausted nudges={recovery_nudges} "
                        f"budget={_MAX_SERVE_RECOVERY_NUDGES} session_id={session_id}"
                    )
            break

        turn_anomalies: tuple[dict[str, Any], ...] = tuple(turn_anomaly_list)

        def _d(key: str) -> int:
            end_v = int(m.get(key, 0) or 0)
            return end_v - int(baseline.get(key, 0) or 0)

        d_input = _d("input_tokens")
        d_output = _d("output_tokens")
        d_reasoning = _d("reasoning_tokens")
        d_cache_read = _d("cache_read_tokens")
        d_cache_write = _d("cache_write_tokens")
        d_turns = _d("turns")
        # WO-LOOPKILL-1: marker-backed loop kills are guard kills the
        # transcript-driven delta cannot see (the sidecar killed the request
        # before any signature persisted), so the drive's own count is added
        # here. Each is then excluded from scoring turns exactly like a
        # transcript-visible guard abort (WO-TURNACCT-1) and carried on
        # guard_aborted_turns — never silent.
        d_guard_aborted = _d("guard_aborted_turns") + loop_killed_turns
        d_finalize_timeouts = _d("finalize_timeouts")
        # WO-TURNACCT-1 (operator 2026-08-10): guard-killed turns are EXCLUDED
        # from scoring turns — their tokens stay metered (real burn), the
        # excluded count is carried on guard_aborted_turns (never silent), and
        # the raw session turn_index cursors stay untouched (watermarks key on
        # them). A killed turn never reads as completed work: the subtraction
        # is what keeps the measurement honest (RC-4).
        # WO-NUDGE-INF-1 (operator 2026-08-11): finalize-killed turns are excluded
        # on exactly the same grounds. This is what keeps recovery from
        # inflating the measurement: a phase that was nudged N times reports
        # the same scoring turns as one that was never nudged, while every
        # burned token stays on the token counters.
        scoring_turns = max(0, d_turns - d_guard_aborted - d_finalize_timeouts)
        d_provider_truncations = _d("provider_truncations")
        d_cap_cutoffs = _d("cap_cutoffs")
        d_cost = (self._cost_usd(m.get("billed") or {}) or 0.0) - (
            self._cost_usd(baseline.get("billed") or {}) or 0.0
        )

        if (
            exit_code == 0
            and d_turns <= 0
            and d_output <= 0
            and d_input <= 0
            and compactions_seen < 2
            and not spend_stop
        ):
            # The phase reached idle but produced NOTHING: the final assistant
            # message was discarded (relay stream-finalize defect, 2026-08-09)
            # or the serve never generated. Loud exit 1 — never a clean zero
            # that lets gates run against a stale worktree.
            # The compaction rule ends the drive BEFORE the turn is metered, so
            # that abort is deliberate, not a silent phase, and must stay clean.
            exit_code = 1
            turn_anomalies = turn_anomalies + (
                {
                    "phase": str(phase),
                    "turn_index": int(m.get("turns", 0)),
                    "terminal": "silent_phase",
                    "reason": "phase produced zero new turns and zero new tokens",
                    "tool_uses": 0,
                },
            )
            self._progress(
                f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                f"status=silent_phase session_id={session_id}"
            )

        self._progress(
            f"PROGRESS run_label={run_label} step=serve-drive-end phase={phase} "
            f"turns={scoring_turns} guard_aborted_turns={d_guard_aborted} "
            f"finalize_timeout_turns={d_finalize_timeouts} "
            f"observation_lost={'1' if observation_lost else '0'} "
            f"recovery_nudges={recovery_nudges} "
            f"session_turns={m.get('turns', 0)} "
            f"input={d_input} output={d_output} reasoning={d_reasoning} "
            f"cache_read={d_cache_read} cache_write={d_cache_write} "
            f"session_id={session_id} cost_usd={d_cost:.4f} "
            f"status={'ok' if idle else (COMPACTIONS_BEFORE_GRADE_WAIT_REASON if compactions_seen >= 2 else wait_reason)}"
        )

        # The largest context of this phase, counted as opencode counts it
        # (prompt + output — the size the out-of-room check and opencode's own
        # TUI use), over the messages at/after the phase-start watermark. None
        # when absent — never 0. The request side alone read 192,334 on a run
        # whose TUI showed 256,688 (1790258326). Maxed into the cell's peak,
        # which cell.end states: a last round that never reaches grading counts.
        try:
            _context_msgs = client.get_messages(session_id)[context_peak_watermark:]
        except ServeClientError:
            _context_msgs = []
        context_peak = max_context_tokens(_context_msgs)
        if context_peak is not None:
            self._cell_context_peak = max(context_peak, self._cell_context_peak or 0)

        return _OpencodeRunStats(
            input_tokens=d_input,
            output_tokens=d_output,
            reasoning_tokens=d_reasoning,
            cache_read_tokens=d_cache_read,
            cache_write_tokens=d_cache_write,
            turns=scoring_turns,
            session_id=session_id,
            killed_reason=killed_reason,
            exit_code=exit_code,
            cost_usd=d_cost,
            spend_limit_reached=spend_stop,
            provider_truncations=d_provider_truncations,
            cap_cutoffs=d_cap_cutoffs,
            resume_count=0,
            turn_anomalies=turn_anomalies,
            unmetered_turns=0,
            unmetered_turn_wall_s=0.0,
            recovery_nudges=recovery_nudges,
            guard_aborted_turns=d_guard_aborted,
            finalize_timeout_turns=d_finalize_timeouts,
            observation_lost_turns=1 if observation_lost else 0,
            context_exhausted=context_hit,
            context_tokens=context_size,
            context_limit_tokens=context_limit,
            context_peak_tokens=context_peak,
            compactions_since_grade=compactions_seen,
        )

    def _run_serve_chunked(
        self,
        *,
        active_cell: DockerCell,
        client: HarnessClient,
        harness: HarnessAdapter | None = None,
        harness_factory: Callable[[Any], HarnessAdapter] | None = None,
        session_id: str,
        prompts: list[str],
        phase_index: int | None = None,
        phase_label: dict[str, Any] | None = None,
        run_label: str,
        sidecar_path: Path | None = None,
        prior_cost_usd: float = 0.0,
        kill_hook: Callable[[], None] | None = None,
        kill_shell: Callable[[int], None] | None = None,
        code_state: Callable[[], str | None] | None = None,
    ) -> _OpencodeRunStats:
        """WO-77 chunked first pass: drive the chunk prompts IN ORDER through the
        one serve session.

        Compaction is NOT a chunk boundary: every chunk drives through
        :meth:`_run_serve`, which checks the end-of-turn fill against
        the compaction line at its send point. A drive is over when the session
        goes IDLE; a non-zero exit ends the whole build there and every later
        chunk is reported ``not_reached``.

        NOTHING HERE READS WHAT THE MODEL WROTE (WO-MARKER-RIP, 2026-09-09).
        The loop used to scan each chunk's own messages for a `CHUNK FINISHED`
        string and re-drive up to ten times when it was absent. That was a
        self-report gating an event the transport already reports, and it is
        deleted — prompts, scan, nudge, budget and failure reason alike.

        Aggregates are the sum of per-chunk deltas (the per-phase metering in
        :meth:`_run_serve` is delta-true).

        ``phase_index`` names the phase from the pack, not from the chunk's
        position in ``prompts``: a caller driving ONE phase per call passes its
        1-based pack index so ``initial-chunk-K`` survives. Omitted, the
        position names the chunk — which is what a multi-chunk direct call
        means.

        ``code_state`` fingerprints the code the step is asked for. A step that ends
        with it unchanged is handed over again, up to ``_MAX_UNBUILT_HANDOVERS`` times
        (constants.py); omitted, a step is driven once.

        ``phase_label`` is the structured identity for that same phase
        (:func:`harness.prompt_pack.phase_label`). There is no emit here: every
        chunk drives through :meth:`_run_serve`, so the label rides the
        one ``phase.start`` each drive publishes and every heartbeat after it.
        """
        sum_input = 0
        sum_output = 0
        sum_reasoning = 0
        sum_cache_read = 0
        sum_cache_write = 0
        sum_turns = 0
        sum_cost = 0.0
        sum_provider_truncations = 0
        sum_cap_cutoffs = 0
        sum_cap_cutoffs_nudged = 0
        # Part D peak is MAXED across chunks, never summed — it is a size, not
        # a count. None until some chunk records one (absent, never 0).
        sum_context_peak: int | None = None
        sum_recovery_nudges = 0
        sum_guard_aborted = 0
        sum_finalize_timeouts = 0
        sum_observation_lost = 0
        anomalies: list[dict[str, Any]] = []
        chunk_reports: list[dict[str, Any]] = []

        def _aggregate(
            *,
            exit_code: int | None,
            killed_reason: str | None,
            context: _OpencodeRunStats | None = None,
            spend_limit_reached: bool = False,
        ) -> _OpencodeRunStats:
            return _OpencodeRunStats(
                input_tokens=sum_input,
                output_tokens=sum_output,
                reasoning_tokens=sum_reasoning,
                cache_read_tokens=sum_cache_read,
                cache_write_tokens=sum_cache_write,
                turns=sum_turns,
                session_id=session_id,
                killed_reason=killed_reason,
                exit_code=exit_code,
                cost_usd=sum_cost,
                spend_limit_reached=spend_limit_reached,
                provider_truncations=sum_provider_truncations,
                cap_cutoffs=sum_cap_cutoffs,
                cap_cutoffs_nudged=sum_cap_cutoffs_nudged,
                turn_anomalies=tuple(anomalies),
                chunk_reports=tuple(chunk_reports),
                recovery_nudges=sum_recovery_nudges,
                guard_aborted_turns=sum_guard_aborted,
                finalize_timeout_turns=sum_finalize_timeouts,
                observation_lost_turns=sum_observation_lost,
                context_exhausted=bool(context and context.context_exhausted),
                context_tokens=context.context_tokens if context else 0,
                context_limit_tokens=context.context_limit_tokens if context else None,
                context_peak_tokens=sum_context_peak,
            )

        def _drive(
            phase: str, prompt: str, *, new_phase: bool = False
        ) -> _OpencodeRunStats:
            nonlocal \
                sum_input, \
                sum_output, \
                sum_reasoning, \
                sum_turns, \
                sum_cost, \
                sum_provider_truncations, \
                sum_cap_cutoffs, \
                sum_cap_cutoffs_nudged, \
                sum_context_peak
            nonlocal sum_cache_read, sum_cache_write
            nonlocal sum_recovery_nudges, sum_guard_aborted, sum_finalize_timeouts
            nonlocal sum_observation_lost
            stats = self._run_serve(
                active_cell=active_cell,
                client=client,
                harness=harness,
                harness_factory=harness_factory,
                session_id=session_id,
                prompt=prompt,
                run_label=run_label,
                phase=phase,
                phase_label=phase_label,
                prior_cost_usd=prior_cost_usd + sum_cost,
                kill_hook=kill_hook,
                kill_shell=kill_shell,
                attempt=1,
                new_phase=new_phase,
            )
            sum_input += stats.input_tokens
            sum_output += stats.output_tokens
            sum_reasoning += stats.reasoning_tokens
            sum_cache_read += stats.cache_read_tokens
            sum_cache_write += stats.cache_write_tokens
            sum_turns += stats.turns
            sum_cost += stats.cost_usd
            sum_provider_truncations += stats.provider_truncations
            sum_cap_cutoffs += stats.cap_cutoffs
            sum_cap_cutoffs_nudged += stats.cap_cutoffs_nudged
            if stats.context_peak_tokens is not None and (
                sum_context_peak is None or stats.context_peak_tokens > sum_context_peak
            ):
                sum_context_peak = stats.context_peak_tokens
            sum_recovery_nudges += stats.recovery_nudges
            sum_guard_aborted += stats.guard_aborted_turns
            sum_finalize_timeouts += stats.finalize_timeout_turns
            sum_observation_lost += stats.observation_lost_turns
            anomalies.extend(stats.turn_anomalies)
            return stats

        for index, chunk_prompt in enumerate(prompts, start=1):
            # The phase NAME is the pack's own 1-based index when the caller
            # drives one phase per call (`phase_index`). It must NOT be derived
            # from the sort position there: a single-element `prompts` always
            # enumerates to 1, which would label every phase `initial-chunk-1`
            # and erase phase identity from `phase.start` and the heartbeat.
            phase = (
                f"initial-chunk-{phase_index}"
                if phase_index is not None
                else f"initial-chunk-{index}"
            )
            if sidecar_path is not None:
                self._append_user_event(
                    kind="chunk",
                    run_label=run_label,
                    sidecar_path=sidecar_path,
                    attempt=1,
                    text=chunk_prompt,
                )
            report: dict[str, Any] = {
                "chunk": index,
                "recovery_nudges": 0,
                "guard_aborted_turns": 0,
                "finalize_timeout_turns": 0,
            }
            code_before = code_state() if code_state is not None else None
            # Only its first message opens a phase. A step handed over again is still
            # the same phase, and the agent keeps what it has read.
            stats = _drive(phase, chunk_prompt, new_phase=True)
            while (
                stats.exit_code == 0
                and stats.killed_reason is None
                and not stats.context_exhausted
                and not stats.spend_limit_reached
                and code_before is not None
                and code_state() == code_before
                and report.get("handed_over_again", 0) < _MAX_UNBUILT_HANDOVERS
            ):
                again = report["handed_over_again"] = (
                    report.get("handed_over_again", 0) + 1
                )
                self._progress(
                    f"PROGRESS run_label={run_label} step=build-handed-over-again "
                    f"phase={phase} code_changed=0 time={again} "
                    f"of={_MAX_UNBUILT_HANDOVERS}"
                )
                prompt = f"{_UNBUILT_NUDGE.strip()}\n\n{chunk_prompt}"
                if sidecar_path is not None:
                    self._append_user_event(
                        kind="chunk",
                        run_label=run_label,
                        sidecar_path=sidecar_path,
                        attempt=1,
                        text=prompt,
                    )
                report["recovery_nudges"] += stats.recovery_nudges
                report["guard_aborted_turns"] += stats.guard_aborted_turns
                report["finalize_timeout_turns"] += stats.finalize_timeout_turns
                stats = _drive(phase, prompt)
            report["recovery_nudges"] += stats.recovery_nudges
            report["guard_aborted_turns"] += stats.guard_aborted_turns
            report["finalize_timeout_turns"] += stats.finalize_timeout_turns
            report.update(
                turns=stats.turns,
                input_tokens=stats.input_tokens,
                output_tokens=stats.output_tokens,
                exit_code=stats.exit_code,
                # Named cause, for the operator strip: "died (worker_died)"
                # rather than "died (exit_code=1)".
                killed_reason=stats.killed_reason,
            )
            chunk_reports.append(report)
            if stats.killed_reason == WORKER_DIED:
                return _aggregate(exit_code=1, killed_reason=WORKER_DIED)
            if stats.killed_reason == INSTRUMENT_FAULT:
                return _aggregate(exit_code=1, killed_reason=INSTRUMENT_FAULT)
            if stats.context_exhausted:
                # The build stops where it ran out of room: no compaction, no
                # next chunk. The runner ends the cell as CONTEXT EXHAUSTED.
                return _aggregate(
                    exit_code=0, killed_reason=CONTEXT_EXHAUSTED, context=stats
                )
            if stats.spend_limit_reached:
                return _aggregate(
                    exit_code=0, killed_reason=None, spend_limit_reached=True
                )
            if stats.exit_code != 0:
                return _aggregate(
                    exit_code=stats.exit_code, killed_reason=stats.killed_reason
                )

        return _aggregate(exit_code=0, killed_reason=None)

    def _record_self_compactions(
        self, harness: HarnessAdapter, session_id: str, *, run_label: str, phase: str
    ) -> None:
        """One live ``compaction`` record for each one the harness made by itself.

        Size and time are the harness's own. Only finished ones are known, so the
        status is always ``done``. The harness's list only grows, so a place in it
        is recorded once; a list that can't be read now is read after the next wait.
        """
        recorded = self.__dict__.setdefault("_self_compactions_recorded", {})
        try:
            found = harness.self_compactions(session_id)
        except ServeClientError:
            return
        line = getattr(self, "_compact_line", None)
        live = getattr(self, "_live", None)
        for one in found[recorded.get(session_id, 0) :]:
            if live is not None:
                live.emit(
                    "compaction",
                    cell_seq=getattr(self, "_cell_seq", None),
                    who="harness",
                    status="done",
                    size_before=one.size_before,
                    line=line,
                    duration_ms=one.duration_ms,
                )
            self._progress(
                f"PROGRESS run_label={run_label} step=self-compact phase={phase} "
                f"status=harness_self_compacted size_before={one.size_before} line={line}"
            )
        recorded[session_id] = len(found)

    def _kill_shell_pid(
        self,
        *,
        run_label: str,
        phase: str,
        pid: int,
        shell_id: str | None,
        kill_shell: Callable[[int], None] | None = None,
    ) -> None:
        """Hand one shell's OS pid to the kill seam; never masks an outcome.

        ``kill_shell`` is optional and default-off (None): the finish task
        wires it to the host kill, and until then the pid is only logged as
        captured. A raising seam is logged (``status=kill_shell_error``) and
        swallowed, so it can never turn a settled turn or an abort into a
        failure. A real kill is logged as ``status=shell_process_killed``.
        """
        if kill_shell is None:
            self._progress(
                f"PROGRESS run_label={run_label} step=server-kill phase={phase} "
                f"action=pid_captured pid={pid} shell_id={shell_id} "
                f"(finish task wires the host kill)"
            )
            return
        try:
            kill_shell(pid)
        except Exception as exc:  # noqa: BLE001 - never mask the outcome.
            self._progress(
                f"PROGRESS run_label={run_label} step=server-kill phase={phase} "
                f"status=kill_shell_error pid={pid} shell_id={shell_id} detail={exc}"
            )
            return
        self._progress(
            f"PROGRESS run_label={run_label} step=server-kill phase={phase} "
            f"status=shell_process_killed pid={pid} shell_id={shell_id}"
        )

    def _settle_turn_end(
        self,
        serve_client: HarnessClient,
        session_id: str,
        helper_ids: list[str],
        *,
        run_label: str,
        phase: str,
        kill_shell: Callable[[int], None] | None = None,
    ) -> str:
        """The agent has fallen quiet: is its turn over?

        Not while a command it left in the background goes on. When that ends,
        opencode wakes the agent with its result, and that is still the same
        turn. ``"re_busied"``: the agent is at work again; the drive waits again
        WITHOUT sending the prompt again. ``"settled"``: the turn is over.

        A server never ends. A command is taken for one when the agent said so
        (``persistent: true``), or when nothing was written for
        ``BACKGROUND_SERVER_SILENCE_S``, or at the latest
        ``BACKGROUND_WRITING_LIMIT_S`` after the agent fell quiet. It is ended
        without waking the agent, and the turn is over once it is gone.
        """

        def say(status: str, **facts: Any) -> None:
            self._progress(
                f"PROGRESS run_label={run_label} step=turn-settle phase={phase} "
                f"status={status} session_id={session_id}"
                + "".join(f" {name}={value}" for name, value in facts.items())
            )

        quiet_since = last_written = time.monotonic()
        written: dict[str, int] = {}
        unreadable_since: float | None = None
        quiet_before = False
        tries = 0
        while True:
            # CONTINUOUS HELPER DISCOVERY: a helper that appears while the turn
            # is settling is part of the family too, so its busy state and its
            # own background command both keep the turn from being settled.
            helper_ids = _merge_helper_ids(
                helper_ids, _discover_helper_ids(serve_client, session_id)
            )
            # ORDER MATTERS. A command that ends goes from the job list to the
            # agent's inbox to the active sessions. Asked in that order it is
            # seen in one of them; the other way round it slips through.
            try:
                running = _family_running_shell_jobs(
                    serve_client, session_id, helper_ids
                )
                busy = (
                    serve_client.family_busy(session_id, helper_ids=helper_ids)
                    if helper_ids
                    else serve_client.session_busy(session_id)
                )
            except ServeClientError as exc:
                now = time.monotonic()
                unreadable_since = now if unreadable_since is None else unreadable_since
                if now - unreadable_since >= BACKGROUND_UNREADABLE_S:
                    say("shell_probe_failed", detail=exc)
                    return "settled"
                time.sleep(BACKGROUND_SETTLE_POLL_S)
                continue
            unreadable_since = None
            if busy:
                say("re_busied")
                return "re_busied"
            if not running:
                if quiet_before:
                    return "settled"
                quiet_before = True
                time.sleep(BACKGROUND_SETTLE_CONFIRM_S)
                continue
            quiet_before = False

            now = time.monotonic()
            for job in running:
                shell_id = _shell_id_of(job)
                size = serve_client.shell_output_size(shell_id) if shell_id else None
                if size is None:
                    continue
                if written.setdefault(shell_id, size) != size:
                    written[shell_id] = size
                    last_written = now
            if (
                all(job.get("persistent") is True for job in running)
                or now - last_written >= BACKGROUND_SERVER_SILENCE_S
                or now - quiet_since >= BACKGROUND_WRITING_LIMIT_S
            ):
                if tries == BACKGROUND_END_TRIES:
                    say("server_left_running", commands=len(running))
                    return "settled"
                tries += 1
                for job in running:
                    self._end_background_command(
                        serve_client,
                        job,
                        run_label=run_label,
                        phase=phase,
                        kill_shell=kill_shell,
                    )
            time.sleep(BACKGROUND_SETTLE_POLL_S)

    def _end_background_command(
        self,
        serve_client: HarnessClient,
        job: dict[str, Any],
        *,
        run_label: str,
        phase: str,
        kill_shell: Callable[[int], None] | None = None,
    ) -> None:
        """End one background command without waking the agent. Never raises.

        Cancelled quietly FIRST: a process that just dies wakes the agent, so
        one whose cancel failed is left alone. opencode ends our shell with the
        cancel, and our shell takes the command with it
        (images/sidecar/supervised-shell.js); the kill by number is for what may
        be left. The pid is asked before the cancel: afterwards opencode doesn't
        know it any more.
        """
        job_id, shell_id = job.get("id"), _shell_id_of(job)
        if not isinstance(job_id, str) or not job_id:
            return
        pid = serve_client.shell_pid(shell_id) if shell_id else None
        try:
            serve_client.cancel_job(job_id, quiet=True)
        except Exception as exc:  # noqa: BLE001 - never mask the turn's outcome.
            self._progress(
                f"PROGRESS run_label={run_label} step=server-kill phase={phase} "
                f"status=cancel_job_error job_id={job_id} detail={exc}"
            )
            return
        self._progress(
            f"PROGRESS run_label={run_label} step=server-kill phase={phase} "
            f"status=server_cancelled job_id={job_id}"
        )
        if pid is not None:
            self._kill_shell_pid(
                run_label=run_label,
                phase=phase,
                pid=pid,
                shell_id=shell_id,
                kill_shell=kill_shell,
            )

    def _abort_family(
        self,
        serve_client: HarnessClient,
        session_id: str,
        helper_ids: list[str],
        *,
        harness: HarnessAdapter | None = None,
        run_label: str,
        phase: str,
        kill_shell: Callable[[int], None] | None = None,
    ) -> None:
        """Stop serve-side generation for the whole family and KEEP it stopped.

        Helpers first (through the harness's own ``stop_helper`` when it can
        stop one helper alone; a joined harness without that is left to the
        lead's cascade), then the lead, then a bounded wait for the family to go
        quiet (RESEARCH-HELPERS E step 2), then a bounded STAY-QUIET window
        (Change-1): the family must keep reading quiet for
        ``FAMILY_ABORT_STAY_QUIET_S``. A family that re-busies inside that
        window (a helper re-woke the lead, or new work started) is aborted again
        and the window restarts; ``FAMILY_ABORT_QUIET_TIMEOUT_S`` is the overall
        ceiling, so the loop can never hang. Every abort is best-effort: a
        failure is logged and must never mask the timeout outcome. With helpers
        off (no helper ids) this is the old single lead abort, plus no extra
        wait.
        """
        helpers = [
            hid for hid in dict.fromkeys(helper_ids or ()) if hid and hid != session_id
        ]
        overall_deadline = time.monotonic() + FAMILY_ABORT_QUIET_TIMEOUT_S

        def _abort_once() -> None:
            nonlocal helpers
            # A helper can start while the abort / wait runs: re-read the tree
            # so every helper that exists now is stopped and has its shells
            # captured too.
            helpers = [
                hid
                for hid in _merge_helper_ids(
                    helpers, _discover_helper_ids(serve_client, session_id)
                )
                if hid and hid != session_id
            ]
            # 2.7.0 ABORT LEAVES SHELLS ALIVE: interrupt + quiet job-cancel stop
            # the agent but NOT the running OS processes. Capture the running
            # shells and their pids BEFORE the abort (the pids are still
            # discoverable then), for the lead AND every helper, and cancel +
            # kill each right after.
            shell_jobs: list[tuple[str | None, int | None, str | None]] = []
            seen_jobs: set[tuple[Any, Any]] = set()
            for target in (session_id, *helpers):
                try:
                    jobs = serve_client.running_shell_jobs(target)
                    for job in jobs:
                        if not isinstance(job, dict):
                            continue
                        key = _job_key(job)
                        if key != (None, None):
                            if key in seen_jobs:
                                continue
                            seen_jobs.add(key)
                        job_id, shell_id = job.get("id"), _shell_id_of(job)
                        shell_jobs.append(
                            (
                                job_id if isinstance(job_id, str) and job_id else None,
                                serve_client.shell_pid(shell_id) if shell_id else None,
                                shell_id,
                            )
                        )
                except Exception as exc:  # noqa: BLE001 - never mask the timeout outcome.
                    self._progress(
                        f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                        f"status=shell_jobs_read_failed target_id={target} reason={exc}"
                    )
            # HONEST PER-HELPER STOP: only a harness that can stop ONE helper
            # alone (opencode: per-session abort; Hermes: subagent.interrupt)
            # has a working stop_helper. A joined harness without one (Pi
            # aborts all its children together with the lead) is stopped by
            # the lead abort cascade below — calling the drive client's abort
            # per helper there only raises (PiSessionMismatch / HermesRpcError)
            # and logs a false failure.
            statement = (
                getattr(harness, "statement", None) if harness is not None else None
            )
            if harness is not None and getattr(statement, "stop_one_helper", False):
                for helper_id in helpers:
                    try:
                        harness.stop_helper(session_id, helper_id)
                    except Exception as exc:  # noqa: BLE001 - never mask the timeout outcome.
                        self._progress(
                            f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                            f"status=helper_abort_failed helper_id={helper_id} reason={exc}"
                        )
                    else:
                        self._progress(
                            f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                            f"status=helper_abort_issued helper_id={helper_id}"
                        )
            try:
                serve_client.abort(session_id)
            except Exception as exc:  # noqa: BLE001 - never mask the timeout outcome.
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=abort_failed reason={exc}"
                )
            else:
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=abort_issued session_id={session_id}"
                )
            for job_id, pid, shell_id in shell_jobs:
                if job_id is not None:
                    try:
                        serve_client.cancel_job(job_id, quiet=True)
                    except Exception as exc:  # noqa: BLE001 - never mask the timeout outcome.
                        self._progress(
                            f"PROGRESS run_label={run_label} step=server-kill "
                            f"phase={phase} status=cancel_job_error "
                            f"job_id={job_id} reason={exc}"
                        )
                if pid is not None:
                    self._kill_shell_pid(
                        run_label=run_label,
                        phase=phase,
                        pid=pid,
                        shell_id=shell_id,
                        kill_shell=kill_shell,
                    )

        _abort_once()
        # The lead's abort is not a promise its helpers stopped. Wait (bounded)
        # for the whole family to be quiet; with helpers off there is no family
        # beyond the lead, so the old behaviour is kept exactly.
        if not helpers:
            return
        if not _wait_family_quiet(
            serve_client,
            session_id,
            helpers,
            timeout_s=max(0.0, overall_deadline - time.monotonic()),
        ):
            self._progress(
                f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                f"status=family_abort_wait_expired "
                f"timeout_s={FAMILY_ABORT_QUIET_TIMEOUT_S:.0f} session_id={session_id}"
            )
            return
        # STAY-QUIET WINDOW: quiet once is not stopped. Observe the family for
        # the full window; a re-busied family is aborted again and the window
        # restarts, all of it bounded by the overall ceiling above.
        while True:
            quiet_since = time.monotonic()
            while True:
                try:
                    busy = serve_client.family_busy(session_id, helper_ids=helpers)
                except ServeClientError:
                    busy = True
                now = time.monotonic()
                if busy:
                    break
                if now - quiet_since >= FAMILY_ABORT_STAY_QUIET_S:
                    self._progress(
                        f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                        f"status=family_stayed_quiet "
                        f"stay_quiet_s={FAMILY_ABORT_STAY_QUIET_S:.1f} "
                        f"session_id={session_id}"
                    )
                    return
                if now >= overall_deadline:
                    self._progress(
                        f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                        f"status=family_abort_stay_quiet_timeout "
                        f"timeout_s={FAMILY_ABORT_QUIET_TIMEOUT_S:.0f} "
                        f"session_id={session_id}"
                    )
                    return
                time.sleep(FAMILY_ABORT_STAY_QUIET_POLL_S)
            # The family re-busied inside the stay-quiet window.
            self._progress(
                f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                f"status=family_reawakened action=re-abort session_id={session_id}"
            )
            _abort_once()
            if not _wait_family_quiet(
                serve_client,
                session_id,
                helpers,
                timeout_s=max(0.0, overall_deadline - time.monotonic()),
            ):
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=family_abort_wait_expired "
                    f"timeout_s={FAMILY_ABORT_QUIET_TIMEOUT_S:.0f} "
                    f"session_id={session_id}"
                )
                return
            if time.monotonic() >= overall_deadline:
                self._progress(
                    f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                    f"status=family_abort_stay_quiet_timeout "
                    f"timeout_s={FAMILY_ABORT_QUIET_TIMEOUT_S:.0f} "
                    f"session_id={session_id}"
                )
                return

    def _wait_for_service(
        self,
        active_cell: DockerCell,
        *,
        first_wait_s: float,
        session_id: str,
        run_label: str,
        phase_label: dict[str, Any] | None,
    ) -> bool:
        """Wait until the model's service takes a request; True if it was off.

        A service that is off says nothing about the model, so nothing is graded
        and nothing is sent: the agent's session stays as it is, the wait is a
        pause on the run's clock like any other, and one token is asked for until
        one comes. Off past SERVICE_WAIT_LIMIT_S, the cell ends as a transport
        failure. A cell that can't ask (a test fake) waits the first wait only.

        HELPERS ARE HELD TOO. A helper whose model is refused reads ``retry``,
        which counts as busy, so the whole-family wait never releases and never
        grades it; the helper waits out the pause like the lead. This pause is
        RUN-GLOBAL, so it asks once here and the ``about`` payload keeps the
        lead's session id (no per-helper wait or record is needed here).
        """
        self._provider_backoff(first_wait_s)
        answers = getattr(active_cell, "model_answers", None)
        if answers is None or answers():
            return False
        live = getattr(self, "_live", None)
        about = {
            "cell_seq": getattr(self, "_cell_seq", None),
            "session_id": session_id,
            "pause_kind": "service",
            **(phase_label or {}),
        }
        if live is not None:
            live.emit("pause.start", **about)
        began, waited_s, asked = time.monotonic(), 0.0, 1
        try:
            while waited_s < SERVICE_WAIT_LIMIT_S:
                # The wait loop holds helper ``retry`` too: a refused helper is
                # busy to the family wait, so it is never graded and never
                # declared stalled while the service is off.
                asked += 1
                wait_s = _provider_backoff_seconds(asked)
                self._provider_backoff(wait_s)
                waited_s += wait_s
                back = answers()
                self._progress(
                    f"PROGRESS run_label={run_label} step=service-wait "
                    f"status={'back' if back else 'off'} waited_s={waited_s:.0f} "
                    f"session_id={session_id}"
                )
                if back:
                    return True
            raise ServeTransportError(
                f"the model's service took no request for {waited_s / 3600:.0f} hours"
            )
        finally:
            held_s = time.monotonic() - began
            self._paused_seconds = getattr(self, "_paused_seconds", 0.0) + held_s
            if live is not None:
                live.emit("pause.end", held_s=round(held_s, 3), **about)

    def _compact_before_send(
        self,
        harness: HarnessAdapter,
        session_id: str,
        *,
        run_label: str,
        active_cell: DockerCell,
        phase_label: dict[str, Any] | None = None,
        new_phase: bool = False,
    ) -> None:
        """Apply the rule once, before a message goes out.

        A compaction that failed twice ends the run and the message is never sent;
        so does a finished turn whose size the harness didn't give. One that failed
        because the model's service was off is asked for again when it is back.
        A "nothing to compact" receipt is neither a failure nor retried: the
        message goes out uncompacted and the drive goes on. The live record is
        written when it is over, with how long it took.
        """
        line = getattr(self, "_compact_line", None)
        if line is None:
            return
        while True:
            began = time.monotonic()
            try:
                outcome = compact_if_needed(
                    harness, session_id, line, new_phase=new_phase
                )
            except TurnSizeMissing as exc:
                raise CompactionFailureError("turn_size_missing") from exc
            if outcome.status == NOT_NEEDED:
                return
            if outcome.status == "nothing_to_compact":
                # opencode 2.7.0 answers "Nothing to compact yet" when there is
                # no summarisable history: no compaction happened, and nothing
                # failed either. The message goes out uncompacted and the drive
                # goes on — no wait-for-service, no CompactionFailureError.
                live = getattr(self, "_live", None)
                if live is not None:
                    live.emit(
                        "compaction",
                        cell_seq=getattr(self, "_cell_seq", None),
                        who="opendyno",
                        status="not_needed",
                        size_before=outcome.used_before,
                        line=line,
                        new_phase=new_phase,
                        duration_ms=int((time.monotonic() - began) * 1000),
                    )
                self._progress(
                    f"PROGRESS run_label={run_label} step=self-compact "
                    f"status=nothing_to_compact line={line} "
                    f"size_before={outcome.used_before} "
                    f"attempts={outcome.attempts}"
                )
                return
            done = outcome.status == "completed"
            if done or not self._wait_for_service(
                active_cell,
                first_wait_s=0,
                session_id=session_id,
                run_label=run_label,
                phase_label=phase_label,
            ):
                break
        live = getattr(self, "_live", None)
        if live is not None:
            live.emit(
                "compaction",
                cell_seq=getattr(self, "_cell_seq", None),
                who="opendyno",
                status="done" if done else "failed",
                size_before=outcome.used_before,
                line=line,
                new_phase=new_phase,
                duration_ms=int((time.monotonic() - began) * 1000),
            )
        self._progress(
            f"PROGRESS run_label={run_label} step=self-compact "
            f"status={'compacted' if done else 'compaction_failed'} line={line} "
            f"size_before={outcome.used_before} attempts={outcome.attempts}"
            + ("" if done else f" detail={outcome.reason}")
        )
        if not done:
            raise CompactionFailureError("compaction_failed")

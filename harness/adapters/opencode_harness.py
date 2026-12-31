"""opencode harness adapter.

Wraps :class:`harness.serve_client.ServeClient` behind the harness-agnostic
contract in :mod:`harness.harness_contract` so the compaction rule never sees
opencode's message/field/error/event shapes. Everything specific to opencode
2.7.0's flat transcript (``type``, ``finish``, ``error``, ``tokens``, ``time``,
``model``, compaction messages) lives here; the rule only asks the contract
methods.

:meth:`OpencodeHarness.version_probe` and :meth:`OpencodeHarness.window_probe`
are extra: the cell-start handshake asks them.
"""

from __future__ import annotations

import math
import time
from pathlib import Path

from harness.context_budget import message_context_tokens, model_limits
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_KIND_BACKGROUND,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    SELF_REPORTED,
    CompactResult,
    Context,
    Ended,
    HarnessClient,
    HarnessStatement,
    Helper,
    SelfCompaction,
    SessionMetrics,
    SessionUsage,
    TurnSizeMissing,
)
from harness.serve_client import COMPACT_TIMEOUT_S, ServeClientError

# How long an aborted compaction may take to let go of the session.
ABORT_WAIT_S = 60.0
# opencode 2.7.0's exact failed-compaction message when there is nothing to
# summarize: a no-op, never a failure. Compared case-insensitively, exact.
_NOTHING_TO_COMPACT_MESSAGE = "nothing to compact yet"
# One cache slot for ``GET /api/model`` on a harness instance: the serve
# declares every model's window, so a poll need not refetch it per helper.
_PROVIDERS_CACHE_KEY = object()
# A helper's name is one line, never more than this many characters (D2).
HELPER_NAME_MAX = 60
# Assistant message error markers (opencode 2.7.0): an error dict whose ``type``
# is ``"aborted"`` is aborted outright; these signatures are the fallback on
# the joined error text.
_ABORTED_SIGNATURES = (
    "aborted",
    "step interrupted",
    "interrupted",
    "task cancelled",
    "tool execution aborted",
)


def _info(message) -> dict:
    return message if isinstance(message, dict) else {}


def _is_compaction(message) -> bool:
    """A compaction message that finished: the receipt ``compact()`` waits for."""
    return (
        isinstance(message, dict)
        and message.get("type") == "compaction"
        and message.get("status") == "completed"
    )


def _took_ms(message) -> int | None:
    times = message.get("time") if isinstance(message, dict) else None
    if not isinstance(times, dict):
        return None
    began, done = times.get("created"), times.get("completed")
    if isinstance(began, int) and isinstance(done, int) and done >= began:
        return done - began
    return None


def _as_int(value) -> int | None:
    return value if isinstance(value, int) else None


def _time_value(message, key: str) -> int | None:
    times = message.get("time") if isinstance(message, dict) else None
    if not isinstance(times, dict):
        return None
    return _as_int(times.get(key))


def _error_text(err) -> str:
    """The joined 2.7.0 error dict: type, message, status."""
    if not isinstance(err, dict):
        return ""
    parts = [err.get("type"), err.get("message"), err.get("status")]
    return " ".join(str(part) for part in parts if part)


def _short_name(value) -> str:
    """A helper's name: one line, cut to 60 characters, never reworded."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:HELPER_NAME_MAX]


def _model_label(value) -> str | None:
    """A model as ``providerID/modelID`` from opencode 2.7.0's model shapes.

    opencode 2.7.0 reports a model as either a string or a dict carrying
    ``id``/``modelID`` + ``providerID`` (an assistant message's ``model`` is
    ``{"id": ..., "providerID": ...}``).
    """
    if isinstance(value, str):
        return value or None
    if not isinstance(value, dict):
        return None
    model_id = value.get("modelID") or value.get("id")
    if not isinstance(model_id, str) or not model_id:
        return None
    provider_id = value.get("providerID") or value.get("provider")
    if isinstance(provider_id, str) and provider_id:
        return f"{provider_id}/{model_id}"
    return model_id


def _looks_aborted(text: str) -> bool:
    lowered = text.lower()
    return any(signature in lowered for signature in _ABORTED_SIGNATURES)


def _subagent_parts(messages) -> list[dict]:
    """The ``subagent`` tool parts in a transcript, oldest first.

    2.7.0 records a helper launch as a tool part on the parent's assistant
    message: ``name == "subagent"``, the child session id at
    ``state.metadata.sessionID`` (confirmed on the real 2.7.0 binary) and the
    task at ``state.input.description`` / ``state.input.agent``.
    """
    parts: list[dict] = []
    for message in messages or []:
        if not isinstance(message, dict) or message.get("type") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for entry in content:
            if (
                isinstance(entry, dict)
                and entry.get("type") == "tool"
                and entry.get("name") == "subagent"
            ):
                parts.append(entry)
    return parts


def _part_child_id(part: dict) -> str | None:
    state = part.get("state")
    metadata = state.get("metadata") if isinstance(state, dict) else None
    child = metadata.get("sessionID") if isinstance(metadata, dict) else None
    return child if isinstance(child, str) and child else None


def _part_input(part: dict, key: str):
    state = part.get("state")
    inputs = state.get("input") if isinstance(state, dict) else None
    return inputs.get(key) if isinstance(inputs, dict) else None


def _newest_assistant(messages) -> dict | None:
    for message in reversed(messages or []):
        if _info(message).get("type") == "assistant":
            return message
    return None


def answered_by(messages) -> str | None:
    """The model that wrote a session's newest answer, as ``provider/model``."""
    newest = _newest_assistant(messages or [])
    if newest is None:
        return None
    return _model_label(newest.get("model")) or _model_label(newest)


def _newest_used(messages) -> int | None:
    """The size of the newest finished request, or None before the first one.

    While a helper works its newest message is the one being written, and that has no
    counts yet. What stood before its latest compaction is no longer its size.
    """
    for message in reversed(messages or []):
        if _is_compaction(message):
            return None
        if _info(message).get("type") == "assistant":
            used = message_context_tokens(message)
            if used > 0:
                return used
    return None


def _newest_time(messages, key: str) -> int | None:
    for message in reversed(messages or []):
        value = _time_value(message, key)
        if value is not None:
            return value
    return None


def _newest_moved(messages) -> int | None:
    """Its last sign of life: the newest message's completion or creation."""
    for message in reversed(messages or []):
        value = _time_value(message, "completed")
        if value is None:
            value = _time_value(message, "created")
        if value is not None:
            return value
    return None


def _model_window(models, model: str) -> int | None:
    """The declared context window of ``model`` inside a ``GET /api/model`` list."""
    if not isinstance(models, list):
        return None
    provider_id, _, model_id = model.partition("/")
    for entry in models:
        if not isinstance(entry, dict):
            continue
        if entry.get("providerID") != provider_id or entry.get("modelID") != model_id:
            continue
        limit = entry.get("limit")
        if not isinstance(limit, dict):
            return None
        context = limit.get("context")
        if isinstance(context, int) and context > 0:
            return context
        return None
    return None


class OpencodeHarness:
    """The opencode harness behind the harness-agnostic contract."""

    def __init__(self, serve_client, *, model: str, version: str) -> None:
        # No network and no model_limits call here: construction is free.
        self._serve_client = serve_client
        self._model = model
        self._version = version
        # ``GET /api/model`` payload, fetched once per harness instance.
        self._providers_cache: dict[object, object] = {}

    @property
    def statement(self) -> HarnessStatement:
        return HarnessStatement(
            name="opencode",
            version=self._version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            # 2.7.0 compacts by itself at 85% of the context window.
            self_compacts_at=math.ceil(model_limits(self._model)["context"] * 0.85),
            # 2.7.0 starts helpers in their own child sessions, each a
            # background job that outlives the lead's turn; the lead is woken
            # by a synthetic result message when a helper ends.
            helpers="detached",
            helpers_at_once=None,  # no limit of its own was found
            helper_context="live",  # the child's newest assistant message tokens
            helper_view="screen",  # watchable via `opencode --server <url> --session H`
            helper_kind=HELPER_KIND_BACKGROUND,
            helper_levels=2,
            # The lead and its helpers all run the model this harness was built
            # with; no other model is allowed in the run.
            allowed_models=(self._model,),
            # opencode's session record lives in its SQLite session DB.
            session_export="database",
            # opencode's helpers are watchable via `opencode --server`.
            screen="screen",
            stop_one_helper=True,
            helper_admission="gate",  # the helpers-at-once gate
            background_job_accounting=True,
            event_stream=True,  # SSE /api/event stream
            usage_reporting="reported",
        )

    # ── contract methods ────────────────────────────────────────────────────

    def open(self, title: str) -> str:
        return self._serve_client.create_session(title=title)

    def send(self, session: str, text: str) -> None:
        self._serve_client.send_prompt(session, text)

    def state(self, session: str) -> str:
        """``busy`` | ``waiting`` | ``idle`` over the lead and its helpers.

        ``waiting``: the lead itself is idle and a helper below it still works.
        It counts as busy everywhere. ``idle`` means the whole family is quiet.
        """
        if self._serve_client.session_busy(session):
            return "busy"
        helper_ids = self._serve_client.children(session)
        if helper_ids and self._serve_client.family_busy(
            session, helper_ids=helper_ids
        ):
            return "waiting"
        return "idle"

    def abort(self, session: str) -> None:
        self._serve_client.abort(session)

    def helpers(self, session: str) -> list[Helper]:
        """Every helper at every level under ``session``, oldest first.

        Depth-first: the lead's direct children (level 1, ``parent=None``),
        each with its own children (level 2, ``parent`` the level-1 helper's
        id) before the next sibling. ``children()`` is durable past helper
        completion (2.7.0 drops the job, the transcript keeps the subagent
        tool part), so the list can be asked at any time and only grows. A
        missing or unreadable transcript yields an ``unknown`` helper, never a
        crash; a repeated id is listed once.
        """
        found: list[Helper] = []
        seen: set[str] = {session}

        def walk(parent_id: str, *, level: int) -> None:
            try:
                children = self._serve_client.children(parent_id)
            except ServeClientError:
                return
            fresh: list[str] = []
            for child in children:
                if (
                    isinstance(child, str)
                    and child
                    and child not in seen
                    and child not in fresh
                ):
                    fresh.append(child)
            if not fresh:
                return
            try:
                jobs = self._serve_client._jobs(parent_id, descendants=False)
            except ServeClientError:
                jobs = []
            by_child: dict[str, dict] = {}
            for job in jobs or ():
                if not isinstance(job, dict) or job.get("kind") != "subagent":
                    continue
                child_id = job.get("childSessionID")
                if isinstance(child_id, str) and child_id and child_id not in by_child:
                    by_child[child_id] = job
            for child_id in fresh:
                seen.add(child_id)
                found.append(
                    self._helper(
                        child_id,
                        by_child.get(child_id) or {},
                        parent=parent_id,
                        level=level,
                    )
                )
                walk(child_id, level=level + 1)

        walk(session, level=1)
        return found

    def stop_helper(self, session: str, id: str) -> None:
        """Stop ONLY this helper; the lead is told and goes on.

        FACTS caveat: cancelling a helper's job wakes the lead even with
        ``?quiet=true``. opencode's abort route is per session, so posting to
        the helper's own id leaves the lead running.
        """
        self._serve_client.abort(id)

    # ── helper translation (opencode's own shapes stay here) ────────────────

    def _shell_jobs_running(self, session_id: str) -> bool:
        """A ``kind == "shell"`` job with ``status == "running"`` under it?

        A helper that ended its turn while a background command it started is
        still running is NOT finished: the shell job under its session is live
        work. Best effort: an unreadable job list reads as none.
        """
        try:
            jobs = self._serve_client._jobs(session_id, descendants=True)
        except (ServeClientError, AttributeError):
            return False
        return any(
            isinstance(job, dict)
            and job.get("kind") == "shell"
            and job.get("status") == "running"
            for job in jobs or ()
        )

    def _helper(
        self, child_id: str, job: dict, *, parent: str | None, level: int
    ) -> Helper:
        """Translate ONE helper from its parent's subagent parts and its transcript.

        ``parent`` is the session id of whoever started this child (the lead's
        id for a level-1 helper); the returned ``Helper.parent`` is ``None``
        for the lead's direct child and the parent id below it. Every read is
        wrapped: an unreadable parent transcript falls back to the job / bare
        one start, and an unreadable child transcript yields an ``unknown``
        helper; neither ever raises.
        """
        job = job if isinstance(job, dict) else {}
        try:
            parent_messages = (
                self._serve_client.get_messages(parent) if parent else None
            )
        except ServeClientError:
            parent_messages = None
        parts: list[dict] = []
        if parent_messages is not None:
            parts = [
                part
                for part in _subagent_parts(parent_messages)
                if _part_child_id(part) == child_id
            ]
        try:
            messages = self._serve_client.get_messages(child_id)
        except ServeClientError:
            messages = None
        try:
            busy = self._serve_client.session_busy(child_id)
        except ServeClientError:
            busy = False

        latest_part = parts[-1] if parts else None
        name = (
            _short_name(_part_input(latest_part, "description"))
            if latest_part is not None
            else ""
        ) or (
            _short_name(job.get("description"))
            or _short_name(job.get("title"))
            or _short_name(job.get("agent"))
        )
        kind = (
            job.get("agent")
            or (_part_input(latest_part, "agent") if latest_part is not None else None)
            or None
        )
        # One round per subagent part the parent started for this child; an
        # unreadable parent transcript falls back to round one.
        round_no = max(1, len(parts))
        # When this round began: 2.7.0's subagent tool returns the moment the helper is
        # launched. Asked for is not begun: above the limit a helper waits for a place
        # first, and that is no work of its.
        part_started = None
        for part in reversed(parts):
            part_started = _time_value(part, "completed") or _time_value(
                part, "created"
            )
            if part_started is not None:
                break
        job_time = job.get("time") if isinstance(job.get("time"), dict) else {}
        started = (
            part_started
            if part_started is not None
            else _as_int(job_time.get("started") or job_time.get("created"))
        )
        # 2.7.0's subagent tool part completes when the tool RETURNS (at
        # launch, since helpers are always background), so it is only the last
        # resort for ``ended``; the child's own newest assistant completion is
        # the helper's real end.
        part_ended = None
        for part in reversed(parts):
            part_ended = _time_value(part, "completed")
            if part_ended is not None:
                break

        assistant = _newest_assistant(messages or []) if messages is not None else None
        err = assistant.get("error") if assistant is not None else None
        error_text = _error_text(err)
        job_status = job.get("status")

        if messages is None:
            helper_state = HELPER_UNKNOWN
        elif (
            isinstance(err, dict)
            and (err.get("type") == "aborted" or _looks_aborted(error_text))
        ) or job_status == "cancelled":
            helper_state = HELPER_ABORTED
        elif error_text or job_status == "error":
            helper_state = HELPER_ERROR
        elif busy or job_status == "running" or self._shell_jobs_running(child_id):
            helper_state = HELPER_WORKING
        elif assistant is not None and assistant.get("finish"):
            helper_state = HELPER_FINISHED
        elif assistant is not None:
            # No finish and no error: it has not gone idle yet.
            helper_state = HELPER_WORKING
        else:
            helper_state = HELPER_UNKNOWN

        used = _newest_used(messages)
        moved = _newest_moved(messages) if messages is not None else None
        if helper_state == HELPER_WORKING:
            ended = None
        else:
            ended = (
                _newest_time(messages or [], "completed")
                if messages is not None
                else None
            )
            if ended is None:
                ended = part_ended
        error = error_text or None
        model = answered_by(messages)
        # A helper's size is its OWN model's context window; a helper that runs
        # the lead's model (or whose model is unknown) keeps the lead's window.
        if isinstance(model, str) and model and model != self._model:
            try:
                size = self._context_window_for(model)
            except Exception:  # noqa: BLE001 - unknown limits stay None, never a crash
                size = None
        else:
            try:
                size = model_limits(self._model)["context"]
            except Exception:  # noqa: BLE001 - unknown limits stay None, never a crash
                size = None
        return Helper(
            id=child_id,
            round=round_no,
            parent=None if level <= 1 else parent,
            name=name,
            kind=kind,
            state=helper_state,
            started=started,
            ended=ended,
            used=used,
            size=size,
            moved=moved,
            error=error,
            level=level,
            model=model,
        )

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """The compactions opencode made by itself, read from its transcript.

        A 2.7.0 transcript records every compaction as its own ``compaction``
        message carrying ``reason`` ("auto" for its own, "manual" for one
        asked through ``compact``) and lifecycle ``status``. The size before it
        is the newest assistant message's tokens (any compaction resets it).
        An unreadable transcript raises: a count must never go down.
        """
        messages = self._serve_client.get_messages(session)
        found: list[SelfCompaction] = []
        size = None
        for message in messages:
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            if kind == "compaction":
                if (
                    message.get("reason") == "auto"
                    and message.get("status") == "completed"
                ):
                    found.append(SelfCompaction(size, _took_ms(message)))
                size = None
            elif kind == "assistant":
                size = message_context_tokens(message) or size
        return found

    def ended(self, session: str) -> Ended:
        """Classify the newest assistant message: finished / error / aborted."""
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Ended("error", "transcript read failed")
        if not messages:
            return Ended("error", "transcript read failed")
        assistant = _newest_assistant(messages)
        if assistant is None:
            return Ended("finished")
        err = assistant.get("error")
        if isinstance(err, dict):
            text = _error_text(err)
            if err.get("type") == "aborted" or _looks_aborted(text):
                return Ended("aborted", text)
            return Ended("error", text)
        return Ended("finished")

    def context(self, session: str) -> Context:
        """Tokens of the newest assistant message since the latest compaction.

        Read back from the end to the latest compaction. An assistant message
        that was aborted or failed states no size, so the one before it stands.
        Nothing between here and the latest compaction means unknown, never an
        old number.
        """
        size = model_limits(self._model)["context"]
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Context(None, size)
        for message in reversed(messages):
            if _is_compaction(message):
                break
            if not isinstance(message, dict) or message.get("type") != "assistant":
                continue
            used = message_context_tokens(message)
            if used > 0:
                return Context(used, size)
            if message.get("finish") and not message.get("error"):
                raise TurnSizeMissing(
                    "opencode finished a turn without its token counts"
                )
        return Context(None, size)

    def compact(self, session: str) -> CompactResult:
        """ONE compaction attempt. The session is idle again whatever comes of it.

        opencode 2.7.0 runs compaction asynchronously: the POST returns at once
        and the outcome lands in the transcript as a ``compaction`` message.
        This polls for the newest one up to COMPACT_TIMEOUT_S. A completed
        receipt is ours only when it carries BOTH ``status == "completed"`` AND
        ``reason == "manual"``; a completed ``reason == "auto"`` message is
        opencode's own background compaction, not our result, so we keep
        waiting. A ``status == "failed"`` message whose error text is exactly
        ``"Nothing to compact yet"`` (case-insensitive) is a no-op and returns
        ``nothing_to_compact``, never a failure; any other failed message is
        reported with its own error text, verbatim.
        A POST failure or a timeout is aborted here so the session goes quiet.
        """
        used_before = self.context(session).used
        try:
            before = len(self._serve_client.get_messages(session))
        except ServeClientError:
            before = 0
        try:
            self._serve_client.compact(session)
        except ServeClientError as exc:
            return self._compact_failed(session, str(exc), used_before)
        deadline = time.monotonic() + COMPACT_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(0.5)
            try:
                messages = self._serve_client.get_messages(session)
            except ServeClientError:
                continue
            tail = [
                m
                for m in messages[before:]
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            if tail:
                newest = tail[-1]
                status = newest.get("status")
                if status == "completed" and newest.get("reason") == "manual":
                    return CompactResult("completed", "", used_before)
                if status == "failed":
                    err = newest.get("error")
                    message = err.get("message") if isinstance(err, dict) else None
                    if (
                        isinstance(message, str)
                        and message.lower() == _NOTHING_TO_COMPACT_MESSAGE
                    ):
                        return CompactResult(
                            "nothing_to_compact", "nothing to compact", used_before
                        )
                    reason = message or "compaction failed"
                    return CompactResult("failed", reason, used_before)
        return self._compact_failed(
            session,
            f"compaction timed out after {COMPACT_TIMEOUT_S:.0f} s",
            used_before,
        )

    def _compact_failed(
        self, session: str, reason: str, used_before: int | None
    ) -> CompactResult:
        try:
            self._serve_client.abort(session)
        except ServeClientError as abort_exc:
            return CompactResult(
                "failed",
                f"{reason}; the abort failed too: {abort_exc}",
                used_before,
            )
        if not self._serve_client.wait_idle(session, timeout_s=ABORT_WAIT_S):
            reason += f"; still busy {ABORT_WAIT_S:.0f} s after the abort"
        return CompactResult("failed", reason, used_before)

    # ── billing / live-drive passthroughs (contract metadata) ───────────────

    def client(self) -> HarnessClient | None:
        """The drive client this adapter owns, or None when there is none."""
        return self._serve_client

    def screen(self) -> str:
        """opencode's helpers are watchable via ``opencode --server``: a screen."""
        return "screen"

    def transcript(self, session: str) -> list:
        """Raw messages for ``session``; empty when there is no client."""
        if self._serve_client is None:
            return []
        return self._serve_client.get_messages(session)

    def session_record_path(self) -> Path | None:
        """opencode bills from the exported DB, not a per-session JSONL."""
        return None

    def usage(self, session: str) -> SessionUsage:
        """LEAD-ONLY cumulative usage, read from the client's metrics."""
        metrics = self._metrics_or_none(session)
        if metrics is None:
            return SessionUsage()
        return SessionUsage(
            input=metrics.get("input_tokens"),
            output=metrics.get("output_tokens"),
            reasoning=metrics.get("reasoning_tokens"),
            cache_read=metrics.get("cache_read_tokens"),
            cache_write=metrics.get("cache_write_tokens"),
            turns=metrics.get("turns"),
            cost=None,
            model=None,
        )

    def session_metrics(self, session: str) -> SessionMetrics:
        """LEAD-ONLY current/delta metrics; for opencode mirrors ``usage``."""
        metrics = self._metrics_or_none(session)
        if metrics is None:
            return SessionMetrics()
        return SessionMetrics(
            input=metrics.get("input_tokens"),
            output=metrics.get("output_tokens"),
            reasoning=metrics.get("reasoning_tokens"),
            cache_read=metrics.get("cache_read_tokens"),
            cache_write=metrics.get("cache_write_tokens"),
            turns=metrics.get("turns"),
            cost=None,
            model=None,
        )

    def _metrics_or_none(self, session: str) -> dict | None:
        if self._serve_client is None:
            return None
        try:
            return self._serve_client.metrics(session)
        except ServeClientError:
            return None

    # ── the two probes of the cell-start handshake (opencode's own routes) ──

    def version_probe(self) -> str | None:
        """The running serve's version from ``GET /api/info``, or None."""
        try:
            payload = self._serve_client.health()
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        version = payload.get("version") if isinstance(payload, dict) else None
        return version if isinstance(version, str) and version else None

    def window_probe(self) -> int | None:
        """The served model's declared context window from ``GET /api/model``."""
        try:
            models = self._serve_client.providers()
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        return _model_window(models, self._model)

    def _context_window_for(self, model: str) -> int | None:
        """Any served model's declared context window from ``GET /api/model``.

        The static worker registry only knows the lead's model; the running
        serve declares every model it serves in its model list. The payload is
        cached on the instance so one poll's helpers share it.
        """
        if _PROVIDERS_CACHE_KEY in self._providers_cache:
            models = self._providers_cache[_PROVIDERS_CACHE_KEY]
        else:
            try:
                models = self._serve_client.providers()
            except Exception:  # noqa: BLE001 - probe failure is None, never a crash
                return None
            self._providers_cache[_PROVIDERS_CACHE_KEY] = models
        return _model_window(models, model)


__all__ = ["OpencodeHarness"]

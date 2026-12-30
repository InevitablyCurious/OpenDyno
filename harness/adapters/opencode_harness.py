"""opencode harness adapter.

Wraps :class:`harness.serve_client.ServeClient` behind the harness-agnostic
contract in :mod:`harness.harness_contract` so the compaction rule never sees
opencode's message/field/error/event shapes. Everything specific to opencode's
transcript (``info.role``, ``info.summary``, ``info.error.name``, ``tokens``)
lives here; the rule only asks the contract methods.

:meth:`OpencodeHarness.version_probe` and :meth:`OpencodeHarness.window_probe`
are extra: the cell-start handshake asks them.
"""

from __future__ import annotations

from harness.context_budget import (
    context_limit_tokens,
    message_context_tokens,
    model_limits,
)
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_KIND_LEAD_WAITS,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    SELF_REPORTED,
    CompactResult,
    Context,
    Ended,
    HarnessStatement,
    Helper,
    SelfCompaction,
    TurnSizeMissing,
)
from harness.serve_client import ServeClientError

# How long an aborted compaction may take to let go of the session.
ABORT_WAIT_S = 60.0
# One cache slot for ``GET /config/providers`` on a harness instance: the serve
# config declares every model's window, so a poll need not refetch it per helper.
_PROVIDERS_CACHE_KEY = object()
# A helper's name is one line, never more than this many characters (D2).
HELPER_NAME_MAX = 60
# Sub-agent task part / message error markers (opencode 1.18.20, RESEARCH-HELPERS
# C1 and D5): how "Task cancelled" differs from "Subagent failed".
_ABORTED_SIGNATURES = (
    "task cancelled",
    "tool execution aborted",
    "interrupted",
    "messageabortederror",
)


def _info(message) -> dict:
    info = message.get("info") if isinstance(message, dict) else None
    return info if isinstance(info, dict) else {}


def _is_compaction(info: dict) -> bool:
    """A summary that was finished: the same receipt ``summarize`` asks for."""
    return (
        info.get("summary") is True
        and bool(info.get("finish"))
        and not info.get("error")
    )


def _took_ms(info: dict) -> int | None:
    time = info.get("time") if isinstance(info.get("time"), dict) else {}
    began, done = time.get("created"), time.get("completed")
    if isinstance(began, int) and isinstance(done, int) and done >= began:
        return done - began
    return None


def _as_int(value) -> int | None:
    return value if isinstance(value, int) else None


def _time_value(info: dict, key: str) -> int | None:
    time = info.get("time")
    if not isinstance(time, dict):
        return None
    return _as_int(time.get(key))


def _error_text(err) -> str:
    """The same join ``ended()`` reports: name, type, code, message."""
    if not isinstance(err, dict):
        return ""
    name = err.get("name")
    data = err.get("data")
    if not isinstance(data, dict):
        data = {}
    parts = [
        name,
        data.get("type"),
        data.get("code"),
        data.get("message") or err.get("message"),
    ]
    return " ".join(str(part) for part in parts if part)


def _short_name(value) -> str:
    """A helper's name: one line, cut to 60 characters, never reworded."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:HELPER_NAME_MAX]


def _model_label(value) -> str | None:
    """A model as ``providerID/modelID`` from opencode's model shapes.

    opencode 1.18.20 reports a model as either a string or a dict carrying
    ``modelID`` + ``providerID`` (task part metadata and assistant message
    info both use the dict; ``metadata.model`` is
    ``{"modelID": ..., "providerID": ...}``).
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


def _child_entries(children) -> list[tuple[str, dict]]:
    """``(id, child)`` for each child the serve listed.

    ``ServeClient.children()`` returns the child ids; the route itself answers
    with the child session objects (``id``, ``title``, ``agent``,
    ``parentID``, ``time``). Either shape is taken, so a client handing back
    the full object keeps the child's own title, agent and creation time.
    """
    entries: list[tuple[str, dict]] = []
    for item in children or ():
        if isinstance(item, dict):
            child_id, meta = item.get("id"), item
        elif isinstance(item, str):
            child_id, meta = item, {}
        else:
            continue
        if isinstance(child_id, str) and child_id:
            entries.append((child_id, meta))
    return entries


def _newest_assistant(messages) -> dict | None:
    for message in reversed(messages or []):
        if _info(message).get("role") == "assistant":
            return message
    return None


def _newest_step_finish_total(messages) -> int | None:
    """The newest request's ``step-finish.tokens.total`` (never a sum)."""
    for message in reversed(messages or []):
        if not isinstance(message, dict):
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        for part in reversed(parts):
            if not isinstance(part, dict) or part.get("type") != "step-finish":
                continue
            tokens = part.get("tokens")
            if not isinstance(tokens, dict):
                continue
            total = tokens.get("total")
            if isinstance(total, int) and total > 0:
                return total
    return None


def _newest_time(messages, key: str) -> int | None:
    for message in reversed(messages or []):
        value = _time_value(_info(message), key)
        if value is not None:
            return value
    return None


def _newest_moved(messages) -> int | None:
    """Its last sign of life: the newest message's completion or creation."""
    for message in reversed(messages or []):
        info = _info(message)
        value = _time_value(info, "completed")
        if value is None:
            value = _time_value(info, "created")
        if value is not None:
            return value
    return None


class OpencodeHarness:
    """The opencode harness behind the harness-agnostic contract."""

    def __init__(self, serve_client, *, model: str, version: str) -> None:
        # No network and no model_limits call here: construction is free.
        self._serve_client = serve_client
        self._model = model
        self._version = version
        # ``/config/providers`` payload, fetched once per harness instance.
        self._providers_cache: dict[object, object] = {}

    @property
    def statement(self) -> HarnessStatement:
        return HarnessStatement(
            name="opencode",
            version=self._version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            self_compacts_at=context_limit_tokens(self._model),
            # 1.18.20's lead stays busy until every helper it started ends
            # (RESEARCH-HELPERS D5, opencode 1.18.20 column).
            helpers="joined",
            helpers_at_once=None,  # no limit of its own was found
            helper_context="live",  # step-finish.tokens.total per request
            helper_view="screen",  # watchable via `opencode attach --session H`
            # 1.18.20 config keeps subagent_depth at 1: a helper asking for a
            # helper is refused ("Subagent depth limit reached").
            helper_kind=HELPER_KIND_LEAD_WAITS,
            helper_levels=1,
            # The lead and its helpers all run the model this harness was built
            # with; no other model is allowed in the run.
            allowed_models=(self._model,),
        )

    # ── contract methods ────────────────────────────────────────────────────

    def open(self, title: str) -> str:
        return self._serve_client.create_session(title=title)

    def send(self, session: str, text: str) -> None:
        self._serve_client.send_prompt(session, text)

    def state(self, session: str) -> str:
        """``busy`` | ``waiting`` | ``idle`` over the lead and its helpers.

        ``waiting``: the lead itself is idle and a helper below it still works
        (or retries). It counts as busy everywhere. ``idle`` means the whole
        family is quiet.
        """
        if self._serve_client.session_busy(session):
            return "busy"
        entries = _child_entries(self._serve_client.children(session))
        helper_ids = [child_id for child_id, _ in entries]
        if helper_ids and self._serve_client.family_busy(
            session, helper_ids=helper_ids
        ):
            return "waiting"
        return "idle"

    def abort(self, session: str) -> None:
        self._serve_client.abort(session)

    def helpers(self, session: str) -> list[Helper]:
        """The lead's helpers, oldest first, from children + its task parts.

        The list can be asked at any time and only grows. ``children`` gives
        the helper ids; the lead's own ``task`` tool parts carry the task's
        name, kind, start and round; each helper's own transcript carries its
        live state, newest request's tokens and last sign of life. A missing
        or unreadable child transcript yields an ``unknown`` helper, never a
        crash.
        """
        entries = _child_entries(self._serve_client.children(session))
        if not entries:
            return []
        try:
            lead_messages = self._serve_client.get_messages(session)
        except ServeClientError:
            lead_messages = []
        tasks = self._task_parts_by_child(lead_messages)
        return [
            self._helper(child_id, meta, tasks.get(child_id, []))
            for child_id, meta in entries
        ]

    def stop_helper(self, session: str, id: str) -> None:
        """Stop ONLY this helper; the lead is told and goes on.

        opencode's abort route is per session, so posting to the helper's own
        id leaves the lead running.
        """
        self._serve_client.abort(id)

    # ── helper translation (opencode's own shapes stay here) ────────────────

    @staticmethod
    def _task_parts_by_child(messages) -> dict[str, list[dict]]:
        """Per helper id, the lead's ``task`` tool parts that point at it.

        A helper's id rides in the tool part's ``state.metadata.sessionId``
        (or the ``task_id`` input when the same helper gets work again). The
        list keeps the lead's order, so its length is the helper's round.
        """
        found: dict[str, list[dict]] = {}
        for message in messages or []:
            if not isinstance(message, dict):
                continue
            parts = message.get("parts")
            if not isinstance(parts, list):
                continue
            for part in parts:
                if (
                    not isinstance(part, dict)
                    or part.get("type") != "tool"
                    or part.get("tool") != "task"
                ):
                    continue
                part_state = part.get("state")
                if not isinstance(part_state, dict):
                    continue
                metadata = part_state.get("metadata")
                if not isinstance(metadata, dict):
                    metadata = {}
                inputs = part_state.get("input")
                if not isinstance(inputs, dict):
                    inputs = {}
                child_id = metadata.get("sessionId") or metadata.get("sessionID")
                if not isinstance(child_id, str) or not child_id:
                    child_id = inputs.get("task_id")
                if isinstance(child_id, str) and child_id:
                    found.setdefault(child_id, []).append(part)
        return found

    def _helper(
        self,
        child_id: str,
        meta: dict,
        task_parts: list[dict],
    ) -> Helper:
        latest = task_parts[-1] if task_parts else {}
        part_state = (
            latest.get("state") if isinstance(latest.get("state"), dict) else {}
        )
        inputs = (
            part_state.get("input") if isinstance(part_state.get("input"), dict) else {}
        )
        timing = (
            part_state.get("time") if isinstance(part_state.get("time"), dict) else {}
        )
        child_time = meta.get("time") if isinstance(meta.get("time"), dict) else {}
        task_error = part_state.get("error")
        if not isinstance(task_error, str) or not task_error:
            task_error = None
        task_status = part_state.get("status")

        name = _short_name(inputs.get("description")) or _short_name(meta.get("title"))
        kind = inputs.get("subagent_type") or meta.get("agent") or None
        # One helper can get work a second time (task_id reuse): each task part
        # the lead wrote for it is one round.
        round_no = max(1, len(task_parts))
        started = _as_int(child_time.get("created"))
        if started is None:
            started = _as_int(timing.get("start"))

        try:
            messages = self._serve_client.get_messages(child_id)
        except ServeClientError:
            messages = None
        try:
            busy = self._serve_client.session_busy(child_id)
        except ServeClientError:
            busy = False

        assistant = _newest_assistant(messages) if messages is not None else None
        info = _info(assistant) if assistant is not None else {}
        err = info.get("error")
        error_text = _error_text(err)
        err_name = err.get("name") if isinstance(err, dict) else None

        if messages is None:
            helper_state = HELPER_UNKNOWN
        elif (
            err_name == "MessageAbortedError"
            or (error_text and _looks_aborted(error_text))
            or (task_error is not None and _looks_aborted(task_error))
        ):
            helper_state = HELPER_ABORTED
        elif error_text or task_error is not None:
            helper_state = HELPER_ERROR
        elif busy or task_status == "running":
            helper_state = HELPER_WORKING
        elif assistant is not None and info.get("finish"):
            helper_state = HELPER_FINISHED
        elif assistant is not None:
            # No finish and no error: it has not gone idle yet.
            helper_state = HELPER_WORKING
        else:
            helper_state = HELPER_UNKNOWN

        used = _newest_step_finish_total(messages) if messages is not None else None
        if used is None and assistant is not None:
            used = message_context_tokens(assistant) or None
        moved = _newest_moved(messages)
        ended = (
            None
            if helper_state == HELPER_WORKING
            else _newest_time(messages, "completed")
        )
        error = error_text or task_error or None
        # The model that answered the helper's newest request: the latest task
        # part's metadata.model first (C1 step 3), else the newest assistant
        # message's info.modelID/providerID (or info.model).
        part_metadata = (
            part_state.get("metadata")
            if isinstance(part_state.get("metadata"), dict)
            else {}
        )
        model = _model_label(part_metadata.get("model"))
        if model is None and assistant is not None:
            model = _model_label(info) or _model_label(info.get("model"))
        # A helper's size is its OWN model's context window; a helper that runs
        # the lead's model (or whose model is unknown) keeps the lead's window.
        if isinstance(model, str) and model and model != self._model:
            try:
                window = self._context_window_for(model)
            except Exception:  # noqa: BLE001 - unknown limits stay None, never a crash
                window = None
        else:
            try:
                window = model_limits(self._model)["context"]
            except Exception:  # noqa: BLE001 - unknown limits stay None, never a crash
                window = None
        return Helper(
            id=child_id,
            round=round_no,
            parent=None,  # depth 1 only: helpers of the lead
            name=name,
            kind=kind,
            state=helper_state,
            started=started,
            ended=ended,
            used=used,
            size=window,
            moved=moved,
            error=error,
            level=1,  # 1.18.20 is depth 1 only: helpers are the lead's direct children
            model=model,
        )

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """The compactions opencode made by itself, read from its transcript.

        opencode marks every compaction with a user message whose ``compaction``
        part says ``auto``: true for its own, false for one asked through
        ``/summarize``. The summary answering it carries the clock times. An
        unreadable transcript raises: a count must never go down.
        """
        messages = self._serve_client.get_messages(session)
        found: list[SelfCompaction] = []
        size = None
        own = False
        for message in messages:
            info = _info(message)
            if info.get("role") == "user":
                own = any(
                    part.get("type") == "compaction" and part.get("auto") is True
                    for part in message.get("parts") or []
                    if isinstance(part, dict)
                )
            elif _is_compaction(info):
                if own:
                    found.append(SelfCompaction(size, _took_ms(info)))
                own, size = False, None
            elif info.get("role") == "assistant" and info.get("summary") is not True:
                size = message_context_tokens(message) or size
        return found

    def ended(self, session: str) -> Ended:
        """Classify the newest transcript message: finished / error / aborted."""
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Ended("error", "transcript read failed")
        if not messages:
            return Ended("error", "transcript read failed")
        newest = messages[-1]
        info = newest.get("info") if isinstance(newest, dict) else None
        if not isinstance(info, dict):
            info = {}
        err = info.get("error")
        if isinstance(err, dict):
            name = err.get("name")
            data = err.get("data")
            if not isinstance(data, dict):
                data = {}
            parts = [
                name,
                data.get("type"),
                data.get("code"),
                data.get("message") or err.get("message"),
            ]
            text = " ".join(str(part) for part in parts if part)
            if name == "MessageAbortedError":
                return Ended("aborted", text)
            return Ended("error", text)
        # idle, no error: a turn with a finish (or no finish at all) is over
        return Ended("finished")

    def context(self, session: str) -> Context:
        """Prompt plus output of the newest completed request in the session.

        Read back from the end to the latest compaction. A request that was
        aborted or failed states no size, so the one before it stands. Nothing
        between here and the latest compaction means unknown, never an old number.
        """
        size = model_limits(self._model)["context"]
        try:
            messages = self._serve_client.get_messages(session)
        except ServeClientError:
            return Context(None, size)
        for message in reversed(messages):
            info = _info(message)
            if _is_compaction(info):
                break
            if info.get("role") != "assistant" or info.get("summary") is True:
                continue
            used = message_context_tokens(message)
            if used > 0:
                return Context(used, size)
            if info.get("finish") and not info.get("error"):
                raise TurnSizeMissing(
                    "opencode finished a turn without its token counts"
                )
        return Context(None, size)

    def compact(self, session: str) -> CompactResult:
        """ONE summarize attempt. The session is idle again whatever comes of it.

        opencode goes on retrying a compaction that never answered, and a second
        request would join that same loop. So a failed one is aborted here.
        """
        used_before = self.context(session).used
        provider_id, _, model_id = self._model.partition("/")
        try:
            self._serve_client.summarize(
                session, provider_id=provider_id, model_id=model_id, auto=False
            )
        except ServeClientError as exc:
            reason = str(exc)
            try:
                self._serve_client.abort(session)
                if not self._serve_client.wait_idle(session, timeout_s=ABORT_WAIT_S):
                    reason += f"; still busy {ABORT_WAIT_S:.0f} s after the abort"
            except ServeClientError as abort_exc:
                reason += f"; the abort failed too: {abort_exc}"
            return CompactResult("failed", reason, used_before)
        return CompactResult("completed", "", used_before)

    # ── the two probes of the cell-start handshake (opencode's own routes) ──

    def version_probe(self) -> str | None:
        """The running serve's version from ``GET /global/health``, or None."""
        try:
            version = self._serve_client.health().get("version")
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        return version if isinstance(version, str) and version else None

    def window_probe(self) -> int | None:
        """The served model's declared context window from ``/config/providers``."""
        try:
            payload = self._serve_client.providers()
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None
        if not isinstance(payload, dict):
            return None
        providers = payload.get("providers")
        if not isinstance(providers, list):
            return None
        provider_id, _, model_id = self._model.partition("/")
        for item in providers:
            if not isinstance(item, dict) or item.get("id") != provider_id:
                continue
            models = item.get("models")
            if not isinstance(models, dict):
                return None
            entry = models.get(model_id)
            if not isinstance(entry, dict):
                return None
            limit = entry.get("limit")
            if not isinstance(limit, dict):
                return None
            context = limit.get("context")
            if isinstance(context, int) and context > 0:
                return context
            return None
        return None

    def _context_window_for(self, model: str) -> int | None:
        """Any served model's declared context window from ``/config/providers``.

        The static worker registry only knows the lead's model; the running
        serve declares every model it serves in its provider config. The
        payload is cached on the instance so one poll's helpers share it.
        """
        if _PROVIDERS_CACHE_KEY in self._providers_cache:
            payload = self._providers_cache[_PROVIDERS_CACHE_KEY]
        else:
            try:
                payload = self._serve_client.providers()
            except Exception:  # noqa: BLE001 - probe failure is None, never a crash
                return None
            self._providers_cache[_PROVIDERS_CACHE_KEY] = payload
        if not isinstance(payload, dict):
            return None
        providers = payload.get("providers")
        if not isinstance(providers, list):
            return None
        provider_id, _, model_id = model.partition("/")
        for item in providers:
            if not isinstance(item, dict) or item.get("id") != provider_id:
                continue
            models = item.get("models")
            if not isinstance(models, dict):
                return None
            entry = models.get(model_id)
            if not isinstance(entry, dict):
                return None
            limit = entry.get("limit")
            if not isinstance(limit, dict):
                return None
            context = limit.get("context")
            if isinstance(context, int) and context > 0:
                return context
            return None
        return None


__all__ = ["OpencodeHarness"]

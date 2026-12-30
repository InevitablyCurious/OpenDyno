"""HTTP client for driving scoring cells through a running ``opencode serve``.

This module talks to an ``opencode serve`` instance via its HTTP API using ONLY
the standard-library ``urllib`` package (consistent with the rest of the
harness, which uses stdlib urllib exclusively -- no requests/httpx). It lets
the harness enqueue a prompt asynchronously, wait for the session to go idle,
and pull the resulting transcript metrics.

Empirically validated against opencode 1.18.10 (serve at host:port):

- ``POST {base}/session`` body ``{}`` -> 201 ``{"id": "ses_...", ...}``.
  (create_session parses ``id`` from the returned JSON.)
- ``POST {base}/session/{sid}/prompt_async`` body
  ``{"parts":[{"type":"text","text":"<prompt>"}]}`` -> 204. The prompt is
  enqueued and the call returns immediately.
- ``GET {base}/session/status`` -> ``{}`` when idle, or
  ``{"<sid>":{"type":"busy"}}`` while that session is generating. A session
  drops out of the map when it goes idle. This is the completion signal.
- ``GET {base}/session/{sid}/message`` -> a JSON list of message objects, each
  with ``info`` (role, tokens{input,output,reasoning,total,cache}, finish,
  cost, time{created,completed}) and ``parts`` (a list of parts, each with a
  ``type`` of "text" | "reasoning" | "step-start" | "step-finish" | "tool" |
  "error" | ...; a step-finish part carries ``reason`` e.g. "stop" plus
  ``tokens`` and ``cost``).
- ``GET {base}/session/{sid}`` -> the session object with tokens/cost/time.
- ``GET {base}/event`` -> server-sent events; ``message.part.delta``
  (``properties.sessionID``, ``partID``, ``field``, ``delta``) carries every
  streamed token, including thinking the stored transcript does not show until
  its block ends (observed on 1.18.10, 2026-09-24; :class:`DeltaCounter`).

WO LI-13 SPLIT: the transport/classification primitives (HTTP helpers, the
transient-read retry, transcript metrics, anomaly classification) live in
``harness/serve_transport.py``; the loop-kill marker contract lives in
``harness/loop_kill_marker.py``. Both are EXPLICITLY re-exported below, so
every public name still resolves from ``harness.serve_client``. The field
semantics for ``extract_transcript_metrics`` and the transport-anomaly
terminal mapping are documented in ``harness/serve_transport.py``'s module
docstring.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.parse

# The remaining code does not call urllib.request directly, but the unit tests
# reach ``sc.urllib.request`` to patch ``urlopen`` (the transport-error wrap
# seam), so the submodule is imported explicitly rather than left to ride in
# transitively on serve_transport's import.
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

# ── EXPLICIT RE-EXPORTS (never ``import *``) ────────────────────────────────
# Every externally-imported name is listed individually so nothing silently
# drops. THE MONKEYPATCH SEAM: ``tests/test_serve_http.py`` patches
# ``harness.serve_client._http_json`` / ``._http_status`` BY STRING, and the
# ``ServeClient`` method bodies below resolve those names as BARE GLOBALS in
# THIS module's namespace at call time — which is exactly why ``ServeClient``
# stays defined here and why these two bindings are imported here rather than
# referenced through ``serve_transport.`` at the call sites.

# WAIT-LEVEL SIGNAL for the compactions-before-grade rule: two COMPLETED
# compactions land before the single grade that would close the round. The
# literal is deliberately the same string the runner uses as its terminal reason
# (``harness/adapters/challenge/runner.py`` COMPACTIONS_BEFORE_GRADE) -- the wait
# SIGNALS, the serve drive MAPS it onto the turn result, the runner DECIDES the
# verdict. Nothing is imported from the runner (that would be a cycle): the two
# constants agree by name, not by reference.
COMPACTIONS_BEFORE_GRADE_WAIT_REASON = "compactions_before_grade"
WORKER_DIED = "worker_died"
from harness.loop_kill_marker import (
    LOOP_KILL_WAIT_REASON,
    loop_kill_marker_name,
    read_any_loop_kill_marker,
    read_loop_kill_marker,
)
from harness.serve_transport import (
    LOOP_GUARD_SIGNATURES,
    REASON_LOOP_GUARD,
    REASON_MODEL_SILENT,
    REASON_PROVIDER_UNAVAILABLE,
    REASON_RELAY_STREAM_INCOMPLETE,
    REASON_STREAM_FINALIZE_TIMEOUT,
    REASON_STREAM_INCOMPLETE,
    RECOVERABLE_STREAM_DEATH_REASONS,
    STREAM_DEATH_SIGNATURES,
    TERMINAL_GUARD_ABORT,
    TERMINAL_TRANSPORT_ERROR,
    ServeClientError,
    _as_list,
    _http_json,
    _http_status,
    _retry_read,
    build_prompt_body,
    classify_step_finish_reason,
    classify_transport_anomaly,
    extract_transcript_metrics,
    is_service_refusal,
    parse_busy_status,
    set_read_retry_observer,
)

# Compaction blocks: ``/summarize`` returns only once the rewrite is done, and a
# model summarization can take minutes.
# It bounds ONE blocking summarize; it is not, and must never become, a run bound.
SUMMARIZE_TIMEOUT_S = 1200.0


def progress_token_of(messages: list) -> tuple[int, int]:
    """``(messages, parts)`` for an already-read message list."""
    parts = 0
    for msg in messages:
        if isinstance(msg, dict):
            parts += len(_as_list(msg.get("parts")))
    return (len(messages), parts)


def tool_call_running(messages: list) -> bool:
    """Is a tool call in flight in the newest assistant message?

    A tool part's ``state.status`` is pending/running until it returns. This
    is what tells a wedged command (the stall bound's reason to exist) apart
    from a model server that sent nothing at all.
    """
    for msg in reversed(messages):
        if (
            not isinstance(msg, dict)
            or (msg.get("info") or {}).get("role") != "assistant"
        ):
            continue
        return any(
            isinstance(part, dict)
            and part.get("type") == "tool"
            and ((part.get("state") or {}).get("status") in ("pending", "running"))
            for part in _as_list(msg.get("parts"))
        )
    return False


class DeltaCounter:
    """Counts the family's streamed deltas on the serve's ``GET /event`` stream.

    The stored transcript does not move while the model thinks: a reasoning
    part is created with empty text and its text lands only when the block
    completes. Measured 2026-09-24 (run 1790258326, ~225k context): the
    part read back with 0 chars for minutes of live streaming, so
    ``(messages, parts)`` sat still through 10 minutes of generation and the
    stall bound killed a thinking model mid-sentence. The serve publishes every
    streamed token as a ``message.part.delta`` event; counting this session's
    makes generation progress, while a wedged tool call or a silent model
    still counts nothing.

    FAMILY DELTAS, LEAD-ONLY COMPACTIONS. ``session_id`` is the LEAD and
    ``extra_session_ids`` are its helpers. A helper's streamed tokens are
    signs of life of the family, so ``count()`` counts the lead AND every
    helper (a lead that waits for a helper moves nothing of its own). But
    ``session.compacted`` is a fact about the session that compacts itself:
    ``compacted_count()`` counts ONLY ``self._session_id`` (the lead), never a
    helper's, because the two-self-compactions-before-grade rule is the
    lead's.

    It also counts the lead's ``session.compacted`` events, kept in a SEPARATE
    field: a compaction is a fact observed on the same stream, while
    ``count()`` is token progress the stall bound reads as liveness. Folding the
    two would make a compaction look like a streamed token.

    The stream is opened in the constructor and fails loud (ServeClientError):
    without it every long thought would read as a stall again. After that a
    daemon thread reads it, reconnecting after a read timeout (a quiet stream,
    e.g. a long prefill) or a drop. ``close()`` only signals: the reader closes
    its own response at its next line or read timeout, because closing it from
    another thread races http.client's readline.
    """

    def __init__(
        self,
        url: str,
        session_id: str,
        *,
        extra_session_ids: frozenset[str] = frozenset(),
        read_timeout_s: float = 30.0,
    ) -> None:
        self._url = url
        self._session_id = session_id
        self._extra_session_ids = frozenset(extra_session_ids) - {session_id}
        self._read_timeout_s = read_timeout_s
        self._count = 0
        self._compacted = 0
        self._stop = threading.Event()
        first = self._open()
        self._thread = threading.Thread(
            target=self._run, args=(first,), name="serve-delta-counter", daemon=True
        )
        self._thread.start()

    def count(self) -> int:
        return self._count

    def compacted_count(self) -> int:
        """The LEAD's ``session.compacted`` events seen on the stream."""
        return self._compacted

    def close(self) -> None:
        self._stop.set()

    def _open(self) -> Any:
        try:
            return urllib.request.urlopen(self._url, timeout=self._read_timeout_s)
        except (OSError, http.client.HTTPException) as exc:
            raise ServeClientError(f"GET {self._url}: {exc}") from exc

    def _run(self, first: Any) -> None:
        resp = first
        while not self._stop.is_set():
            try:
                if resp is None:
                    resp = self._open()
                with resp:
                    for raw in resp:
                        if self._stop.is_set():
                            return
                        self._take(raw)
            except (ServeClientError, OSError, http.client.HTTPException, ValueError):
                pass
            resp = None
            # Reconnect after a timeout or a drop; stop promptly when closed.
            if self._stop.wait(1.0):
                return

    def _take(self, raw: bytes) -> None:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            return
        try:
            event = json.loads(line[len("data:") :])
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        properties = event.get("properties") or {}
        sid = properties.get("sessionID")
        if not isinstance(sid, str):
            return
        event_type = event.get("type")
        if sid == self._session_id:
            if event_type == "message.part.delta":
                self._count += 1
            elif event_type == "session.compacted":
                # Compaction counting stays with the LEAD: a helper's self
                # compaction is its own, never a reason to end the round.
                self._compacted += 1
        elif sid in self._extra_session_ids and event_type == "message.part.delta":
            # A helper's streamed tokens are family signs of life, never a
            # compaction count.
            self._count += 1


class ServeClient:
    """Thin stdlib-urllib client for a running ``opencode serve``.

    Real IO only; no retries on transient errors (the harness decides).
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        poll_interval: float = 2.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.poll_interval = poll_interval

    def _url(self, path: str) -> str:
        return self.base_url + path

    def create_session(self, title: str | None = None) -> str:
        """POST /session -> return the created session id.

        ``title`` (when given) seeds the opencode session DB ``session.title``
        so the prod dashboard can identify bench sessions; omitted, the body
        stays ``{}`` and opencode assigns its default title.
        """
        body: dict[str, Any] = {"title": title} if title is not None else {}
        payload = _http_json(
            "POST", self._url("/session"), body=body, timeout=self.timeout
        )
        if not isinstance(payload, dict) or not payload.get("id"):
            raise ServeClientError(f"create_session: no 'id' in response: {payload!r}")
        return payload["id"]

    def send_prompt(self, session_id: str, prompt: str) -> None:
        """POST prompt_async; raise :class:`ServeClientError` on non-204."""
        url = self._url(
            f"/session/{urllib.parse.quote(session_id, safe='')}/prompt_async"
        )
        status = _http_status(
            "POST", url, body=build_prompt_body(prompt), timeout=self.timeout
        )
        if status != 204:
            raise ServeClientError(f"send_prompt: expected 204, got {status}")

    def completed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Count compactions at index >= ``watermark`` that ACTUALLY COMPLETED.

        THE RECEIPT, AND THE TRAP IT AVOIDS. `AssistantMessage` carries a boolean
        `summary` flag, and the obvious reading — "a message flagged summary is a
        summary" — is WRONG. Measured on run 1788415430 (2026-09-03): of 73
        compaction-agent messages, 68 were killed mid-stream by the relay's loop
        guard, and ALL 68 still carried `summary: true`. A check that trusted the
        flag reported 68 successful compactions where none had occurred.

        The flag says what the message WAS FOR, not what it achieved. Neither is
        "no `error`" a receipt: a compaction killed by the process group carries
        no finish, NO error, and zeroed tokens — the kill never reached the
        transcript, so the absence of an error proves nothing. What a FINISHED
        compaction has is `finish` set to a non-empty string (`stop`), written
        when the stream that rewrites the context returns.

        So this counts a message only when it is an assistant message flagged
        `summary`, with no `info.error`, AND a non-empty `info.finish`. The
        `agent == "compaction"` arm is gone: the flag is what marks the rewrite,
        and the finish is what proves it landed.

        Read-only by design: this reports, and the caller records. Nothing acts
        on a zero — a cell that did not compact is a cell that did not compact.
        """
        found = 0
        for msg in self.get_messages(session_id)[watermark:]:
            if not isinstance(msg, dict):
                continue
            info = msg.get("info")
            if not isinstance(info, dict):
                continue
            if info.get("role") != "assistant":
                continue
            if info.get("summary") is not True:
                continue
            finish = info.get("finish")
            if not isinstance(finish, str) or not finish:
                continue
            if info.get("error"):
                continue
            found += 1
        return found

    def guard_killed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Count compactions at index >= ``watermark`` KILLED by the relay loop
        guard.

        The worker's own compaction (``agent=compaction``) is fired by the
        plugin, never the harness. When the relay's loop guard kills it,
        opencode AUTO-RETRIES it (``compaction_restores``) — a self-sustaining
        storm the harness must FAIL FAST on, not nudge around (the harness does
        not drive compaction, so a recovery nudge is meaningless there). This
        counts exactly those killed compactions and is DISJOINT from the
        build-turn guard-abort path: build turns carry ``agent=build``, never
        ``agent=compaction``, so a build kill is never counted here.
        """
        found = 0
        for msg in self.get_messages(session_id)[watermark:]:
            if not isinstance(msg, dict):
                continue
            info = msg.get("info")
            if not isinstance(info, dict):
                continue
            if info.get("role") != "assistant":
                continue
            is_compaction = (
                info.get("agent") == "compaction" or info.get("summary") is True
            )
            if not is_compaction:
                continue
            err = info.get("error")
            if not isinstance(err, dict):
                continue
            err_data = err.get("data") if isinstance(err.get("data"), dict) else {}
            err_text = str(err_data.get("message") or err.get("message") or "").lower()
            if any(sig in err_text for sig in LOOP_GUARD_SIGNATURES):
                found += 1
        return found

    def abort(self, session_id: str) -> None:
        """POST /session/{sid}/abort to stop serve-side generation.

        Returns None on any 2xx; raises :class:`ServeClientError` on a non-2xx
        status or on any HTTP/URLError/OSError (wrapped by :func:`_http_status`).
        """
        url = self._url(f"/session/{urllib.parse.quote(session_id, safe='')}/abort")
        status = _http_status("POST", url, body=None, timeout=self.timeout)
        if status < 200 or status >= 300:
            raise ServeClientError(f"abort: expected 2xx, got {status}")

    def summarize(
        self, session_id: str, *, provider_id: str, model_id: str, auto: bool = False
    ) -> None:
        """POST /session/{sid}/summarize to compact the session now.

        Blocks until the compaction finishes (the server returns only when the
        rewrite is done). ``provider_id``/``model_id`` are REQUIRED by the
        payload schema — a body-less call 400s. ``auto`` means "auto-continue
        AFTER the compaction" (inject the synthetic continue turn), NOT "enable
        compaction": this call compacts regardless of the session's
        ``compaction.auto`` setting. The harness passes ``auto=False`` because
        it drives the next turn itself and does not want the engine's synthetic
        continue turn between chunks.

        A write, so never routed through ``_retry_read`` (replaying would
        re-compact).

        PROOF THE COMPACTION LANDED. A 2xx from ``/summarize`` is not proof:
        the rewrite can fail without surfacing as an HTTP error. After the POST
        the transcript must carry at least one COMPLETED compaction since the
        pre-POST message count — the same receipt :meth:`completed_compactions_since`
        defines (assistant + ``summary`` + non-empty ``finish``, no ``error``).
        If none appeared, :class:`ServeClientError` is raised so the caller can
        retry or abort instead of assuming the context was rewritten.
        """
        url = self._url(f"/session/{urllib.parse.quote(session_id, safe='')}/summarize")
        body = {"providerID": provider_id, "modelID": model_id, "auto": auto}
        before = len(self.get_messages(session_id))
        status = _http_status("POST", url, body=body, timeout=SUMMARIZE_TIMEOUT_S)
        if status < 200 or status >= 300:
            raise ServeClientError(f"summarize: expected 2xx, got {status}")
        if self.completed_compactions_since(session_id, before) < 1:
            raise ServeClientError(
                "summarize: 2xx but no completed compaction appeared in the transcript"
            )

    def session_busy(self, session_id: str | Iterable[str]) -> bool:
        """GET /session/status -> parse_busy_status for ``session_id``.

        ``session_id`` may be one session id or an iterable of ids (busy iff
        ANY is busy). Retried: this is the completion signal polled by
        :meth:`wait_idle` and :meth:`wait_busy`. A transient fault here must
        not read as "idle".
        """
        payload = _retry_read(
            lambda: _http_json(
                "GET", self._url("/session/status"), body=None, timeout=self.timeout
            ),
            what="session_busy",
        )
        if not isinstance(payload, dict):
            return False
        return parse_busy_status(payload, session_id)

    def children(self, session_id: str) -> list[str]:
        """GET /session/{sid}/children -> the child session ids.

        opencode returns a list of child session objects each carrying ``id``;
        a missing or non-list payload yields ``[]``. A read, so routed through
        :func:`_retry_read` like the other probes.
        """
        url = self._url(f"/session/{urllib.parse.quote(session_id, safe='')}/children")
        payload = _retry_read(
            lambda: _http_json("GET", url, body=None, timeout=self.timeout),
            what=f"children({session_id})",
        )
        if not isinstance(payload, list):
            return []
        return [
            item["id"]
            for item in payload
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
        ]

    def descendants(self, session_id: str) -> list[str]:
        """Every descendant session id under ``session_id``, at every level.

        Walks :meth:`children` breadth-first. Ids are deduplicated in discovery
        order and ``session_id`` itself is never returned; an ancestor that
        points back at the walk is skipped by the same ``seen`` set, so a cycle
        in the session tree cannot loop. A children read that fails past its
        retries raises :class:`ServeClientError`, exactly as :meth:`children`
        does — the caller decides whether an unreadable tree is busy or empty.
        """
        found: list[str] = []
        seen: set[str] = {session_id}
        queue: list[str] = [session_id]
        while queue:
            parent = queue.pop(0)
            for child in self.children(parent):
                if child in seen:
                    continue
                seen.add(child)
                found.append(child)
                queue.append(child)
        return found

    def family_busy(self, lead_id: str, *, helper_ids: list[str] | None = None) -> bool:
        """GET /session/status once -> busy when the lead OR any helper works.

        ``helper_ids`` given: ask about the lead and exactly those helpers (no
        children read on every poll). Omitted: the lead's current descendants
        at EVERY level, read via :meth:`descendants` (helpers of helpers are
        part of the family too). Retried like :meth:`session_busy`; a transient
        fault here must not read as "idle".
        """
        helpers = (
            list(helper_ids) if helper_ids is not None else self.descendants(lead_id)
        )
        payload = _retry_read(
            lambda: _http_json(
                "GET", self._url("/session/status"), body=None, timeout=self.timeout
            ),
            what="family_busy",
        )
        if not isinstance(payload, dict):
            return False
        return parse_busy_status(payload, [lead_id, *helpers])

    def get_messages(self, session_id: str) -> list:
        """GET /session/{sid}/message -> parsed JSON message list.

        Retries transient observation faults (:func:`_retry_read`): this is the
        endpoint D-SERVE-MESSAGE-500 intermittently 500s on, and it is also the
        harness's only window onto the session — a single unretried failure
        here previously voided a 32-minute cell.
        """
        url = self._url(f"/session/{urllib.parse.quote(session_id, safe='')}/message")
        payload = _retry_read(
            lambda: _http_json("GET", url, body=None, timeout=self.timeout),
            what=f"get_messages({session_id})",
        )
        return _as_list(payload)

    def health(self) -> dict:
        """GET /global/health -> parsed JSON dict (``{"healthy": true, "version": ...}``).

        A read, so routed through :func:`_retry_read` like the other probes.
        Raises :class:`ServeClientError` on a non-2xx status or a non-object body.
        """
        payload = _retry_read(
            lambda: _http_json(
                "GET", self._url("/global/health"), body=None, timeout=self.timeout
            ),
            what="health",
        )
        if not isinstance(payload, dict):
            raise ServeClientError(f"health: expected a JSON object, got {payload!r}")
        return payload

    def providers(self) -> dict:
        """GET /config/providers -> parsed JSON dict (``{"providers": [...], "default": ...}``).

        A read, so routed through :func:`_retry_read` like the other probes.
        Raises :class:`ServeClientError` on a non-2xx status or a non-object body.
        """
        payload = _retry_read(
            lambda: _http_json(
                "GET", self._url("/config/providers"), body=None, timeout=self.timeout
            ),
            what="providers",
        )
        if not isinstance(payload, dict):
            raise ServeClientError(
                f"providers: expected a JSON object, got {payload!r}"
            )
        return payload

    def session_progress_token(self, session_id: str) -> tuple[int, int]:
        """A cheap-to-compare marker of how far the STORED transcript has got.

        ``(messages, parts)``: new messages, steps and tool calls. It does NOT
        move while one block of thinking or text streams (the part's text is
        stored only when the block ends) — :meth:`wait_idle_detailed` adds the
        streamed-delta count from :meth:`open_delta_counter` for that.
        """
        return progress_token_of(_as_list(self.get_messages(session_id)))

    def open_delta_counter(
        self, session_id: str, *, helper_ids: list[str] | None = None
    ) -> DeltaCounter:
        """Start counting this family's streamed deltas (``GET /event``).

        ``helper_ids`` adds each helper's streamed tokens to the liveness
        count; ``session.compacted`` stays LEAD-ONLY (see :class:`DeltaCounter`).
        """
        return DeltaCounter(
            self._url("/event"),
            session_id,
            extra_session_ids=frozenset(helper_ids or ()),
        )

    def _family_progress_token(self, session_ids: list[str]) -> tuple[int, int]:
        """Sum of ``session_progress_token`` over the lead and its helpers."""
        messages = 0
        parts = 0
        for sid in session_ids:
            m, p = self.session_progress_token(sid)
            messages += m
            parts += p
        return (messages, parts)

    def session_tool_running(self, session_id: str) -> bool:
        """:func:`tool_call_running` over the session's stored messages."""
        return tool_call_running(_as_list(self.get_messages(session_id)))

    def wait_idle(self, session_id: str, *, timeout_s: float = 600.0, **kwargs) -> bool:
        """Poll :meth:`session_busy` until idle or timeout.

        Returns True if the session reached idle, False otherwise. See
        :meth:`wait_idle_detailed` when the caller needs to tell a stalled turn
        apart from its own ``timeout_s`` deadline running out.
        """
        reached, _ = self.wait_idle_detailed(session_id, timeout_s=timeout_s, **kwargs)
        return reached

    @staticmethod
    def _compaction_abort_due(self_compactions: Callable[[], int]) -> bool:
        """Whether the two-SELF-compactions-before-grade rule has fired.

        COUNTS ONLY THE ENGINE'S OWN (UNASKED) COMPACTIONS. ``self_compactions``
        reads the ``session.compacted`` events the current wait's DeltaCounter
        observed on the serve's event stream. OpenDyno's asked ``summarize`` runs
        between waits, so no wait's counter sees it and it can never count here.
        ONE IS HEALTHY, TWO IS STUCK: the first self-compaction is recovery; a
        second before any grade means the round rewrote context instead of
        fixing.
        """
        return self_compactions() >= 2

    def wait_idle_detailed(
        self,
        session_id: str,
        *,
        # None = unbounded by wall clock (rely on stall/liveness); a non-None value is a caller's explicit wait deadline, not a run budget.
        timeout_s: float | None = None,
        stall_timeout_s: float | None = None,
        progress_interval_s: float = 30.0,
        loop_kill_marker_dir: str | None = None,
        turn_start_ts_ms: int | None = None,
        worker_alive: Callable[[], bool] | None = None,
        compaction_watermark: int | None = None,
        helper_ids: list[str] | None = None,
        settle_s: float = 0.3,
    ) -> tuple[bool, str]:
        """Poll until idle, a stall/liveness signal fires, or the caller's
        explicit ``timeout_s`` deadline (if any) expires.

        Returns ``(reached_idle, reason)`` where reason is one of ``idle``,
        ``timeout`` (only when the caller passed an explicit ``timeout_s``),
        ``stalled`` (a tool call never returned), ``model_silent``
        (no tool call running and the model server sent nothing for the whole
        stall bound), ``compactions_before_grade``, ``loop_killed`` or
        ``worker_died``.

        SETTLE RE-CHECK (Change-1). The family first reading NOT busy is a
        moment, not proof the turn is over: a helper finishing and its waiting
        message reaching the lead can land between that status read and the
        lead being woken again, so a single idle read would release the harness
        "in between" and grade work the family is still doing. Once the family
        reads not busy, the wait sleeps ``settle_s`` and reads the family (or
        the session when there are no helpers) ONE more time; only a family
        that is STILL quiet returns ``(True, "idle")``. ``settle_s=0`` disables
        the re-check (the old single-read behaviour, kept for tests).

        FAMILY WAIT. ``helper_ids`` names the lead's helpers (default None =
        no helpers = the single-session behaviour). When present the wait is
        for the whole family: ``idle`` requires the lead AND every helper to
        be quiet (``family_busy``); sign-of-life counts the lead and every
        helper's transcript progress AND streamed deltas, so a lead waiting
        for a helper is never called stalled; a loop-kill marker on ANY of
        them ends the wait with ``loop_killed``. Two things stay LEAD-ONLY:
        the ``session.compacted`` count (compaction rule) and the
        ``session_tool_running`` stall classification.

        COMPACTIONS BEFORE GRADE. ``compaction_watermark`` is the ARMING switch,
        not a count: a non-None value (feedback rounds) arms the rule for this
        wait, and None (build) leaves it off so a build's own compactions never
        count. When armed, the wait reads its own :class:`DeltaCounter`'s
        ``session.compacted`` count on every busy tick and again on the idle
        return, and returns ``compactions_before_grade`` at the SECOND
        self-compaction — opencode's own auto-compaction, never OpenDyno's
        asked ``summarize`` (which happens between waits and is never observed
        by a wait's counter). This is what closes the never-idle hole: a model
        calling tools continuously inside one endless agent turn, with opencode
        auto-compacting underneath, never reaches a turn boundary, so a check
        that only ran at turn ends never saw it and the cell was graded anyway.
        The idle return checks first, so a compaction landing just before idle
        is caught too.

        A FULL CONTEXT IS NOT A REASON TO STOP WAITING. With auto-compaction on,
        a session at its token threshold compacts and keeps going, and a turn
        that overflows ends by itself (the session goes idle and the transcript
        carries ``ContextOverflowError``). Either way the wait has nothing to
        decide about the context — it ends on idle, a stall, or a liveness
        signal.

        WORKER DIED. A failed busy probe counts as busy (above) — right for a
        blip, wrong when the worker container itself has stopped: run 1789712833
        waited out the whole 90-minute budget on a container the model had
        killed. So on a failed probe ``worker_alive`` is asked, and a dead worker
        ends the wait at once with ``worker_died``.

        A probe that fails even after retries is treated as STILL BUSY, never
        as idle. Reading "idle" from a failed probe is the dangerous direction:
        it releases the harness to gate a worktree the worker is still writing
        (the 2026-08-09 turns=0/gates-race void). Waiting costs only time, and a
        sustained outage cannot decide the turn by itself: the stall bound only
        rules on a progress token it could not read either. Such a wait ends
        only when the caller passes an explicit ``timeout_s``; the serve drive
        passes none and relies on the worker-died probe instead.

        WHY A STALL BOUND EXISTS (2026-08-24). ``session_busy`` cannot tell
        "working hard" from "wedged": a hung tool call leaves the session BUSY
        forever. A live cell ran `timeout 3 npm start &` followed by
        `pkill -f "npm start"`, which killed npm but not the node server npm had
        spawned; the orphan held the tool call's stdout pipe open, the tool call
        never returned, and the session stayed busy. The drive passes no run
        budget, so the stall bound IS the no-progress guard: progress is sampled
        independently of busyness, and a turn that stops progressing is ended in
        ``stall_timeout_s`` while a working turn is never cut off by a clock.

        Sampling is deliberately infrequent (``progress_interval_s``): the probe
        reads the whole message list, which is far too heavy for the busy-poll
        cadence.

        LOOP-KILL MARKER (fast path). The guard signature is only observable in
        the transcript after the turn ends, so a loop-killed turn otherwise
        sits busy until the stall bound ends it. When
        ``loop_kill_marker_dir`` is given, each poll also checks for THIS
        session's marker (``loop-kill-<session_id>.json``) — and, with
        ``helper_ids``, each helper's — at least as new as
        ``turn_start_ts_ms`` (epoch ms; None means any timestamp counts) and
        ends the wait immediately with ``loop_killed``. The marker is CONSUMED
        on the way out, so it can end this turn and no other. With the default
        ``loop_kill_marker_dir=None`` the check never runs and behaviour is
        unchanged.
        """
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        helpers = [sid for sid in dict.fromkeys(helper_ids or ()) if sid != session_id]
        stall_deadline: float | None = None
        last_token: tuple[int, ...] | None = None
        next_progress_check = time.monotonic()
        # Streamed tokens are progress the stored transcript cannot show. The
        # self-compaction count rides the same stream, so the counter is also
        # opened when the compaction rule is armed even without a stall bound.
        if stall_timeout_s is not None or compaction_watermark is not None:
            deltas = (
                self.open_delta_counter(session_id, helper_ids=helpers)
                if helpers
                else self.open_delta_counter(session_id)
            )
        else:
            deltas = None
        try:
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    return False, "timeout"
                if loop_kill_marker_dir is not None:
                    killed = read_any_loop_kill_marker(
                        loop_kill_marker_dir,
                        turn_start_ts_ms,
                        session_ids=[session_id, *helpers],
                        consume=True,
                    )
                    if killed is not None:
                        return False, LOOP_KILL_WAIT_REASON
                try:
                    busy = (
                        self.family_busy(session_id, helper_ids=helpers)
                        if helpers
                        else self.session_busy(session_id)
                    )
                except ServeClientError:
                    busy = True
                    if worker_alive is not None and not worker_alive():
                        return False, WORKER_DIED
                if not busy:
                    # SETTLE RE-CHECK: one short poll after the first not-busy
                    # read, so the in-between moment (a helper just finished
                    # and is about to wake the lead) is never read as done.
                    if settle_s > 0:
                        time.sleep(settle_s)
                        try:
                            busy = (
                                self.family_busy(session_id, helper_ids=helpers)
                                if helpers
                                else self.session_busy(session_id)
                            )
                        except ServeClientError:
                            busy = True
                            if worker_alive is not None and not worker_alive():
                                return False, WORKER_DIED
                    if not busy:
                        # Final count before releasing the harness. The busy tick
                        # below covers the never-idle turn; this covers the turn that
                        # compacted and THEN went idle, whose last compaction can land
                        # between the final busy tick and the idle transition.
                        if (
                            compaction_watermark is not None
                            and deltas is not None
                            and self._compaction_abort_due(deltas.compacted_count)
                        ):
                            return False, COMPACTIONS_BEFORE_GRADE_WAIT_REASON
                        return True, "idle"

                # Busy tick: the ONLY place the compactions-before-grade rule can
                # be enforced for a turn that never ends -- the drive used to
                # count at turn boundaries, which such a turn never reaches.
                # A free local read of the wait's DeltaCounter, so every tick.
                if (
                    compaction_watermark is not None
                    and deltas is not None
                    and self._compaction_abort_due(deltas.compacted_count)
                ):
                    return False, COMPACTIONS_BEFORE_GRADE_WAIT_REASON

                now = time.monotonic()
                if stall_timeout_s is not None and now >= next_progress_check:
                    next_progress_check = now + progress_interval_s
                    try:
                        token = (
                            self._family_progress_token([session_id, *helpers])
                            if helpers
                            else self.session_progress_token(session_id)
                        )
                    except ServeClientError:
                        # A probe outage is not evidence of a stall. Leave the
                        # existing deadline alone rather than start counting down
                        # against a session we simply cannot see.
                        token = None
                    if token is not None and deltas is not None:
                        token = (*token, deltas.count())
                    if token is not None and stall_timeout_s is not None:
                        if token != last_token:
                            last_token = token
                            stall_deadline = now + stall_timeout_s
                        elif stall_deadline is None:
                            stall_deadline = now + stall_timeout_s
                        elif now >= stall_deadline:
                            # A command that never returned is the model's turn
                            # wedging; silence with no command running is the
                            # model server's. An unreadable session decides
                            # nothing — the next probe asks again.
                            try:
                                running = self.session_tool_running(session_id)
                            except ServeClientError:
                                running = None
                            if running is True:
                                return False, "stalled"
                            if running is False:
                                return False, REASON_MODEL_SILENT

                time.sleep(self.poll_interval)
        finally:
            if deltas is not None:
                deltas.close()

    def wait_busy(self, session_id: str, *, timeout_s: float = 60.0) -> bool:
        """Poll :meth:`session_busy` until busy or timeout.

        ``prompt_async`` is fire-and-forget: the serve marks the session busy
        only when it picks the prompt up. A bare ``wait_idle`` started in that
        window sees a false idle and returns instantly (the 2026-08-09
        turns=0/gates-race-the-worktree void). Always confirm busy first.
        Returns True if the session went busy, False on timeout.

        A failed probe is treated as NOT-yet-busy so the wait continues: the
        conservative direction here is to keep waiting for confirmation rather
        than declare a pickup that was never observed.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.session_busy(session_id):
                    return True
            except ServeClientError:
                pass
            time.sleep(self.poll_interval)
        return False

    def metrics(self, session_id: str, *, since: int | None = None) -> dict:
        """Return :func:`extract_transcript_metrics` for the session messages.

        ``since`` windows the scan to messages at index >= ``since``. A killed
        turn's ``info.error`` persists in the transcript FOREVER, so a caller
        that classifies transport anomalies must scan only what the current
        drive produced — a cumulative read re-matches the same kill on every
        later phase (the 2026-08-10 chunk-2 defect: a drive that had already
        recovered was reclassified ``guard_abort`` on each later read until the
        recovery budget was exhausted and the cell voided).
        """
        messages = self.get_messages(session_id)
        if since is not None:
            messages = messages[since:]
        return extract_transcript_metrics(messages)


def founder_attach_command(host_port: int, session_id: str | None = None) -> str:
    """Return the one-line re-attach command for an ``opencode serve``.

    Carries ``--session`` whenever the cell session id is known: without it the
    TUI opens on the attach client's own default project view (a "new session"
    screen) instead of the live worker session (2026-08-09 founder trap).
    """
    cmd = f"opencode attach http://127.0.0.1:{host_port}"
    if session_id:
        cmd += f" --session {session_id}"
    return cmd


# Explicit public surface.
__all__ = [
    "COMPACTIONS_BEFORE_GRADE_WAIT_REASON",
    "LOOP_GUARD_SIGNATURES",
    "LOOP_KILL_WAIT_REASON",
    "REASON_LOOP_GUARD",
    "REASON_PROVIDER_UNAVAILABLE",
    "REASON_RELAY_STREAM_INCOMPLETE",
    "REASON_STREAM_FINALIZE_TIMEOUT",
    "REASON_STREAM_INCOMPLETE",
    "RECOVERABLE_STREAM_DEATH_REASONS",
    "STREAM_DEATH_SIGNATURES",
    "TERMINAL_GUARD_ABORT",
    "TERMINAL_TRANSPORT_ERROR",
    "ServeClient",
    "ServeClientError",
    "build_prompt_body",
    "classify_step_finish_reason",
    "classify_transport_anomaly",
    "extract_transcript_metrics",
    "founder_attach_command",
    "is_service_refusal",
    "loop_kill_marker_name",
    "parse_busy_status",
    "read_any_loop_kill_marker",
    "read_loop_kill_marker",
    "set_read_retry_observer",
]

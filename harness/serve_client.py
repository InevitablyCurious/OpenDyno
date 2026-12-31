"""HTTP client for driving scoring cells through a running ``opencode serve``.

This module talks to an ``opencode serve`` (2.7.0) instance via its HTTP API
using ONLY the standard-library ``urllib`` package (consistent with the rest
of the harness, which uses stdlib urllib exclusively -- no requests/httpx). It
lets the harness enqueue a prompt asynchronously, wait for the session to go
idle, and pull the resulting transcript metrics.

Empirically validated against opencode 2.7.0 (serve at host:port; HTTP Basic
auth user ``opencode`` with the per-cell password; most responses wrap the
payload as ``{"data": ...}`` -- see :func:`unwrap_data`):

- ``POST {base}/api/session`` body ``{}`` or ``{"title": ...}`` -> 200
  ``{"data": {"id": "ses_...", ...}}``. ``create_session`` parses ``id`` from
  the unwrapped payload.
- ``POST {base}/api/session/{sid}/prompt`` body ``{"text": "<prompt>"}`` ->
  200. The prompt is enqueued and the call returns immediately.
- ``GET {base}/api/session/active`` -> ``{"data": {"<sid>": ...}}``: a session
  appears while it is active and drops out when it goes idle.
- ``GET {base}/api/session/{sid}/inbox`` -> ``{"data": [...]}``: a non-empty
  inbox means work is still waiting for that session.
- ``GET {base}/api/experimental/job?sessionID={sid}&descendants={bool}`` ->
  ``{"data": [Job]}``. A subagent job carries ``kind`` "subagent", ``id``,
  ``sessionID``, ``status``, ``childSessionID``, ``agent``, ``description``;
  a shell job carries ``kind`` "shell", ``id``, ``sessionID``, ``status``,
  ``shellID``, ``command``. A subagent job with ``status == "running"`` is
  live work, and its ``childSessionID`` is a child session.
- ``POST {base}/api/session/{sid}/interrupt`` stops the session's generation.
- ``POST {base}/api/experimental/job/{id}/cancel?quiet=true`` cancels a job
  without waking the agent; the process stays alive and must be killed after.
- ``GET {base}/api/shell/{id}`` -> ``{"data": {..., "pid": int}}``: the shell's
  OS pid (the job object carries none).
- ``POST {base}/api/session/{sid}/compact`` body ``{}`` -> 200 (async: the
  rewrite lands in the transcript later).
- ``GET {base}/api/session/{sid}/message?order=asc&limit=50`` -> ``{"data":
  [...], "cursor": {"previous": ..., "next": ...}}``. ``order=asc`` goes on the
  FIRST page only; follow ``cursor.next`` with ``?limit=50&cursor=...`` (never
  combined with ``order``: 2.7.0 rejects that with HTTP 400
  ``InvalidCursorError``) until ``cursor.next`` is ``None`` or a page returns
  an empty ``data`` list. Messages are FLAT dicts: ``type``
  ("user" | "assistant" | "idle" | "synthetic" | "compaction"), ``tokens``
  ``{input, output, reasoning, cache: {read, write}}``, ``finish``,
  ``rawFinish``, ``error`` ``{type, message, status}``, ``cost``, ``content``
  (entries of ``{type: "text"|"reasoning"|"tool", ...}``), ``model``, ``time``.
- ``GET {base}/api/event`` -> server-sent events; each ``data:`` line is JSON
  ``{id, created, type, location, data: {sessionID, ...}}``. Streamed
  progress arrives as ``session.text.delta``, ``session.reasoning.delta``,
  ``session.tool.called``, ``session.tool.success``, ``session.tool.failed``
  and ``session.step.ended``; ``session.compaction.ended`` marks a compaction
  finishing (:class:`DeltaCounter`).
- ``GET {base}/api/info`` -> bare (NOT ``data``-wrapped) ``{"version":
  "2.7.0", "pid": ..., "urls": [...], ...}``.
- ``GET {base}/api/model`` -> ``{"data": [{"id", "modelID", "providerID",
  "limit": {"context", "output"}, ...}]}``.
- ``GET {base}/api/permission/request`` -> ``{"location": ..., "data":
  [{"id", "sessionID", "action", "resources"}]}``;
  ``POST {base}/api/session/{sid}/permission/{rid}/reply`` body
  ``{"decision": ...}`` -> 204.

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

import copy
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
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
# referenced through ``serve_transport.`` at the call sites. ``urllib.request``
# is imported explicitly above so the tests can reach ``sc.urllib.request``
# and patch ``urlopen`` (the transport-error wrap seam).

# WAIT-LEVEL SIGNAL for the compactions-before-grade rule: two COMPLETED
# compactions land before the single grade that would close the round. The
# literal is deliberately the same string the runner uses as its terminal reason
# (``harness/adapters/challenge/runner.py`` COMPACTIONS_BEFORE_GRADE) -- the wait
# SIGNALS, the serve drive MAPS it onto the turn result, the runner DECIDES the
# verdict. Nothing is imported from the runner (that would be a cycle): the two
# constants agree by name, not by reference.
COMPACTIONS_BEFORE_GRADE_WAIT_REASON = "compactions_before_grade"
#: The run has cost what its owner allowed (harness/adapters/challenge/spend.py).
SPEND_LIMIT_WAIT_REASON = "spend_limit"
WORKER_DIED = "worker_died"
#: The harness's own transport (Pi's RPC stdio stream) broke mid-run, so the
#: session can no longer be observed or driven: the run ends as an instrument
#: fault, never a silent hang.
INSTRUMENT_FAULT = "instrument_fault"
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
    NonJsonResponse,
    ServeClientError,
    _as_list,
    _basic_auth,
    _http_json,
    _http_status,
    _retry_read,
    billed_tokens,
    build_prompt_body,
    classify_step_finish_reason,
    classify_transport_anomaly,
    extract_transcript_metrics,
    is_service_refusal,
    last_assistant_message,
    message_generation_tokens,
    message_has_tool_part,
    set_read_retry_observer,
    unwrap_data,
)

# Compaction: the 2.7.0 ``POST /api/session/{id}/compact`` returns 200
# immediately and the rewrite lands asynchronously in the transcript. This
# bounds that POST; it is not, and must never become, a run bound.
COMPACT_TIMEOUT_S = 1200.0

# Event types on the serve's event stream that count as generation progress.
_PROGRESS_EVENT_TYPES = frozenset(
    {
        "session.text.delta",
        "session.reasoning.delta",
        "session.tool.called",
        "session.tool.success",
        "session.tool.failed",
        "session.step.ended",
    }
)

# Message pagination: 50 per page, read oldest-first with ``order=asc``;
# follow ``cursor.next`` until it is None. Bounded so a serve that never
# terminates the cursor raises instead of looping forever.
_MESSAGE_PAGE_LIMIT = 50
_MAX_MESSAGE_PAGES = 1000

#: A cursor no command's output reaches (:meth:`ServeClient.shell_output_size`).
_PAST_ANY_OUTPUT = 10**12

# A setup's tool (MCP) servers. 2.7.0 starts them beside everything else and fills
# /api/mcp as it goes: the list counts once it had this long and none is pending.
_MCP_SETTLE_S = 2.5
_MCP_POLL_S = 0.2

#: How long :meth:`ServeClient.abort` spends making sure a cancelled helper's
#: wake is aborted and dropped, and how often it looks (seconds).
_ABORT_QUIET_TIMEOUT_S = 2.0
_ABORT_QUIET_POLL_S = 0.02


def progress_token_of(messages: list) -> tuple[int, int]:
    """``(messages, content entries)`` for an already-read message list."""
    parts = 0
    for msg in messages:
        if isinstance(msg, dict):
            parts += len(_as_list(msg.get("content")))
    return (len(messages), parts)


def tool_call_running(messages: list) -> bool:
    """Is a tool call in flight in the newest assistant message?

    A tool content entry's ``state.status`` is running/streaming until it
    returns. This is what tells a wedged command (the stall bound's reason to
    exist) apart from a model server that sent nothing at all.
    """
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("type") != "assistant":
            continue
        return any(
            isinstance(part, dict)
            and part.get("type") == "tool"
            and ((part.get("state") or {}).get("status") in ("running", "streaming"))
            for part in _as_list(msg.get("content"))
        )
    return False


class DeltaCounter:
    """Counts the family's streamed progress on the serve's ``GET /api/event`` stream.

    The stored transcript does not move while the model thinks: a reasoning
    block is created with empty text and its text lands only when the block
    completes. Measured 2026-09-24 (run 1790258326, ~225k context): the stored
    transcript sat still through 10 minutes of generation and the stall bound
    killed a thinking model mid-sentence. The serve publishes every streamed
    step as an event on the event stream; counting this session's makes
    generation progress, while a wedged tool call or a silent model still
    counts nothing.

    FAMILY PROGRESS, LEAD-ONLY COMPACTIONS. ``session_id`` is the LEAD and
    ``extra_session_ids`` are its helpers. A helper's streamed events are
    signs of life of the family, so ``count()`` counts the lead AND every
    helper (a lead that waits for a helper moves nothing of its own). But
    ``session.compaction.ended`` is a fact about the session that compacts
    itself: ``compacted_count()`` counts ONLY ``self._session_id`` (the lead),
    never a helper's, because the two-self-compactions-before-grade rule is the
    lead's.

    It also counts the lead's ``session.compaction.ended`` events, kept in a
    SEPARATE field: a compaction is a fact observed on the same stream, while
    ``count()`` is progress the stall bound reads as liveness. Folding the two
    would make a compaction look like streamed output.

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
        password: str | None = None,
    ) -> None:
        self._url = url
        self._session_id = session_id
        self._extra_session_ids = set(extra_session_ids) - {session_id}
        self._read_timeout_s = read_timeout_s
        self._password = password
        self._count = 0
        self._compacted = 0
        self._stop = threading.Event()
        first = self._open()
        self._thread = threading.Thread(
            target=self._run, args=(first,), name="serve-delta-counter", daemon=True
        )
        self._thread.start()

    def follow(self, session_id: str) -> None:
        """Count this helper's events too, from now on: it started in the meantime."""
        if session_id != self._session_id:
            self._extra_session_ids.add(session_id)

    def count(self) -> int:
        return self._count

    def compacted_count(self) -> int:
        """The LEAD's ``session.compaction.ended`` events seen on the stream."""
        return self._compacted

    def close(self) -> None:
        self._stop.set()

    def _open(self) -> Any:
        target: Any = self._url
        if self._password is not None:
            target = urllib.request.Request(
                self._url, headers={"Authorization": _basic_auth(self._password)}
            )
        try:
            return urllib.request.urlopen(target, timeout=self._read_timeout_s)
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
        event_type = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            return
        sid = data.get("sessionID")
        if not isinstance(sid, str):
            return
        if sid == self._session_id:
            if event_type in _PROGRESS_EVENT_TYPES:
                self._count += 1
            elif event_type == "session.compaction.ended":
                # Compaction counting stays with the LEAD: a helper's self
                # compaction is its own, never a reason to end the round.
                self._compacted += 1
        elif sid in self._extra_session_ids and event_type in _PROGRESS_EVENT_TYPES:
            # A helper's streamed events are family signs of life, never a
            # compaction count.
            self._count += 1


def _tools_offered(log_text: str, server: str) -> int:
    """How many tools a server offers. Only opencode's log says it (2.7.0):
    ``mcp connected" server=<name> tools=<n>``."""
    said = re.findall(
        rf'mcp connected" server={re.escape(server)} tools=(\d+)', log_text
    )
    return int(said[-1]) if said else 0


def _server_states(servers: list) -> dict[str, dict]:
    """opencode's ``/api/mcp`` list -> ``{name: state}``."""
    return {
        str(s.get("name") or s.get("id")): s.get("status") or {}
        for s in servers
        if isinstance(s, dict)
    }


def tool_server_wrong(
    name: str,
    *,
    status: Any,
    offered: int,
    error: Any = None,
    timeout_s: float,
    location_directory: str,
) -> str | None:
    """Why a tool server is wrong, or ``None`` when it is fine.

    Shared by every adapter's MCP readiness check so the fault text is one
    place: a ``disabled`` server is fine (callers skip it), one still
    ``pending`` never came up in time, any other non-``connected`` status
    didn't start (first line of its error, or the status itself), and a
    ``connected`` server offering no tools is looking in the wrong place.
    """
    if status == "disabled":
        return None
    if status == "pending":
        return f"its tool `{name}` isn't up after {timeout_s:.0f} seconds"
    if status != "connected":
        why = str(error or status).strip()
        return f"its tool `{name}` doesn't start: {why.splitlines()[0][:200]}"
    if not offered:
        return (
            f"its tool `{name}` starts but offers nothing. Does it look at "
            f"{location_directory}?"
        )
    return None


def the_setup_isnt_ready(wrong: list[str]) -> None:
    """Raise :class:`ServeClientError` naming every wrong tool server."""
    if wrong:
        raise ServeClientError("the setup isn't ready: " + "; ".join(wrong))


def mcp_faults(
    servers: list,
    log_text: str,
    location_directory: str,
    timeout_s: float,
) -> tuple[dict[str, int], list[str]]:
    """What each tool server offers (``{name: tools}``) and what is wrong."""
    offered: dict[str, int] = {}
    wrong: list[str] = []
    for name, state in _server_states(servers).items():
        if state.get("status") == "disabled":
            continue
        offered[name] = _tools_offered(log_text, name)
        fault = tool_server_wrong(
            name,
            status=state.get("status"),
            offered=offered[name],
            error=state.get("error"),
            timeout_s=timeout_s,
            location_directory=location_directory,
        )
        if fault is not None:
            wrong.append(fault)
    return offered, wrong


class ServeClient:
    """Thin stdlib-urllib client for a running ``opencode serve`` (2.7.0).

    Real IO only. Observation reads go through :func:`_retry_read` (transient
    faults are retried); writes never retry. Every request carries HTTP Basic
    auth when ``password`` is set.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        poll_interval: float = 2.0,
        password: str | None = None,
        kill_pid: Callable[[int], None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.poll_interval = poll_interval
        self._password = password
        # Ends a process by the number opencode names it with. That number means
        # something only where opencode itself runs: from a container it belongs to
        # some OTHER program on this machine. So there is no default, and without
        # one this client never ends a process.
        self._kill_pid = kill_pid

    def _url(self, path: str) -> str:
        return self.base_url + path

    # ── generic JSON pass-throughs (the helpers_gate seam) ──────────────────

    def get_json(self, path: str) -> Any:
        """GET ``path`` -> parsed JSON (Basic auth when a password is set)."""
        return _http_json("GET", self._url(path), password=self._password)

    def post_json(self, path: str, body: dict | None = None) -> Any:
        """POST ``path`` with JSON ``body`` -> parsed JSON."""
        return _http_json("POST", self._url(path), body=body, password=self._password)

    # ── session lifecycle ───────────────────────────────────────────────────

    def create_session(self, title: str | None = None, agent: str | None = None) -> str:
        """POST /api/session -> return the created session id.

        The response is ``{"data": {"id": "ses_...", ...}}``. ``title`` (when
        given) seeds the opencode session DB ``session.title`` so the prod
        dashboard can identify bench sessions; omitted, the body stays ``{}``
        and opencode assigns its default title.
        """
        body: dict[str, Any] = {"title": title} if title is not None else {}
        if agent is not None:
            body["agent"] = agent
        payload = _http_json(
            "POST",
            self._url("/api/session"),
            body=body,
            timeout=self.timeout,
            password=self._password,
        )
        data = unwrap_data(payload)
        if not isinstance(data, dict) or not data.get("id"):
            raise ServeClientError(f"create_session: no 'id' in response: {payload!r}")
        return data["id"]

    def send_prompt(self, session_id: str, prompt: str) -> None:
        """POST /api/session/{sid}/prompt; raise on any status but 200.

        The prompt is enqueued and the call returns immediately (the 2.7.0
        prompt route answers 200, never 204).
        """
        url = self._url(
            f"/api/session/{urllib.parse.quote(session_id, safe='')}/prompt"
        )
        status = _http_status(
            "POST",
            url,
            body=build_prompt_body(prompt),
            timeout=self.timeout,
            password=self._password,
        )
        if status != 200:
            raise ServeClientError(f"send_prompt: expected 200, got {status}")

    def interrupt(self, session_id: str) -> None:
        """POST /api/session/{sid}/interrupt to stop serve-side generation.

        Returns None on any 2xx; raises :class:`ServeClientError` on a non-2xx
        status or on any HTTP/URLError/OSError (wrapped by :func:`_http_status`).
        """
        url = self._url(
            f"/api/session/{urllib.parse.quote(session_id, safe='')}/interrupt"
        )
        status = _http_status(
            "POST", url, body=None, timeout=self.timeout, password=self._password
        )
        if status < 200 or status >= 300:
            raise ServeClientError(f"interrupt: expected 2xx, got {status}")

    def abort(self, session_id: str) -> None:
        """Stop the session and its whole family.

        Interrupts the session, then ends its family. opencode 2.7.0 leaves
        three things behind that this must handle, in order:

        1. **A running background shell's OS process survives** ``interrupt``
           and ``cancel?quiet=true``. A client that was given ``kill_pid`` reads
           each :meth:`shell_pid` BEFORE the cancels (afterwards the serve no
           longer knows the shell) and ends it after them. Without it the process
           is the caller's: a run ends it inside the container (``_abort_family``).
        2. **Cancelling a subagent job ends its child session**, and the child
           reports a ``<background-result kind="subagent">`` to the parent: that
           synthetic item is queued on the parent's inbox, wakes it into a new
           turn, and (left pending) keeps ``session_busy`` true forever. The
           lead is interrupted and its inbox cancelled until it is quiet twice,
           so the wake turn is aborted and the queued items dropped.
        3. **Helper sessions** are aborted by the job cancel; each one is also
           interrupted best-effort so a helper whose job already dropped is
           still stopped.

        Returns None; raises :class:`ServeClientError` on a non-2xx status or
        transport failure for the interrupt or a job cancel (the first fatal
        answer wins, as before). The shell-pid capture, helper interrupts and
        inbox drops are best-effort and never mask that error.
        """
        # 1. Interrupt the lead first: keeps the fail-fast answer on a dead or
        #    erroring serve, and stops an active lead turn outright.
        self.interrupt(session_id)
        # 2. Read the shell jobs' OS pids while the serve still knows them.
        shell_pids = (
            [] if self._kill_pid is None else self._running_shell_pids(session_id)
        )
        self._drop_inbox_best_effort(session_id)
        # 3. Cancel every descendant job quietly: helpers go aborted and their
        #    background shells stop.
        helpers: list[str] = []
        for job in self._jobs(session_id, descendants=True):
            if not isinstance(job, dict):
                continue
            if job.get("kind") == "subagent":
                child = job.get("childSessionID")
                if isinstance(child, str) and child and child not in helpers:
                    helpers.append(child)
            job_id = job.get("id")
            if not isinstance(job_id, str) or not job_id:
                continue
            self.cancel_job(job_id, quiet=True)
        # 4. Make sure each helper session is aborted (best effort).
        for helper in helpers:
            try:
                self.interrupt(helper)
            except ServeClientError:
                pass
        # 5. Keep interrupting the lead and dropping its inbox until it is
        #    quiet on two looks: a cancelled helper wakes the lead, and a wake
        #    turn's model request would replace the abort with its error.
        self._hold_lead_quiet(session_id)
        # 6. The quiet cancel leaves the shell PROCESS alive: end it now.
        for pid in shell_pids:
            self._kill_pid(pid)

    def _running_shell_pids(self, session_id: str) -> list[int]:
        """The OS pids of every running background shell under ``session_id``.

        Best effort: an unreadable job list or shell info yields ``[]`` and
        never raises (the caller is already aborting).
        """
        targets: list[int] = []
        try:
            jobs = self.running_shell_jobs(session_id)
        except ServeClientError:
            return []
        for job in jobs:
            shell_id = job.get("shellID") or job.get("id")
            if not isinstance(shell_id, str) or not shell_id:
                continue
            pid = self.shell_pid(shell_id)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                targets.append(pid)
        return targets

    def _hold_lead_quiet(self, session_id: str) -> None:
        """Interrupt + drop inbox until the lead is quiet on two consecutive looks."""
        deadline = time.monotonic() + _ABORT_QUIET_TIMEOUT_S
        quiet = 0
        while True:
            try:
                self.interrupt(session_id)
            except ServeClientError:
                pass
            self._drop_inbox_best_effort(session_id)
            try:
                active = session_id in self._active_session_ids()
            except ServeClientError:
                active = True
            try:
                pending = bool(self._inbox(session_id))
            except ServeClientError:
                pending = True
            if not active and not pending:
                quiet += 1
                if quiet >= 2:
                    return
            else:
                quiet = 0
            if time.monotonic() >= deadline:
                return
            time.sleep(_ABORT_QUIET_POLL_S)

    def _drop_inbox_best_effort(self, session_id: str) -> int:
        """Cancel every pending inbox item; a failure is swallowed."""
        try:
            return self.cancel_inbox(session_id)
        except ServeClientError:
            return 0

    def cancel_inbox_item(self, session_id: str, inbox_id: str) -> None:
        """DELETE /api/session/{sid}/inbox/{inbox_id} -> 204.

        Drops one queued item (a synthetic background result, a steer prompt)
        so it can never wake the session. A write, so never retried; raises
        :class:`ServeClientError` on a non-204 status or transport failure.
        """
        sid = urllib.parse.quote(session_id, safe="")
        iid = urllib.parse.quote(inbox_id, safe="")
        url = self._url(f"/api/session/{sid}/inbox/{iid}")
        status = _http_status(
            "DELETE", url, body=None, timeout=self.timeout, password=self._password
        )
        if status != 204:
            raise ServeClientError(f"cancel_inbox_item: expected 204, got {status}")

    def cancel_inbox(self, session_id: str) -> int:
        """Cancel every pending inbox item on ``session_id``; returns the count.

        Each item is deleted through :meth:`cancel_inbox_item`; an item that
        was already consumed by the session answers 404 and is skipped (the
        inbox is a moving target). The read of the inbox is retried like the
        other probes; a failed read raises :class:`ServeClientError`.
        """
        cancelled = 0
        for item in self._inbox(session_id):
            inbox_id = item.get("id") if isinstance(item, dict) else None
            if not isinstance(inbox_id, str) or not inbox_id:
                continue
            try:
                self.cancel_inbox_item(session_id, inbox_id)
            except ServeClientError:
                continue
            cancelled += 1
        return cancelled

    def cancel_job(self, job_id: str, *, quiet: bool = True) -> None:
        """POST /api/experimental/job/{id}/cancel[?quiet=true] -> 2xx.

        ``quiet=true`` cancels without waking the agent: the job is cancelled
        but the underlying process stays alive and must be killed afterwards
        (the pid comes from :meth:`shell_pid`). A write, so never routed
        through :func:`_retry_read`. Raises :class:`ServeClientError` on a
        non-2xx status or transport failure.
        """
        quoted = urllib.parse.quote(job_id, safe="")
        suffix = "?quiet=true" if quiet else ""
        url = self._url(f"/api/experimental/job/{quoted}/cancel{suffix}")
        status = _http_status(
            "POST", url, body=None, timeout=self.timeout, password=self._password
        )
        if status < 200 or status >= 300:
            raise ServeClientError(f"cancel_job: expected 2xx, got {status}")

    def shell_pid(self, shell_id: str) -> int | None:
        """Best-effort OS pid of a shell (GET /api/shell/{id} -> ``pid``).

        The job object carries NO pid; the shell's ``Shell.Info`` does. The
        read goes through :func:`_retry_read` like the other probes, but this
        is best-effort: any failure (an unimplemented route, an unexpected
        shape, a dead serve) returns None and NEVER raises — the caller
        tolerates None.
        """
        quoted = urllib.parse.quote(shell_id, safe="")
        url = self._url(f"/api/shell/{quoted}")
        try:
            payload = _retry_read(
                lambda: _http_json(
                    "GET", url, timeout=self.timeout, password=self._password
                ),
                what=f"shell_pid({shell_id})",
            )
            data = unwrap_data(payload)
        except Exception:  # noqa: BLE001 - best-effort read, never raise.
            return None
        if not isinstance(data, dict):
            return None
        pid = data.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            return pid
        return None

    def shell_output_size(self, shell_id: str) -> int | None:
        """How many characters a command has written so far; None when unknown.

        GET /api/shell/{id}/output with a cursor past its end: ``size`` comes
        without the text. Best-effort like :meth:`shell_pid`, never raises.
        """
        quoted = urllib.parse.quote(shell_id, safe="")
        url = self._url(f"/api/shell/{quoted}/output?cursor={_PAST_ANY_OUTPUT}")
        try:
            payload = _retry_read(
                lambda: _http_json(
                    "GET", url, timeout=self.timeout, password=self._password
                ),
                what=f"shell_output_size({shell_id})",
            )
            data = unwrap_data(payload)
        except Exception:  # noqa: BLE001 - best-effort read, never raise.
            return None
        size = data.get("size") if isinstance(data, dict) else None
        if isinstance(size, int) and not isinstance(size, bool):
            return size
        return None

    def compact(self, session_id: str) -> None:
        """POST /api/session/{sid}/compact body ``{}`` -> 200 (async).

        The 2.7.0 compaction route returns as soon as it accepts the request:
        the rewrite lands in the transcript later, and the caller waits for the
        resulting compaction message (see :meth:`completed_compactions_since`).

        A write, so never routed through ``_retry_read`` (replaying would
        re-compact).
        """
        url = self._url(
            f"/api/session/{urllib.parse.quote(session_id, safe='')}/compact"
        )
        status = _http_status(
            "POST",
            url,
            body={},
            timeout=COMPACT_TIMEOUT_S,
            password=self._password,
        )
        if status != 200:
            raise ServeClientError(f"compact: expected 200, got {status}")

    # ── compaction receipts (message-based) ─────────────────────────────────

    def completed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Count compactions at index >= ``watermark`` that ACTUALLY COMPLETED.

        A 2.7.0 compaction is its own transcript message: ``type ==
        "compaction"`` with a ``status``. Only ``status == "completed"`` is a
        receipt — a failed or killed rewrite carries ``status == "failed"``
        (and an ``error``), and the absence of an error is not enough on its
        own. This counts the completed ones since the watermark.

        Read-only by design: this reports, and the caller records. Nothing acts
        on a zero — a cell that did not compact is a cell that did not compact.
        """
        found = 0
        for msg in self.get_messages(session_id)[watermark:]:
            if not isinstance(msg, dict):
                continue
            if msg.get("type") != "compaction":
                continue
            if msg.get("status") != "completed":
                continue
            found += 1
        return found

    def guard_killed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Count compactions at index >= ``watermark`` KILLED by the relay loop
        guard.

        The worker's own compaction is fired by the plugin, never the harness.
        When the relay's loop guard kills it, opencode AUTO-RETRIES it — a
        self-sustaining storm the harness must FAIL FAST on, not nudge around
        (the harness does not drive compaction, so a recovery nudge is
        meaningless there). This counts exactly those failed compaction
        messages whose ``error.message`` carries a loop-guard signature, and is
        DISJOINT from the build-turn guard-abort path: build turns are
        assistant messages, never ``type == "compaction"``.
        """
        found = 0
        for msg in self.get_messages(session_id)[watermark:]:
            if not isinstance(msg, dict):
                continue
            if msg.get("type") != "compaction":
                continue
            if msg.get("status") != "failed":
                continue
            error = msg.get("error")
            err_text = (
                str(error.get("message") or "").lower()
                if isinstance(error, dict)
                else ""
            )
            if any(sig in err_text for sig in LOOP_GUARD_SIGNATURES):
                found += 1
        return found

    # ── who is working (2.7.0 jobs / inbox / active sessions) ───────────────

    def _jobs(self, session_id: str, *, descendants: bool) -> list:
        """GET /api/experimental/job for ``session_id`` -> the job list."""
        quoted = urllib.parse.quote(session_id, safe="")
        url = self._url(
            f"/api/experimental/job?sessionID={quoted}"
            f"&descendants={'true' if descendants else 'false'}"
        )
        payload = _retry_read(
            lambda: _http_json(
                "GET", url, timeout=self.timeout, password=self._password
            ),
            what=f"jobs({session_id})",
        )
        return _as_list(unwrap_data(payload))

    def running_helpers(self, session_id: str) -> list[str]:
        """The helpers at work right now, at every level, from one small answer.

        opencode takes a helper off this list the moment it ends, so it says who works
        and never who has worked (:meth:`descendants` does).
        """
        return [
            job["childSessionID"]
            for job in self._jobs(session_id, descendants=True)
            if isinstance(job, dict)
            and job.get("kind") == "subagent"
            and job.get("status") == "running"
            and isinstance(job.get("childSessionID"), str)
            and job["childSessionID"]
        ]

    def at_this_moment(self, known: dict[str, list] | None = None) -> ServeClient:
        """The same client, reading each transcript once.

        For a round of questions about one moment: who helped, how full is each one, what
        did they use. Asked one by one they read the lead's whole transcript again for
        every helper. ``known`` are transcripts that can't have changed: not read at all.
        """
        once = copy.copy(self)
        read = dict(known or {})

        def get_messages(session_id: str) -> list:
            if session_id not in read:
                read[session_id] = self.get_messages(session_id)
            return read[session_id]

        once.get_messages = get_messages  # type: ignore[method-assign]
        return once

    def _inbox(self, session_id: str) -> list:
        """GET /api/session/{sid}/inbox -> the pending inbox entries."""
        quoted = urllib.parse.quote(session_id, safe="")
        url = self._url(f"/api/session/{quoted}/inbox")
        payload = _retry_read(
            lambda: _http_json(
                "GET", url, timeout=self.timeout, password=self._password
            ),
            what=f"inbox({session_id})",
        )
        return _as_list(unwrap_data(payload))

    def _active_session_ids(self) -> set[str]:
        """GET /api/session/active -> the set of currently active session ids."""
        url = self._url("/api/session/active")
        payload = _retry_read(
            lambda: _http_json(
                "GET", url, timeout=self.timeout, password=self._password
            ),
            what="active_sessions",
        )
        data = unwrap_data(payload)
        if not isinstance(data, dict):
            return set()
        return {sid for sid in data if isinstance(sid, str)}

    def session_busy(self, session_id: str) -> bool:
        """Is ``session_id`` working? Inbox non-empty OR active in the session map.

        ORDER MATTERS: work moves from the inbox to the active sessions. Asked
        the other way round, a message picked up between the two reads is in
        neither.

        Retried: this is the completion signal polled by :meth:`wait_idle` and
        :meth:`wait_busy`. A transient fault here must not read as "idle".
        """
        if self._inbox(session_id):
            return True
        return session_id in self._active_session_ids()

    def children(self, session_id: str) -> list[str]:
        """The direct child session ids of ``session_id``, durable past helper end.

        opencode 2.7.0 DROPS a subagent job from ``/api/experimental/job`` the
        instant the helper completes, so the live job list alone loses a
        helper's session id the moment it finishes. The ids therefore come
        from BOTH:

        (a) the live non-descendant jobs: ``kind == "subagent"`` entries
            carrying a truthy ``childSessionID``; and
        (b) the session's OWN transcript: every assistant message's ``content``
            entry with ``type == "tool"`` and ``name == "subagent"``, whose
            child session id lives at ``state.metadata.sessionID`` (confirmed
            against the real 2.7.0 binary).

        Merged and deduplicated in discovery order (jobs first, then
        transcript). Reads, so routed through :func:`_retry_read` via
        :meth:`_jobs` and :meth:`get_messages`.
        """
        found: list[str] = []
        for job in self._jobs(session_id, descendants=False):
            if not isinstance(job, dict) or job.get("kind") != "subagent":
                continue
            child = job.get("childSessionID")
            if isinstance(child, str) and child and child not in found:
                found.append(child)
        for message in self.get_messages(session_id):
            if not isinstance(message, dict) or message.get("type") != "assistant":
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for entry in content:
                if (
                    not isinstance(entry, dict)
                    or entry.get("type") != "tool"
                    or entry.get("name") != "subagent"
                ):
                    continue
                state = entry.get("state")
                metadata = state.get("metadata") if isinstance(state, dict) else None
                child = (
                    metadata.get("sessionID") if isinstance(metadata, dict) else None
                )
                if isinstance(child, str) and child and child not in found:
                    found.append(child)
        return found

    def running_shell_jobs(self, session_id: str) -> list[dict]:
        """The lead's RUNNING background shell jobs (2.7.0 ``kind == "shell"``).

        Read-only, routed through :func:`_retry_read` via :meth:`_jobs`
        (``descendants=true``). A background command that never ends (a
        server) keeps its job ``status == "running"`` forever; one that ends
        leaves this list and wakes the agent with a synthetic
        ``<background-result>`` message instead.
        """
        return [
            job
            for job in self._jobs(session_id, descendants=True)
            if isinstance(job, dict)
            and job.get("kind") == "shell"
            and job.get("status") == "running"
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
        """Is the lead or any helper working?

        ``helper_ids`` given: ask about the lead and exactly those helpers (no
        children read on every poll). Omitted: the lead's current descendants
        at EVERY level, read via :meth:`descendants` (helpers of helpers are
        part of the family too).

        Busy when ANY of: a ``kind == "subagent"`` job with ``status ==
        "running"`` among the lead's jobs (``descendants=true``), a
        ``kind == "shell"`` job with ``status == "running"`` owned by a family
        member (a leftover background command), a family member is
        :meth:`session_busy` (active or non-empty inbox), or a family member is
        in the active session map. Retried reads; a transient fault here must
        not read as "idle".
        """
        helpers = (
            list(helper_ids) if helper_ids is not None else self.descendants(lead_id)
        )
        family = [lead_id, *helpers]
        family_set = set(family)
        for job in self._jobs(lead_id, descendants=True):
            if not isinstance(job, dict):
                continue
            if job.get("kind") == "subagent" and job.get("status") == "running":
                return True
            if job.get("kind") == "shell" and job.get("status") == "running":
                owner = job.get("sessionID")
                if not isinstance(owner, str) or not owner or owner in family_set:
                    return True
        for sid in family:
            if self.session_busy(sid):
                return True
        active = self._active_session_ids()
        return any(sid in active for sid in family)

    # ── transcript + probes ─────────────────────────────────────────────────

    def get_messages(self, session_id: str) -> list:
        """GET /api/session/{sid}/message -> the full oldest-first message list.

        Page 1 is ``?order=asc&limit=50``; later pages are
        ``?limit=50&cursor=...`` (NO ``order``: opencode 2.7.0 answers 400
        ``InvalidCursorError: Cursor cannot be combined with order`` when the
        two are combined). Follows ``cursor.next`` until it is ``None`` or a
        page returns an empty ``data`` list (2.7.0 may return a non-null
        ``next`` even after a short page), at most 1000 pages, else
        :class:`ServeClientError`. Retries transient observation faults
        (:func:`_retry_read`): this is the harness's only window onto the
        session, and a single unretried failure here previously voided a
        32-minute cell.
        """
        quoted = urllib.parse.quote(session_id, safe="")
        first_url = self._url(
            f"/api/session/{quoted}/message?order=asc&limit={_MESSAGE_PAGE_LIMIT}"
        )
        next_page = self._url(
            f"/api/session/{quoted}/message?limit={_MESSAGE_PAGE_LIMIT}"
        )

        def _fetch(url: str) -> dict:
            payload = _retry_read(
                lambda u=url: _http_json(
                    "GET", u, timeout=self.timeout, password=self._password
                ),
                what=f"get_messages({session_id})",
            )
            return payload if isinstance(payload, dict) else {}

        messages: list = []
        payload = _fetch(first_url)
        messages.extend(_as_list(payload.get("data")))
        cursor_box = payload.get("cursor")
        next_cursor = cursor_box.get("next") if isinstance(cursor_box, dict) else None
        pages = 1
        while next_cursor:
            if pages >= _MAX_MESSAGE_PAGES:
                raise ServeClientError("message pagination did not terminate")
            url = next_page + f"&cursor={urllib.parse.quote(next_cursor, safe='')}"
            payload = _fetch(url)
            page_data = _as_list(payload.get("data"))
            if not page_data:
                break
            messages.extend(page_data)
            cursor_box = payload.get("cursor")
            next_cursor = (
                cursor_box.get("next") if isinstance(cursor_box, dict) else None
            )
            pages += 1
        return messages

    def health(self) -> dict:
        """GET /api/info -> the raw JSON dict (NOT ``data``-wrapped).

        Shape: ``{"version": "2.7.0", "pid": ..., "urls": [...], ...}`` — read
        ``version`` from the top level. A read, so routed through
        :func:`_retry_read` like the other probes. Raises
        :class:`ServeClientError` on a non-2xx status or a non-object body.
        """
        payload = _retry_read(
            lambda: _http_json(
                "GET",
                self._url("/api/info"),
                timeout=self.timeout,
                password=self._password,
            ),
            what="health",
        )
        if not isinstance(payload, dict):
            raise ServeClientError(f"health: expected a JSON object, got {payload!r}")
        return payload

    def providers(self) -> list:
        """GET /api/model -> the served model list (unwrapped ``data``).

        Each entry carries ``id``, ``modelID``, ``providerID`` and ``limit``
        (``{"context", "output"}``). The model list populates asynchronously
        after serve is ready, so an empty list is re-polled up to 10 times
        with a short sleep (~5s total) before giving up; the list (possibly
        empty) is returned. Raises :class:`ServeClientError` on a non-2xx
        status.
        """

        def _fetch() -> Any:
            return _retry_read(
                lambda: _http_json(
                    "GET",
                    self._url("/api/model"),
                    timeout=self.timeout,
                    password=self._password,
                ),
                what="providers",
            )

        models = _as_list(unwrap_data(_fetch()))
        for _ in range(10):
            if models:
                break
            time.sleep(0.5)
            models = _as_list(unwrap_data(_fetch()))
        return models

    # ── setup MCP servers ───────────────────────────────────────────────────

    def tool_servers(
        self,
        *,
        location_directory: str,
        log_reader: Callable[[], str],
        timeout_s: float = 60.0,
        settle_s: float = _MCP_SETTLE_S,
        poll_interval_s: float = _MCP_POLL_S,
    ) -> tuple[dict[str, int], list[str]]:
        """Wait for a setup's tool servers; then what each offers, and what is wrong.

        Two faults go unnoticed otherwise, since opencode sends its messages all the
        same: a server that isn't up, and one that is up and offers nothing.
        """
        quoted = urllib.parse.quote(location_directory, safe="")
        path = f"/api/mcp?location%5Bdirectory%5D={quoted}"
        started = time.monotonic()
        while True:
            servers = _as_list(
                unwrap_data(_retry_read(lambda: self.get_json(path), what="mcp"))
            )
            waited = time.monotonic() - started
            states = _server_states(servers)
            pending = [n for n, st in states.items() if st.get("status") == "pending"]
            if (waited >= settle_s and not pending) or waited >= timeout_s:
                break
            time.sleep(poll_interval_s)
        return mcp_faults(servers, log_reader(), location_directory, timeout_s)

    def wait_for_mcp(self, **kwargs: Any) -> None:
        """:meth:`tool_servers`, and a :class:`ServeClientError` if one isn't right."""
        _, wrong = self.tool_servers(**kwargs)
        the_setup_isnt_ready(wrong)

    def context_usage(self, session_id: str) -> dict:
        """GET /api/experimental/session/{sid}/context/usage -> unwrapped usage."""
        quoted = urllib.parse.quote(session_id, safe="")
        url = self._url(f"/api/experimental/session/{quoted}/context/usage")
        payload = _retry_read(
            lambda: _http_json(
                "GET", url, timeout=self.timeout, password=self._password
            ),
            what=f"context_usage({session_id})",
        )
        return unwrap_data(payload)

    def permission_requests(self) -> list:
        """GET /api/permission/request -> the pending permission requests."""
        payload = _retry_read(
            lambda: _http_json(
                "GET",
                self._url("/api/permission/request"),
                timeout=self.timeout,
                password=self._password,
            ),
            what="permission_requests",
        )
        return _as_list(unwrap_data(payload))

    def reply_permission(
        self, session_id: str, request_id: str, decision: str = "once"
    ) -> None:
        """POST /api/session/{sid}/permission/{rid}/reply -> 204."""
        sid = urllib.parse.quote(session_id, safe="")
        rid = urllib.parse.quote(request_id, safe="")
        url = self._url(f"/api/session/{sid}/permission/{rid}/reply")
        status = _http_status(
            "POST",
            url,
            body={"decision": decision},
            timeout=self.timeout,
            password=self._password,
        )
        if status != 204:
            raise ServeClientError(f"reply_permission: expected 204, got {status}")

    def log(self, session_id: str, after: str | None = None) -> str:
        """GET /api/experimental/session/{sid}/log -> the raw SSE text body.

        This endpoint answers with SSE text, not JSON, so it is never routed
        through :func:`_http_json`: a direct ``urlopen`` carrying the Basic
        auth header, decoded as UTF-8.
        """
        quoted = urllib.parse.quote(session_id, safe="")
        url = self._url(f"/api/experimental/session/{quoted}/log")
        if after:
            url += f"?after={urllib.parse.quote(after, safe='')}"
        headers = {}
        if self._password is not None:
            headers["Authorization"] = _basic_auth(self._password)
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
            raise ServeClientError(f"GET {url} failed: {exc}") from exc

    def session_progress_token(self, session_id: str) -> tuple[int, int]:
        """A cheap-to-compare marker of how far the STORED transcript has got.

        ``(messages, content entries)``: new messages, steps and tool calls. It
        does NOT move while one block of thinking or text streams (the block's
        content lands only when it ends) — :meth:`wait_idle_detailed` adds the
        streamed event count from :meth:`open_delta_counter` for that.
        """
        return progress_token_of(_as_list(self.get_messages(session_id)))

    def open_delta_counter(
        self, session_id: str, *, helper_ids: list[str] | None = None
    ) -> DeltaCounter:
        """Start counting this family's streamed progress (``GET /api/event``).

        ``helper_ids`` adds each helper's streamed events to the liveness
        count; ``session.compaction.ended`` stays LEAD-ONLY (see
        :class:`DeltaCounter`).
        """
        return DeltaCounter(
            self._url("/api/event"),
            session_id,
            extra_session_ids=frozenset(helper_ids or ()),
            password=self._password,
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
        reads the ``session.compaction.ended`` events the current wait's
        DeltaCounter observed on the serve's event stream. OpenDyno's asked
        ``compact`` runs between waits, so no wait's counter sees it and it can
        never count here. ONE IS HEALTHY, TWO IS STUCK: the first
        self-compaction is recovery; a second before any grade means the round
        rewrote context instead of fixing.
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
        spend_limit_reached: Callable[[], bool] | None = None,
        find_helpers: Callable[[], Iterable[str]] | None = None,
    ) -> tuple[bool, str]:
        """Poll until idle, a stall/liveness signal fires, or the caller's
        explicit ``timeout_s`` deadline (if any) expires.

        Returns ``(reached_idle, reason)`` where reason is one of ``idle``,
        ``timeout`` (only when the caller passed an explicit ``timeout_s``),
        ``stalled`` (a tool call never returned), ``model_silent``
        (no tool call running and the model server sent nothing for the whole
        stall bound), ``compactions_before_grade``, ``loop_killed``,
        ``worker_died`` or ``spend_limit`` (``spend_limit_reached``, asked every
        ``progress_interval_s``, said the run has cost what it may).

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
        helper's transcript progress AND streamed events, so a lead waiting
        for a helper is never called stalled; a loop-kill marker on ANY of
        them ends the wait with ``loop_killed``. Two things stay LEAD-ONLY:
        the ``session.compaction.ended`` count (compaction rule) and the
        ``session_tool_running`` stall classification.

        HELPERS THAT START MEANWHILE. ``find_helpers`` names the ones at work right
        now (:class:`harness.helpers_watch.HelperWatch`) and is asked on every tick,
        so it must be free. One that wasn't in ``helper_ids`` joins the family from
        then on: its events and its transcript are signs of life like anybody's.

        COMPACTIONS BEFORE GRADE. ``compaction_watermark`` is the ARMING switch,
        not a count: a non-None value (feedback rounds) arms the rule for this
        wait, and None (build) leaves it off so a build's own compactions never
        count. When armed, the wait reads its own :class:`DeltaCounter`'s
        ``session.compaction.ended`` count on every busy tick and again on the
        idle return, and returns ``compactions_before_grade`` at the SECOND
        self-compaction — opencode's own auto-compaction, never OpenDyno's
        asked ``compact`` (which happens between waits and is never observed
        by a wait's counter). This is what closes the never-idle hole: a model
        calling tools continuously inside one endless agent turn, with opencode
        auto-compacting underneath, never reaches a turn boundary, so a check
        that only ran at turn ends never saw it and the cell was graded anyway.
        The idle return checks first, so a compaction landing just before idle
        is caught too.

        A FULL CONTEXT IS NOT A REASON TO STOP WAITING. With auto-compaction on,
        a session at its token threshold compacts and keeps going, and a turn
        that overflows ends by itself (the session goes idle and the transcript
        carries the error). Either way the wait has nothing to decide about the
        context — it ends on idle, a stall, or a liveness signal.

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
        next_spend_check = time.monotonic() + progress_interval_s
        # Streamed events are progress the stored transcript cannot show. The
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
        # Whose transcripts show that the family gets on: all of them, or, when somebody
        # keeps track, those at work. One that has ended doesn't move any more.
        at_work = helpers
        try:
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    return False, "timeout"
                if find_helpers is not None:
                    at_work = [sid for sid in find_helpers() if sid != session_id]
                    for sid in at_work:
                        if sid not in helpers:
                            helpers.append(sid)
                            if deltas is not None:
                                deltas.follow(sid)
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
                if spend_limit_reached is not None and now >= next_spend_check:
                    next_spend_check = now + progress_interval_s
                    if spend_limit_reached():
                        return False, SPEND_LIMIT_WAIT_REASON
                if stall_timeout_s is not None and now >= next_progress_check:
                    next_progress_check = now + progress_interval_s
                    try:
                        token = (
                            self._family_progress_token([session_id, *at_work])
                            if at_work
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

    def wait_busy(
        self, session_id: str, *, timeout_s: float = 60.0, since: int | None = None
    ) -> bool:
        """Poll :meth:`session_busy` until busy or timeout.

        The prompt POST is fire-and-forget: the serve marks the session busy
        only when it picks the prompt up. A bare ``wait_idle`` started in that
        window sees a false idle and returns instantly (the 2026-08-09
        turns=0/gates-race-the-worktree void). Always confirm busy first.
        Returns True if the session went busy, False on timeout.

        ``since`` is how many messages the session had before the prompt. A turn
        can be over before it is looked at: a service that is off refuses at
        once, and opencode 2.7.0 ends the turn on a 401 without another try.
        Its answer then stands in the transcript, and that is a pickup too.
        Without it such a turn read as "never picked up", a minute later, and
        the service was not waited for.

        A failed probe is treated as NOT-yet-busy so the wait continues: the
        conservative direction here is to keep waiting for confirmation rather
        than declare a pickup that was never observed.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.session_busy(session_id):
                    return True
                if since is not None and any(
                    isinstance(message, dict) and message.get("type") == "assistant"
                    for message in self.get_messages(session_id)[since:]
                ):
                    return True
            except ServeClientError:
                pass
            time.sleep(self.poll_interval)
        return False

    def metrics(self, session_id: str, *, since: int | None = None) -> dict:
        """Return :func:`extract_transcript_metrics` for the session messages.

        ``since`` windows the scan to messages at index >= ``since``. A killed
        turn's ``error`` field persists in the transcript FOREVER, so a caller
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

    def spend_usage(self, session_id: str) -> list[tuple[str | None, dict[str, int]]]:
        """Token lines for live spend metering: the lead then every descendant.

        The lead's line carries ``model=None`` (the run's own card); each
        descendant's carries the model of its newest assistant answer (``None``
        when it has none yet, billed at the lead's card). Tokens are the same
        five sums :func:`billed_tokens` yields over the session transcript.
        """
        # Local import: opencode_harness imports this module at module level.
        from harness.adapters.opencode_harness import answered_by

        lines: list[tuple[str | None, dict[str, int]]] = []
        for sid in (session_id, *self.descendants(session_id)):
            messages = self.get_messages(sid)
            model = None if sid == session_id else answered_by(messages)
            lines.append((model, billed_tokens(messages)))
        return lines


def founder_attach_command(host_port: int, session_id: str | None = None) -> str:
    """Return the one-line re-attach command for an ``opencode serve``.

    2.7.0 dropped the ``attach`` subcommand: point the TUI at the running server with
    ``--server``. Carries ``--session`` whenever the cell session id is known:
    without it the TUI opens on its own default project view (a "new session"
    screen) instead of the live worker session (2026-08-09 founder trap).
    """
    cmd = f"opencode --server http://127.0.0.1:{host_port}"
    if session_id:
        cmd += f" --session {session_id}"
    return cmd


# Explicit public surface.
__all__ = [
    "COMPACTIONS_BEFORE_GRADE_WAIT_REASON",
    "COMPACT_TIMEOUT_S",
    "DeltaCounter",
    "INSTRUMENT_FAULT",
    "LOOP_GUARD_SIGNATURES",
    "LOOP_KILL_WAIT_REASON",
    "NonJsonResponse",
    "REASON_LOOP_GUARD",
    "REASON_MODEL_SILENT",
    "REASON_PROVIDER_UNAVAILABLE",
    "REASON_RELAY_STREAM_INCOMPLETE",
    "REASON_STREAM_FINALIZE_TIMEOUT",
    "REASON_STREAM_INCOMPLETE",
    "RECOVERABLE_STREAM_DEATH_REASONS",
    "STREAM_DEATH_SIGNATURES",
    "TERMINAL_GUARD_ABORT",
    "TERMINAL_TRANSPORT_ERROR",
    "SPEND_LIMIT_WAIT_REASON",
    "ServeClient",
    "ServeClientError",
    "build_prompt_body",
    "classify_step_finish_reason",
    "classify_transport_anomaly",
    "extract_transcript_metrics",
    "founder_attach_command",
    "is_service_refusal",
    "last_assistant_message",
    "loop_kill_marker_name",
    "mcp_faults",
    "message_generation_tokens",
    "message_has_tool_part",
    "read_any_loop_kill_marker",
    "read_loop_kill_marker",
    "set_read_retry_observer",
    "the_setup_isnt_ready",
    "tool_server_wrong",
    "unwrap_data",
]

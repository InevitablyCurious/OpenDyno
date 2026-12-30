"""Concurrency cap for opencode helpers through the 2.7.0 permission queue.

With ``permission.subagent = "ask"`` (the worker config when helpers are on,
``harness/adapters/challenge/worker_config.py``) opencode holds every helper
the lead asks for in ``GET /api/permission/request`` until somebody answers
``POST /api/session/{sessionID}/permission/{requestID}/reply`` with
``{"decision": "once"}`` (204). opencode has no limit of its own (conformance
row 27), so this module turns a running ``opencode serve`` into the gate: at
most ``cap`` helpers work at once. With ``cap`` "unlimited" nobody waits: every
ask is answered in the round that sees it, and nobody is counted.

A helper waiting in the queue is NOT a stall. The family wait already counts
helper progress (``wait_idle_detailed(helper_ids=...)``); this gate only
decides when a queued helper may start. Nothing here classifies a turn.

ONE ROUND (``admit_ready``):

1. ``GET /api/permission/request`` -> the pending asks (each carries ``id``,
   ``sessionID`` and ``metadata.description``).
2. Who is working: every helper under the lead, at every level
   (``descendants(session)`` / ``children(session)`` walked recursively, a
   urllib fallback reading ``subagent`` ``childSessionID``s from
   ``GET /api/experimental/job``). A helper is working when its OWN session is
   busy (active or non-empty inbox), or when its ``subagent`` job runs and it
   has no helper of its own at work: it is just starting.
   A helper that WAITS takes no place, or those it waits for never get one.
   opencode shows both kinds of waiting as work, so they are told apart here:
   for a place (its session is active, with an ask of its own in the queue) and
   for its helpers (its job runs on until they are done, its session doesn't).
3. While ``working + freshly-admitted < cap``, reply ``"once"`` to the next
   pending ask at ``POST /api/session/{sessionID}/permission/{id}/reply`` with
   body ``{"decision": "once"}``. The ask's own ``sessionID`` is required in
   the route; it is carried on the ask. "freshly admitted" is a short window
   (``fresh_window_s``, 0.3 s like row 27): opencode needs a moment to move a
   just-answered ask out of the queue and into the job/inbox/active view, and
   without the window one round could admit past the cap.

THE SEAM. The gate prefers the dedicated ``serve_client`` 2.7.0 methods —
``permission_requests()``, ``reply_permission(session_id, request_id,
decision)``, ``descendants()``/``children()`` and ``session_busy()``; else
``serve_client.get_json(path)`` / ``post_json(path, body)`` (the in-memory
unit-test fake); else the module-level stdlib-urllib helpers over
``serve_client.base_url`` (a plain client / real :class:`ServeClient`), which
a test can monkeypatch too. It never needs a real opencode binary.

REPAIR. ``run(stop_event, poll_s)`` calls ``admit_ready`` every ``poll_s``
seconds until ``stop_event`` is set. ANY transient failure (connection drop,
non-204 reply, malformed payload) is swallowed and retried on the next poll;
the loop never dies on it, and it logs a progress line once per distinct
failure signature. A reply that failed is NOT marked answered, so the same ask
is attempted again next round.
"""

from __future__ import annotations

import contextlib
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

from harness.helpers_setting import UNLIMITED, HelpersAtOnce
from harness.serve_transport import _http_json as _serve_http_json
from harness.serve_transport import _http_status as _serve_http_status
from harness.serve_transport import unwrap_data

# One poll round's default wait. Small enough that a freed place admits the
# next waiting helper promptly, large enough not to spin the HTTP API.
DEFAULT_POLL_S = 0.05

# How long after a reply its helper counts as occupying a place even before
# opencode shows it in the job/inbox/active view (row 27's 0.3 s).
FRESH_WINDOW_S = 0.3


class HelperGateError(RuntimeError):
    """A gate read/reply could not be completed this round."""


def _http_get_json(url: str, timeout: float) -> Any:
    """Default GET seam over the serve's ``base_url`` (stdlib urllib)."""
    return _serve_http_json("GET", url, body=None, timeout=timeout)


def _http_post_status(url: str, body: dict[str, Any], timeout: float) -> int:
    """Default POST seam over the serve's ``base_url`` (stdlib urllib)."""
    return _serve_http_status("POST", url, body=body, timeout=timeout)


class HelperGate:
    """Hold the live helper cap: admit queued ``subagent`` asks up to ``cap``.

    ``cap`` is a positive whole number, or "unlimited".

    ``serve_client`` is a :class:`harness.serve_client.ServeClient` (its
    ``base_url`` and/or seams are used for the calls) or an in-memory fake
    exposing the same seam methods. ``lead_id`` is the lead session whose
    children are the helpers; when omitted it is learned from a pending ask's
    ``sessionID`` (and then remembered).
    """

    def __init__(
        self,
        serve_client: Any,
        cap: HelpersAtOnce,
        lead_id: str | None = None,
        *,
        log: Callable[[str], None] | None = None,
        fresh_window_s: float = FRESH_WINDOW_S,
        timeout: float = 5.0,
    ) -> None:
        if cap != UNLIMITED and (
            isinstance(cap, bool) or not isinstance(cap, int) or cap < 1
        ):
            raise ValueError(
                f"helpers cap must be a positive whole number or unlimited, got {cap!r}"
            )
        self._serve = serve_client
        self._cap = cap
        self._lead_id = lead_id
        self._log = log
        self._fresh_window_s = float(fresh_window_s)
        self._timeout = float(timeout)
        # Ids already answered "once" this gate's lifetime: an answered ask
        # may linger in the queue for a poll and must not be answered twice.
        self._replied: set[str] = set()
        # Monotonic timestamps of replies still inside the fresh window.
        self._fresh: list[float] = []
        base = getattr(serve_client, "base_url", "")
        self._base_url = str(base).rstrip("/") if isinstance(base, str) else ""

    @property
    def cap(self) -> HelpersAtOnce:
        return self._cap

    # ── transport seams ────────────────────────────────────────────────────

    def _get_json(self, path: str) -> Any:
        getter = getattr(self._serve, "get_json", None)
        if callable(getter):
            return getter(path)
        if not self._base_url:
            raise HelperGateError("serve client exposes neither get_json nor base_url")
        return _http_get_json(self._base_url + path, self._timeout)

    def _permission_requests(self) -> list[dict[str, Any]]:
        """The pending permission asks from ``GET /api/permission/request``."""
        reader = getattr(self._serve, "permission_requests", None)
        if callable(reader):
            payload: Any = unwrap_data(reader())
        else:
            payload = unwrap_data(self._get_json("/api/permission/request"))
        if not isinstance(payload, list):
            raise HelperGateError(
                "GET /api/permission/request: expected a list, "
                f"got {type(payload).__name__}"
            )
        return [ask for ask in payload if isinstance(ask, dict)]

    def _post_reply(self, ask_id: str, session_id: str) -> None:
        """Reply ``"once"`` to an ask at the 2.7.0 session-scoped route."""
        replier = getattr(self._serve, "reply_permission", None)
        if callable(replier):
            replier(session_id, ask_id, "once")
            return
        rid = urllib.parse.quote(ask_id, safe="")
        sid = urllib.parse.quote(session_id, safe="")
        path = f"/api/session/{sid}/permission/{rid}/reply"
        body = {"decision": "once"}
        poster = getattr(self._serve, "post_json", None)
        if callable(poster):
            result = poster(path, body)
        else:
            if not self._base_url:
                raise HelperGateError(
                    "serve client exposes neither reply_permission, "
                    "post_json nor base_url"
                )
            result = _http_post_status(self._base_url + path, body, self._timeout)
        status = _status_of(result)
        if status is not None and status != 204:
            raise HelperGateError(f"POST {path}: expected 204, got {status}")

    def _job_children(self, session_id: str, *, descendants: bool) -> list[str]:
        """Helpers from ``GET /api/experimental/job`` subagent jobs."""
        path = (
            "/api/experimental/job?sessionID="
            f"{urllib.parse.quote(session_id, safe='')}"
            f"&descendants={'true' if descendants else 'false'}"
        )
        payload = unwrap_data(self._get_json(path))
        if not isinstance(payload, list):
            raise HelperGateError(
                f"GET {path}: expected a list, got {type(payload).__name__}"
            )
        ids: list[str] = []
        for job in payload:
            if not isinstance(job, dict) or job.get("kind") != "subagent":
                continue
            child = job.get("childSessionID")
            if isinstance(child, str) and child and child not in ids:
                ids.append(child)
        return ids

    def _children(self, session_id: str) -> list[str]:
        reader = getattr(self._serve, "children", None)
        if callable(reader):
            payload: Any = reader(session_id)
            return _ids_of(payload, what=f"children({session_id})")
        return self._job_children(session_id, descendants=False)

    def _descendants(self, lead_id: str) -> list[str]:
        """Every helper under ``lead_id`` at every level, breadth-first.

        Prefers the client's ``descendants`` seam (which already walks the
        subagent-job tree). Otherwise walks ``_children`` (seam or job
        fallback). Each session is visited once, so a malformed cycle cannot
        loop forever.
        """
        reader = getattr(self._serve, "descendants", None)
        if callable(reader):
            payload: Any = reader(lead_id)
            ids = _ids_of(payload, what=f"descendants({lead_id})")
            return [sid for sid in dict.fromkeys(ids) if sid != lead_id]
        descendants: list[str] = []
        seen: set[str] = {lead_id}
        queue = [lead_id]
        while queue:
            for child_id in self._children(queue.pop(0)):
                if child_id in seen:
                    continue
                seen.add(child_id)
                descendants.append(child_id)
                queue.append(child_id)
        return descendants

    def _running_jobs(self, lead_id: str) -> set[tuple[str, str]]:
        """Every ``subagent`` job that runs, as ``(who started it, the helper)``."""
        path = (
            "/api/experimental/job?sessionID="
            f"{urllib.parse.quote(lead_id, safe='')}"
            "&descendants=true"
        )
        payload = unwrap_data(self._get_json(path))
        if not isinstance(payload, list):
            raise HelperGateError(
                f"GET {path}: expected a list, got {type(payload).__name__}"
            )
        running: set[tuple[str, str]] = set()
        for job in payload:
            if not isinstance(job, dict):
                continue
            if job.get("kind") != "subagent" or job.get("status") != "running":
                continue
            child = job.get("childSessionID")
            if isinstance(child, str) and child:
                running.add((str(job.get("sessionID")), child))
        return running

    def _session_busy(self, session_id: str) -> bool:
        """Is this session itself working (active or non-empty inbox)?"""
        probe = getattr(self._serve, "session_busy", None)
        if callable(probe):
            return bool(probe(session_id))
        quoted = urllib.parse.quote(session_id, safe="")
        inbox = unwrap_data(self._get_json(f"/api/session/{quoted}/inbox"))
        if not isinstance(inbox, list):
            raise HelperGateError(
                f"GET /api/session/{quoted}/inbox: expected a list, "
                f"got {type(inbox).__name__}"
            )
        if inbox:
            return True
        active = unwrap_data(self._get_json("/api/session/active"))
        if not isinstance(active, dict):
            raise HelperGateError(
                "GET /api/session/active: expected an object, "
                f"got {type(active).__name__}"
            )
        return session_id in active

    # ── the round ──────────────────────────────────────────────────────────

    def _at_work(self, lead_id: str, asks: list[dict[str, Any]]) -> int:
        """How many places are taken.

        Only a helper that is ITSELF working takes one (see ONE ROUND, 2). Three that
        wait for their own helpers would otherwise fill three places and stand still
        for good.
        """
        children = self._descendants(lead_id)
        jobs = self._running_jobs(lead_id)
        running = {helper for _, helper in jobs}
        has_helpers = {who for who, _ in jobs}
        wants_a_place = {_ask_session_id(ask) for ask in asks}
        return sum(
            1
            for helper in children
            if helper not in wants_a_place
            and (
                (helper in running and helper not in has_helpers)
                or self._session_busy(helper)
            )
        )

    def admit_ready(self) -> dict[str, int | str | None]:
        """Run one gate round and return ``{pending, admitted, working, cap}``.

        ``working`` is None without a limit: then nobody is counted. Raises on any
        failed read/reply; :meth:`run` catches and retries.
        """
        asks = self._permission_requests()
        lead_id = self._resolve_lead(asks)
        working = None
        if self._cap != UNLIMITED:
            working = self._at_work(lead_id, asks) if lead_id else 0

        pending = [
            ask
            for ask in asks
            if isinstance(ask.get("id"), str)
            and ask["id"]
            and ask["id"] not in self._replied
        ]
        admitted = 0
        if lead_id is not None:
            for ask in pending:
                self._prune_fresh()
                if working is not None and working + len(self._fresh) >= self._cap:
                    break
                ask_id = ask["id"]
                ask_session_id = _ask_session_id(ask) or lead_id
                self._post_reply(ask_id, ask_session_id)
                self._replied.add(ask_id)
                self._fresh.append(time.monotonic())
                admitted += 1
                self._say(
                    f"admitted helper id={ask_id} "
                    f"session={ask_session_id} "
                    f"description={_description_of(ask)!r} "
                    + (
                        ""
                        if working is None
                        else f"working={working} fresh={len(self._fresh)} "
                    )
                    + f"pending={len(pending)} cap={self._cap}"
                )
        return {
            "pending": len(pending),
            "admitted": admitted,
            "working": working,
            "cap": self._cap,
        }

    # ── the loop ───────────────────────────────────────────────────────────

    def run(self, stop_event: Any, poll_s: float = DEFAULT_POLL_S) -> None:
        """Poll :meth:`admit_ready` until ``stop_event`` is set.

        Never raises: a failed round is repaired by retrying on the next poll,
        with one progress line per distinct failure signature (and one line
        when it recovers). Sleeps on ``stop_event.wait(poll_s)`` so it is
        bounded and stops promptly.
        """
        interval = max(float(poll_s), 0.001)
        logged_failures: set[str] = set()
        # Track transition failure->ok for the recovery line. ``current`` is
        # only used inside ``except``, so import-free TypeError at timeout is
        # impossible; None is a sentinel, not a failure signature.
        failing = False
        while not stop_event.is_set():
            try:
                summary = self.admit_ready()
            except Exception as exc:  # noqa: BLE001 - repair, never crash the loop
                signature = f"{type(exc).__name__}: {exc}"
                failing = True
                if signature not in logged_failures:
                    logged_failures.add(signature)
                    self._say(f"transient failure, retrying: {signature}")
            else:
                if failing:
                    failing = False
                    self._say(
                        f"recovered pending={summary['pending']} "
                        f"working={summary['working']} cap={summary['cap']}"
                    )
            stop_event.wait(interval)

    # ── helpers ────────────────────────────────────────────────────────────

    def _resolve_lead(self, asks: list[dict[str, Any]]) -> str | None:
        if self._lead_id:
            return self._lead_id
        for ask in asks:
            value = _ask_session_id(ask)
            if value is not None:
                self._lead_id = value
                return value
        for attr in ("lead_id", "session_id"):
            value = getattr(self._serve, attr, None)
            if isinstance(value, str) and value:
                self._lead_id = value
                return value
        return None

    def _prune_fresh(self) -> None:
        cutoff = time.monotonic() - self._fresh_window_s
        self._fresh = [ts for ts in self._fresh if ts > cutoff]

    def _say(self, line: str) -> None:
        if self._log is not None:
            # Logging must never stop the gate.
            with contextlib.suppress(Exception):
                self._log(line)


def _ask_session_id(ask: dict[str, Any]) -> str | None:
    for key in ("sessionID", "session_id"):
        value = ask.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _ids_of(payload: Any, *, what: str) -> list[str]:
    if not isinstance(payload, list):
        raise HelperGateError(f"{what}: expected a list, got {type(payload).__name__}")
    ids: list[str] = []
    for item in payload:
        if isinstance(item, str) and item:
            ids.append(item)
        elif isinstance(item, dict):
            sid = item.get("id")
            if isinstance(sid, str) and sid:
                ids.append(sid)
    return ids


def _description_of(ask: dict[str, Any]) -> str | None:
    metadata = ask.get("metadata")
    if isinstance(metadata, dict):
        desc = metadata.get("description")
        if isinstance(desc, str):
            return desc
    return None


def _status_of(result: Any) -> int | None:
    """The HTTP status a ``post_json`` seam returned, when it carries one."""
    if isinstance(result, bool):
        return None
    if isinstance(result, int):
        return result
    if isinstance(result, dict):
        for key in ("status", "status_code", "statusCode"):
            value = result.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    status = getattr(result, "status", None)
    if isinstance(status, int) and not isinstance(status, bool):
        return status
    return None


__all__ = [
    "DEFAULT_POLL_S",
    "FRESH_WINDOW_S",
    "HelperGate",
    "HelperGateError",
]

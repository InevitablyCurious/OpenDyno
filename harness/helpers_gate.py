"""Concurrency cap for opencode helpers through the permission queue.

With ``permission.task = "ask"`` (the worker config when helpers are on,
``harness/adapters/challenge/worker_config.py``) opencode holds every helper
the lead asks for in ``GET /permission`` until somebody answers
``POST /permission/{id}/reply {"reply": "once"}``. opencode has no limit of
its own (conformance row 27), so this module turns a running ``opencode serve``
into the gate: at most ``cap`` helpers work at once.

A helper waiting in the queue is NOT a stall. The family wait already counts
helper progress (``wait_idle_detailed(helper_ids=...)``); this gate only
decides when a queued helper may start. Nothing here classifies a turn.

ONE ROUND (``admit_ready``):

1. ``GET /permission`` -> the pending asks (each carries ``id`` and
   ``metadata.description``).
2. ``GET /session/status`` + every helper under the lead, at every level
   (``children(session)`` or ``GET /session/{session}/children`` walked
   recursively) -> how many helpers are working now: a session whose status
   ``type`` is ``busy`` or ``retry`` (row 27's definition; a refused helper
   retrying its model counts as occupying its place). A session that is absent
   from status or ``idle`` is NOT working — a helper that is only waiting for
   helpers of its own is not busy/retry, so it takes no slot.
3. While ``working + freshly-admitted < cap``, reply ``"once"`` to the next
   pending ask. "freshly admitted" is a short window (``fresh_window_s``,
   0.3 s like row 27): opencode needs a moment to move a just-answered ask out
   of the queue and into ``/session/status``, and without the window one round
   could admit past the cap.

THE SEAM. The gate reads ``serve_client.get_json(path)`` /
``serve_client.post_json(path, body)`` when the client exposes them (the
in-memory unit-test fake); otherwise it calls the module-level stdlib-urllib
helpers over ``serve_client.base_url`` (a real :class:`ServeClient`), which a
test can monkeypatch too. It never needs a real opencode binary.

REPAIR. ``run(stop_event, poll_s)`` calls ``admit_ready`` every ``poll_s``
seconds until ``stop_event`` is set. ANY transient failure (connection drop,
non-2xx reply, malformed payload) is swallowed and retried on the next poll;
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

from harness.serve_transport import _http_json as _serve_http_json
from harness.serve_transport import _http_status as _serve_http_status

# One poll round's default wait. Small enough that a freed place admits the
# next waiting helper promptly, large enough not to spin the HTTP API.
DEFAULT_POLL_S = 0.05

# How long after a reply its helper counts as occupying a place even before
# opencode shows it busy in ``/session/status`` (row 27's 0.3 s).
FRESH_WINDOW_S = 0.3

# The ``/session/status`` types that occupy a helper place. Only a helper that
# is itself busy or retry (working) takes a slot. A helper that is only WAITING
# for helpers of its own is not busy/retry, so it takes NO slot: it has nothing
# to run until its helpers finish, and those helpers are counted at every level
# instead. Counting the waiting parent too would deadlock — a cap filled with
# waiting parents would admit none of the helpers they are waiting for.
WORKING_STATUS_TYPES = ("busy", "retry")


class HelperGateError(RuntimeError):
    """A gate read/reply could not be completed this round."""


def _http_get_json(url: str, timeout: float) -> Any:
    """Default GET seam over the serve's ``base_url`` (stdlib urllib)."""
    return _serve_http_json("GET", url, body=None, timeout=timeout)


def _http_post_status(url: str, body: dict[str, Any], timeout: float) -> int:
    """Default POST seam over the serve's ``base_url`` (stdlib urllib)."""
    return _serve_http_status("POST", url, body=body, timeout=timeout)


class HelperGate:
    """Hold the live helper cap: admit queued ``task`` asks up to ``cap``.

    ``serve_client`` is a :class:`harness.serve_client.ServeClient` (its
    ``base_url`` is used for the HTTP calls) or an in-memory fake exposing
    ``get_json(path)`` / ``post_json(path, body)``. ``lead_id`` is the lead
    session whose children are the helpers; when omitted it is learned from a
    pending ask's ``sessionID`` (and then remembered).
    """

    def __init__(
        self,
        serve_client: Any,
        cap: int,
        lead_id: str | None = None,
        *,
        log: Callable[[str], None] | None = None,
        fresh_window_s: float = FRESH_WINDOW_S,
        timeout: float = 5.0,
    ) -> None:
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ValueError(
                f"helpers cap must be a positive whole number, got {cap!r}"
            )
        self._serve = serve_client
        self._cap = cap
        self._lead_id = lead_id
        self._log = log
        self._fresh_window_s = float(fresh_window_s)
        self._timeout = float(timeout)
        # Ids already answered "once" this gate's lifetime: an answered ask
        # may linger in /permission for a poll and must not be answered twice.
        self._replied: set[str] = set()
        # Monotonic timestamps of replies still inside the fresh window.
        self._fresh: list[float] = []
        base = getattr(serve_client, "base_url", "")
        self._base_url = str(base).rstrip("/") if isinstance(base, str) else ""

    @property
    def cap(self) -> int:
        return self._cap

    # ── transport seams ────────────────────────────────────────────────────

    def _get_json(self, path: str) -> Any:
        getter = getattr(self._serve, "get_json", None)
        if callable(getter):
            return getter(path)
        if not self._base_url:
            raise HelperGateError("serve client exposes neither get_json nor base_url")
        return _http_get_json(self._base_url + path, self._timeout)

    def _post_reply(self, ask_id: str) -> None:
        path = f"/permission/{urllib.parse.quote(ask_id, safe='')}/reply"
        body = {"reply": "once"}
        poster = getattr(self._serve, "post_json", None)
        if callable(poster):
            result = poster(path, body)
        else:
            if not self._base_url:
                raise HelperGateError(
                    "serve client exposes neither post_json nor base_url"
                )
            result = _http_post_status(self._base_url + path, body, self._timeout)
        status = _status_of(result)
        if status is not None and not (200 <= status < 300):
            raise HelperGateError(f"POST {path}: expected 2xx, got {status}")

    def _children(self, lead_id: str) -> list[str]:
        reader = getattr(self._serve, "children", None)
        if callable(reader):
            payload: Any = reader(lead_id)
        else:
            quoted = urllib.parse.quote(lead_id, safe="")
            payload = self._get_json(f"/session/{quoted}/children")
        if not isinstance(payload, list):
            raise HelperGateError(
                f"children({lead_id}): expected a list, got {payload!r}"
            )
        ids: list[str] = []
        for item in payload:
            if isinstance(item, str) and item:
                ids.append(item)
            elif isinstance(item, dict):
                sid = item.get("id")
                if isinstance(sid, str) and sid:
                    ids.append(sid)
        return ids

    def _descendants(self, lead_id: str) -> list[str]:
        """Every helper under ``lead_id`` at every level, breadth-first.

        ``_children`` answers one level only; a helper may now start helpers
        of its own, so the gate walks the whole tree. Each session is visited
        once, so a malformed cycle cannot loop forever.
        """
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

    # ── the round ──────────────────────────────────────────────────────────

    def admit_ready(self) -> dict[str, int]:
        """Run one gate round and return ``{pending, admitted, working, cap}``.

        Raises on any failed read/reply; :meth:`run` catches and retries.
        """
        raw_asks = self._get_json("/permission")
        if not isinstance(raw_asks, list):
            raise HelperGateError(
                f"GET /permission: expected a list, got {type(raw_asks).__name__}"
            )
        asks = [a for a in raw_asks if isinstance(a, dict)]
        lead_id = self._resolve_lead(asks)

        payload = self._get_json("/session/status")
        if not isinstance(payload, dict):
            raise HelperGateError(
                f"GET /session/status: expected an object, got {type(payload).__name__}"
            )
        children = self._descendants(lead_id) if lead_id else []
        # Only a session whose OWN status is busy/retry takes a slot. A helper
        # that is only waiting for its own helpers is not busy/retry, so it is
        # not counted; its helpers are, at every level. That is what avoids a
        # two-level deadlock: waiting parents never crowd out the work they wait on.
        working = sum(
            1
            for child_id in children
            if isinstance(payload.get(child_id), dict)
            and payload[child_id].get("type") in WORKING_STATUS_TYPES
        )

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
                if working + len(self._fresh) >= self._cap:
                    break
                ask_id = ask["id"]
                self._post_reply(ask_id)
                self._replied.add(ask_id)
                self._fresh.append(time.monotonic())
                admitted += 1
                self._say(
                    f"admitted helper id={ask_id} "
                    f"description={_description_of(ask)!r} "
                    f"working={working} fresh={len(self._fresh)} "
                    f"pending={len(pending)} cap={self._cap}"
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
            for key in ("sessionID", "session_id"):
                value = ask.get(key)
                if isinstance(value, str) and value:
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
    "WORKING_STATUS_TYPES",
    "HelperGate",
    "HelperGateError",
]

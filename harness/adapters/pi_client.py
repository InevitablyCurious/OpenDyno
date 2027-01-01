"""Pi drive client: the ``HarnessClient`` surface over ``PiRpcClient``.

The runner's drive loop (``harness/adapters/challenge/serve.py``) speaks to a
live harness through :class:`harness.harness_contract.HarnessClient`. opencode's
``ServeClient`` (``harness/serve_client.py``) is the reference implementation;
this module implements the same names and semantics over Pi's
``pi --mode rpc`` stdio protocol (``harness.adapters.pi_harness.PiRpcClient``).

THE LOAD-BEARING CONTRACT is :meth:`PiClient.get_messages`: Pi's own
``get_messages`` AgentMessage list is translated into opencode 2.7.0's FLAT
message dicts (``type``, ``role``, ``tokens``, ``content``, ``finish``,
``error``, ``model``, ``time``, ``cost``), so every helper in
``harness.serve_transport`` (``extract_transcript_metrics``, ``billed_tokens``,
``classify_transport_anomaly``, ...) and ``opencode_harness.answered_by`` works
on Pi transcripts unchanged.

What Pi cannot do, stated honestly (documented per method below):

* Pi has no per-turn interrupt: ``interrupt`` and ``abort`` both stop the whole
  family (``clear_queue`` then ``abort`` on the lead RPC process).
* Pi emits no shell-job list; background accounting is a documented ``cant_do``
  (``running_shell_jobs`` is always ``[]``, ``shell_pid``/``shell_output_size``
  are ``None``, ``cancel_job`` is a no-op).
* Pi reports no self-compactions (``guard_killed_compactions_since`` is ``0``;
  ``wait_idle_detailed`` ignores ``compaction_watermark``).
* Pi has no SSE event stream: progress is sampled from the transcript plus
  ``get_state.messageCount`` instead of opencode's DeltaCounter.
* Pi's RPC exposes only the lead transcript and has no MCP-status command;
  ``wait_for_mcp`` runs the container's ``pi mcp list --json`` through the
  cell's exec seam (the same one :class:`DockerPiTransport` uses) and maps each
  server through ``harness.serve_client.tool_server_wrong``.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from harness.adapters.opencode_harness import answered_by
from harness.adapters.pi_harness import PiRpcError
from harness.harness_contract import (
    SessionMetrics,
    SessionUsage,
)
from harness.serve_client import (
    INSTRUMENT_FAULT,
    SPEND_LIMIT_WAIT_REASON,
    WORKER_DIED,
    progress_token_of,
    the_setup_isnt_ready,
    tool_call_running,
    tool_server_wrong,
)
from harness.serve_transport import (
    REASON_MODEL_SILENT,
    ServeClientError,
    billed_tokens,
    extract_transcript_metrics,
)

# Pi stop reasons -> the opencode finish word (same mapping the Pi conformance
# driver uses). ``classify_step_finish_reason`` normalizes the rest.
_FINISH = {
    "stop": "stop",
    "toolUse": "tool-calls",
    "length": "length",
    "error": "error",
    "aborted": "aborted",
    "pending": "pending",
    "deferred": "deferred",
}

# A Pi errorMessage often carries an HTTP status as a leading number
# (observed: ``400: {"message": "...", "type": "invalid_request_error"}``).
_ERROR_STATUS_RE = re.compile(r"^\s*(\d{3})\b")


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _count(value: Any) -> int:
    """An int token count; 0 for a value that was not carried."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _message_time(message: dict) -> dict:
    """Pi's millisecond ``timestamp`` -> opencode's ``time`` object."""
    ts = _as_int(message.get("timestamp"))
    if ts is None:
        return {}
    return {"created": ts, "completed": ts}


def _texts(content: Any) -> list[str]:
    """Plain text blocks of a Pi content value (string or block list)."""
    if isinstance(content, str):
        return [content]
    texts: list[str] = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                texts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    texts.append(text)
    return texts


def _text_content(content: Any) -> list[dict]:
    return [{"type": "text", "text": text} for text in _texts(content)]


def _opencode_tokens(usage: Any) -> dict:
    """Pi ``Usage`` -> opencode's token shape.

    Pi's ``reasoning`` is already included in ``output`` (Pi message-types.md);
    opencode reports the two disjoint and sums both when billing, so subtract
    it from ``output`` to keep ``extract_transcript_metrics``/``billed_tokens``
    from counting it twice.
    """
    usage = usage if isinstance(usage, dict) else {}
    output = _as_int(usage.get("output")) or 0
    reasoning = _as_int(usage.get("reasoning")) or 0
    if reasoning > 0 and output >= reasoning:
        output -= reasoning
    tokens: dict = {
        "input": _as_int(usage.get("input")) or 0,
        "output": output,
        "reasoning": reasoning,
        "cache": {
            "read": _as_int(usage.get("cacheRead")) or 0,
            "write": _as_int(usage.get("cacheWrite")) or 0,
        },
    }
    total = _as_int(usage.get("totalTokens"))
    if total is not None and total > 0:
        tokens["total"] = total
    return tokens


def _opencode_cost(usage: Any) -> float:
    """Pi ``usage.cost`` (per-kind object or a plain number) -> a USD float."""
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        return float(cost)
    if isinstance(cost, dict):
        total = cost.get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            return float(total)
    return 0.0


def _opencode_error(message: dict) -> dict | None:
    """Pi ``errorMessage`` -> opencode's ``error`` object ``{type, message, status}``.

    The status is parsed from a leading 3-digit code or a JSON payload so
    ``is_service_refusal`` and the relay signature classifiers keep working.
    """
    raw = message.get("error")
    if isinstance(raw, dict):
        err = dict(raw)
        err.setdefault("type", "error")
        err.setdefault("message", "")
        return err
    text = message.get("errorMessage")
    if not isinstance(text, str) or not text.strip():
        if isinstance(raw, str) and raw.strip():
            text = raw
        else:
            return None
    text = text.strip()
    status: int | None = None
    match = _ERROR_STATUS_RE.match(text)
    if match:
        status = int(match.group(1))
    kind = "error"
    brace = text.find("{")
    if brace != -1:
        try:
            parsed = json.loads(text[brace:])
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            value = parsed.get("type") or parsed.get("code")
            if isinstance(value, str) and value:
                kind = value
            if status is None:
                parsed_status = _as_int(parsed.get("status"))
                if parsed_status is not None:
                    status = parsed_status
    return {"type": kind, "message": text, "status": status}


def _tool_part(name: str, arguments: Any, result: dict | None) -> dict:
    """One opencode-shaped ``tool`` content entry (toolCall + its result)."""
    state: dict[str, Any] = {
        "status": "running",
        "input": arguments if isinstance(arguments, dict) else {},
        "output": None,
        "error": None,
        "metadata": {},
        "time": {},
    }
    if result is not None:
        text = "\n".join(_texts(result.get("content")))
        is_error = bool(result.get("isError"))
        state["status"] = "error" if is_error else "completed"
        state["output"] = None if is_error else text
        state["error"] = text if is_error else None
    return {"type": "tool", "name": name, "tool": name, "state": state}


def _assistant_content(content: Any, results_by_call: dict[str, dict]) -> list[dict]:
    parts: list[dict] = []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        return parts
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append({"type": "text", "text": block.get("text") or ""})
        elif btype == "thinking":
            parts.append(
                {
                    "type": "reasoning",
                    "text": block.get("thinking") or block.get("text") or "",
                }
            )
        elif btype == "toolCall":
            call_id = block.get("id")
            result = results_by_call.get(call_id) if isinstance(call_id, str) else None
            parts.append(
                _tool_part(
                    str(block.get("name") or ""),
                    block.get("arguments") or {},
                    result,
                )
            )
    return parts


def _assistant_message(
    message: dict, results_by_call: dict[str, dict]
) -> dict[str, Any]:
    usage = message.get("usage")
    stop_reason = message.get("stopReason")
    out: dict[str, Any] = {
        "type": "assistant",
        "role": "assistant",
        "content": _assistant_content(message.get("content"), results_by_call),
        "tokens": _opencode_tokens(usage),
        "finish": _FINISH.get(stop_reason, stop_reason),
        "error": _opencode_error(message),
        "cost": _opencode_cost(usage),
        "time": _message_time(message),
    }
    if isinstance(stop_reason, str):
        out["rawFinish"] = stop_reason
    provider = message.get("provider")
    model_id = message.get("model")
    if isinstance(provider, str) and provider:
        out["providerID"] = provider
    if isinstance(model_id, str) and model_id:
        out["modelID"] = model_id
        out["model"] = {
            "id": model_id,
            "providerID": provider if isinstance(provider, str) and provider else None,
        }
    return out


def _translate_messages(raw: list) -> list[dict[str, Any]]:
    """Pi AgentMessage list -> opencode-shaped flat message dicts.

    Adapted from the Pi conformance driver's ``_translate_messages`` so the
    same transcript joins hold: ``toolResult`` rows merge into the assistant
    ``toolCall`` part that made them, ``compactionSummary`` becomes an opencode
    ``compaction`` message (``status == "completed"``), and user/system rows
    keep their text content.
    """
    results_by_call: dict[str, dict] = {}
    for message in raw or []:
        if isinstance(message, dict) and message.get("role") == "toolResult":
            call_id = message.get("toolCallId")
            if isinstance(call_id, str):
                results_by_call[call_id] = message
    out: list[dict[str, Any]] = []
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            out.append(
                {
                    "type": "system",
                    "role": "system",
                    "content": _text_content(message.get("content")),
                    "time": _message_time(message),
                }
            )
            continue
        if role == "toolResult":
            continue  # merged into the assistant message's toolCall entry
        if role == "compactionSummary":
            out.append(
                {
                    "type": "compaction",
                    "role": "assistant",
                    "status": "completed",
                    "summary": True,
                    "finish": "stop",
                    "content": [{"type": "text", "text": message.get("summary") or ""}],
                    "error": None,
                    "time": _message_time(message),
                }
            )
            continue
        if role == "assistant":
            out.append(_assistant_message(message, results_by_call))
            continue
        out.append(
            {
                "type": role or "unknown",
                "role": role or "unknown",
                "content": _text_content(message.get("content")),
                "time": _message_time(message),
            }
        )
    return out


# ── the setup's MCP servers (``pi mcp list``) ───────────────────────────────

# Pi's ``pi mcp list`` states the wait keeps polling for; every other state is
# settled (a connected server with no tools is a settled fault).
_PI_MCP_UNSETTLED = frozenset({"connecting", "pending"})

# ``pi mcp list`` human first lines: ``<name>: <state> (<exposure>, <scope>)``.
_PI_MCP_HUMAN_HEAD = re.compile(
    r"^(?P<name>[A-Za-z0-9_-]+): (?P<state>"
    r"connected(?:, (?P<tools>\d+) tools?)?"
    r"|needs sign-in|disabled|failed|closed|disconnected|connecting|pending"
    r") \([^)]*\)$"
)
_PI_MCP_HUMAN_SKIP = (
    "  tools:",
    "  project override:",
    "  sign in with:",
    "  offers resources",
)


def _pi_mcp_json_unknown(stderr: str) -> bool:
    """True when the installed ``pi`` refused ``--json`` (an older wrapper)."""
    return bool(re.search(r"Unknown option:?\s+--json", stderr))


def _pi_mcp_json_entries(
    text: str,
) -> tuple[list[dict[str, Any]], list[str]] | None:
    """``pi mcp list --json`` stdout -> normalized entries + config errors.

    Shape (1.12.0): ``{"servers": [{name, enabled, exposure, state,
    tools: [names], error?}], "errors": [str], ...}``. None when the output is
    not that JSON (yet).
    """
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    raw_servers = payload.get("servers")
    if not isinstance(raw_servers, list):
        return None
    entries: list[dict[str, Any]] = []
    for server in raw_servers:
        if not isinstance(server, dict):
            continue
        name = server.get("name") or server.get("id")
        if not isinstance(name, str) or not name:
            continue
        tools = server.get("tools")
        if isinstance(tools, list):
            offered = len(tools)
        elif isinstance(tools, int) and not isinstance(tools, bool):
            offered = tools
        else:
            offered = 0
        state = server.get("state")
        entries.append(
            {
                "name": name,
                "enabled": server.get("enabled") is not False,
                "state": state if isinstance(state, str) and state else "failed",
                "offered": offered,
                "error": server.get("error"),
            }
        )
    raw_errors = payload.get("errors")
    errors = [str(item) for item in raw_errors] if isinstance(raw_errors, list) else []
    return entries, errors


def _pi_mcp_text_entries(
    text: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """The human ``pi mcp list`` output -> the same normalized shape."""
    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    current: dict[str, Any] | None = None
    after_head = 0
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        head = _PI_MCP_HUMAN_HEAD.match(line)
        if head:
            state = head.group("state")
            connected = state.startswith("connected")
            entries.append(
                {
                    "name": head.group("name"),
                    "enabled": state != "disabled",
                    "state": "connected"
                    if connected
                    else ("needs-auth" if state == "needs sign-in" else state),
                    "offered": int(head.group("tools") or 0),
                    "error": None,
                }
            )
            current = entries[-1]
            after_head = 0
            continue
        if line.startswith("config error: "):
            errors.append(line[len("config error: ") :])
            current = None
            continue
        if current is None or not line.strip():
            continue
        after_head += 1
        if after_head == 1 or line.startswith(_PI_MCP_HUMAN_SKIP):
            continue  # the transport line, then the tool list/notes
        if current["state"] not in ("connected", "disabled"):
            detail = line.strip()
            current["error"] = (
                f"{current['error']}\n{detail}" if current["error"] else detail
            )
    return entries, errors


def _pi_mcp_wrong(
    entries: list[dict[str, Any]],
    errors: list[str],
    *,
    timeout_s: float,
    location_directory: str,
) -> list[str]:
    """The shared fault sentences for every tool server that isn't right."""
    wrong: list[str] = []
    for entry in entries:
        if not entry["enabled"]:
            continue
        state = entry["state"]
        fault = tool_server_wrong(
            entry["name"],
            # A server still connecting at the deadline is the opencode
            # "pending": it never came up in time.
            status="pending" if state == "connecting" else state,
            offered=entry["offered"],
            error=entry["error"],
            timeout_s=timeout_s,
            location_directory=location_directory,
        )
        if fault is not None:
            wrong.append(fault)
    for error in errors:
        named = re.search(r'server "([^"]+)"', error)
        name = named.group(1) if named else "mcp.json"
        fault = tool_server_wrong(
            name,
            status="failed",
            offered=0,
            error=error,
            timeout_s=timeout_s,
            location_directory=location_directory,
        )
        if fault is not None:
            wrong.append(fault)
    return wrong


# ── the drive client ────────────────────────────────────────────────────────


class PiClient:
    """The same live-drive surface as opencode's ``ServeClient``, over Pi RPC.

    Wraps one :class:`harness.adapters.pi_harness.PiRpcClient` (one lead
    ``pi --mode rpc`` process). RPC failures surface as
    :class:`harness.serve_transport.ServeClientError` so the drive loop's
    existing error handling (failed busy probe => still busy, worker-died
    probe, observation-lost terminal) behaves identically for Pi.
    """

    def __init__(
        self,
        rpc: Any,
        *,
        exec_argv: Callable[[list[str]], list[str]] | None = None,
    ) -> None:
        self._rpc = rpc
        self.poll_interval = 0.5
        self.base_url = ""
        # The cell's ``(inner) -> argv`` prefix for non-RPC commands (``pi mcp
        # list``). A client over a DockerPiTransport inherits its seam; None
        # (statement/unit use) leaves wait_for_mcp a no-op.
        self._exec_argv = exec_argv
        if self._exec_argv is None:
            transport = getattr(rpc, "_transport", None)
            self._exec_argv = getattr(transport, "_exec_argv", None)
        # None on a normal client; a dict on an ``at_this_moment`` copy so
        # every transcript is read at most once for a moment's questions.
        self._message_cache: dict[str, list] | None = None

    # ── internal helpers ────────────────────────────────────────────────────

    def _rpc_call(self, what: str, fn: Callable[..., Any], *args: Any, **kwargs: Any):
        try:
            return fn(*args, **kwargs)
        except ServeClientError:
            raise
        except Exception as exc:  # noqa: BLE001 - RPC boundary -> ServeClientError
            raise ServeClientError(f"{what}: {exc}") from exc

    def _helper_ids(self, accessor: str) -> list[str]:
        fn = getattr(self._rpc, accessor, None)
        if not callable(fn):
            return []
        try:
            return list(fn())
        except Exception as exc:  # noqa: BLE001 - RPC boundary -> ServeClientError
            raise ServeClientError(f"{accessor}: {exc}") from exc

    def _fetch_messages(self, session_id: str) -> list:
        # Pi's RPC serves only the lead's transcript; a helper id ("call_1#0")
        # is not a Pi session, so never return the lead's rows under it.
        helper_ids = self._helper_ids("helper_ids")
        if session_id in helper_ids:
            return []
        raw = self._rpc_call(
            f"get_messages({session_id})", self._rpc.request, "get_messages"
        )
        messages = raw.get("messages") if isinstance(raw, dict) else None
        if not isinstance(messages, list):
            return []
        return _translate_messages(messages)

    # ── session lifecycle ───────────────────────────────────────────────────

    def create_session(self, title: str | None = None, agent: str | None = None) -> str:
        """Open (or reset) the lead Pi process and return its session id.

        Pi has no per-session agent selector, so ``agent`` is ignored.
        """
        _ = agent
        return self._rpc_call("create_session", self._rpc.open, title if title else "")

    def send_prompt(self, session_id: str, prompt: str) -> None:
        self._rpc_call("send_prompt", self._rpc.send, session_id, prompt)

    def interrupt(self, session_id: str) -> None:
        """Stop generation. Pi has no per-turn interrupt: abort is the whole stop."""
        self._rpc_call("interrupt", self._rpc.abort, session_id)

    def abort(self, session_id: str) -> None:
        """Clear queued messages then abort the lead RPC process (whole family)."""
        self._rpc_call("abort", self._rpc.abort, session_id)

    def close(self) -> None:
        self._rpc.close()

    # ── transcript + metrics ────────────────────────────────────────────────

    def get_messages(self, session_id: str) -> list:
        """The session's opencode-shaped transcript (oldest first).

        On an ``at_this_moment`` copy each session is read once and memoized.
        """
        cache = self._message_cache
        if cache is not None and session_id in cache:
            return cache[session_id]
        messages = self._fetch_messages(session_id)
        if cache is not None:
            cache[session_id] = messages
        return messages

    def metrics(self, session_id: str, *, since: int | None = None) -> dict:
        """``extract_transcript_metrics`` over the (optionally windowed) rows."""
        messages = self.get_messages(session_id)
        if since is not None:
            messages = messages[since:]
        return extract_transcript_metrics(messages)

    def session_progress_token(self, session_id: str) -> tuple:
        """Transcript + ``get_state.messageCount`` liveness marker (no SSE on Pi)."""
        messages = self.get_messages(session_id)
        token = progress_token_of(messages)
        payload = self._rpc_call(
            f"session_progress_token({session_id})", self._rpc.request, "get_state"
        )
        count = (
            _as_int(payload.get("messageCount")) if isinstance(payload, dict) else None
        )
        return (*token, count)

    def session_tool_running(self, session_id: str) -> bool:
        """Is a tool call in flight in the newest assistant message?"""
        return tool_call_running(self.get_messages(session_id))

    # ── who is working ──────────────────────────────────────────────────────

    def descendants(self, session_id: str) -> list[str]:
        """Every helper id Pi has tracked for this lead, at every level."""
        _ = session_id
        return self._helper_ids("helper_ids")

    def running_helpers(self, session_id: str) -> list[str]:
        """The helper ids whose tracked state is still ``working``."""
        _ = session_id
        return self._helper_ids("working_helper_ids")

    def session_busy(self, session_id: str) -> bool:
        """True when Pi's ``get_state`` says the family is busy or waiting."""
        state = self._rpc_call("session_busy", self._rpc.state, session_id)
        return state in ("busy", "waiting")

    def family_busy(self, lead_id: str, *, helper_ids: list[str] | None = None) -> bool:
        """Same as :meth:`session_busy` for the lead.

        Pi is lead-waits: helpers finish inside the lead's turn (``state()``
        already reports ``waiting`` while a subagent tool call runs), so nothing
        outlives the lead's turn except a leaked background program, which the
        teardown sweep handles separately.
        """
        _ = helper_ids
        return self.session_busy(lead_id)

    # ── shell jobs (Pi exposes no shell-job list) ───────────────────────────

    def running_shell_jobs(self, session_id: str) -> list[dict]:
        """Always empty: Pi's bash tool exposes no background job list."""
        _ = session_id
        return []

    def shell_pid(self, shell_id: str) -> int | None:
        _ = shell_id
        return None

    def shell_output_size(self, shell_id: str) -> int | None:
        _ = shell_id
        return None

    def cancel_job(self, job_id: str, *, quiet: bool = True) -> None:
        """No-op: Pi has no job list to cancel from."""
        _ = (job_id, quiet)
        return None

    def guard_killed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Always 0: Pi reports no compaction messages or compaction kills."""
        _ = (session_id, watermark)
        return 0

    # ── moment snapshot ─────────────────────────────────────────────────────

    def at_this_moment(self, known: dict[str, list] | None = None) -> "PiClient":
        """A fresh client over the same RPC whose ``get_messages`` is memoized.

        ``known`` transcripts are reused without reading; each other session is
        read once on first ask (mirrors ``ServeClient.at_this_moment``).
        """
        once = PiClient(self._rpc, exec_argv=self._exec_argv)
        once.poll_interval = self.poll_interval
        once.base_url = self.base_url
        once._message_cache = dict(known or {})
        return once

    # ── waiting ─────────────────────────────────────────────────────────────

    def connection_lost(self) -> bool:
        """True once the RPC stdio stream under Pi has ended (EOF, read/write
        failure, or close). False while the pipe is healthy."""
        probe = getattr(self._rpc, "connection_lost", None)
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - a probe failure is not proof of a loss
            return False

    def wait_busy(
        self, session_id: str, *, timeout_s: float = 60.0, since: int | None = None
    ) -> bool:
        """Poll :meth:`session_busy` until busy or ``timeout_s``.

        A failed probe counts as not-yet-busy (keep waiting). ``since`` is how
        many messages existed before the prompt: a turn that finished before
        the first probe (or refused at once) left an assistant message and is
        a pickup too.

        A lost RPC connection ends the wait at once as not-busy: the caller
        probes :meth:`connection_lost` and ends the run as an instrument fault
        instead of waiting out the grace period on a dead pipe.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.connection_lost():
                return False
            try:
                if self.session_busy(session_id):
                    return True
                if since is not None and any(
                    isinstance(message, dict) and message.get("type") == "assistant"
                    for message in self.get_messages(session_id)[since:]
                ):
                    return True
            except ServeClientError:
                if self.connection_lost():
                    return False
            time.sleep(self.poll_interval)
        return False

    def wait_idle(
        self, session_id: str, *, timeout_s: float = 600.0, **kwargs: Any
    ) -> bool:
        """Poll :meth:`wait_idle_detailed` until idle or timeout; True when idle."""
        reached, _ = self.wait_idle_detailed(session_id, timeout_s=timeout_s, **kwargs)
        return reached

    def wait_idle_detailed(
        self,
        session_id: str,
        *,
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
        """Poll until idle, a stall/liveness signal fires, or ``timeout_s`` expires.

        Reasons match ``ServeClient.wait_idle_detailed``: ``idle``, ``timeout``,
        ``stalled`` (a tool call never returned), ``model_silent`` (no tool call
        running and the model sent nothing for the stall bound), ``spend_limit``,
        ``worker_died`` and ``instrument_fault`` (the RPC stdio stream itself
        broke and can never answer again).

        Pi differences, documented: ``compaction_watermark`` is ignored (Pi
        reports no self-compactions, so the two-compactions stop cannot count
        them) and ``loop_kill_marker_dir`` is ignored (the loop-kill marker is
        an opencode-sidecar signal). ``progress_interval_s`` sets how often the
        progress token is sampled; Pi has no SSE DeltaCounter, so the token is
        ``(messages, content entries, get_state.messageCount)``.
        """
        _ = (loop_kill_marker_dir, turn_start_ts_ms, compaction_watermark)
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        helpers = [sid for sid in dict.fromkeys(helper_ids or ()) if sid != session_id]
        stall_deadline: float | None = None
        last_token: tuple | None = None
        next_progress_check = time.monotonic()
        next_spend_check = time.monotonic() + progress_interval_s
        at_work = helpers
        while True:
            if self.connection_lost():
                return False, INSTRUMENT_FAULT
            if deadline is not None and time.monotonic() >= deadline:
                return False, "timeout"
            if find_helpers is not None:
                at_work = [sid for sid in find_helpers() if sid != session_id]
                for sid in at_work:
                    if sid not in helpers:
                        helpers.append(sid)
            try:
                busy = (
                    self.family_busy(session_id, helper_ids=helpers)
                    if helpers
                    else self.session_busy(session_id)
                )
            except ServeClientError:
                if self.connection_lost():
                    return False, INSTRUMENT_FAULT
                busy = True
                if worker_alive is not None and not worker_alive():
                    return False, WORKER_DIED
            if not busy:
                # SETTLE RE-CHECK: a helper finishing and its message reaching
                # the lead can land between the status read and the lead waking.
                if settle_s > 0:
                    time.sleep(settle_s)
                    try:
                        busy = (
                            self.family_busy(session_id, helper_ids=helpers)
                            if helpers
                            else self.session_busy(session_id)
                        )
                    except ServeClientError:
                        if self.connection_lost():
                            return False, INSTRUMENT_FAULT
                        busy = True
                        if worker_alive is not None and not worker_alive():
                            return False, WORKER_DIED
                if not busy:
                    return True, "idle"
            now = time.monotonic()
            if spend_limit_reached is not None and now >= next_spend_check:
                next_spend_check = now + progress_interval_s
                if spend_limit_reached():
                    return False, SPEND_LIMIT_WAIT_REASON
            if stall_timeout_s is not None:
                if now >= next_progress_check:
                    next_progress_check = now + progress_interval_s
                    try:
                        token: tuple | None = self.session_progress_token(session_id)
                    except ServeClientError:
                        # A probe outage is not evidence of a stall: leave the
                        # existing deadline alone.
                        token = None
                    if token is not None:
                        if token != last_token:
                            last_token = token
                            stall_deadline = now + stall_timeout_s
                        elif stall_deadline is None:
                            stall_deadline = now + stall_timeout_s
                if stall_deadline is not None and now >= stall_deadline:
                    try:
                        running = self.session_tool_running(session_id)
                    except ServeClientError:
                        running = None
                    if running is True:
                        return False, "stalled"
                    if running is False:
                        return False, REASON_MODEL_SILENT
            time.sleep(self.poll_interval)

    # ── setup / readiness ───────────────────────────────────────────────────

    def _run_pi_mcp(
        self,
        exec_argv: Callable[[list[str]], list[str]],
        inner: list[str],
        timeout_s: float,
    ) -> tuple[str, str, int | None]:
        """Run one ``pi mcp ...`` in the cell -> (stdout, stderr, returncode)."""
        try:
            done = subprocess.run(
                exec_argv(inner),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "", str(exc), None
        return done.stdout or "", done.stderr or "", done.returncode

    def wait_for_mcp(self, **kwargs: Any) -> None:
        """Wait until the setup's MCP servers are up and offer tools.

        Runs the container's ``pi mcp list --json`` through the cell's exec seam
        (the same ``docker exec`` prefix :class:`DockerPiTransport` uses),
        polling while a server is still connecting or ``timeout_s`` runs out.
        ``--json`` is the 1.12.0 CLI's own output (exit 1 when a server is not
        connected, with valid JSON still on stdout); if the installed binary
        refuses the flag, the human ``pi mcp list`` output is parsed instead.
        Fault text comes from the shared ``tool_server_wrong`` /
        ``the_setup_isnt_ready`` pair, so a Pi run ends naming a missing server
        exactly as an opencode run does. A client with no exec seam (unit or
        statement use) does nothing.
        """
        exec_argv = self._exec_argv
        if exec_argv is None:
            return
        location_directory = str(kwargs.get("location_directory") or "")
        timeout_s = float(kwargs.get("timeout_s", 60.0))
        poll_interval_s = float(kwargs.get("poll_interval_s", self.poll_interval))
        settle_s = float(kwargs.get("settle_s", 0.0))
        started = time.monotonic()
        deadline = started + timeout_s
        use_json = True
        reading: tuple[list[dict[str, Any]], list[str]] | None = None
        detail = ""
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            inner = ["pi", "mcp", "list"] + (["--json"] if use_json else [])
            stdout, stderr, _rc = self._run_pi_mcp(
                exec_argv, inner, max(1.0, remaining)
            )
            detail = (stderr or stdout or "").strip()
            if use_json:
                reading = _pi_mcp_json_entries(stdout)
                if reading is None and _pi_mcp_json_unknown(stderr):
                    use_json = False
                    continue  # retry the human form at once
            else:
                reading = _pi_mcp_text_entries(stdout) if stdout.strip() else None
            waited = time.monotonic() - started
            unsettled = reading is None or any(
                entry["state"] in _PI_MCP_UNSETTLED
                for entry in reading[0]
                if entry["enabled"]
            )
            if (waited >= settle_s and not unsettled) or waited >= timeout_s:
                break
            time.sleep(poll_interval_s)
        if reading is None:
            fault = tool_server_wrong(
                "pi mcp list",
                status="failed",
                offered=0,
                error=detail or f"no output in {timeout_s:.0f} seconds",
                timeout_s=timeout_s,
                location_directory=location_directory,
            )
            wrong = [fault] if fault is not None else []
        else:
            wrong = _pi_mcp_wrong(
                reading[0],
                reading[1],
                timeout_s=timeout_s,
                location_directory=location_directory,
            )
        the_setup_isnt_ready(wrong)

    def providers(self) -> list:
        """Pi's configured models (``get_available_models.models``), else ``[]``."""
        try:
            payload = self._rpc.request("get_available_models")
        except Exception:  # noqa: BLE001 - best-effort model list
            return []
        models = payload.get("models") if isinstance(payload, dict) else None
        return models if isinstance(models, list) else []

    def health(self) -> dict:
        """``{"version": pi --version}`` (``None`` when the transport has none)."""
        version = None
        if hasattr(self._rpc, "version"):
            version = self._rpc_call("health", self._rpc.version)
        return {"version": version}

    def set_read_retry_observer(self, cb: Any) -> None:
        """No-op: Pi RPC has no HTTP read retries to observe."""
        _ = cb
        return None

    # ── billing / adapter additions ─────────────────────────────────────────

    def spend_usage(self, session_id: str) -> list[tuple[str | None, dict[str, int]]]:
        """Token lines for live spend metering: the lead then every helper.

        Pi's RPC serves only the lead's transcript, so the lead's line is
        :func:`billed_tokens` over ``get_messages`` at ``model=None`` (the run's
        own card). Helpers arrive on Pi's tool-execution events; each line is
        billed at the model Pi reported for that helper and carries its summed
        tokens. Pi's ``output`` already includes reasoning, so the five kinds
        are kept disjoint by splitting reasoning OUT of output (answers in
        ``output_tokens``, thinking in ``reasoning_tokens``).
        """
        lines: list[tuple[str | None, dict[str, int]]] = [
            (None, billed_tokens(self.get_messages(session_id)))
        ]
        helpers = self._rpc_call(
            f"helpers({session_id})", self._rpc.helpers, session_id
        )
        for helper in helpers or []:
            output = _count(helper.output)
            reasoning = _count(helper.reasoning)
            if reasoning > 0 and output >= reasoning:
                output -= reasoning
            lines.append(
                (
                    helper.model,
                    {
                        "input_tokens": _count(helper.input),
                        "output_tokens": output,
                        "reasoning_tokens": reasoning,
                        "cache_read_tokens": _count(helper.cache_read),
                        "cache_write_tokens": _count(helper.cache_write),
                    },
                )
            )
        return lines

    def usage(self, session: str) -> SessionUsage:
        """Cumulative lead-only usage summed over the transcript's calls."""
        messages = self.get_messages(session)
        metrics = extract_transcript_metrics(messages)
        billed = billed_tokens(messages)
        return SessionUsage(
            input=billed.get("input_tokens"),
            output=billed.get("output_tokens"),
            reasoning=billed.get("reasoning_tokens"),
            cache_read=billed.get("cache_read_tokens"),
            cache_write=billed.get("cache_write_tokens"),
            turns=metrics.get("turns"),
            cost=metrics.get("cost_usd"),
            model=answered_by(messages),
        )

    def session_metrics(self, session: str) -> SessionMetrics:
        """Current lead-only metrics from the transcript."""
        messages = self.get_messages(session)
        metrics = extract_transcript_metrics(messages)
        return SessionMetrics(
            input=metrics.get("input_tokens"),
            output=metrics.get("output_tokens"),
            reasoning=metrics.get("reasoning_tokens"),
            cache_read=metrics.get("cache_read_tokens"),
            cache_write=metrics.get("cache_write_tokens"),
            turns=metrics.get("turns"),
            cost=metrics.get("cost_usd"),
            model=answered_by(messages),
        )

    def transcript(self, session: str) -> list:
        """Raw opencode-shaped messages, the same read as :meth:`get_messages`."""
        return self.get_messages(session)

    def session_record_path(self) -> Path | None:
        """Pi's on-disk session JSONL path (``get_state.sessionFile``), else None."""
        raw = None
        try:
            fn = getattr(self._rpc, "session_file_path", None)
            if callable(fn):
                raw = fn()
            else:
                payload = self._rpc.request("get_state")
                raw = payload.get("sessionFile") if isinstance(payload, dict) else None
        except Exception:  # noqa: BLE001 - best-effort record path
            return None
        return Path(raw) if isinstance(raw, str) and raw else None

    def screen(self) -> str:
        """Pi has no screen surface: ``"none"``."""
        return "none"


__all__ = ["PiClient"]

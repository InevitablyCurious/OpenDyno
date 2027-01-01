"""Hermes 1.1.2 transport + drive client.

Hermes's only door is its shared gateway WebSocket ``/api/ws`` plus
``hooks.outbound`` HTTP pushes. The gateway runs inside the worker container on
an ephemeral ``127.0.0.1`` port the host cannot reach, so — exactly like Pi's
``DockerPiTransport`` — a small in-container Node driver
(``images/harness/hermes-driver.mjs``) owns the gateway child, the WebSocket
and the push receiver and relays everything over stdio, one JSON object per
line. :class:`HermesRpcClient` speaks that relay and exposes the contract
operations; :class:`HermesClient` is the ``HarnessClient`` (live-drive) surface
over it, mirroring :class:`harness.adapters.pi_client.PiClient`.

Protocol facts this translation relies on (stage-1 findings, ``harness/INFO.md``):

* ``session.create`` answers ``{session_id, revision, execution_generation}``;
  ``prompt.submit`` queues a turn and the turn ends with a ``message.complete``
  EVENT carrying ``status`` (``complete`` | ``error`` | ``interrupted``).
* ``session.mutate {operation:"compress"}`` is IN-PLACE on the WS path and needs
  ``request_id``, ``expected_revision``, ``expected_generation`` and
  ``payload:{}``; a conflict answers ``revision_conflict``/``stale_generation``
  with the fresh revision in ``error.data``.
* ``session.info.mcp_servers`` is the only reliable MCP status list: a dead
  server is ``status:"failed"``, an empty one is ``status:"connected"`` with
  ``tools: 0``; Hermes refuses neither.
* Usage counters come from push ``post_api_request`` events (``extra.usage``),
  never from ``session.stats`` (those counters reset at a compaction).
* Context ``used`` is the newest push ``post_api_request`` ``prompt_tokens``
  plus ``completion_tokens`` (prompt only when completion is absent) — never
  ``session.stats.context_tokens``, which resets at a compaction; the window
  comes from push ``context_length``, with
  ``session.stats.context_length`` only as a last resort.
* ``approval.request`` (a WS event, or a relayed ``server_request``) is
  answered with ``approval.respond {session_id, execution_generation,
  prompt_id, choice:"once"}`` for every request (including writes to
  AGENTS.md/CLAUDE.md/SOUL.md and Hermes's other protected paths).
* ``session.resume`` re-attaches an existing session and folds its
  ``pending`` list; a paused ``unknown`` admission is resolved with
  ``prompt.resolve_unknown`` so the lost turn ends ``terminal/interrupted``.

Everything this module can read is read-only; the only writes are the gateway
RPC commands the contract asks for.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from harness.agent_events import (
    AgentEventSink,
    reasoning_delta,
    step_ended,
    step_started,
    tool_called,
    tool_failed,
    tool_succeeded,
)
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    CompactResult,
    Context,
    Ended,
    Helper,
    SelfCompaction,
    SessionMetrics,
    SessionUsage,
)
from harness.live_stream import LiveStream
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
    extract_transcript_metrics,
)

# Toolsets passed to ``session.create`` unless the caller supplies its own.
DEFAULT_TOOLSETS = ("terminal", "file", "delegation", "memory", "skills")
# How long one gateway RPC command may take to answer.
REQUEST_TIMEOUT_S = 60.0
# One compress can run a long summarisation pass; the stage-1 driver used 660 s.
COMPACT_TIMEOUT_S = 660.0
# How long a background review may hold the next message before the hold is
# cut (the review itself keeps running; the hold is released and logged).
REVIEW_HOLD_TIMEOUT_S = 600.0
# Poll interval of the blocking review hold in ``send``.
REVIEW_HOLD_POLL_S = 0.05
# A helper's name is one line, never more than this many characters (D2).
HELPER_NAME_MAX = 60
# Stderr kept for loud error messages.
_STDERR_LIMIT = 64 * 1024

# The in-container driver lives in the harness image at /opt/bench; the host
# copy is the same file in this repository (used by HermesProcessTransport).
_REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVER_PATH = _REPO_ROOT / "images" / "harness" / "hermes-driver.mjs"

# The fixed context window the run config declares when neither a push nor
# ``session.stats`` has stated it yet.
DEFAULT_WINDOW = 262_144

# The choice that allows one approval in Hermes's approval.respond vocabulary
# (its prompts offer ``["once", "deny", ...]`` and refuse any other value).
ALLOW_APPROVAL_CHOICE = "once"


def _approval_allow_choice(choices: Any) -> str | None:
    """Hermes's allow choice for an approval prompt (``once``), when offered."""
    if not isinstance(choices, (list, tuple)):
        return ALLOW_APPROVAL_CHOICE
    return ALLOW_APPROVAL_CHOICE if ALLOW_APPROVAL_CHOICE in choices else None


class HermesRpcError(RuntimeError):
    """The Hermes transport failed or answered something unusable."""


class HermesBinaryMissing(HermesRpcError):
    """The hermes executable was not found on PATH (or HERMES_BIN)."""


class HermesCommandError(HermesRpcError):
    """The Hermes gateway answered a command with a JSON-RPC error."""

    def __init__(
        self,
        command: str,
        error: str,
        *,
        code: Any = None,
        data: Any = None,
    ) -> None:
        super().__init__(error)
        self.command = command
        self.error = error
        self.code = code
        self.data = data


def resolve_hermes_binary(env: Mapping[str, str], hermes_binary: str = "hermes") -> str:
    """Resolve the hermes executable from env ``HERMES_BIN`` or ``PATH``."""
    candidate = env.get("HERMES_BIN") if hermes_binary == "hermes" else None
    candidate = candidate or hermes_binary
    found = shutil.which(candidate, path=env.get("PATH", ""))
    if found is None:
        raise HermesBinaryMissing(
            f"hermes executable {candidate!r} not found on PATH "
            f"({env.get('PATH', '')!r}); install Hermes or set HERMES_BIN"
        )
    return found


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _pick_int(mapping: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = _as_int(mapping.get(key))
        if value is not None:
            return value
    return None


def _hermes_tokens(usage: Any) -> dict:
    """Hermes usage -> opencode's token shape (``control/events.mjs``).

    Hermes reports ``reasoning`` separately from ``output`` (observed
    ``output: 10, reasoning: 0``), so unlike Pi nothing is subtracted. Both the
    WS message usage spellings (``input``/``output``) and the push usage
    spellings (``prompt_tokens``/``completion_tokens``/``*_tokens``) are read.
    """
    u = usage if isinstance(usage, dict) else {}
    details = (
        u.get("prompt_tokens_details")
        if isinstance(u.get("prompt_tokens_details"), dict)
        else {}
    )
    cache = u.get("cache") if isinstance(u.get("cache"), dict) else {}
    input_tokens = _pick_int(u, "input", "prompt", "input_tokens", "prompt_tokens") or 0
    output_tokens = (
        _pick_int(u, "output", "completion", "output_tokens", "completion_tokens") or 0
    )
    reasoning = _pick_int(u, "reasoning", "reasoning_tokens") or 0
    cache_read = _as_int(details.get("cached_tokens"))
    if cache_read is None:
        cache_read = _as_int(cache.get("read"))
    if cache_read is None:
        cache_read = _pick_int(u, "cache_read", "cache_read_tokens", "cacheRead")
    cache_write = _as_int(details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = _as_int(cache.get("write"))
    if cache_write is None:
        cache_write = _pick_int(u, "cache_write", "cache_write_tokens", "cacheWrite")
    return {
        "input": input_tokens,
        "output": output_tokens,
        "reasoning": reasoning,
        "cache": {"read": cache_read or 0, "write": cache_write or 0},
    }


def _push_usage_fields(usage: Any) -> tuple[int, int, int, int, int]:
    """One push ``extra.usage`` -> (input, output, cache_read, cache_write, reasoning).

    Hermes's ``prompt_tokens`` is the WHOLE prompt (fresh + cache_read +
    cache_write) while ``input_tokens`` is the fresh bucket alone
    (``agent/usage_pricing.py::CanonicalUsage``), so prefer ``input_tokens`` and
    only subtract the cache split from ``prompt_tokens`` when it is absent.
    Hermes's ``output_tokens`` includes reasoning (its own bill charges output
    only), so reasoning is taken out of ``output_tokens``: the five kinds stay
    disjoint for ``Price.cost_usd``, which bills output and reasoning at the
    output rate.
    """
    u = usage if isinstance(usage, dict) else {}
    details = (
        u.get("prompt_tokens_details")
        if isinstance(u.get("prompt_tokens_details"), dict)
        else {}
    )
    completion_details = (
        u.get("completion_tokens_details")
        if isinstance(u.get("completion_tokens_details"), dict)
        else {}
    )
    cache_read = _as_int(details.get("cached_tokens"))
    if cache_read is None:
        cache_read = _pick_int(u, "cache_read_tokens", "cache_read", "cacheRead") or 0
    cache_write = _as_int(details.get("cache_write_tokens"))
    if cache_write is None:
        cache_write = (
            _pick_int(u, "cache_write_tokens", "cache_write", "cacheWrite") or 0
        )
    input_tokens = _pick_int(u, "input_tokens")
    if input_tokens is None:
        prompt_tokens = _pick_int(u, "prompt_tokens")
        if prompt_tokens is not None:
            input_tokens = max(0, prompt_tokens - cache_read - cache_write)
    output_tokens = _pick_int(u, "completion_tokens", "output_tokens") or 0
    reasoning = _pick_int(u, "reasoning_tokens", "reasoning")
    if reasoning is None:
        reasoning = _as_int(completion_details.get("reasoning_tokens")) or 0
    if reasoning > 0 and output_tokens >= reasoning:
        output_tokens -= reasoning
    return input_tokens or 0, output_tokens, cache_read, cache_write, reasoning


# Aux tasks Hermes already excludes from its own auxiliary bill; their push
# records are dropped here too so live usage and the offline bill agree.
_EXCLUDED_AUX_TASKS = frozenset({"moa_reference", "moa_aggregator"})
_AUX_USAGE_LOCK = threading.Lock()

# Hermes subagent words -> the contract's helper states (D5).
_SUBAGENT_STATUS_TO_STATE = {
    "completed": HELPER_FINISHED,
    "complete": HELPER_FINISHED,
    "success": HELPER_FINISHED,
    "succeeded": HELPER_FINISHED,
    "finished": HELPER_FINISHED,
    "done": HELPER_FINISHED,
    "ok": HELPER_FINISHED,
    "error": HELPER_ERROR,
    "failed": HELPER_ERROR,
    "failure": HELPER_ERROR,
    "timeout": HELPER_ERROR,
    "aborted": HELPER_ABORTED,
    "abort": HELPER_ABORTED,
    "interrupted": HELPER_ABORTED,
    "cancelled": HELPER_ABORTED,
    "canceled": HELPER_ABORTED,
    "stopped": HELPER_ABORTED,
}


def _short_name(value: Any) -> str:
    """A helper's name: one line, cut to 60 characters, never reworded."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:HELPER_NAME_MAX]


@dataclass
class _HelperRecord:
    """One helper (sub-agent) as the WS events and child pushes described it."""

    id: str
    subagent_id: str | None = None
    child_session_id: str | None = None
    name: str = ""
    model: str | None = None
    state: str = HELPER_UNKNOWN
    started: int | None = None
    ended: int | None = None
    moved: int | None = None
    used: int | None = None
    size: int | None = None
    error: str | None = None
    input: int | None = None
    output: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    reasoning: int | None = None
    turns: int = 0


def _error_text(value: Any) -> str:
    """A human string out of a Hermes error shape."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        message = value.get("message") or value.get("error") or value.get("detail")
        if isinstance(message, str) and message.strip():
            return message.strip()
        if message is not None:
            return str(message).strip()
    if value is not None:
        return str(value).strip()
    return ""


def _complete_error(payload: Mapping[str, Any]) -> str:
    for key in ("error", "error_message", "error_text"):
        text = _error_text(payload.get(key))
        if text:
            return text
    text = payload.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return ""


def _tool_error_text(payload: Mapping[str, Any]) -> str:
    result = payload.get("result")
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, str) and err.strip():
                return err.strip()
            if err is not None:
                return json.dumps(err, ensure_ascii=False)
        return result
    if result is not None:
        try:
            return json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(result)
    return ""


def _mcp_tools_offered(entry: Mapping[str, Any]) -> int:
    tools = entry.get("tools")
    if isinstance(tools, (list, dict)):
        return len(tools)
    offered = _as_int(tools)
    if offered is None:
        offered = _as_int(entry.get("tools_count"))
    if offered is None:
        offered = _as_int(entry.get("tool_count"))
    return offered if offered is not None else 0


class HermesTransport(Protocol):
    """The line-exchanging seam under :class:`HermesRpcClient`."""

    def start(self) -> None: ...
    def write_line(self, line: str) -> None: ...
    def read_line(self) -> str | None: ...
    def close(self) -> None: ...
    def version(self) -> str: ...
    @property
    def stderr_text(self) -> str: ...
    @property
    def closed(self) -> bool: ...


class HermesProcessTransport:
    """One ``node hermes-driver.mjs`` child in the caller's isolated env.

    For host/in-container unit use: the driver is spawned directly and owns the
    local ``hermes`` binary. Enforces the isolated env (``HERMES_HOME``,
    ``HOME``, ``HERMES_GATEWAY_LOCK_DIR``) before starting anything.
    """

    def __init__(
        self,
        env: Mapping[str, str],
        hermes_binary: str = "hermes",
        cwd: str | os.PathLike | None = None,
        driver_path: str | os.PathLike | None = None,
    ) -> None:
        missing = [
            key
            for key in ("HERMES_HOME", "HOME", "HERMES_GATEWAY_LOCK_DIR")
            if not env.get(key)
        ]
        if missing:
            raise HermesRpcError(
                "Hermes must run in an isolated home: missing " + ", ".join(missing)
            )
        self._env = dict(env)
        candidate = self._env.get("HERMES_BIN") if hermes_binary == "hermes" else None
        self._hermes_binary = candidate or hermes_binary
        self._env["HERMES_BIN"] = self._hermes_binary
        self._cwd = str(cwd) if cwd is not None else None
        if self._cwd is not None:
            self._env.setdefault("CWD", self._cwd)
        self._driver_path = (
            Path(driver_path) if driver_path is not None else DRIVER_PATH
        )
        if not self._driver_path.is_file():
            raise HermesRpcError(f"Hermes driver not found: {self._driver_path}")
        self._proc: subprocess.Popen[bytes] | None = None
        self._version: str | None = None
        self._stderr_chunks: list[bytes] = []
        self._stderr_len = 0
        self._stderr_thread: threading.Thread | None = None
        self._stderr_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed = False

    @property
    def model(self) -> str | None:
        """Hermes's model lives in config.yaml, not argv."""
        return None

    def start(self) -> None:
        if self._proc is not None:
            return
        argv = ["node", str(self._driver_path)]
        try:
            self._proc = subprocess.Popen(
                argv,
                cwd=self._cwd,
                env=self._env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise HermesRpcError(f"failed to start hermes driver: {exc}") from exc
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="hermes-driver-stderr", daemon=True
        )
        self._stderr_thread.start()
        self._closed = False

    def version(self) -> str:
        if self._version is not None:
            return self._version
        binary = resolve_hermes_binary(self._env, self._hermes_binary)
        try:
            done = subprocess.run(
                [binary, "--version"],
                cwd=self._cwd,
                env=self._env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HermesRpcError(f"could not read hermes version: {exc}") from exc
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if done.returncode != 0 or not lines:
            detail = (done.stderr or done.stdout or "").strip()
            raise HermesRpcError(
                f"hermes --version failed: {detail or done.returncode}"
            )
        self._version = lines[0]
        return self._version

    def write_line(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise HermesRpcError("hermes driver is not running")
        data = line.encode("utf-8")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise HermesRpcError(
                    f"could not write to hermes driver: {exc}; "
                    f"stderr: {self.stderr_text}"
                ) from exc

    def read_line(self) -> str | None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return None
        raw = proc.stdout.readline()
        if raw == b"":
            return None
        if raw.endswith(b"\n"):
            raw = raw[:-1]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        return raw.decode("utf-8", errors="replace")

    def _drain_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while True:
            chunk = proc.stderr.read1(4096)
            if not chunk:
                break
            with self._stderr_lock:
                if self._stderr_len < _STDERR_LIMIT:
                    kept = chunk[: _STDERR_LIMIT - self._stderr_len]
                    self._stderr_chunks.append(kept)
                    self._stderr_len += len(kept)

    @property
    def stderr_text(self) -> str:
        with self._stderr_lock:
            raw = b"".join(self._stderr_chunks)
        return raw.decode("utf-8", errors="replace").strip()

    @property
    def closed(self) -> bool:
        """True after :meth:`close` closed this transport (never before start)."""
        return self._closed

    def close(self) -> None:
        self._closed = True
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1)
        self._proc = None


class DockerHermesTransport:
    """One ``node hermes-driver.mjs`` child inside a worker container.

    The caller supplies ``exec_argv`` (a ``(inner: list[str]) -> list[str]``
    callable that prefixes ``docker exec -i -w /work <container>`` and the
    isolated ``-e`` env), the same seam :class:`DockerPiTransport` uses.
    """

    def __init__(
        self,
        exec_argv,
        *,
        cwd: str = "/work",
        driver_path: str = "/opt/bench/hermes-driver.mjs",
    ) -> None:
        self._exec_argv = exec_argv
        self._cwd = cwd
        self._driver_path = driver_path
        self._proc: subprocess.Popen[bytes] | None = None
        self._version: str | None = None
        self._stderr_chunks: list[bytes] = []
        self._stderr_len = 0
        self._stderr_thread: threading.Thread | None = None
        self._stderr_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed = False

    @property
    def model(self) -> str | None:
        """Hermes's model lives in config.yaml, not argv."""
        return None

    def start(self) -> None:
        if self._proc is not None:
            return
        argv = ["node", self._driver_path]
        try:
            self._proc = subprocess.Popen(
                self._exec_argv(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise HermesRpcError(
                f"failed to start hermes driver in the container: {exc}"
            ) from exc
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="hermes-driver-stderr", daemon=True
        )
        self._stderr_thread.start()
        self._closed = False

    def version(self) -> str:
        if self._version is not None:
            return self._version
        try:
            done = subprocess.run(
                self._exec_argv(["hermes", "--version"]),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HermesRpcError(f"could not read hermes version: {exc}") from exc
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if done.returncode != 0 or not lines:
            detail = (done.stderr or done.stdout or "").strip()
            raise HermesRpcError(
                f"hermes --version failed: {detail or done.returncode}"
            )
        self._version = lines[0]
        return self._version

    def write_line(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise HermesRpcError("hermes driver is not running")
        data = line.encode("utf-8")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise HermesRpcError(
                    f"could not write to hermes driver: {exc}; "
                    f"stderr: {self.stderr_text}"
                ) from exc

    def read_line(self) -> str | None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return None
        raw = proc.stdout.readline()
        if raw == b"":
            return None
        if raw.endswith(b"\n"):
            raw = raw[:-1]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        return raw.decode("utf-8", errors="replace")

    def _drain_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        while True:
            chunk = proc.stderr.read1(4096)
            if not chunk:
                break
            with self._stderr_lock:
                if self._stderr_len < _STDERR_LIMIT:
                    kept = chunk[: _STDERR_LIMIT - self._stderr_len]
                    self._stderr_chunks.append(kept)
                    self._stderr_len += len(kept)

    @property
    def stderr_text(self) -> str:
        with self._stderr_lock:
            raw = b"".join(self._stderr_chunks)
        return raw.decode("utf-8", errors="replace").strip()

    @property
    def closed(self) -> bool:
        """True after :meth:`close` closed this transport (never before start)."""
        return self._closed

    def close(self) -> None:
        self._closed = True
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1)
        self._proc = None


class HermesRpcClient:
    """Speaks the Hermes gateway relay and exposes the contract operations.

    One client owns one lead session on one gateway WebSocket (through the
    driver transport). Lines are read on a daemon thread and folded into
    state/transcript; commands are correlated by the string ``id`` the driver
    echoes back.
    """

    def __init__(
        self,
        transport: HermesTransport,
        *,
        window: int | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,
        now_ms: Callable[[], int] | None = None,
        agent_events_path: str | os.PathLike | None = None,
        toolsets: Sequence[str] | str | None = None,
        cwd: str = "/work",
        review_hold_timeout_s: float = REVIEW_HOLD_TIMEOUT_S,
        live_stream: LiveStream | None = None,
        helpers_model: str | None = None,
        aux_usage_path: str | os.PathLike | None = None,
    ) -> None:
        self._transport = transport
        self._live = live_stream
        self._aux_usage_path = str(aux_usage_path) if aux_usage_path else None
        # The run's qualified helpers model card key (e.g. ``box/small``);
        # Hermes sends its config's bare model id (``small``) on the wire, so
        # ``helpers()`` emits this qualified name to match opencode/Pi.
        self._helpers_model = helpers_model
        self._window = window
        self._window_cache: int | None = None
        self._timeout_s = timeout_s
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))
        self._review_hold_timeout_s = float(review_hold_timeout_s)
        self._toolsets = self._normalize_toolsets(toolsets)
        self._cwd = cwd or "/work"
        self._started = False
        self._closed = False
        self._connection_lost = False
        self._reader: threading.Thread | None = None
        self._version: str | None = None
        self._pending: dict[str, dict] = {}
        self._pending_lock = threading.Lock()
        self._request_counter = 0
        self._state_lock = threading.RLock()
        self._session_id: str | None = None
        self._opened = False
        self._revision: int | None = None
        self._execution_generation: int | None = None
        self._turn_active = False
        self._turn_seq = 0
        self._last_complete: dict | None = None
        self._last_end_kind: str | None = None
        self._message_error: str = ""
        # An interrupt was accepted for the active turn; its own
        # message.complete/message.error has not landed yet, so ended() must
        # report the abort instead of the previous turn's outcome.
        self._pending_abort = False
        # Helpers (sub-agents) folded from WS subagent.* events and push
        # post_api_request / on_session_end keyed by child session_id.
        self._helpers: dict[str, _HelperRecord] = {}
        self._working_helpers: set[str] = set()
        # Background review hold: a live next message supersedes (cancels)
        # an in-flight review, so the next message waits for review.complete
        # (or the cutoff). ``_review_cut`` counts reviews the cutoff released;
        # ``_review_waiting_complete`` stops a late push from the same review
        # re-arming the hold after a cut.
        self._review_active = False
        self._review_started_ms: int | None = None
        self._review_cut = 0
        self._review_waiting_complete = False
        self._event_counter = 0
        self._submission_counter = 0
        self._transcript: list[dict] = []
        self._current_assistant: dict | None = None
        self._tool_parts: dict[str, dict] = {}
        self._pending_user_text: str | None = None
        self._usage_totals = {
            "input": 0,
            "output": 0,
            "reasoning": 0,
            "cache_read": 0,
            "cache_write": 0,
            "turns": 0,
        }
        self._last_prompt_tokens: int | None = None
        self._last_completion_tokens: int | None = None
        self._answered_approvals: set[str] = set()
        self._event_sink = AgentEventSink(agent_events_path)

    @staticmethod
    def _normalize_toolsets(toolsets: Sequence[str] | str | None) -> list[str]:
        if toolsets is None:
            return list(DEFAULT_TOOLSETS)
        if isinstance(toolsets, str):
            return [part.strip() for part in toolsets.split(",") if part.strip()]
        return [str(part) for part in toolsets]

    # ── process lifetime ────────────────────────────────────────────────────

    def start(self) -> None:
        if self._closed:
            raise HermesRpcError("hermes RPC client is closed")
        if self._started:
            return
        self._transport.start()
        self._started = True
        self._reader = threading.Thread(
            target=self._read_loop, name="hermes-rpc-reader", daemon=True
        )
        self._reader.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._connection_lost = True
        try:
            self._transport.close()
        finally:
            self._fail_pending(HermesRpcError("hermes RPC client closed"))
            if self._reader is not None:
                self._reader.join(timeout=2)

    def version(self) -> str:
        if self._version is None:
            value = self._transport.version()
            if not isinstance(value, str) or not value.strip():
                raise HermesRpcError("hermes --version returned nothing")
            self._version = value.strip()
        return self._version

    @property
    def model(self) -> str | None:
        """Hermes's model lives in config.yaml, so the transport reports None."""
        value = getattr(self._transport, "model", None)
        return value if isinstance(value, str) and value else None

    def _stderr(self) -> str:
        value = getattr(self._transport, "stderr_text", "")
        if callable(value):
            value = value()
        return str(value or "")

    # ── line exchange ───────────────────────────────────────────────────────

    def connection_lost(self) -> bool:
        """True once the driver's stdio stream has ended or answered fatal."""
        if self._connection_lost or self._closed:
            return True
        return bool(getattr(self._transport, "closed", False))

    def _read_loop(self) -> None:
        try:
            while True:
                line = self._transport.read_line()
                if line is None:
                    break
                self._handle_line(line)
        except Exception as exc:  # noqa: BLE001 - surface as pending-request error
            self._connection_lost = True
            self._fail_pending(HermesRpcError(f"hermes reader failed: {exc}"))
            return
        self._connection_lost = True
        self._fail_pending(
            HermesRpcError(f"hermes driver ended; stderr: {self._stderr()}")
        )

    def _fail_pending(self, error: Exception) -> None:
        with self._pending_lock:
            slots = list(self._pending.values())
            self._pending.clear()
        for slot in slots:
            slot["error"] = error
            slot["event"].set()

    def _handle_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            record = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(record, dict):
            return
        record_type = record.get("type")
        if record_type == "response":
            self._resolve_response(record)
            return
        if record_type == "event":
            self._handle_event(record)
            return
        if record_type == "ready":
            version = record.get("version")
            if isinstance(version, str) and version.strip():
                with self._state_lock:
                    self._version = version.strip()
            return
        if record_type == "fatal":
            error = str(record.get("error") or "hermes driver failed")
            self._connection_lost = True
            self._fail_pending(HermesRpcError(error))
            return
        if record_type == "server_request":
            self._handle_server_request(record)
            return
        # unknown rows are parsed and kept out of the fold.

    def _handle_server_request(self, record: dict) -> None:
        if record.get("method") != "approval.request":
            return
        params = record.get("params")
        if not isinstance(params, dict):
            return
        nested = params.get("payload")
        payload = nested if isinstance(nested, dict) else params
        if "session_id" not in payload and isinstance(params.get("session_id"), str):
            payload = {**payload, "session_id": params["session_id"]}
        self._on_approval_request(payload)

    def _resolve_response(self, record: dict) -> None:
        request_id = record.get("id")
        if request_id is None:
            return
        key = str(request_id)
        with self._pending_lock:
            slot = self._pending.pop(key, None)
        if slot is None:
            return
        slot["response"] = record
        slot["event"].set()

    def request(self, command: str, **fields) -> dict:
        """Send one gateway command and wait for its matching response result."""
        return self._request(command, dict(fields), timeout_s=self._timeout_s)

    def _request(
        self, command: str, params: dict, *, timeout_s: float | None = None
    ) -> dict:
        self.start()
        if self.connection_lost():
            raise HermesRpcError(
                f"hermes RPC connection lost; stderr: {self._stderr()}"
            )
        timeout = self._timeout_s if timeout_s is None else timeout_s
        with self._pending_lock:
            self._request_counter += 1
            request_id = f"hermes-{self._request_counter}"
            slot = {"event": threading.Event(), "response": None, "error": None}
            self._pending[request_id] = slot
        payload = {"id": request_id, "command": command, "params": params}
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            self._transport.write_line(line)
        except Exception as exc:
            self._connection_lost = True
            with self._pending_lock:
                self._pending.pop(request_id, None)
            if isinstance(exc, HermesRpcError):
                raise
            raise HermesRpcError(f"could not send hermes {command}: {exc}") from exc
        if not slot["event"].wait(timeout):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise HermesRpcError(
                f"hermes {command} timed out after {timeout:.0f}s; "
                f"stderr: {self._stderr()}"
            )
        if slot["error"] is not None:
            raise slot["error"]
        response = slot["response"]
        if not isinstance(response, dict):
            raise HermesRpcError(f"hermes {command} produced no response")
        error = response.get("error")
        if isinstance(error, dict) and error:
            raise HermesCommandError(
                command,
                str(error.get("message") or "command failed"),
                code=error.get("code"),
                data=error.get("data"),
            )
        if error:
            raise HermesCommandError(command, str(error))
        result = response.get("result")
        data = result if isinstance(result, dict) else {}
        if command in ("session.create", "session.resume"):
            self._absorb_session_result(command, data)
        return data

    def _absorb_session_result(self, command: str, data: dict) -> None:
        ref = data.get("ref") if isinstance(data.get("ref"), dict) else {}
        session_id = (
            data.get("session_id")
            or ref.get("session_id")
            or data.get("stored_session_id")
        )
        revision = _as_int(data.get("revision"))
        generation = _as_int(data.get("execution_generation"))
        with self._state_lock:
            if (
                isinstance(session_id, str)
                and session_id
                and (self._session_id is None or command == "session.resume")
            ):
                self._session_id = session_id
            if revision is not None:
                self._revision = revision
            if generation is not None:
                self._execution_generation = generation

    # ── event folding ───────────────────────────────────────────────────────

    @staticmethod
    def _payload_session(payload: dict) -> str | None:
        for key in ("session_id", "sessionId", "stored_session_id"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        ref = payload.get("ref")
        if isinstance(ref, dict):
            value = ref.get("session_id")
            if isinstance(value, str) and value:
                return value
        return None

    def _handle_event(self, record: dict) -> None:
        event_type = record.get("event_type")
        if not isinstance(event_type, str):
            event_type = ""
        payload = record.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if record.get("source") == "push":
            self._handle_push(event_type, payload)
            return
        self._handle_ws_event(event_type, payload)

    def _handle_ws_event(self, event_type: str, payload: dict) -> None:
        is_subagent = event_type.startswith("subagent.") or event_type in (
            "subagent_stop",
            "subagent_start",
        )
        is_approval = event_type == "approval.request"
        with self._state_lock:
            sid = self._payload_session(payload)
            if self._session_id is None and sid is not None and not is_subagent:
                self._session_id = sid
            if (
                sid is not None
                and self._session_id is not None
                and sid != self._session_id
                and not is_subagent
                and not is_approval
            ):
                return
            revision = _as_int(payload.get("revision"))
            if revision is not None:
                self._revision = revision
            generation = _as_int(payload.get("execution_generation"))
            if generation is not None:
                self._execution_generation = generation
            pending = payload.get("pending")
            if isinstance(pending, list):
                for item in pending:
                    if not isinstance(item, dict):
                        continue
                    pgen = _as_int(item.get("execution_generation"))
                    if pgen is not None:
                        self._execution_generation = max(
                            self._execution_generation or 0, pgen
                        )
            context_length = _as_int(payload.get("context_length"))
            if (
                context_length is not None
                and context_length > 0
                and self._window is None
            ):
                self._window_cache = context_length
            self._event_counter += 1
        if event_type == "message.start":
            self._on_message_start(payload)
        elif event_type == "message.complete":
            self._on_message_complete(payload)
        elif event_type == "message.error":
            self._on_message_error(payload)
        elif event_type == "tool.start":
            self._on_tool_start(payload)
        elif event_type == "tool.complete":
            self._on_tool_complete(payload)
        elif event_type == "thinking.delta":
            text = payload.get("text")
            if isinstance(text, str) and text:
                self._emit_reasoning(text)
        elif event_type == "message.delta":
            delta = self._thinking_delta(payload)
            if delta:
                self._emit_reasoning(delta)
        elif event_type == "subagent.start":
            self._on_subagent_start(payload)
        elif event_type == "subagent.complete":
            self._on_subagent_complete(payload)
        elif event_type == "subagent.interrupt":
            self._on_subagent_interrupt(payload)
        elif event_type in ("subagent_stop", "subagent.stop"):
            self._on_subagent_stop(payload)
        elif event_type.startswith("subagent."):
            self._on_subagent_progress(payload)
        elif event_type == "review.start":
            self._review_start()
        elif event_type == "review.complete":
            self._review_complete()
        elif event_type == "review.superseded":
            self._review_superseded()
        elif event_type == "approval.request":
            self._on_approval_request(payload)

    def _on_approval_request(self, payload: dict) -> None:
        """Answer one approval with the allow choice (``once``).

        Every approval is answered, including Hermes's protected-instruction
        gate (AGENTS.md/CLAUDE.md/SOUL.md). The response is sent off the
        reader thread (``approval.respond`` is an RPC whose reply the reader
        thread must read).
        """
        prompt_id = payload.get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id:
            return
        choice = _approval_allow_choice(payload.get("choices"))
        if choice is None:
            return
        generation = _as_int(payload.get("execution_generation"))
        with self._state_lock:
            session_id = self._payload_session(payload) or self._session_id
            if generation is None:
                generation = self._execution_generation
            if (
                not isinstance(session_id, str)
                or not session_id
                or generation is None
                or prompt_id in self._answered_approvals
            ):
                return
            self._answered_approvals.add(prompt_id)
        threading.Thread(
            target=self._answer_approval,
            args=(session_id, generation, prompt_id, choice),
            name="hermes-approval-responder",
            daemon=True,
        ).start()

    def _answer_approval(
        self, session_id: str, generation: int, prompt_id: str, choice: str
    ) -> None:
        try:
            self.request(
                "approval.respond",
                session_id=session_id,
                execution_generation=generation,
                prompt_id=prompt_id,
                choice=choice,
            )
        except HermesRpcError:
            pass

    def _handle_push(self, event_type: str, payload: dict) -> None:
        name = event_type or payload.get("hook_event_name")
        if name == "post_compaction":
            # The lead's clean-up hook; helper accounting comes from the WS
            # subagent.* events and child post_api_request pushes, so nothing
            # to fold here yet.
            return
        if name == "on_session_end":
            self._on_push_session_end(payload)
            return
        if name in ("subagent_stop", "subagent.interrupt", "subagent.stop"):
            if name == "subagent.interrupt":
                self._on_subagent_interrupt(payload)
            else:
                self._on_subagent_stop(payload)
            return
        if name == "post_auxiliary_call":
            self._on_auxiliary_call(payload)
            return
        if name != "post_api_request":
            return
        with self._state_lock:
            session_id = payload.get("session_id")
            if not isinstance(session_id, str) or not session_id:
                return
            extra = payload.get("extra")
            extra = extra if isinstance(extra, dict) else {}
            usage = extra.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            context_length = _as_int(extra.get("context_length"))
            if session_id != self._session_id:
                if self._session_id is not None:
                    self._fold_helper_push(session_id, extra, usage, context_length)
                return
            # A fork turn (the background review) reuses the lead's session_id
            # but names its own task_id. Its usage still lands on the lead
            # (folded once below, never double-counted), and it arms the review
            # hold until review.complete or the cutoff.
            task_id = extra.get("task_id") or payload.get("task_id")
            if isinstance(task_id, str) and task_id and task_id != session_id:
                self._review_start_locked(self._now_ms())
            if (
                context_length is not None
                and context_length > 0
                and self._window is None
            ):
                self._window_cache = context_length
            prompt_tokens = _pick_int(usage, "prompt_tokens", "input_tokens")
            if prompt_tokens is not None:
                self._last_prompt_tokens = prompt_tokens
                self._last_completion_tokens = _pick_int(
                    usage, "completion_tokens", "output_tokens", "output", "completion"
                )
            (
                input_tokens,
                output_tokens,
                cache_read,
                cache_write,
                reasoning,
            ) = _push_usage_fields(usage)
            self._usage_totals["input"] += input_tokens
            self._usage_totals["output"] += output_tokens
            self._usage_totals["reasoning"] += reasoning
            self._usage_totals["cache_read"] += cache_read
            self._usage_totals["cache_write"] += cache_write
            self._usage_totals["turns"] += 1

    # ── auxiliary calls (the clean-up summary's model call) ─────────────────

    def _on_auxiliary_call(self, payload: dict) -> None:
        """Fold one ``post_auxiliary_call`` push (e.g. the compress summary).

        The clean-up summary call is turn-less, so the push carries
        ``session_id == ""`` and the record falls back to the lead session.
        Its five disjoint kinds land on the lead totals WITHOUT bumping
        ``turns``; with a path supplied, one JSON record is appended to the
        per-cell ``aux-usage.jsonl`` (best-effort, like the event sink).
        """
        extra = payload.get("extra") or {}
        if not isinstance(extra, dict):
            return
        usage = extra.get("usage")
        if not isinstance(usage, dict):
            return
        task = str(extra.get("aux_task") or "")
        if task in _EXCLUDED_AUX_TASKS:
            return
        inp, out, cache_read, cache_write, reasoning = _push_usage_fields(usage)
        with self._state_lock:
            session_id = str(payload.get("session_id") or self._session_id or "")
            self._usage_totals["input"] += inp
            self._usage_totals["output"] += out
            self._usage_totals["reasoning"] += reasoning
            self._usage_totals["cache_read"] += cache_read
            self._usage_totals["cache_write"] += cache_write
        path = self._aux_usage_path
        if not path:
            return
        record = {
            "session_id": session_id,
            "task": task,
            "model": str(extra.get("model") or ""),
            "response_model": str(extra.get("response_model") or ""),
            "provider": str(extra.get("provider") or ""),
            "api_request_id": str(extra.get("api_request_id") or ""),
            "input_tokens": inp,
            "output_tokens": out,
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "reasoning_tokens": reasoning,
        }
        line = json.dumps(record, ensure_ascii=False)
        with _AUX_USAGE_LOCK:
            try:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
            except OSError:
                pass

    # ── helper (sub-agent) folding ──────────────────────────────────────────

    @staticmethod
    def _subagent_info(payload: Mapping[str, Any]) -> dict[str, Any]:
        """One subagent event/push -> its helper identity and words.

        WS events carry the fields at the payload top level; push hooks carry
        them under ``extra`` (and ``body.extra``). ``session_id`` is never read
        as the child id: on a push it is the lead's id.
        """
        sources: list[Mapping[str, Any]] = [payload]
        extra = payload.get("extra")
        if isinstance(extra, dict):
            sources.append(extra)
        body = payload.get("body")
        if isinstance(body, dict):
            sources.append(body)
            body_extra = body.get("extra")
            if isinstance(body_extra, dict):
                sources.append(body_extra)

        def first_str(*keys: str) -> str | None:
            for source in sources:
                for key in keys:
                    value = source.get(key)
                    if isinstance(value, str) and value.strip():
                        return value
            return None

        return {
            "subagent_id": first_str("subagent_id", "subagentId", "child_subagent_id"),
            "child_session_id": first_str(
                "child_session_id", "childSessionId", "child_session"
            ),
            "goal": first_str("goal", "name", "task", "description", "child_goal"),
            "model": first_str("model", "provider_model", "model_name"),
            "status": first_str("status", "child_status"),
            "error": first_str(
                "error", "error_message", "error_text", "failure_class", "failure"
            ),
        }

    def _helper_for_subagent(self, subagent_id: str) -> _HelperRecord | None:
        record = self._helpers.get(subagent_id)
        if record is not None:
            return record
        for candidate in self._helpers.values():
            if candidate.subagent_id == subagent_id:
                return candidate
        return None

    def _helper_for_child(self, child_session_id: str) -> _HelperRecord | None:
        for candidate in self._helpers.values():
            if candidate.child_session_id == child_session_id:
                return candidate
        return None

    def _rename_helper(self, old_id: str, new_id: str) -> None:
        """Re-key a helper (e.g. a push-first placeholder adopts its subagent id).

        Insertion order is preserved (oldest first) and the working set follows.
        """
        if old_id == new_id or old_id not in self._helpers:
            return
        record = self._helpers[old_id]
        record.id = new_id
        reordered: dict[str, _HelperRecord] = {}
        for key, value in self._helpers.items():
            reordered[new_id if key == old_id else key] = value
        self._helpers = reordered
        if old_id in self._working_helpers:
            self._working_helpers.discard(old_id)
            self._working_helpers.add(new_id)

    def _resolve_helper(
        self,
        *,
        subagent_id: str | None,
        child_session_id: str | None,
        create: bool,
    ) -> _HelperRecord | None:
        """Find a helper by either id; create it and adopt subagent_id when known."""
        record = None
        if subagent_id:
            record = self._helper_for_subagent(subagent_id)
        if record is None and child_session_id:
            record = self._helper_for_child(child_session_id)
        helper_id = subagent_id or child_session_id
        if record is None:
            if not create or not helper_id:
                return None
            record = _HelperRecord(id=helper_id)
            self._helpers[helper_id] = record
        if subagent_id and record.id != subagent_id and record.subagent_id is None:
            self._rename_helper(record.id, subagent_id)
        if subagent_id:
            record.subagent_id = subagent_id
        if child_session_id:
            record.child_session_id = child_session_id
        return record

    def _on_subagent_start(self, payload: dict) -> None:
        now = self._now_ms()
        info = self._subagent_info(payload)
        with self._state_lock:
            record = self._resolve_helper(
                subagent_id=info["subagent_id"],
                child_session_id=info["child_session_id"],
                create=True,
            )
            if record is None:
                return
            if info["goal"]:
                record.name = info["goal"]
            if info["model"]:
                record.model = info["model"]
            record.state = HELPER_WORKING
            record.started = now
            record.ended = None
            record.moved = now
            record.error = None
            self._working_helpers.add(record.id)

    def _on_subagent_complete(self, payload: dict) -> None:
        now = self._now_ms()
        info = self._subagent_info(payload)
        with self._state_lock:
            record = self._resolve_helper(
                subagent_id=info["subagent_id"],
                child_session_id=info["child_session_id"],
                create=True,
            )
            if record is None:
                return
            status = (info["status"] or "").strip().lower()
            state = _SUBAGENT_STATUS_TO_STATE.get(status, HELPER_FINISHED)
            if info["goal"] and not record.name:
                record.name = info["goal"]
            if info["model"] and not record.model:
                record.model = info["model"]
            record.state = state
            record.ended = now
            record.moved = now
            if state == HELPER_ERROR and info["error"] and not record.error:
                record.error = info["error"]
            self._working_helpers.discard(record.id)

    def _on_subagent_interrupt(self, payload: dict) -> None:
        now = self._now_ms()
        info = self._subagent_info(payload)
        with self._state_lock:
            record = self._resolve_helper(
                subagent_id=info["subagent_id"],
                child_session_id=info["child_session_id"],
                create=False,
            )
            if record is None:
                return
            if record.state in (HELPER_WORKING, HELPER_UNKNOWN):
                record.state = HELPER_ABORTED
                record.ended = now
            record.moved = now
            self._working_helpers.discard(record.id)

    def _on_subagent_stop(self, payload: dict) -> None:
        """Batch-end (``subagent_stop``): settle only helpers not already done.

        Per-helper done is ``subagent.complete`` (WS) or child ``on_session_end``
        (push); ``subagent_stop`` lags to the batch end. A helper that already
        reached a terminal state keeps it; one still working settles to the
        stop's status when it names one, else ``aborted``.
        """
        now = self._now_ms()
        info = self._subagent_info(payload)
        status = (info["status"] or "").strip().lower()
        with self._state_lock:
            if info["subagent_id"] or info["child_session_id"]:
                record = self._resolve_helper(
                    subagent_id=info["subagent_id"],
                    child_session_id=info["child_session_id"],
                    create=False,
                )
                targets = [record] if record is not None else []
            else:
                targets = list(self._helpers.values())
            for record in targets:
                if record.state in (HELPER_WORKING, HELPER_UNKNOWN):
                    record.state = _SUBAGENT_STATUS_TO_STATE.get(status, HELPER_ABORTED)
                    record.ended = now
                record.moved = now
                self._working_helpers.discard(record.id)
            if not (info["subagent_id"] or info["child_session_id"]):
                self._working_helpers.clear()

    def _on_subagent_progress(self, payload: dict) -> None:
        """Any other ``subagent.*`` event: refresh an existing helper's liveness."""
        now = self._now_ms()
        info = self._subagent_info(payload)
        with self._state_lock:
            record = self._resolve_helper(
                subagent_id=info["subagent_id"],
                child_session_id=info["child_session_id"],
                create=False,
            )
            if record is None:
                return
            record.moved = now
            if info["model"] and not record.model:
                record.model = info["model"]
            if info["goal"] and not record.name:
                record.name = info["goal"]

    def _fold_helper_push(
        self,
        child_session_id: str,
        extra: Mapping[str, Any],
        usage: Mapping[str, Any],
        context_length: int | None,
    ) -> None:
        """One child ``post_api_request`` push: usage, newest used, window, model."""
        now = self._now_ms()
        task_id = extra.get("task_id")
        task_id = task_id if isinstance(task_id, str) and task_id else None
        record = self._helper_for_child(child_session_id)
        if record is None and task_id:
            record = self._helper_for_subagent(task_id)
        if record is None:
            # Start event was missed: a placeholder keeps the usage; a later
            # subagent.start adopts it (or its subagent id).
            record = _HelperRecord(
                id=task_id or child_session_id,
                subagent_id=task_id,
                child_session_id=child_session_id,
                state=HELPER_UNKNOWN,
                started=now,
                moved=now,
            )
            self._helpers[record.id] = record
        if record.child_session_id is None:
            record.child_session_id = child_session_id
        if task_id and record.subagent_id is None:
            record.subagent_id = task_id
        model = None
        for key in ("model", "provider_model", "model_name"):
            value = extra.get(key)
            if isinstance(value, str) and value.strip():
                model = value
                break
        if model:
            record.model = model
        if context_length is not None and context_length > 0:
            record.size = context_length
        prompt_tokens = _pick_int(usage, "prompt_tokens", "input_tokens")
        if prompt_tokens is not None:
            record.used = prompt_tokens
        input_tokens, output_tokens, cache_read, cache_write, reasoning = (
            _push_usage_fields(usage)
        )
        record.input = (record.input or 0) + input_tokens
        record.output = (record.output or 0) + output_tokens
        record.cache_read = (record.cache_read or 0) + cache_read
        record.cache_write = (record.cache_write or 0) + cache_write
        record.reasoning = (record.reasoning or 0) + reasoning
        record.turns += 1
        record.moved = now

    def _on_push_session_end(self, payload: dict) -> None:
        """A child's ``on_session_end`` push: the helper's per-helper done."""
        now = self._now_ms()
        session_id = payload.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return
        extra = payload.get("extra")
        extra = extra if isinstance(extra, dict) else {}
        with self._state_lock:
            if session_id == self._session_id:
                # The lead's own turn ends through message.complete.
                return
            task_id = extra.get("task_id")
            task_id = task_id if isinstance(task_id, str) and task_id else None
            record = self._helper_for_child(session_id)
            if record is None and task_id:
                record = self._helper_for_subagent(task_id)
            if record is None:
                return
            if record.child_session_id is None:
                record.child_session_id = session_id
            if extra.get("interrupted") is True:
                state = HELPER_ABORTED
            elif extra.get("failed") is True or extra.get("failure_class"):
                state = HELPER_ERROR
            else:
                state = HELPER_FINISHED
            if record.state in (HELPER_WORKING, HELPER_UNKNOWN):
                record.state = state
            record.ended = record.ended if record.ended is not None else now
            record.moved = now
            if state == HELPER_ERROR and not record.error:
                detail = _error_text(
                    extra.get("failure_class") or extra.get("turn_exit_reason")
                )
                if detail:
                    record.error = detail
            for key in ("model", "provider_model", "model_name"):
                value = extra.get(key)
                if isinstance(value, str) and value.strip():
                    record.model = value
                    break
            self._working_helpers.discard(record.id)

    # ── background-review hold ──────────────────────────────────────────────
    #
    # A live next message supersedes (cancels) an in-flight background review,
    # so the client holds the next message until the review ends. The review's
    # start arrives as the driver's ``review.start`` event (or a lead-session
    # ``post_api_request`` push whose ``task_id`` is not the lead session id);
    # its end is the authoritative ``review.complete`` event (agent.log's
    # "Background review complete"). The cutoff releases the hold if the review
    # never ends; the review itself is not cancelled and its usage stays folded.

    def _emit_review_locked(
        self,
        state: str,
        *,
        started_at: int | None = None,
        ended_at: int | None = None,
    ) -> None:
        """Emit one ``review`` row; caller holds ``_state_lock``. Never raises."""
        if self._live is None:
            return
        self._live.emit(
            "review",
            session_id=self._session_id,
            state=state,
            started_at=started_at,
            ended_at=ended_at,
        )

    def _review_start_locked(self, now: int) -> None:
        """Arm the review hold on the first signal of an in-flight review."""
        if self._review_active or self._review_waiting_complete:
            return
        self._review_active = True
        self._review_started_ms = now
        self._emit_review_locked("working", started_at=now)

    def _review_start(self) -> None:
        now = self._now_ms()
        with self._state_lock:
            self._review_start_locked(now)

    def _review_end_locked(self, *, superseded: bool) -> None:
        """End the review hold; a late end after the cutoff is a no-op row-wise."""
        if not self._review_active and not self._review_waiting_complete:
            return
        already_cut = self._review_waiting_complete
        started = self._review_started_ms
        self._review_active = False
        self._review_started_ms = None
        self._review_waiting_complete = False
        if not already_cut:
            self._emit_review_locked(
                "cut" if superseded else "finished",
                started_at=started,
                ended_at=self._now_ms(),
            )

    def _review_complete(self) -> None:
        """The authoritative review end: release the hold and re-arm for later reviews."""
        with self._state_lock:
            self._review_end_locked(superseded=False)

    def _review_superseded(self) -> None:
        """The review was superseded by a live message: end it, re-arm for later reviews."""
        with self._state_lock:
            self._review_end_locked(superseded=True)

    def _review_hold_active_locked(self, now: int) -> bool:
        """True while a review holds the next message; release at the cutoff.

        Caller holds ``_state_lock``. At the cutoff the hold is released and the
        cut counted; a late push from that same review does not re-arm the hold
        until its ``review.complete`` arrives.
        """
        if not self._review_active:
            return False
        started = self._review_started_ms
        timeout_s = self._review_hold_timeout_s
        if (
            started is not None
            and timeout_s > 0
            and now - started >= int(timeout_s * 1000)
        ):
            self._review_active = False
            self._review_started_ms = None
            self._review_cut += 1
            self._review_waiting_complete = True
            self._emit_review_locked("cut", started_at=started, ended_at=now)
            return False
        return True

    def review_hold_active(self) -> bool:
        """True while a background review holds the next message (cutoff applied)."""
        now = self._now_ms()
        with self._state_lock:
            return self._review_hold_active_locked(now)

    @property
    def review_cut(self) -> int:
        """How many in-flight reviews the hold cutoff released."""
        with self._state_lock:
            return self._review_cut

    def wait_for_review(self, *, poll_s: float = REVIEW_HOLD_POLL_S) -> None:
        """Block the next message until the review completes or the cutoff.

        The injectable clock decides the cutoff (a test can run it in
        milliseconds); a lost connection releases the wait so the caller's
        command fails normally instead of hanging.
        """
        while True:
            now = self._now_ms()
            with self._state_lock:
                active = self._review_hold_active_locked(now)
            if not active:
                return
            if self.connection_lost():
                with self._state_lock:
                    self._review_active = False
                    self._review_started_ms = None
                return
            time.sleep(poll_s)

    # ── transcript + board (state lock held by callers where noted) ─────────

    def _append_user_message(self, text: str, now: int) -> dict:
        message = {
            "type": "user",
            "role": "user",
            "content": [{"type": "text", "text": text}],
            "time": {"created": now},
        }
        self._transcript.append(message)
        return message

    def _ensure_assistant(self, now: int) -> dict:
        if self._current_assistant is None:
            message = {
                "type": "assistant",
                "role": "assistant",
                "content": [],
                "tokens": {},
                "finish": None,
                "error": None,
                "time": {"created": now},
            }
            self._transcript.append(message)
            self._current_assistant = message
        return self._current_assistant

    def _on_message_start(self, payload: dict) -> None:
        now = self._now_ms()
        with self._state_lock:
            user_text = payload.get("user_text")
            if self._pending_user_text is not None:
                self._pending_user_text = None
            elif isinstance(user_text, str) and user_text:
                self._append_user_message(user_text, now)
            self._ensure_assistant(now)
            session_id = self._session_id
        if self._event_sink.enabled:
            self._event_sink.emit(step_started(now, session_id))

    def _on_message_complete(self, payload: dict) -> None:
        now = self._now_ms()
        with self._state_lock:
            self._turn_active = False
            self._pending_abort = False
            self._turn_seq += 1
            self._last_complete = dict(payload)
            self._last_end_kind = "complete"
            self._message_error = ""
            assistant = self._ensure_assistant(now)
            text = payload.get("content")
            if not isinstance(text, str) or not text:
                text = payload.get("text")
            if (
                isinstance(text, str)
                and text
                and not any(
                    isinstance(part, dict) and part.get("type") == "text"
                    for part in assistant["content"]
                )
            ):
                assistant["content"].append({"type": "text", "text": text})
            assistant["tokens"] = _hermes_tokens(payload.get("usage"))
            status = payload.get("status")
            if isinstance(status, str):
                assistant["rawFinish"] = status
            if status == "complete":
                assistant["finish"] = "stop"
                assistant["error"] = None
            elif status in ("interrupted", "aborted", "cancelled"):
                assistant["finish"] = "aborted"
                assistant["error"] = None
            elif status in ("error", "failed"):
                assistant["finish"] = "error"
                detail = _complete_error(payload)
                assistant["error"] = {
                    "type": "error",
                    "message": detail or "turn failed",
                }
            else:
                assistant["finish"] = "error"
                detail = _complete_error(payload)
                assistant["error"] = (
                    {"type": "error", "message": detail} if detail else None
                )
            assistant["time"]["completed"] = now
            self._current_assistant = None
            self._tool_parts.clear()
            session_id = self._session_id
        if self._event_sink.enabled:
            self._event_sink.emit(
                step_ended(now, session_id, _hermes_tokens(payload.get("usage")))
            )

    def _on_message_error(self, payload: dict) -> None:
        now = self._now_ms()
        detail = (
            _complete_error(payload)
            or _error_text(payload.get("message"))
            or "message error"
        )
        with self._state_lock:
            self._turn_active = False
            self._pending_abort = False
            self._turn_seq += 1
            self._last_end_kind = "message.error"
            self._message_error = detail
            assistant = self._ensure_assistant(now)
            assistant["finish"] = "error"
            assistant["error"] = {"type": "error", "message": detail}
            assistant["time"]["completed"] = now
            self._current_assistant = None
            self._tool_parts.clear()

    def _on_tool_start(self, payload: dict) -> None:
        now = self._now_ms()
        tool = payload.get("tool_name") or payload.get("name")
        args = payload.get("args")
        call_id = payload.get("tool_call_id") or payload.get("tool_id")
        with self._state_lock:
            assistant = self._ensure_assistant(now)
            name = tool if isinstance(tool, str) and tool else "tool"
            part = {
                "type": "tool",
                "name": name,
                "tool": name,
                "state": {
                    "status": "running",
                    "input": args if isinstance(args, dict) else {},
                    "output": None,
                    "error": None,
                    "metadata": {},
                    "time": {"start": now},
                },
            }
            if isinstance(call_id, str) and call_id:
                self._tool_parts[call_id] = part
            assistant["content"].append(part)
            session_id = self._session_id
        if self._event_sink.enabled:
            self._event_sink.emit(tool_called(now, session_id, tool, args))

    def _on_tool_complete(self, payload: dict) -> None:
        now = self._now_ms()
        tool = payload.get("tool_name") or payload.get("name")
        args = payload.get("args")
        call_id = payload.get("tool_call_id") or payload.get("tool_id")
        is_error = bool(payload.get("is_error"))
        error_text = _tool_error_text(payload) if is_error else ""
        result = payload.get("result")
        if isinstance(result, str):
            output_text: str | None = result
        elif result is not None:
            try:
                output_text = json.dumps(result, ensure_ascii=False)
            except (TypeError, ValueError):
                output_text = str(result)
        else:
            output_text = None
        with self._state_lock:
            assistant = self._ensure_assistant(now)
            part = None
            if isinstance(call_id, str) and call_id:
                part = self._tool_parts.pop(call_id, None)
            name = tool if isinstance(tool, str) and tool else "tool"
            if part is None:
                part = {
                    "type": "tool",
                    "name": name,
                    "tool": name,
                    "state": {
                        "status": "running",
                        "input": args if isinstance(args, dict) else {},
                        "output": None,
                        "error": None,
                        "metadata": {},
                        "time": {"start": now},
                    },
                }
                assistant["content"].append(part)
            state = part["state"]
            state["status"] = "error" if is_error else "completed"
            state["output"] = None if is_error else output_text
            state["error"] = error_text if is_error else None
            state["time"]["end"] = now
            if name == "delegate_task":
                self._fold_delegate_task_results(result, now)
            session_id = self._session_id
        if self._event_sink.enabled:
            if is_error:
                error = {"message": error_text} if error_text else None
                self._event_sink.emit(tool_failed(now, session_id, tool, error))
            else:
                self._event_sink.emit(tool_succeeded(now, session_id, tool, args))

    def _fold_delegate_task_results(self, result: Any, now: int) -> None:
        """Fold ``delegate_task`` result entries into their helper records.

        Each entry names its helper (``subagent_id``/``task_id``) and carries
        the child's rich ``error`` text (e.g. ``"HTTP 400: …"``); the
        subagent events only carry the bare ``failure_class``. Caller holds
        ``_state_lock``.
        """
        parsed = result
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except ValueError:
                return
        if not isinstance(parsed, dict):
            return
        entries = parsed.get("results")
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            detail = _error_text(entry.get("error"))
            if not detail:
                continue
            subagent_id = entry.get("subagent_id") or entry.get("task_id")
            subagent_id = (
                subagent_id
                if isinstance(subagent_id, str) and subagent_id.strip()
                else None
            )
            child_session_id = entry.get("child_session_id")
            child_session_id = (
                child_session_id
                if isinstance(child_session_id, str) and child_session_id.strip()
                else None
            )
            if subagent_id is None and child_session_id is None:
                continue
            record = self._resolve_helper(
                subagent_id=subagent_id,
                child_session_id=child_session_id,
                create=False,
            )
            if record is None:
                continue
            record.error = detail
            if record.state in (HELPER_WORKING, HELPER_UNKNOWN):
                record.state = HELPER_ERROR
                if record.ended is None:
                    record.ended = now
            record.moved = now
            self._working_helpers.discard(record.id)

    @staticmethod
    def _thinking_delta(payload: dict) -> str:
        for key in ("thinking", "reasoning"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        kind = (
            payload.get("kind")
            or payload.get("channel")
            or payload.get("delta_type")
            or payload.get("segment_type")
        )
        if isinstance(kind, str) and kind.lower() in (
            "thinking",
            "reasoning",
            "thought",
        ):
            text = payload.get("text") or payload.get("delta")
            if isinstance(text, str) and text:
                return text
        return ""

    def _emit_reasoning(self, delta: str) -> None:
        if not self._event_sink.enabled:
            return
        now = self._now_ms()
        with self._state_lock:
            session_id = self._session_id
        self._event_sink.emit(reasoning_delta(now, session_id, delta))

    # ── contract operations ─────────────────────────────────────────────────

    def _require_open(self, session: str) -> None:
        if not self._opened or self._session_id is None:
            raise HermesRpcError("no Hermes session is open; call open(title) first")
        if session != self._session_id:
            raise HermesRpcError(
                f"session {session!r} is not the open Hermes session {self._session_id!r}"
            )

    def open(self, title: str) -> str:
        """Create the lead session and return its session id."""
        self.start()
        _ = title  # Hermes session.create takes no title
        data = self.request(
            "session.create",
            source="tool",
            cwd=self._cwd,
            toolsets=list(self._toolsets),
            yolo=True,
            ignore_rules=False,
        )
        ref = data.get("ref") if isinstance(data.get("ref"), dict) else {}
        session_id = data.get("session_id") or ref.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise HermesRpcError(
                f"hermes session.create returned no session_id: {data!r}"
            )
        with self._state_lock:
            self._session_id = session_id
            self._revision = _as_int(data.get("revision"))
            self._execution_generation = _as_int(data.get("execution_generation"))
            self._opened = True
            self._turn_active = False
            self._pending_abort = False
            self._turn_seq = 0
            self._last_complete = None
            self._last_end_kind = None
            self._message_error = ""
            self._event_counter = 0
            self._helpers.clear()
            self._working_helpers.clear()
            self._review_active = False
            self._review_started_ms = None
            self._review_cut = 0
            self._review_waiting_complete = False
            self._transcript.clear()
            self._current_assistant = None
            self._tool_parts.clear()
            self._pending_user_text = None
            self._usage_totals = {
                "input": 0,
                "output": 0,
                "reasoning": 0,
                "cache_read": 0,
                "cache_write": 0,
                "turns": 0,
            }
            self._last_prompt_tokens = None
            self._last_completion_tokens = None
            self._answered_approvals.clear()
        return session_id

    def resume(self, session: str) -> str:
        """Re-attach an existing session and resolve a lost ``unknown`` turn.

        Sends ``session.resume {session_id}`` (folded by
        :meth:`_absorb_session_result`), then — only when the resumed snapshot
        carries a pending ``unknown`` admission — sends ``prompt.resolve_unknown
        {session_id, admission_id, execution_generation}`` so the lost turn ends
        ``terminal/interrupted`` and the next turn runs.
        """
        self.start()
        data = self.request("session.resume", session_id=session)
        ref = data.get("ref") if isinstance(data.get("ref"), dict) else {}
        session_id = data.get("session_id") or ref.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise HermesRpcError(
                f"hermes session.resume returned no session_id: {data!r}"
            )
        with self._state_lock:
            self._session_id = session_id
            self._opened = True
            self._turn_active = data.get("running") is True
            self._pending_abort = False
        pending = data.get("pending")
        if not isinstance(pending, list):
            return session_id
        for item in pending:
            if not isinstance(item, dict) or item.get("status") != "unknown":
                continue
            admission_id = item.get("admission_id")
            generation = _as_int(item.get("execution_generation"))
            with self._state_lock:
                if generation is None:
                    generation = self._execution_generation
            if not isinstance(admission_id, str) or not admission_id:
                continue
            if generation is None:
                continue
            self.request(
                "prompt.resolve_unknown",
                session_id=session_id,
                admission_id=admission_id,
                execution_generation=generation,
            )
        return session_id

    def send(self, session: str, text: str) -> None:
        self._require_open(session)
        # A live message cancels an in-flight background review, so hold this
        # message until the review completes (or the cutoff releases it).
        self.wait_for_review()
        now = self._now_ms()
        with self._state_lock:
            self._turn_active = True
            self._pending_abort = False
            seq_before = self._turn_seq
            user_message = self._append_user_message(text, now)
            self._pending_user_text = text
            self._submission_counter += 1
            submission_id = (
                f"sub-{os.getpid()}-{self._submission_counter}-{uuid.uuid4().hex[:12]}"
            )
        try:
            self.request(
                "prompt.submit",
                session_id=session,
                submission_id=submission_id,
                text=text,
            )
        except Exception:
            with self._state_lock:
                if self._transcript and self._transcript[-1] is user_message:
                    self._transcript.pop()
                self._pending_user_text = None
                self._turn_active = False
            raise
        with self._state_lock:
            if self._turn_seq != seq_before:
                # message.complete landed while prompt.submit was in flight.
                self._turn_active = False

    def state(self, session: str) -> str:
        """``busy`` while a turn or background review runs, ``waiting`` while helpers work, else ``idle``.

        Hermes is lead-waits (inline): a turn runs until ``message.complete``.
        ``_working_helpers`` is filled from WS ``subagent.*`` events, so this
        returns ``waiting`` while any tracked helper still works. An in-flight
        background review reports ``busy`` (the next message is held for it; a
        review that outlasts the cutoff releases the hold).
        """
        self._require_open(session)
        now = self._now_ms()
        with self._state_lock:
            if self._review_hold_active_locked(now):
                return "busy"
            if self._turn_active:
                return "busy"
            if self._working_helpers:
                return "waiting"
        return "idle"

    def ended(self, session: str) -> Ended:
        """Classify the lead's last turn outcome (``message.complete``/``message.error``)."""
        self._require_open(session)
        with self._state_lock:
            kind = self._last_end_kind
            complete = self._last_complete
            message_error = self._message_error
            pending_abort = self._pending_abort
        if pending_abort:
            return Ended("aborted", "")
        if kind == "message.error":
            return Ended("error", message_error or "")
        if not isinstance(complete, dict):
            return Ended("error", "no completed turn")
        status = complete.get("status")
        if status == "complete":
            return Ended("finished")
        if isinstance(status, str) and status in (
            "interrupted",
            "aborted",
            "cancelled",
        ):
            return Ended("aborted", "")
        if isinstance(status, str) and status in ("error", "failed"):
            return Ended("error", _complete_error(complete))
        outcome = complete.get("outcome")
        if status is None and outcome == "completed":
            return Ended("finished")
        if outcome in ("cancelled", "interrupted", "aborted"):
            return Ended("aborted", "")
        if outcome in ("error", "failed"):
            return Ended("error", _complete_error(complete))
        return Ended(
            "error",
            _complete_error(complete) or f"unrecognised turn status {status!r}",
        )

    def context(self, session: str) -> Context:
        """The lead's context: ``used`` from the newest push request, ``size`` the window.

        ``session.stats`` counters (``context_tokens`` included) reset at a
        compaction, so ``used`` never comes from there; it is the newest push
        ``post_api_request`` ``prompt_tokens`` + ``completion_tokens`` (prompt
        only when the completion count is absent). The window comes from push
        ``context_length`` (or the configured window), with
        ``session.stats.context_length`` only as a last resort.
        """
        self._require_open(session)
        with self._state_lock:
            prompt = self._last_prompt_tokens
            completion = self._last_completion_tokens
            used = (
                prompt + completion
                if prompt is not None and completion is not None
                else prompt
            )
            cached_window = self._window_cache
        if cached_window is not None:
            size = cached_window
        elif self._window is not None:
            size = self._window
        else:
            size = None
            stats: dict | None = None
            try:
                stats = self.request("session.stats", session_id=session)
            except HermesCommandError:
                stats = None
            if isinstance(stats, dict):
                context_length = _as_int(stats.get("context_length"))
                if context_length is not None and context_length > 0:
                    size = context_length
                    with self._state_lock:
                        self._window_cache = context_length
            if size is None:
                size = DEFAULT_WINDOW
        return Context(used, size)

    def compact(self, session: str) -> CompactResult:
        """ONE manual compress attempt (``session.mutate`` in-place), idle afterwards."""
        self._require_open(session)
        before: int | None = None
        try:
            before = self.context(session).used
        except HermesRpcError:
            before = None
        data: dict | None = None
        failure = ""
        for attempt in range(2):
            with self._state_lock:
                revision = self._revision
                generation = self._execution_generation
            request_id = (
                f"req-{os.getpid()}-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
            )
            params = {
                "session_id": session,
                "request_id": request_id,
                "expected_revision": revision,
                "operation": "compress",
                "payload": {},
                "expected_generation": generation,
            }
            try:
                data = self._request(
                    "session.mutate", params, timeout_s=COMPACT_TIMEOUT_S
                )
                failure = ""
                break
            except HermesCommandError as exc:
                failure = exc.error or str(exc)
                extra = exc.data if isinstance(exc.data, dict) else {}
                fresh_revision = _as_int(extra.get("revision"))
                if (
                    attempt == 0
                    and exc.error in ("revision_conflict", "stale_generation")
                    and fresh_revision is not None
                ):
                    with self._state_lock:
                        self._revision = fresh_revision
                        fresh_generation = _as_int(extra.get("execution_generation"))
                        if fresh_generation is not None:
                            self._execution_generation = fresh_generation
                    continue
                data = None
                break
            except HermesRpcError as exc:
                failure = str(exc)
                data = None
                break
        if data is None:
            try:
                self.abort(session)
            except HermesRpcError:
                pass
            return CompactResult("failed", failure or "compress failed", before)
        with self._state_lock:
            revision = _as_int(data.get("revision"))
            if revision is not None:
                self._revision = revision
            generation = _as_int(data.get("execution_generation"))
            if generation is not None:
                self._execution_generation = generation
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        noop = data.get("noop") if "noop" in data else summary.get("noop")
        status = data.get("status")
        if noop is True or status == "noop":
            return CompactResult("nothing_to_compact", "", before)
        if status is None and noop is False:
            return CompactResult("completed", "", before)
        reason = data.get("error")
        if not isinstance(reason, str) or not reason:
            reason = data.get("message")
        if not isinstance(reason, str) or not reason:
            reason = status if isinstance(status, str) and status else ""
        if not reason:
            reason = failure or "compress failed"
        try:
            self.abort(session)
        except HermesRpcError:
            pass
        return CompactResult("failed", reason, before)

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """Always empty: Hermes's own clean-up is off for OpenDyno runs."""
        self._require_open(session)
        return []

    def _qualified_helper_model(self, model: str | None) -> str | None:
        """Emit the qualified helpers model when the recorded model matches it.

        Hermes sends its config's bare model id (``small``) on the wire while
        opencode/Pi report the qualified card key (``box/small``). Only a
        recorded value equal to the configured helpers model or its bare
        suffix is qualified; any other value passes through untouched.
        """
        configured = self._helpers_model
        if not configured or not model:
            return model
        bare = configured.rsplit("/", 1)[-1]
        if model == configured or model == bare:
            return configured
        return model

    def helpers(self, session: str) -> list[Helper]:
        """The session's helpers (sub-agents), oldest first, from WS + pushes.

        One record per Hermes ``subagent_id`` (or child session id until the
        start event names one); each is a level-1 child of the lead. Usage and
        the newest ``used``/``size`` come from the child's ``post_api_request``
        pushes; state comes from ``subagent.start``/``subagent.complete`` and
        both child ``on_session_end`` and the WS ``subagent.*`` events.
        """
        self._require_open(session)
        with self._state_lock:
            lead_id = self._session_id
            records = list(self._helpers.values())
            return [
                Helper(
                    id=record.id,
                    round=1,
                    parent=lead_id,
                    name=_short_name(record.name),
                    kind=None,
                    state=record.state,
                    started=record.started,
                    ended=record.ended,
                    used=record.used,
                    size=record.size,
                    moved=record.moved,
                    error=record.error,
                    level=1,
                    model=self._qualified_helper_model(record.model),
                    input=record.input,
                    output=record.output,
                    cache_read=record.cache_read,
                    cache_write=record.cache_write,
                    cost=None,
                    turns=record.turns,
                )
                for record in records
            ]

    def helper_ids(self) -> list[str]:
        """Ids of tracked helpers, oldest first."""
        with self._state_lock:
            return list(self._helpers)

    def working_helper_ids(self) -> list[str]:
        """Ids of tracked helpers still working, oldest first."""
        with self._state_lock:
            return [
                helper_id
                for helper_id in self._helpers
                if helper_id in self._working_helpers
            ]

    def abort(self, session: str) -> None:
        """Interrupt the lead turn, clear the active-turn flag, and end any review hold.

        An accepted interrupt on an active turn leaves a pending-abort mark so
        ``ended()`` reports ``aborted`` immediately, until the interrupt's own
        ``message.complete``/``message.error`` (or the next ``send``/``open``)
        clears it. An in-flight background review is superseded (ended with a
        ``cut`` row), just as a live next message supersedes it.
        """
        self._require_open(session)
        with self._state_lock:
            generation = self._execution_generation
            seq_before = self._turn_seq
            pending = self._turn_active
            if pending:
                self._pending_abort = True
        try:
            self.request(
                "session.interrupt",
                session_id=session,
                execution_generation=generation,
            )
        except Exception:
            with self._state_lock:
                if pending:
                    self._pending_abort = False
            raise
        else:
            with self._state_lock:
                if self._turn_seq != seq_before:
                    # The end event already landed while interrupt was in flight.
                    self._pending_abort = False
        finally:
            with self._state_lock:
                self._turn_active = False
                if self._review_active or self._review_waiting_complete:
                    self._review_end_locked(superseded=True)

    def session_record_path(self) -> None:
        """Hermes has no session JSONL path here; the adapter/worker exports HERMES_HOME."""
        return

    def _lead_totals(self, session: str) -> dict | None:
        with self._state_lock:
            if self._session_id is None or session != self._session_id:
                return None
            return dict(self._usage_totals)

    def usage_totals(self) -> dict[str, int]:
        """The lead's billed tokens by kind, from push ``post_api_request`` events.

        The five keys match :func:`harness.serve_transport.billed_tokens`
        (``input_tokens``, ``output_tokens``, ``reasoning_tokens``,
        ``cache_read_tokens``, ``cache_write_tokens``); the buckets are disjoint,
        so ``Price.cost_usd`` prices each kind at its own rate.
        """
        with self._state_lock:
            totals = dict(self._usage_totals)
        return {
            "input_tokens": totals["input"],
            "output_tokens": totals["output"],
            "reasoning_tokens": totals["reasoning"],
            "cache_read_tokens": totals["cache_read"],
            "cache_write_tokens": totals["cache_write"],
        }

    def helper_totals(self, session: str) -> list[tuple[str | None, dict[str, int]]]:
        """Each helper's qualified model and summed billed tokens, oldest first."""
        self._require_open(session)
        with self._state_lock:
            records = list(self._helpers.values())
            return [
                (
                    self._qualified_helper_model(record.model),
                    {
                        "input_tokens": _count(record.input),
                        "output_tokens": _count(record.output),
                        "reasoning_tokens": _count(record.reasoning),
                        "cache_read_tokens": _count(record.cache_read),
                        "cache_write_tokens": _count(record.cache_write),
                    },
                )
                for record in records
            ]

    def usage(self, session: str) -> SessionUsage:
        """LEAD-ONLY cumulative usage summed from push ``post_api_request`` events."""
        totals = self._lead_totals(session)
        if totals is None or not totals["turns"]:
            return SessionUsage()
        return SessionUsage(
            input=totals["input"],
            output=totals["output"],
            reasoning=totals["reasoning"],
            cache_read=totals["cache_read"],
            cache_write=totals["cache_write"],
            turns=totals["turns"],
        )

    def session_metrics(self, session: str) -> SessionMetrics:
        """LEAD-ONLY current metrics; mirrors :meth:`usage`."""
        totals = self._lead_totals(session)
        if totals is None or not totals["turns"]:
            return SessionMetrics()
        return SessionMetrics(
            input=totals["input"],
            output=totals["output"],
            reasoning=totals["reasoning"],
            cache_read=totals["cache_read"],
            cache_write=totals["cache_write"],
            turns=totals["turns"],
        )

    def transcript(self, session: str) -> list[dict]:
        """The lead's opencode-shaped transcript accumulated from WS events."""
        with self._state_lock:
            if self._session_id is None or session != self._session_id:
                return []
            return copy.deepcopy(self._transcript)

    def event_counter(self) -> int:
        """Monotonic count of lead WS events folded (progress liveness marker)."""
        with self._state_lock:
            return self._event_counter


def _count(value: Any) -> int:
    """An int token count; 0 for a value that was not carried."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class HermesClient:
    """The same live-drive surface as opencode's ``ServeClient``, over Hermes RPC.

    Wraps one :class:`HermesRpcClient`. RPC failures surface as
    :class:`harness.serve_transport.ServeClientError` so the drive loop's
    existing error handling behaves identically for Hermes.
    """

    def __init__(self, rpc: Any) -> None:
        self._rpc = rpc
        self.poll_interval = 0.5
        self.base_url = ""
        # None on a normal client; a dict on an ``at_this_moment`` copy so
        # every transcript is read at most once for a moment's questions.
        self._message_cache: dict[str, list] | None = None

    # ── internal helpers ────────────────────────────────────────────────────

    def _rpc_call(self, what: str, fn: Callable[..., Any], *args: Any, **kwargs: Any):
        try:
            return fn(*args, **kwargs)
        except ServeClientError:
            raise
        except Exception as exc:
            raise ServeClientError(f"{what}: {exc}") from exc

    def _helper_ids(self, accessor: str) -> list[str]:
        fn = getattr(self._rpc, accessor, None)
        if not callable(fn):
            return []
        try:
            return list(fn())
        except Exception as exc:
            raise ServeClientError(f"{accessor}: {exc}") from exc

    def _fetch_messages(self, session_id: str) -> list:
        # Hermes's relay only carries the lead's transcript; a helper id is
        # not the lead's session, so never return lead rows under it.
        helper_ids = self._helper_ids("helper_ids")
        if session_id in helper_ids:
            return []
        fn = getattr(self._rpc, "transcript", None)
        if not callable(fn):
            return []
        rows = self._rpc_call(f"transcript({session_id})", fn, session_id)
        return rows if isinstance(rows, list) else []

    # ── session lifecycle ───────────────────────────────────────────────────

    def create_session(self, title: str | None = None, agent: str | None = None) -> str:
        """Create the lead Hermes session and return its session id.

        Hermes has no per-session agent selector, so ``agent`` is ignored.
        """
        _ = agent
        return self._rpc_call("create_session", self._rpc.open, title if title else "")

    def resume_session(self, session_id: str) -> str:
        """Resume an existing Hermes session and resolve a lost unknown turn."""
        return self._rpc_call("resume_session", self._rpc.resume, session_id)

    def send_prompt(self, session_id: str, prompt: str) -> None:
        self._rpc_call("send_prompt", self._rpc.send, session_id, prompt)

    def interrupt(self, session_id: str) -> None:
        """Stop generation (same whole-lead stop as :meth:`abort`)."""
        self._rpc_call("interrupt", self._rpc.abort, session_id)

    def abort(self, session_id: str) -> None:
        """Interrupt the lead turn and clear the active-turn flag."""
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
        """Transcript + WS event counter liveness marker (no SSE on Hermes)."""
        messages = self.get_messages(session_id)
        token = progress_token_of(messages)
        probe = getattr(self._rpc, "event_counter", None)
        marker = (
            self._rpc_call("session_progress_token", probe) if callable(probe) else 0
        )
        return (*token, marker)

    def session_tool_running(self, session_id: str) -> bool:
        """Is a tool call in flight in the newest assistant message?"""
        return tool_call_running(self.get_messages(session_id))

    # ── who is working ──────────────────────────────────────────────────────

    def descendants(self, session_id: str) -> list[str]:
        """Every helper id Hermes has tracked for this lead."""
        _ = session_id
        return self._helper_ids("helper_ids")

    def running_helpers(self, session_id: str) -> list[str]:
        """The helper ids whose tracked state is still ``working``."""
        _ = session_id
        return self._helper_ids("working_helper_ids")

    def session_busy(self, session_id: str) -> bool:
        """True when the lead's turn is active, helpers work, or a review is in flight."""
        state = self._rpc_call("session_busy", self._rpc.state, session_id)
        return state in ("busy", "waiting")

    def family_busy(self, lead_id: str, *, helper_ids: list[str] | None = None) -> bool:
        """Same as :meth:`session_busy` for the lead.

        Hermes is lead-waits (inline): helpers finish inside the lead's turn,
        so nothing outlives the lead's turn except leaked background programs
        (teardown sweep handles those).
        """
        _ = helper_ids
        return self.session_busy(lead_id)

    # ── shell jobs (Hermes exposes no shell-job list here) ──────────────────

    def running_shell_jobs(self, session_id: str) -> list[dict]:
        """Always empty for 2a: no shell-job list is read from Hermes."""
        _ = session_id
        return []

    def shell_pid(self, shell_id: str) -> int | None:
        _ = shell_id
        return None

    def shell_output_size(self, shell_id: str) -> int | None:
        _ = shell_id
        return None

    def cancel_job(self, job_id: str, *, quiet: bool = True) -> None:
        """No-op for 2a: Hermes has no job list to cancel from."""
        _ = (job_id, quiet)

    def guard_killed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Always 0: Hermes's own clean-up is off for OpenDyno runs."""
        _ = (session_id, watermark)
        return 0

    # ── moment snapshot ─────────────────────────────────────────────────────

    def at_this_moment(self, known: dict[str, list] | None = None) -> HermesClient:
        """A fresh client over the same RPC whose ``get_messages`` is memoized."""
        once = HermesClient(self._rpc)
        once.poll_interval = self.poll_interval
        once.base_url = self.base_url
        once._message_cache = dict(known or {})
        return once

    # ── waiting ─────────────────────────────────────────────────────────────

    def connection_lost(self) -> bool:
        """True once the driver's stdio stream under Hermes has ended."""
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

        A failed probe counts as not-yet-busy (keep waiting); a lost connection
        ends the wait at once so the caller ends the run as an instrument fault.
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
        ``stalled``, ``model_silent``, ``spend_limit``, ``worker_died`` and
        ``instrument_fault`` (the driver's stdio stream broke). ``compaction_
        watermark``, ``loop_kill_marker_dir`` and ``turn_start_ts_ms`` are
        ignored (Hermes reports no self-compactions here).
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

    def wait_for_mcp(self, **kwargs: Any) -> None:
        """Wait for ``session.info.mcp_servers`` to settle before the first message.

        A slow MCP server (one running its own init on startup) reports
        ``connecting``/``pending`` at the first read, so re-read until every
        non-disabled server has left those states or ``timeout_s`` elapses,
        then judge the final snapshot (read-only; ``poll_s`` is the gap between
        reads). Hermes will not refuse a dead server (``status:"failed"``) or a
        connected-but-empty one (``tools: 0``), so a run ends here naming the
        server through the shared ``tool_server_wrong`` / ``the_setup_isnt_ready``
        pair. Creates the session if none is open; a response with no
        ``mcp_servers`` field is a no-op.
        """
        timeout_s = float(kwargs.get("timeout_s", 60.0))
        poll_s = float(kwargs.get("poll_s", 1.0))
        location_directory = str(kwargs.get("location_directory") or "")
        session_id = getattr(self._rpc, "_session_id", None)
        opened = bool(getattr(self._rpc, "_opened", False))
        if not opened or not isinstance(session_id, str) or not session_id:
            session_id = self.create_session()

        def still_connecting(entries: list) -> bool:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("disabled") is True:
                    continue
                name = entry.get("name") or entry.get("id")
                if not isinstance(name, str) or not name:
                    continue
                status = entry.get("status")
                if not isinstance(status, str) or not status:
                    status = "connected" if entry.get("connected") is True else "failed"
                if status == "disabled":
                    continue
                if status in ("connecting", "pending"):
                    return True
            return False

        deadline = time.monotonic() + max(timeout_s, 0.0)
        while True:
            info = self._rpc_call(
                "session.info", self._rpc.request, "session.info", session_id=session_id
            )
            if not isinstance(info, dict):
                return
            servers = info.get("mcp_servers")
            if not isinstance(servers, list):
                return
            if not still_connecting(servers):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(max(0.0, min(poll_s, remaining)))
        wrong: list[str] = []
        for entry in servers:
            if not isinstance(entry, dict):
                continue
            if entry.get("disabled") is True:
                continue
            name = entry.get("name") or entry.get("id")
            if not isinstance(name, str) or not name:
                continue
            status = entry.get("status")
            if not isinstance(status, str) or not status:
                status = "connected" if entry.get("connected") is True else "failed"
            if status == "disabled":
                continue
            offered = _mcp_tools_offered(entry)
            if status != "failed" and offered > 0:
                continue
            fault = tool_server_wrong(
                name,
                status=status,
                offered=offered,
                error=entry.get("error"),
                timeout_s=timeout_s,
                location_directory=location_directory,
            )
            if fault is not None:
                wrong.append(fault)
        the_setup_isnt_ready(wrong)

    def providers(self) -> list:
        """Hermes's providers live in config.yaml, not an RPC list; ``[]``."""
        return []

    def health(self) -> dict:
        """``{"version": hermes --version}`` (``None`` when the transport has none)."""
        version = None
        if hasattr(self._rpc, "version"):
            version = self._rpc_call("health", self._rpc.version)
        return {"version": version}

    def set_read_retry_observer(self, cb: Any) -> None:
        """No-op: the Hermes gateway relay has no HTTP read retries to observe."""
        _ = cb

    # ── billing / adapter additions ─────────────────────────────────────────

    def spend_usage(self, session_id: str) -> list[tuple[str | None, dict[str, int]]]:
        """Token lines for live spend metering: the lead then every helper.

        Every line is the accurate five-kind sum of the session's per-call
        ``post_api_request`` pushes (never the WS message transcript, whose
        running totals carry no cache counts). The lead's line is at
        ``model=None`` (the run's own card); each helper's line carries its own
        model.
        """
        lines: list[tuple[str | None, dict[str, int]]] = [
            (None, self._rpc_call("usage_totals", self._rpc.usage_totals))
        ]
        helpers = self._rpc_call(
            f"helper_totals({session_id})", self._rpc.helper_totals, session_id
        )
        lines.extend(helpers or [])
        return lines

    def usage(self, session: str) -> SessionUsage:
        """LEAD-ONLY cumulative usage from push ``post_api_request`` events."""
        return self._rpc_call("usage", self._rpc.usage, session)

    def session_metrics(self, session: str) -> SessionMetrics:
        """LEAD-ONLY current metrics from push ``post_api_request`` events."""
        return self._rpc_call("session_metrics", self._rpc.session_metrics, session)

    def transcript(self, session: str) -> list:
        """Raw opencode-shaped messages, the same read as :meth:`get_messages`."""
        return self.get_messages(session)

    def session_record_path(self) -> Path | None:
        fn = getattr(self._rpc, "session_record_path", None)
        if not callable(fn):
            return None
        try:
            raw = fn()
        except Exception:  # noqa: BLE001 - best-effort record path
            return None
        return Path(raw) if isinstance(raw, str) and raw else None

    def screen(self) -> str:
        """Hermes has no screen surface here: ``"none"``."""
        return "none"


__all__ = [
    "DEFAULT_TOOLSETS",
    "DEFAULT_WINDOW",
    "DRIVER_PATH",
    "DockerHermesTransport",
    "HermesBinaryMissing",
    "HermesClient",
    "HermesCommandError",
    "HermesProcessTransport",
    "HermesRpcClient",
    "HermesRpcError",
    "HermesTransport",
    "resolve_hermes_binary",
]

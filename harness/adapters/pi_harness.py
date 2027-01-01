"""Pi 1.12.0 harness adapter behind the harness-agnostic contract.

Pi has no built-in helpers. Its makers ship a worked example
(``examples/extensions/subagent``), copied into :data:`EXTENSION_DIR` with the
sample ``model:`` lines removed (so helpers inherit the lead's model) and both
limits set to 3. The copy is loaded only for the lead through ``-e``; helpers
are separate ``pi --mode json -p --no-session`` processes spawned by the
extension, so they never load it again.

The adapter speaks Pi's RPC protocol (``pi --mode rpc``): one JSON record per
line on stdin, responses and session events on stdout. Key truths of the
installed program (Pi 1.12.0) this translation relies on:

* ``get_session_stats`` carries ``contextUsage {tokens, contextWindow}``
  (``tokens`` is null right after compaction); the lead's context never
  includes a helper's.
* ``compact`` aborts the current operation first and never retries; its
  response carries ``tokensBefore`` and ``estimatedTokensAfter``.
* ``abort`` continues queued steering/follow-up messages, so it is always
  preceded by ``clear_queue``.
* Pi's own compaction is invisible: the subagent example reads only finished
  messages, and no RPC command lists self-compactions (``self_compactions`` is
  always empty, hence ``self_compaction="unreported"``).
* Helpers carry no id and no parent field. A helper's stable id is
  ``f"{toolCallId}#{place}"`` (``place`` = index in the tool's results list)
  and its parent is always the lead.
* ``results[].usage.contextTokens`` is the helper's LAST model request, never
  a sum (the example's own index.ts sets it from ``message.usage.totalTokens``
  on every ``message_end``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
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
    HELPER_KIND_LEAD_WAITS,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    SELF_UNREPORTED,
    CompactResult,
    Context,
    Ended,
    HarnessClient,
    HarnessStatement,
    Helper,
    SelfCompaction,
    SessionMetrics,
    SessionUsage,
)

# The adapter-owned copy of Pi's official subagent extension.
EXTENSION_DIR = Path(__file__).resolve().parent / "pi_extension"
EXTENSION_INDEX = EXTENSION_DIR / "index.ts"
# The extension's own name for the tool that starts helpers.
SUBAGENT_TOOL = "subagent"
# A helper's name is one line, never more than this many characters (D2).
HELPER_NAME_MAX = 60
# How long one RPC command may take to answer.
REQUEST_TIMEOUT_S = 60.0
# Stderr kept for loud error messages.
_STDERR_LIMIT = 64 * 1024

_MAX_CONCURRENCY_RE = re.compile(
    r"^\s*const\s+MAX_CONCURRENCY\s*=\s*(\d+)\s*;", re.MULTILINE
)

# Pi's own helper words -> the contract's helper states (RESEARCH-HELPERS D5).
_STATUS_TO_STATE = {
    "pending": HELPER_WORKING,
    "running": HELPER_WORKING,
    "completed": HELPER_FINISHED,
    "failed": HELPER_ERROR,
    "aborted": HELPER_ABORTED,
}


class PiRpcError(RuntimeError):
    """The Pi RPC transport failed or answered something unusable."""


class PiBinaryMissing(PiRpcError):
    """The pi executable was not found on PATH (or PI_BINARY)."""


class PiCommandError(PiRpcError):
    """Pi answered a command with ``success: false``."""

    def __init__(self, command: str, error: str) -> None:
        super().__init__(error)
        self.command = command
        self.error = error


class PiSessionMismatch(PiRpcError):
    """A contract call named a session that is not the open Pi session."""


def _as_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _pi_opencode_tokens(usage) -> dict:
    """Pi ``Usage`` -> opencode's token shape (``control/events.mjs``).

    Pi's ``reasoning`` is already included in ``output``; opencode reports the
    two disjoint and sums both, so subtract it from ``output`` (``reasoning`` is
    a subset of ``output``) to keep ``contextOf`` from counting it twice.
    """
    u = usage if isinstance(usage, dict) else {}
    output = _as_int(u.get("output")) or 0
    reasoning = _as_int(u.get("reasoning")) or 0
    if reasoning > 0 and output >= reasoning:
        output -= reasoning
    return {
        "input": _as_int(u.get("input")) or 0,
        "output": output,
        "reasoning": reasoning,
        "cache": {
            "read": _as_int(u.get("cacheRead")) or 0,
            "write": _as_int(u.get("cacheWrite")) or 0,
        },
    }


def _sum_messages_reasoning(result) -> int | None:
    """Sum ``usage.reasoning`` over a helper result's own messages.

    Pi's subagent extension drops ``reasoning`` from its aggregate ``usage``
    (its UsageStats carries no reasoning field), but each helper message's own
    ``usage`` still carries it. Sum it here so the helper's thinking can be
    split out of its output. None when the result carries no messages.
    """
    messages = result.get("messages")
    if not isinstance(messages, list):
        return None
    total = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if isinstance(usage, dict):
            total += _as_int(usage.get("reasoning")) or 0
    return total


# Tool inputs remembered by call id for the neutral ``session.tool.success``
# row (the end event carries no args); newest only, like EventRing's calls.
_TOOL_INPUTS_KEPT = 200


def short_name(task) -> str:
    """A helper's name: one line, cut to 60 characters, never reworded."""
    if not isinstance(task, str):
        return ""
    return " ".join(task.split())[:HELPER_NAME_MAX]


def read_max_concurrency(extension_index: str | os.PathLike = EXTENSION_INDEX) -> int:
    """Read ``MAX_CONCURRENCY`` from the extension's own index.ts.

    The at-once cap lives in the extension file; never hard-code a copy here.
    A missing file or constant is a loud failure.
    """
    path = Path(extension_index)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PiRpcError(f"cannot read Pi extension {path}: {exc}") from exc
    match = _MAX_CONCURRENCY_RE.search(text)
    if match is None:
        raise PiRpcError(f"{path}: no MAX_CONCURRENCY constant found")
    value = int(match.group(1))
    if value <= 0:
        raise PiRpcError(f"{path}: MAX_CONCURRENCY must be positive, got {value}")
    return value


def resolve_pi_binary(env: Mapping[str, str], pi_binary: str = "pi") -> str:
    """Resolve the pi executable from env ``PI_BINARY`` or ``PATH``.

    Never silently skips a missing binary: a missing executable raises
    :class:`PiBinaryMissing`.
    """
    candidate = env.get("PI_BINARY") if pi_binary == "pi" else None
    candidate = candidate or pi_binary
    found = shutil.which(candidate, path=env.get("PATH", ""))
    if found is None:
        raise PiBinaryMissing(
            f"pi executable {candidate!r} not found on PATH "
            f"({env.get('PATH', '')!r}); install Pi 1.12.0 or set PI_BINARY"
        )
    return found


class RpcTransport(Protocol):
    """The line-exchanging seam under :class:`PiRpcClient`."""

    extension_path: Path

    def start(self) -> None: ...
    def write_line(self, line: str) -> None: ...
    def read_line(self) -> str | None: ...
    def close(self) -> None: ...
    def version(self) -> str: ...


def build_pi_argv(
    *,
    extension_paths: list[str | os.PathLike] | tuple[str | os.PathLike, ...] = (),
    model: str | None = None,
    approve: bool = False,
    setup_run: bool = False,
) -> list[str]:
    """The ``pi --mode rpc`` launch argv for a lead process.

    ``setup_run=True`` is the production/setup path: it loads the setup's own
    files (AGENTS.md context, skills, MCP servers, extensions) by NOT passing
    the suppression flags and by loading every ``extension_paths`` entry. The
    default (``setup_run=False``) is the isolated host path the conformance
    driver uses: ``-ne`` plus ``--no-context-files --no-skills
    --no-prompt-templates --no-mcp`` so a shared home's files are never read.
    """
    argv = ["--mode", "rpc"]
    if not setup_run:
        argv.append("-ne")
    for ext in extension_paths:
        argv.extend(["-e", str(ext)])
    if approve:
        argv.append("--approve")
    else:
        argv.append("--no-approve")
    if not setup_run:
        argv.extend(
            ["--no-context-files", "--no-skills", "--no-prompt-templates", "--no-mcp"]
        )
    if model:
        argv.extend(["--model", model])
    return argv


class PiProcessTransport:
    """One ``pi --mode rpc`` child process in the caller's isolated env."""

    def __init__(
        self,
        *,
        env: Mapping[str, str],
        pi_binary: str = "pi",
        extension_path: str | os.PathLike | None = None,
        model: str | None = None,
        cwd: str | os.PathLike | None = None,
    ) -> None:
        missing = [key for key in ("PI_CODING_AGENT_DIR", "HOME") if not env.get(key)]
        if missing:
            raise PiRpcError(
                "Pi must run in an isolated agent dir and home: missing "
                + ", ".join(missing)
            )
        self._env = dict(env)
        self._env.setdefault("PI_OFFLINE", "1")
        self._pi_binary = pi_binary
        self.extension_path = (
            Path(extension_path) if extension_path is not None else EXTENSION_INDEX
        )
        if not self.extension_path.is_file():
            raise PiRpcError(f"Pi subagent extension not found: {self.extension_path}")
        self._agents_src = self.extension_path.parent / "agents"
        if not self._agents_src.is_dir():
            raise PiRpcError(f"Pi agent files not found: {self._agents_src}")
        self._model = model
        self._cwd = str(cwd) if cwd is not None else None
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
        """The ``--model`` this lead process was started with, or None."""
        return self._model

    def _install_agents(self) -> None:
        """Copy the stripped agent files where the extension discovers them.

        ``agents.ts`` looks for user-scope agents in ``getAgentDir()/agents``
        (``$PI_CODING_AGENT_DIR/agents`` here), not beside the extension file.
        """
        dest = Path(self._env["PI_CODING_AGENT_DIR"]) / "agents"
        dest.mkdir(parents=True, exist_ok=True)
        sources = sorted(self._agents_src.glob("*.md"))
        if not sources:
            raise PiRpcError(f"no agent files to install from {self._agents_src}")
        for source in sources:
            dest.joinpath(source.name).write_bytes(source.read_bytes())

    def start(self) -> None:
        if self._proc is not None:
            return
        binary = resolve_pi_binary(self._env, self._pi_binary)
        self._install_agents()
        argv = [
            binary,
            *build_pi_argv(
                extension_paths=[self.extension_path],
                model=self._model,
                setup_run=False,
            ),
        ]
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
            raise PiRpcError(f"failed to start pi ({binary}): {exc}") from exc
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="pi-rpc-stderr", daemon=True
        )
        self._stderr_thread.start()
        self._closed = False

    def version(self) -> str:
        if self._version is not None:
            return self._version
        binary = resolve_pi_binary(self._env, self._pi_binary)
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
            raise PiRpcError(f"could not read pi version: {exc}") from exc
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if done.returncode != 0 or not lines:
            detail = (done.stderr or done.stdout or "").strip()
            raise PiRpcError(f"pi --version failed: {detail or done.returncode}")
        self._version = lines[0]
        return self._version

    def write_line(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise PiRpcError("pi process is not running")
        data = line.encode("utf-8")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise PiRpcError(
                    f"could not write to pi: {exc}; stderr: {self.stderr_text}"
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


class DockerPiTransport:
    """One ``pi --mode rpc`` child inside a worker container (``docker exec -i``).

    The caller supplies ``exec_argv`` (a ``(inner: list[str]) -> list[str]``
    callable that prefixes ``docker exec -i -w /work <container>``), the
    ``extension_paths`` to load (the makers' subagent extension baked into the
    image, plus each of the setup's own extensions), and the lead ``model``.
    A setup run loads the setup's files (no suppression). ``_install_agents``
    is NOT done here: the caller copies the setup folder into the container's
    ``$PI_CODING_AGENT_DIR`` (and the extension's bundled agents) before
    starting the process.
    """

    def __init__(
        self,
        exec_argv,
        *,
        extension_paths=(),
        model=None,
        pi_binary="pi",
    ) -> None:
        self._exec_argv = exec_argv
        self._pi_binary = pi_binary
        self._extension_paths = [Path(p) for p in extension_paths]
        self.extension_path = (
            self._extension_paths[0] if self._extension_paths else EXTENSION_INDEX
        )
        self._model = model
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
        return self._model

    def start(self) -> None:
        if self._proc is not None:
            return
        argv = [
            self._pi_binary,
            *build_pi_argv(
                extension_paths=self._extension_paths,
                model=self._model,
                setup_run=True,
            ),
        ]
        try:
            self._proc = subprocess.Popen(
                self._exec_argv(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise PiRpcError(f"failed to start pi in the container: {exc}") from exc
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="pi-rpc-stderr", daemon=True
        )
        self._stderr_thread.start()
        self._closed = False

    def version(self) -> str:
        if self._version is not None:
            return self._version
        try:
            done = subprocess.run(
                self._exec_argv([self._pi_binary, "--version"]),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PiRpcError(f"could not read pi version: {exc}") from exc
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        if done.returncode != 0 or not lines:
            detail = (done.stderr or done.stdout or "").strip()
            raise PiRpcError(f"pi --version failed: {detail or done.returncode}")
        self._version = lines[0]
        return self._version

    def write_line(self, line: str) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise PiRpcError("pi process is not running")
        data = line.encode("utf-8")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise PiRpcError(
                    f"could not write to pi: {exc}; stderr: {self.stderr_text}"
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


@dataclass
class _HelperRecord:
    """One helper as the tool_execution events last described it."""

    id: str
    call_id: str
    place: int
    round: int
    agent: str | None = None
    task: str = ""
    status: str = "pending"
    state: str = HELPER_WORKING
    started: int | None = None
    ended: int | None = None
    used: int | None = None
    moved: int | None = None
    error: str | None = None
    model: str | None = None
    input: int | None = None
    output: int | None = None
    reasoning: int | None = None
    cache_read: int | None = None
    cache_write: int | None = None
    cost: float | None = None
    turns: int | None = None
    signature: tuple | None = None


class PiRpcClient:
    """Speaks Pi's RPC protocol and exposes the contract operations.

    One client owns one ``pi --mode rpc`` process (one lead session). Events
    are read on a daemon thread and folded into helper/state tracking; commands
    are correlated by the optional string ``id`` the RPC protocol accepts.
    """

    def __init__(
        self,
        transport: RpcTransport,
        *,
        window: int | None = None,
        windows: dict[str, int] | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,
        now_ms: Callable[[], int] | None = None,
        extension_path: str | os.PathLike | None = None,
        agent_events_path: str | os.PathLike | None = None,
    ) -> None:
        self._transport = transport
        self._window = window
        self._windows = dict(windows) if windows else None
        self._window_cache: int | None = None
        self._timeout_s = timeout_s
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))
        default_extension = getattr(transport, "extension_path", EXTENSION_INDEX)
        self.extension_path = Path(
            extension_path if extension_path is not None else default_extension
        )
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
        self._helpers: dict[str, _HelperRecord] = {}
        self._active_calls: set[str] = set()
        self._call_starts: dict[str, int] = {}
        self._last_settled: bool | None = None
        self._settle_counter = 0
        # Neutral board-event rows (the run's agent-events.jsonl). Disabled when
        # no path was supplied; then every emission below is a no-op.
        self._event_sink = AgentEventSink(agent_events_path)
        self._tool_inputs: dict[str, Any] = {}

    # ── process lifetime ────────────────────────────────────────────────────

    def start(self) -> None:
        if self._closed:
            raise PiRpcError("pi RPC client is closed")
        if self._started:
            return
        self._transport.start()
        self._started = True
        self._reader = threading.Thread(
            target=self._read_loop, name="pi-rpc-reader", daemon=True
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
            self._fail_pending(PiRpcError("pi RPC client closed"))
            if self._reader is not None:
                self._reader.join(timeout=2)

    def version(self) -> str:
        if self._version is None:
            value = self._transport.version()
            if not isinstance(value, str) or not value.strip():
                raise PiRpcError("pi --version returned nothing")
            self._version = value.strip()
        return self._version

    @property
    def model(self) -> str | None:
        """The ``--model`` the lead process was started with, if the transport says."""
        value = getattr(self._transport, "model", None)
        return value if isinstance(value, str) and value else None

    def session_file_path(self) -> str | None:
        """The lead session's on-disk JSONL record (``get_state.sessionFile``).

        ``None`` when Pi reports no path (ephemeral session or a fake transport
        that omits the field). Raises :class:`PiRpcError` when the RPC fails.
        """
        data = self.request("get_state")
        value = data.get("sessionFile")
        return value if isinstance(value, str) and value else None

    def _stderr(self) -> str:
        value = getattr(self._transport, "stderr_text", "")
        if callable(value):
            value = value()
        return str(value or "")

    # ── line exchange ───────────────────────────────────────────────────────

    def connection_lost(self) -> bool:
        """True once Pi's RPC stdio stream has ended.

        Set when the reader thread sees EOF or fails, when a write fails, or
        when the client/transport is closed. The drive loop probes this on
        every wait tick: a broken stdio pipe can never answer again, so the
        run must end as an instrument fault instead of polling forever.
        """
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
            self._fail_pending(PiRpcError(f"pi reader failed: {exc}"))
            return
        self._connection_lost = True
        self._fail_pending(PiRpcError(f"pi process ended; stderr: {self._stderr()}"))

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
        if record.get("type") == "response":
            self._resolve_response(record)
            return
        self._handle_event(record)

    def _resolve_response(self, record: dict) -> None:
        request_id = record.get("id")
        if not isinstance(request_id, str):
            return
        with self._pending_lock:
            slot = self._pending.pop(request_id, None)
        if slot is None:
            return
        slot["response"] = record
        slot["event"].set()

    def request(self, command: str, **fields) -> dict:
        """Send one RPC command and wait for its matching response's data."""
        self.start()
        if self.connection_lost():
            raise PiRpcError(f"pi RPC connection lost; stderr: {self._stderr()}")
        with self._pending_lock:
            self._request_counter += 1
            request_id = f"pi-{self._request_counter}"
            slot = {"event": threading.Event(), "response": None, "error": None}
            self._pending[request_id] = slot
        payload = {"id": request_id, "type": command}
        payload.update(
            {key: value for key, value in fields.items() if value is not None}
        )
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            self._transport.write_line(line)
        except Exception as exc:
            self._connection_lost = True
            with self._pending_lock:
                self._pending.pop(request_id, None)
            if isinstance(exc, PiRpcError):
                raise
            raise PiRpcError(f"could not send pi {command}: {exc}") from exc
        if not slot["event"].wait(self._timeout_s):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise PiRpcError(
                f"pi {command} timed out after {self._timeout_s:.0f}s; "
                f"stderr: {self._stderr()}"
            )
        if slot["error"] is not None:
            raise slot["error"]
        response = slot["response"]
        if not isinstance(response, dict):
            raise PiRpcError(f"pi {command} produced no response")
        if response.get("success") is not True:
            message = response.get("error")
            raise PiCommandError(command, str(message or "command failed"))
        data = response.get("data")
        return data if isinstance(data, dict) else {}

    # ── event tracking (tool_execution -> helpers, agent_settled) ──────────

    def _handle_event(self, record: dict) -> None:
        event_type = record.get("type")
        call_id = record.get("toolCallId")
        is_subagent = (
            record.get("toolName") == SUBAGENT_TOOL
            and isinstance(call_id, str)
            and bool(call_id)
        )
        if event_type == "tool_execution_start" and is_subagent:
            self._on_subagent_start(call_id, record.get("args"))
        elif event_type == "tool_execution_update" and is_subagent:
            self._on_subagent_update(call_id, record)
        elif event_type == "tool_execution_end" and is_subagent:
            self._on_subagent_end(call_id, record)
        elif event_type == "agent_settled":
            self._on_agent_settled(bool(record.get("aborted")))
        self._emit_board_event(record)

    def _emit_board_event(self, record: dict) -> None:
        """Translate one lead RPC event into the run's neutral agent-event rows.

        Only called when an ``agent_events_path`` was wired in. Mirrors the
        opencode mapping (``control/events.mjs::mapEvent``): Pi's
        ``turn_start``/``turn_end`` are one model step (``session.step.*``),
        ``tool_execution_start``/``end`` a tool call (``session.tool.*``), and a
        ``thinking_delta`` message update a ``session.reasoning.delta``. Every
        row is stamped with the lead's Pi session id.
        """
        sink = self._event_sink
        if not sink.enabled:
            return
        event_type = record.get("type")
        with self._state_lock:
            session_id = self._session_id
        now = self._now_ms()
        if event_type == "turn_start":
            sink.emit(step_started(now, session_id))
        elif event_type == "turn_end":
            message = record.get("message")
            usage = message.get("usage") if isinstance(message, dict) else None
            sink.emit(step_ended(now, session_id, _pi_opencode_tokens(usage)))
        elif event_type == "tool_execution_start":
            call_id = record.get("toolCallId")
            if isinstance(call_id, str) and call_id:
                with self._state_lock:
                    self._tool_inputs[call_id] = record.get("args")
                    if len(self._tool_inputs) > _TOOL_INPUTS_KEPT:
                        self._tool_inputs.pop(next(iter(self._tool_inputs)))
            sink.emit(
                tool_called(now, session_id, record.get("toolName"), record.get("args"))
            )
        elif event_type == "tool_execution_end":
            call_id = record.get("toolCallId")
            call_input = None
            if isinstance(call_id, str) and call_id:
                with self._state_lock:
                    call_input = self._tool_inputs.pop(call_id, None)
            if bool(record.get("isError")):
                text = self._result_text(record.get("result"))
                error = {"message": text} if text else None
                sink.emit(tool_failed(now, session_id, record.get("toolName"), error))
            else:
                sink.emit(
                    tool_succeeded(now, session_id, record.get("toolName"), call_input)
                )
        elif event_type == "message_update":
            assistant_event = record.get("assistantMessageEvent")
            if (
                isinstance(assistant_event, dict)
                and assistant_event.get("type") == "thinking_delta"
            ):
                delta = assistant_event.get("delta")
                if isinstance(delta, str) and delta:
                    sink.emit(reasoning_delta(now, session_id, delta))

    def _on_agent_settled(self, aborted: bool) -> None:
        now = self._now_ms()
        with self._state_lock:
            self._last_settled = aborted
            self._settle_counter += 1
            if aborted:
                for record in self._helpers.values():
                    if record.call_id in self._active_calls and (
                        record.state == HELPER_WORKING
                    ):
                        record.status = "aborted"
                        record.state = HELPER_ABORTED
                        record.ended = now
                        record.moved = now
            self._active_calls.clear()

    @staticmethod
    def _entries_from_args(args) -> list[tuple[str | None, str]]:
        if not isinstance(args, dict):
            return []
        for key in ("tasks", "chain"):
            items = args.get(key)
            if isinstance(items, list) and items:
                entries: list[tuple[str | None, str]] = []
                for item in items:
                    if not isinstance(item, dict):
                        entries.append((None, ""))
                        continue
                    agent = item.get("agent")
                    task = item.get("task")
                    entries.append(
                        (
                            agent if isinstance(agent, str) else None,
                            task if isinstance(task, str) else "",
                        )
                    )
                return entries
        agent = args.get("agent")
        task = args.get("task")
        if isinstance(agent, str) and isinstance(task, str):
            return [(agent, task)]
        return []

    def _on_subagent_start(self, call_id: str, args) -> None:
        now = self._now_ms()
        entries = self._entries_from_args(args)
        with self._state_lock:
            rounds = self._call_starts.get(call_id, 0) + 1
            self._call_starts[call_id] = rounds
            self._active_calls.add(call_id)
            for place, (agent, task) in enumerate(entries):
                self._observe_started(call_id, place, rounds, agent, task, now)

    def _observe_started(
        self,
        call_id: str,
        place: int,
        round_no: int,
        agent: str | None,
        task: str,
        now: int,
    ) -> None:
        helper_id = f"{call_id}#{place}"
        record = self._helpers.get(helper_id)
        if record is None:
            self._helpers[helper_id] = _HelperRecord(
                id=helper_id,
                call_id=call_id,
                place=place,
                round=round_no,
                agent=agent,
                task=task,
                status="pending",
                state=HELPER_WORKING,
                started=now,
                moved=now,
                signature=("pending", 0, None, task, None, agent, None),
            )
            return
        # Same toolCallId turned up again: the same helper got work again.
        record.round = round_no
        record.agent = agent or record.agent
        record.task = task or record.task
        record.status = "pending"
        record.state = HELPER_WORKING
        record.started = now
        record.ended = None
        record.used = None
        record.error = None
        record.model = None
        record.moved = now
        record.signature = (
            "pending",
            0,
            None,
            record.task,
            None,
            record.agent,
            None,
        )

    @staticmethod
    def _results_of(result) -> list:
        if not isinstance(result, dict):
            return []
        details = result.get("details")
        if not isinstance(details, dict):
            return []
        results = details.get("results")
        return results if isinstance(results, list) else []

    @staticmethod
    def _result_text(result) -> str:
        """The text blocks of a tool_execution_end result."""
        if not isinstance(result, dict):
            return ""
        content = result.get("content")
        if isinstance(content, str):
            return content
        texts: list[str] = []
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    text = block.get("text")
                    if isinstance(text, str):
                        texts.append(text)
                elif isinstance(block, str):
                    texts.append(block)
        return " ".join(texts)

    @classmethod
    def _tool_unavailable(cls, result) -> bool:
        """Whether an empty-results end is Pi refusing the tool itself.

        When the subagent tool is not registered, Pi still emits
        ``tool_execution_start`` with the call's args and then ends the call
        with an error like "Tool subagent not found" and no results; no helper
        process or model request ever started.
        """
        text = cls._result_text(result).lower()
        return any(
            marker in text
            for marker in (
                "not found",
                "unknown tool",
                "unavailable tool",
                "is not available",
            )
        )

    def _retract_call(self, call_id: str) -> None:
        """Drop helpers recorded for a call whose tool never ran."""
        for helper_id in [
            hid for hid, record in self._helpers.items() if record.call_id == call_id
        ]:
            del self._helpers[helper_id]
        self._call_starts.pop(call_id, None)
        self._active_calls.discard(call_id)

    def _on_subagent_update(self, call_id: str, event: dict) -> None:
        now = self._now_ms()
        results = self._results_of(event.get("partialResult"))
        with self._state_lock:
            if call_id not in self._active_calls:
                self._active_calls.add(call_id)
            self._apply_results(call_id, results, now)

    def _on_subagent_end(self, call_id: str, event: dict) -> None:
        now = self._now_ms()
        result = event.get("result")
        results = self._results_of(result)
        with self._state_lock:
            if not results and self._tool_unavailable(result):
                self._retract_call(call_id)
                return
            self._apply_results(call_id, results, now)
            self._active_calls.discard(call_id)

    def _apply_results(self, call_id: str, results: list, now: int) -> None:
        round_no = self._call_starts.get(call_id, 1)
        for place, result in enumerate(results):
            if not isinstance(result, dict):
                continue
            helper_id = f"{call_id}#{place}"
            record = self._helpers.get(helper_id)
            if record is None:
                record = _HelperRecord(
                    id=helper_id,
                    call_id=call_id,
                    place=place,
                    round=round_no,
                    started=now,
                    moved=now,
                )
                self._helpers[helper_id] = record
            agent = result.get("agent")
            task = result.get("task")
            status = result.get("status")
            status = status if isinstance(status, str) and status else "pending"
            state = _STATUS_TO_STATE.get(status, HELPER_UNKNOWN)
            usage = result.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            context_tokens = _as_int(usage.get("contextTokens"))
            if context_tokens is not None and context_tokens <= 0:
                context_tokens = None
            error_value = result.get("errorMessage")
            error = (
                error_value.strip()
                if isinstance(error_value, str) and error_value.strip()
                else None
            )
            model_value = result.get("model")
            messages = result.get("messages")
            message_count = len(messages) if isinstance(messages, list) else 0
            stop_reason = result.get("stopReason")
            stop_reason = stop_reason if isinstance(stop_reason, str) else None

            if isinstance(agent, str) and agent:
                record.agent = agent
            if isinstance(task, str) and task:
                record.task = task
            if isinstance(model_value, str) and model_value:
                record.model = model_value
            record.status = status
            record.state = state
            record.error = error
            if context_tokens is not None:
                record.used = context_tokens
            record.input = _as_int(usage.get("input"))
            record.output = _as_int(usage.get("output"))
            record.reasoning = _sum_messages_reasoning(result)
            record.cache_read = _as_int(usage.get("cacheRead"))
            record.cache_write = _as_int(usage.get("cacheWrite"))
            cost_value = usage.get("cost")
            record.cost = (
                float(cost_value) if isinstance(cost_value, (int, float)) else None
            )
            turns_value = usage.get("turns")
            record.turns = turns_value if isinstance(turns_value, int) else None
            signature = (
                status,
                message_count,
                context_tokens,
                record.task,
                error,
                record.agent,
                stop_reason,
            )
            if record.signature != signature:
                record.signature = signature
                record.moved = now
            if state == HELPER_WORKING:
                record.ended = None
            elif record.ended is None:
                record.ended = now

    # ── contract operations ─────────────────────────────────────────────────

    def _require_open(self, session: str) -> None:
        if not self._opened or self._session_id is None:
            raise PiRpcError("no Pi session is open; call open(title) first")
        if session != self._session_id:
            raise PiSessionMismatch(
                f"session {session!r} is not the open Pi session {self._session_id!r}"
            )

    @staticmethod
    def _check_payload_session(session: str, payload: dict) -> None:
        session_id = payload.get("sessionId")
        if isinstance(session_id, str) and session_id and session_id != session:
            raise PiSessionMismatch(
                f"pi answered for session {session_id!r}, not {session!r}"
            )

    def _reset_tracking(self) -> None:
        with self._state_lock:
            self._helpers.clear()
            self._active_calls.clear()
            self._call_starts.clear()
            self._tool_inputs.clear()
            self._last_settled = None
        self._window_cache = None

    def open(self, title: str) -> str:
        """Start the lead process (or reset it) and return its session id."""
        self.start()
        if self._opened:
            data = self.request("new_session")
            if data.get("cancelled") is True:
                raise PiRpcError("pi refused to start a new session (cancelled)")
            self._reset_tracking()
        state = self.request("get_state")
        session_id = state.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise PiRpcError(f"pi get_state returned no sessionId: {state!r}")
        self._session_id = session_id
        self._opened = True
        self._last_settled = None
        if title:
            self.request("set_session_name", name=title)
        return session_id

    def send(self, session: str, text: str) -> None:
        self._require_open(session)
        with self._state_lock:
            settled_before = self._settle_counter
        self.request("prompt", message=text)
        # Clear the previous run's settle flag unless this run already settled
        # on the reader thread while the prompt response was in flight.
        with self._state_lock:
            if self._settle_counter == settled_before:
                self._last_settled = None

    def state(self, session: str) -> str:
        """``busy`` | ``waiting`` | ``idle`` over the lead and its helpers.

        ``busy``: the lead is streaming, compacting, or has queued messages.
        ``waiting``: the lead itself is quiet and a subagent tool call is still
        running. ``idle``: the whole family is quiet.
        """
        self._require_open(session)
        payload = self.request("get_state")
        self._check_payload_session(session, payload)
        if payload.get("isStreaming") is True:
            return "busy"
        if payload.get("isCompacting") is True:
            return "busy"
        pending = _as_int(payload.get("pendingMessageCount")) or 0
        if pending > 0:
            return "busy"
        with self._state_lock:
            if self._active_calls:
                return "waiting"
        return "idle"

    def ended(self, session: str) -> Ended:
        """Classify the lead's last assistant message and the last settle."""
        self._require_open(session)
        data = self.request("get_messages")
        messages = data.get("messages")
        if not isinstance(messages, list):
            messages = []
        assistant = None
        for message in reversed(messages):
            if isinstance(message, dict) and message.get("role") == "assistant":
                assistant = message
                break
        stop = assistant.get("stopReason") if assistant is not None else None
        error_value = assistant.get("errorMessage") if assistant is not None else None
        error_text = error_value.strip() if isinstance(error_value, str) else ""
        if self._last_settled is True:
            # agent_settled.aborted is authoritative even between turns.
            return Ended("aborted", error_text if stop == "aborted" else "")
        if assistant is None:
            return Ended("error", "no assistant message")
        if stop == "aborted":
            return Ended("aborted", error_text)
        if stop == "error":
            return Ended("error", error_text)
        return Ended("finished")

    def _session_stats(self, session: str) -> dict:
        stats = self.request("get_session_stats")
        self._check_payload_session(session, stats)
        return stats

    def context(self, session: str) -> Context:
        """The lead's own context size from ``get_session_stats``.

        ``contextUsage.tokens`` is null right after compaction until a fresh
        response exists; that is reported as unknown (``None``), never stale.
        """
        self._require_open(session)
        stats = self._session_stats(session)
        usage = stats.get("contextUsage")
        if isinstance(usage, dict):
            used = _as_int(usage.get("tokens"))
            window = _as_int(usage.get("contextWindow"))
            if window is not None and window > 0:
                self._window_cache = window
                return Context(used, window)
            return Context(used, self._window)
        return Context(None, self._window)

    def compact(self, session: str) -> CompactResult:
        """ONE manual compact attempt; Pi aborts the turn and never retries.

        Whatever the result, the session is idle afterwards: a ``success:false``
        means Pi already aborted the operation; a transport timeout is aborted
        explicitly before this returns, so the caller never sees a busy session
        after a compact result.
        """
        self._require_open(session)
        before = self.context(session).used
        try:
            data = self.request("compact")
        except PiCommandError as exc:
            if "nothing to compact" in exc.error.lower():
                return CompactResult("nothing_to_compact", "nothing to compact", before)
            return CompactResult("failed", exc.error, before)
        except PiRpcError as exc:
            # A hung compact surfaces as a client timeout; abort so the session
            # is idle, then report the failure (never leave it busy).
            try:
                self.request("clear_queue")
                self.request("abort")
            except PiRpcError:
                pass
            return CompactResult("failed", str(exc), before)
        tokens_before = _as_int(data.get("tokensBefore"))
        used_before = tokens_before if tokens_before is not None else before
        return CompactResult("completed", "", used_before)

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """Always empty: Pi's own compactions are never reported."""
        self._require_open(session)
        return []

    def _helper_window(self, session: str) -> int | None:
        if self._window is not None:
            return self._window
        if self._window_cache is not None:
            return self._window_cache
        stats = self._session_stats(session)
        usage = stats.get("contextUsage")
        if isinstance(usage, dict):
            window = _as_int(usage.get("contextWindow"))
            if window is not None and window > 0:
                self._window_cache = window
                return window
        return None

    def helper_ids(self) -> list[str]:
        """Ids of the helpers tracked from live ``tool_execution`` events, oldest first."""
        with self._state_lock:
            return [record.id for record in self._helpers.values()]

    def working_helper_ids(self) -> list[str]:
        """Ids of the tracked helpers whose state is still ``working``."""
        with self._state_lock:
            return [
                record.id
                for record in self._helpers.values()
                if record.state == HELPER_WORKING
            ]

    def helpers(self, session: str) -> list[Helper]:
        """The session's helpers, oldest first, from tool_execution events."""
        self._require_open(session)
        with self._state_lock:
            records = list(self._helpers.values())
        default_window: int | None = None
        default_loaded = False
        helpers: list[Helper] = []
        for record in records:
            size = (
                self._windows.get(record.model, None)
                if self._windows and record.model
                else None
            )
            if size is None:
                if not default_loaded:
                    default_window = self._helper_window(session)
                    default_loaded = True
                size = default_window
            helpers.append(
                Helper(
                    id=record.id,
                    round=record.round,
                    # Pi reports no parent field; every helper is the lead's.
                    parent=None,
                    name=short_name(record.task),
                    kind=record.agent or None,
                    state=record.state,
                    started=record.started,
                    ended=record.ended,
                    used=record.used,
                    size=size,
                    moved=record.moved,
                    error=record.error,
                    level=1,
                    model=record.model,
                    input=record.input,
                    output=record.output,
                    reasoning=record.reasoning,
                    cache_read=record.cache_read,
                    cache_write=record.cache_write,
                    cost=record.cost,
                    turns=record.turns,
                )
            )
        return helpers

    def abort(self, session: str) -> None:
        """Clear queued messages, then abort (abort alone continues the queue)."""
        self._require_open(session)
        self.request("clear_queue")
        self.request("abort")


class PiHarness:
    """The Pi 1.12.0 harness behind the harness-agnostic contract."""

    def __init__(
        self,
        client: PiRpcClient | None,
        *,
        version: str | None = None,
        extension_path: str | os.PathLike | None = None,
    ) -> None:
        self._client = client
        self._version = version
        # The drive client (PiClient over the same RPC client), built lazily.
        self._drive_client: HarnessClient | None = None
        if extension_path is not None:
            self._extension_index = Path(extension_path)
        elif client is not None:
            self._extension_index = client.extension_path
        else:
            self._extension_index = EXTENSION_INDEX

    def _running(self) -> PiRpcClient:
        if self._client is None:
            raise PiRpcError("PiHarness has no client; statement-only use cannot run")
        return self._client

    @property
    def statement(self) -> HarnessStatement:
        version = self._version
        if version is None:
            version = self._running().version()
        # Helpers inherit the lead's model (the extension's agent files carry no
        # model: lines), so the allowed set is the lead's --model when known.
        model = self._client.model if self._client is not None else None
        return HarnessStatement(
            name="pi",
            version=version,
            reports_size=True,  # get_session_stats contextUsage
            can_compact=True,  # the compact RPC command exists
            self_compaction=SELF_UNREPORTED,
            self_compacts_at=None,
            helpers="joined",  # the subagent tool returns after every child ends
            helpers_at_once=read_max_concurrency(self._extension_index),
            helper_context="live",  # results[].usage.contextTokens per update
            helper_view="none",  # no screen/text view; messages ride only updates
            helper_kind=HELPER_KIND_LEAD_WAITS,
            # Helpers never load the extension (-e only on the lead), so a
            # helper's helper is refused: one level deep (Change-1 counting).
            helper_levels=1,
            allowed_models=(model,) if model else None,
            # Pi stores its session transcript as a JSONL file on disk.
            session_export="jsonl",
            # Pi has no screen surface: its events come over its RPC stdio stream.
            screen="none",
            stop_one_helper=False,  # the subagent tool aborts all children together
            helper_admission="internal",  # the extension's MAX_CONCURRENCY cap
            background_job_accounting=False,  # helpers run inside the lead's tool call
            event_stream=True,  # RPC events on the stdio stream
            usage_reporting="partial",  # per-turn usage only in helper updates
        )

    def version_probe(self) -> str | None:
        """The running Pi's version from ``pi --version``, or None."""
        try:
            return self._running().version()
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None

    def window_probe(self) -> int | None:
        """The served lead model's declared context window, or None.

        The window is what the run's ``models.json`` card declares; the client
        records it (``PiRpcClient._window`` / ``_window_cache``) once the lead's
        context has been read. None while it is still unknown.
        """
        try:
            client = self._running()
        except PiRpcError:
            return None
        for value in (
            getattr(client, "_window", None),
            getattr(client, "_window_cache", None),
        ):
            if isinstance(value, int) and value > 0:
                return value
        return None

    # ── contract methods ────────────────────────────────────────────────────

    def open(self, title: str) -> str:
        return self._running().open(title)

    def send(self, session: str, text: str) -> None:
        self._running().send(session, text)

    def state(self, session: str) -> str:
        return self._running().state(session)

    def ended(self, session: str) -> Ended:
        return self._running().ended(session)

    def context(self, session: str) -> Context:
        return self._running().context(session)

    def compact(self, session: str) -> CompactResult:
        return self._running().compact(session)

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """Always empty: Pi compacts itself without telling anyone."""
        return self._running().self_compactions(session)

    def helpers(self, session: str) -> list[Helper]:
        return self._running().helpers(session)

    def stop_helper(self, session: str, id: str) -> None:
        """Unsupported: Pi cannot stop one helper alone.

        The extension aborts every child of the `subagent` tool call together;
        a single helper's process is not addressable from the lead.
        """
        raise NotImplementedError(
            "pi cannot stop one helper alone: the subagent tool aborts all of "
            "its children together"
        )

    def abort(self, session: str) -> None:
        self._running().abort(session)

    # ── billing / live-drive passthroughs (contract metadata) ───────────────

    def client(self) -> HarnessClient | None:
        """The drive client this adapter owns, or None when there is none."""
        if self._client is None:
            return None
        if self._drive_client is None:
            # Lazy import: pi_client imports this module's PiRpcClient type.
            from harness.adapters.pi_client import PiClient

            self._drive_client = PiClient(self._client)
        return self._drive_client

    def screen(self) -> str:
        """Pi has no screen surface: its work is watched through RPC events only."""
        return "none"

    def transcript(self, session: str) -> list:
        """Raw messages for ``session``; empty when there is no client."""
        client = self.client()
        if client is None:
            return []
        return client.get_messages(session)

    def session_record_path(self) -> Path | None:
        """Pi's on-disk session JSONL path (``get_state.sessionFile``), else None."""
        if self._client is None:
            return None
        fn = getattr(self._client, "session_file_path", None)
        if not callable(fn):
            return None
        try:
            raw = fn()
        except Exception:  # noqa: BLE001 - best-effort record path
            return None
        return Path(raw) if isinstance(raw, str) and raw else None

    def usage(self, session: str) -> SessionUsage:
        """LEAD-ONLY cumulative usage from Pi's ``get_session_stats``."""
        values = self._stats_usage(session)
        if values is None:
            return SessionUsage()
        return SessionUsage(**values)

    def session_metrics(self, session: str) -> SessionMetrics:
        """LEAD-ONLY current metrics from ``get_session_stats``; mirrors ``usage``."""
        values = self._stats_usage(session)
        if values is None:
            return SessionMetrics()
        return SessionMetrics(**values)

    def _stats_usage(self, session: str) -> dict | None:
        """The usage fields ``get_session_stats`` reports, or None on failure."""
        _ = session
        if self._client is None:
            return None
        try:
            stats = self._client.request("get_session_stats")
        except Exception:  # noqa: BLE001 - best-effort usage read
            return None
        if not isinstance(stats, dict):
            return None
        tokens = stats.get("tokens")
        tokens = tokens if isinstance(tokens, dict) else {}
        cost_block = stats.get("cost")
        cost_total = (
            cost_block.get("total") if isinstance(cost_block, dict) else cost_block
        )
        cost = (
            float(cost_total)
            if isinstance(cost_total, (int, float)) and not isinstance(cost_total, bool)
            else None
        )
        model = self._client.model if self._client is not None else None
        return {
            "input": _as_int(tokens.get("input")),
            "output": _as_int(tokens.get("output")),
            "cache_read": _as_int(tokens.get("cacheRead")),
            "cache_write": _as_int(tokens.get("cacheWrite")),
            "turns": _as_int(stats.get("assistantMessages")),
            "cost": cost,
            "model": model if isinstance(model, str) and model else None,
        }

    # ── extra (not part of the contract): orderly shutdown ─────────────────

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


__all__ = [
    "DockerPiTransport",
    "EXTENSION_DIR",
    "EXTENSION_INDEX",
    "PiBinaryMissing",
    "PiCommandError",
    "PiHarness",
    "PiProcessTransport",
    "PiRpcClient",
    "PiRpcError",
    "PiSessionMismatch",
    "build_pi_argv",
    "read_max_concurrency",
    "resolve_pi_binary",
    "short_name",
]

"""Harness-neutral conformance driver contract + shared base driver.

The conformance rows in :mod:`tests.conformance.shared.rows` talk ONLY to this
module's driver surface: the harness contract
(:class:`harness.harness_contract.HarnessAdapter`), the scripted
:class:`~tests.conformance.shared.pretend_model.PretendModel`, and the driver
hooks below. A harness (opencode, Pi, …) subclasses
:class:`BaseDriver` and implements the hooks its rows need; the rows never see
the harness's own HTTP routes, event names, transcript shapes or permission
queue.

Capability flags the rows read to decide CANT vs PASS/FAIL live on the driver
(``stop_one_supported``, ``helper_reuse_supported``,
``event_reconnect_supported``, ``external_hold``,
``compaction_summary_visible``, ``helper_self_compaction_visible``,
``compact_reaches_model``, ``helper_stream_progress_visible``,
``session_id_on_model_requests``, ``helper_transcript_visible``,
``transcript_per_request``) and on the harness statement (``can_compact``,
``self_compaction``).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from harness.harness_contract import HarnessAdapter
from tests.conformance.shared.pretend_model import PretendModel


class CompactionCounter(Protocol):
    """Counts the harness's own compaction events observed on a live stream."""

    def compacted_count(self) -> int: ...

    def close(self) -> None: ...


class _NullCompactionCounter:
    """The no-stream default: never counts anything."""

    def compacted_count(self) -> int:
        return 0

    def close(self) -> None:
        return None


@runtime_checkable
class Driver(Protocol):
    """The harness-neutral contract the conformance rows are written against."""

    # ── lifecycle / identity ────────────────────────────────────────────────
    model: PretendModel
    harness: HarnessAdapter
    root: Path
    expected_version: str
    context_window: int
    self_compacts_at: int | None
    model_id: str
    helper_tool_name: str
    harness_name: str
    helper_nesting_supported: bool
    helper_model_id: str | None
    helper_context_window: int | None

    # ── capability flags (rows decide CANT from these) ──────────────────────
    stop_one_supported: bool
    helper_reuse_supported: bool
    event_reconnect_supported: bool
    external_hold: bool
    multi_model_supported: bool
    # A manual compact leaves a summary/user message pair in the transcript.
    compaction_summary_visible: bool
    # A helper's own self-compaction shows up in its transcript.
    helper_self_compaction_visible: bool
    # A manual compact() always reaches the model to summarize.
    compact_reaches_model: bool
    # A helper emits progress per streamed chunk.
    helper_stream_progress_visible: bool
    # Model requests carry the lead session id.
    session_id_on_model_requests: bool
    # A helper's transcript is readable.
    helper_transcript_visible: bool
    # The transcript has one assistant message per request with per-request totals.
    transcript_per_request: bool
    compact_timeout_s: float | None
    admit_log: list[dict[str, Any]]
    # How many transcript messages a successful asked compaction adds.
    compaction_added_message_count: int

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def prepare_row(self, number: int) -> None: ...
    def settle(self) -> None: ...
    def print_extra(self, results: list[Any]) -> None: ...

    # ── sessions / turns ────────────────────────────────────────────────────
    def new_session(self, title: str) -> str: ...
    def helper_tool_call(
        self, description: str, prompt: str, **kw: Any
    ) -> dict[str, Any]: ...
    def helper_tool_calls(
        self, specs: list[tuple[str, str]]
    ) -> list[dict[str, Any]]: ...
    def background_shell_tool_call(
        self, command: str, pidfile: Path
    ) -> dict[str, Any]: ...
    # ── harness expectations the shared rows read ───────────────────────────
    def expected_helper_name(self, description: str, prompt: str) -> str: ...
    def expected_helper_refusals(self) -> list[str]: ...
    def compaction_primer(self) -> dict[str, Any]: ...
    def compact_retry_count(self) -> int: ...
    def helper_id_from_request(self, body: dict[str, Any]) -> str: ...
    def session_busy(self, session: str) -> bool: ...
    def wait_busy(
        self, session: str, timeout_s: float = 10.0, *, since: int | None = None
    ) -> bool: ...
    def wait_idle(self, session: str, timeout_s: float = 15.0) -> bool: ...
    def send_and_wait(
        self,
        session: str,
        prompt: str,
        *,
        timeout_s: float = 60.0,
        compaction_watermark: int | None = None,
    ) -> tuple[bool, bool, str]: ...
    def wait_family_idle(self, session: str, timeout_s: float = 30.0) -> bool: ...
    def wait_idle_detailed(
        self,
        session: str,
        *,
        timeout_s: float | None = None,
        stall_timeout_s: float | None = None,
        progress_interval_s: float = 1.0,
        helper_ids: list[str] | None = None,
        compaction_watermark: int | None = None,
    ) -> tuple[bool, str]: ...

    # ── observation hooks ───────────────────────────────────────────────────
    def read_messages(self, session: str) -> list: ...
    def children(self, session: str) -> list[str]: ...
    def read_window(self) -> int | None: ...
    def read_version(self) -> str | None: ...
    def served_model_address(self) -> str: ...
    def open_events(self) -> None: ...
    def cut_events(self) -> None: ...
    def fresh_harness(self) -> HarnessAdapter: ...
    def open_compaction_counter(self, session: str) -> CompactionCounter: ...
    def completed_compactions_since(self, session: str, watermark: int) -> int: ...
    def inject_compact_timeout(self, seconds: float) -> Any: ...
    def no_helpers_serve(self) -> Any: ...
    def held_serve(self) -> Any: ...
    def multi_model_serve(
        self, helper_model_id: str, helper_context_window: int
    ) -> Any: ...
    def pending_helper_asks(self) -> list[dict[str, Any]]: ...
    def admit_helpers(self, *, cap: int) -> None: ...
    def working_helpers(self, session: str) -> int: ...
    def record_helper_lines(self, session: str) -> list[dict[str, Any]]: ...
    def save_helper_fixture(
        self, number: int, lines: list[dict[str, Any]]
    ) -> str | None: ...


class BaseDriver:
    """Shared turn-driving over the harness contract, plus neutral defaults.

    Everything here uses only ``harness.*`` (the contract) and the pretend
    model. A harness driver subclasses this and overrides the observation hooks
    that need its own HTTP routes, plus the turn-driving hooks marked below.
    """

    helper_tool_name = "subagent"
    # the harness's shell/command tool name — `shell` for opencode, `bash` for Pi
    shell_tool_name: str = "shell"
    harness_name = "harness"
    stop_one_supported = True
    helper_reuse_supported = False
    event_reconnect_supported = False
    external_hold = False
    multi_model_supported = True
    compaction_summary_visible = True
    helper_self_compaction_visible = True
    # A manual compact() always reaches the model to summarize.
    compact_reaches_model = True
    # A helper emits progress per streamed chunk.
    helper_stream_progress_visible = True
    # Model requests carry the lead session id.
    session_id_on_model_requests = True
    # A helper's transcript is readable.
    helper_transcript_visible = True
    # The transcript has one assistant message per request with per-request totals.
    transcript_per_request = True
    helper_nesting_supported = False
    helper_model_id: str | None = None
    helper_context_window: int | None = None
    compact_timeout_s: float | None = None
    # How many transcript messages a successful asked compaction adds: 1 for
    # opencode 2.7.0 (one compaction receipt), 2 for the old user+summary pair.
    compaction_added_message_count: int = 2

    model: PretendModel
    harness: HarnessAdapter
    root: Path
    expected_version: str
    context_window: int
    self_compacts_at: int | None
    model_id: str

    def __init__(
        self,
        *,
        model: PretendModel,
        harness: HarnessAdapter,
        root: Path,
        expected_version: str,
        context_window: int,
        self_compacts_at: int | None,
        model_id: str,
    ) -> None:
        self.model = model
        self.harness = harness
        self.root = Path(root)
        self.expected_version = expected_version
        self.context_window = context_window
        self.self_compacts_at = self_compacts_at
        self.model_id = model_id
        self.helper_model_id = None
        self.helper_context_window = None
        self.sessions: list[str] = []
        self.admit_log: list[dict[str, Any]] = []

    # ── lifecycle ───────────────────────────────────────────────────────────

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def prepare_row(self, number: int) -> None:
        """Per-row setup hook (opencode starts a fresh model + serve for helpers)."""
        return

    def settle(self) -> None:
        """Best-effort cleanup between rows: release hangs, abort busy sessions."""
        self.model.release_hangs()
        for sid in list(self.sessions):
            with contextlib.suppress(Exception):
                if self.session_busy(sid):
                    self.harness.abort(sid)

    def print_extra(self, results: list[Any]) -> None:
        return None

    # ── sessions / turns ────────────────────────────────────────────────────

    def new_session(self, title: str) -> str:
        sid = self.harness.open(title)
        self.sessions.append(sid)
        return sid

    def helper_tool_call(
        self, description: str, prompt: str, **kw: Any
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {"description": description, "prompt": prompt}
        arguments.update(kw)
        return {"name": self.helper_tool_name, "arguments": arguments}

    def helper_tool_calls(self, specs: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """The harness-neutral way to start N helpers in one assistant turn."""
        return [
            self.helper_tool_call(description, prompt) for description, prompt in specs
        ]

    def background_shell_tool_call(self, command: str, pidfile: Path) -> dict[str, Any]:
        """A shell call that leaves ``command`` running after the tool returns.

        Default: the shell's own ``&`` with the child pid written to
        ``pidfile``. A harness with a tracked background-shell parameter
        (opencode 2.7.0 ``background: true``) overrides this so the engine
        itself knows the job (and its pid) outlives the call.
        """
        return {
            "name": self.shell_tool_name,
            "arguments": {
                "command": (
                    f"{command} >/dev/null 2>&1 & echo $! > {pidfile}; echo started"
                )
            },
        }

    # ── harness expectations (defaults are opencode's; each harness overrides) ─

    def expected_helper_name(self, description: str, prompt: str) -> str:
        """The name this harness gives a helper started with (description, prompt)."""
        return description

    def expected_helper_refusals(self) -> list[str]:
        """Case-insensitive refusal texts when a helper asks for a helper of its own."""
        return ["unavailable tool 'subagent'", "depth limit"]

    def compaction_primer(self) -> dict[str, Any]:
        """Content strings/usage that reach this harness's compact-able state.

        ``long_prompt`` / ``long_answer`` replace the row's scripted content;
        ``self_compact_tokens`` is the prompt size a turn must report to cross the
        harness's own self-compaction line; ``summary`` is the text the scripted
        model returns for a compaction (a harness needing a summary template
        overrides it).
        """
        return {
            "long_prompt": "P" * 6000,
            "long_answer": "A" * 6000,
            "self_compact_tokens": 240000,
            "summary": "SHORT SUMMARY",
        }

    def compact_retry_count(self) -> int:
        """How many retryable response errors the harness's retry policy makes."""
        return 2

    def helper_id_from_request(self, body: dict[str, Any]) -> str:
        return ""

    def session_busy(self, session: str) -> bool:
        """Whether the lead is busy right now (a failed read counts as busy)."""
        try:
            return self.harness.state(session) != "idle"
        except Exception:  # noqa: BLE001 - conservative on a failed read
            return True

    def wait_busy(
        self, session: str, timeout_s: float = 10.0, *, since: int | None = None
    ) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                if self.harness.state(session) != "idle":
                    return True
            time.sleep(0.05)
        return False

    def wait_idle(self, session: str, timeout_s: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                if self.harness.state(session) == "idle":
                    return True
            time.sleep(0.05)
        return False

    def send_and_wait(
        self,
        session: str,
        prompt: str,
        *,
        timeout_s: float = 60.0,
        compaction_watermark: int | None = None,
    ) -> tuple[bool, bool, str]:
        """Send one prompt, confirm busy, then wait for idle (or a wait reason)."""
        try:
            before = len(self.read_messages(session))
        except Exception:  # noqa: BLE001 - a pre-read is best effort
            before = None
        self.harness.send(session, prompt)
        saw_busy = self.wait_busy(session, since=before)
        reached, reason = self.wait_idle_detailed(
            session, timeout_s=timeout_s, compaction_watermark=compaction_watermark
        )
        return saw_busy, reached, reason

    def wait_family_idle(self, session: str, timeout_s: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                if self.harness.state(session) == "idle":
                    return True
            time.sleep(0.05)
        return False

    def wait_idle_detailed(
        self,
        session: str,
        *,
        timeout_s: float | None = None,
        stall_timeout_s: float | None = None,
        progress_interval_s: float = 1.0,
        helper_ids: list[str] | None = None,
        compaction_watermark: int | None = None,
    ) -> tuple[bool, str]:
        """Contract-only fallback: poll ``harness.state()`` until the family is idle."""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while deadline is None or time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                if self.harness.state(session) == "idle":
                    return True, "idle"
            time.sleep(0.05)
        return False, "timeout"

    # ── observation hooks (neutral defaults; a harness driver overrides) ────

    def read_messages(self, session: str) -> list:
        return []

    def children(self, session: str) -> list[str]:
        return []

    def read_window(self) -> int | None:
        return None

    def read_version(self) -> str | None:
        return None

    def served_model_address(self) -> str:
        return ""

    def open_events(self) -> None:
        return None

    def cut_events(self) -> None:
        return None

    def fresh_harness(self) -> HarnessAdapter:
        return self.harness

    def open_compaction_counter(self, session: str) -> CompactionCounter:
        return _NullCompactionCounter()

    def completed_compactions_since(self, session: str, watermark: int) -> int:
        return 0

    @contextlib.contextmanager
    def inject_compact_timeout(self, seconds: float) -> Iterator[None]:
        """Temporarily lower the harness's compaction-answer limit (row 8)."""
        yield

    @contextlib.contextmanager
    def no_helpers_serve(self) -> Iterator[Driver]:
        """A configuration where the harness cannot start helpers (row 12)."""
        yield self

    @contextlib.contextmanager
    def held_serve(self) -> Iterator[Driver]:
        """A configuration where the harness holds each helper ask (row 27)."""
        yield self

    @contextlib.contextmanager
    def multi_model_serve(
        self, helper_model_id: str, helper_context_window: int
    ) -> Iterator[Driver]:
        """Serve the lead and its helpers on different pretend models (row 34)."""
        raise NotImplementedError(
            "this harness driver does not implement multi_model_serve"
        )
        yield self  # pragma: no cover - keeps this a context manager

    def pending_helper_asks(self) -> list[dict[str, Any]]:
        return []

    def admit_helpers(self, *, cap: int) -> None:
        return None

    def working_helpers(self, session: str) -> int:
        return sum(
            1 for helper in self.harness.helpers(session) if helper.state == "working"
        )

    def record_helper_lines(self, session: str) -> list[dict[str, Any]]:
        """The lead's helpers as live.jsonl ``helper`` whole-truth records."""
        helpers = self.harness.helpers(session)
        try:
            family_state = self.harness.state(session)
        except Exception:  # noqa: BLE001 - a record read must never fail the row
            family_state = "busy"
        lead_waiting = family_state == "waiting"
        ts_ms = int(time.time() * 1000)
        return [
            {
                "v": 1,
                "ts": ts_ms,
                "kind": "helper",
                "session_id": session,
                "helper_id": helper.id,
                "round": helper.round,
                "parent_id": helper.parent,
                "name": helper.name,
                "agent": helper.kind,
                "model": helper.model,
                "level": helper.level,
                "state": helper.state,
                "started_at": helper.started,
                "ended_at": helper.ended,
                "used": helper.used,
                "size": helper.size,
                "error": helper.error,
                "lead_waiting": lead_waiting,
            }
            for helper in helpers
        ]

    def save_helper_fixture(
        self, number: int, lines: list[dict[str, Any]]
    ) -> str | None:
        return None


__all__ = ["BaseDriver", "CompactionCounter", "Driver"]

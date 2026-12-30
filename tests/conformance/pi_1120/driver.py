"""Pi 1.12.0 conformance driver.

Implements the harness-neutral :class:`tests.conformance.shared.driver.BaseDriver`
hooks over the real installed ``pi`` binary: each lead is one ``pi --mode rpc``
process (``PiProcessTransport`` + ``PiRpcClient`` + ``PiHarness``) pointed at the
shared scripted pretend model, with the adapter's stripped subagent extension
loaded for the lead only.

What the driver encodes about Pi 1.12.0 (observed live against the pretend model):

* Helpers are ``subagent`` tool calls. Several single-mode ``subagent`` tool calls
  from one assistant message run CONCURRENTLY (Pi's agent loop executes tool calls
  with ``Promise.all`` by default), so the single form ``{agent, task}`` is used
  for every row, including the multi-helper rows.
* Pi has no description field on the tool call; the helper's name is the first 60
  characters of ``task`` (``PiHarness``/D2). The rows put the conformance routing
  tag ``[H<N>]`` at the start of the task so the pretend model can route it, so
  the task-derived name carries that tag too.
* No stop-one, no helper reuse (task_id/continue/resume), no event reconnect (one
  RPC stdio stream; a missed update heals on the next one), and no external hold
  (Pi's own MAX_CONCURRENCY in the extension is internal).
* Pi emits no helper update while a message streams (only on ``message_end``), so
  a stall wait over the RPC events cannot tell a streaming helper from a silent
  one; ``wait_idle_detailed`` reports that honestly as ``RowCant`` when a stall
  limit would otherwise fire.
* A transcript is exposed in the neutral ``{info, parts}`` shape: Pi's
  ``assistant`` messages become ``info.role="assistant"`` with ``tokens.total``,
  tool calls are merged with their ``toolResult`` into ``parts[].type="tool"``,
  and a Pi ``compactionSummary`` (if one ever appears) maps to a summary message.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for _entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import pi_config as pc

from harness.adapters.pi_harness import (
    EXTENSION_DIR,
    EXTENSION_INDEX,
    SUBAGENT_TOOL,
    PiHarness,
    PiProcessTransport,
    PiRpcClient,
    PiRpcError,
    PiSessionMismatch,
    short_name,
)
from harness.harness_contract import (
    CompactResult,
    HarnessAdapter,
)
from tests.conformance.shared.driver import BaseDriver, CompactionCounter
from tests.conformance.shared.pretend_model import PretendModel
from tests.conformance.shared.suite import RowCant

# How long one RPC command may take to answer (the driver's compact-answer limit).
RPC_TIMEOUT_S = 45.0
# Pi stop reasons -> the neutral transcript's finish word.
_FINISH = {
    "stop": "stop",
    "toolUse": "tool-calls",
    "length": "length",
    "error": "error",
    "aborted": "aborted",
    "pending": "pending",
    "deferred": "deferred",
}


class _RecordingPiRpcClient(PiRpcClient):
    """PiRpcClient that keeps the raw RPC events for driver-side observation.

    The harness adapter folds events into helpers/state; the driver additionally
    needs the helper ``messages`` carried in tool results (for read_messages on a
    helper id), a monotonic receipt time per event (for the stall wait) and the
    ``compaction_end`` receipts (for the compaction counter).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._events_lock = self._state_lock
        self.events: list[dict[str, Any]] = []
        self.helper_messages: dict[str, list[dict[str, Any]]] = {}
        self._last_event_at = 0.0

    def _handle_event(self, record: dict[str, Any]) -> None:
        with self._events_lock:
            self.events.append(record)
            self._last_event_at = time.monotonic()
            if (
                record.get("type") in ("tool_execution_update", "tool_execution_end")
                and record.get("toolName") == SUBAGENT_TOOL
            ):
                call_id = record.get("toolCallId")
                if isinstance(call_id, str) and call_id:
                    payload = record.get("partialResult")
                    if not isinstance(payload, dict):
                        payload = record.get("result")
                    self._capture_helper_messages(call_id, payload)
        super()._handle_event(record)

    def _capture_helper_messages(self, call_id: str, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        details = payload.get("details")
        if not isinstance(details, dict):
            return
        results = details.get("results")
        if not isinstance(results, list):
            return
        for place, result in enumerate(results):
            if not isinstance(result, dict):
                continue
            messages = result.get("messages")
            if isinstance(messages, list):
                self.helper_messages[f"{call_id}#{place}"] = messages

    def last_event_monotonic(self) -> float:
        with self._events_lock:
            return self._last_event_at

    def completed_compactions(self) -> int:
        with self._events_lock:
            return sum(
                1
                for event in self.events
                if event.get("type") == "compaction_end"
                and isinstance(event.get("result"), dict)
                and event.get("aborted") is not True
            )

    @contextlib.contextmanager
    def temporary_request_timeout(self, seconds: float) -> Iterator[None]:
        old = self._timeout_s
        self._timeout_s = float(seconds)
        try:
            yield
        finally:
            self._timeout_s = old


class _PiConformanceHarness(PiHarness):
    """PiHarness plus the contract's "idle after any compact result" guarantee.

    ``PiHarness.compact`` catches Pi's ``success: false`` answers, but a hung
    compaction surfaces as a client timeout (``PiRpcError``) while Pi is still
    compacting. The contract says the session is idle afterwards whatever happens,
    so a timeout is aborted here and reported as a failed compaction.
    """

    def compact(self, session: str) -> CompactResult:
        before = self.context(session).used
        try:
            return super().compact(session)
        except PiRpcError as exc:
            reason = str(exc)
            try:
                self.abort(session)
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and self.state(session) != "idle":
                    time.sleep(0.05)
                if self.state(session) != "idle":
                    reason += "; still busy after the abort"
            except Exception as abort_exc:  # noqa: BLE001 - report, never mask
                reason += f"; the abort failed too: {abort_exc}"
            return CompactResult("failed", reason, before)


class _EventCompactionCounter:
    """Counts completed compaction receipts seen on this client's RPC stream."""

    def __init__(self, client: _RecordingPiRpcClient) -> None:
        self._client = client
        self._baseline = client.completed_compactions()

    def compacted_count(self) -> int:
        return self._client.completed_compactions() - self._baseline

    def close(self) -> None:
        return None


class PiDriver(BaseDriver):
    """Pi 1.12.0 behind the harness-neutral conformance driver."""

    helper_tool_name = SUBAGENT_TOOL
    shell_tool_name = "bash"
    harness_name = "pi"
    stop_one_supported = False
    helper_reuse_supported = False
    event_reconnect_supported = False
    external_hold = False
    # The extension loads only in the lead (helpers are plain pi processes),
    # so a helper has no subagent tool and a helper's helper is refused.
    helper_nesting_supported = False
    # Pi leaves no summary message in the transcript for a manual compact and
    # reports nothing for a helper's own self-compaction (the subagent example
    # reads only finished messages); both transcript-shape checks are skipped.
    compaction_summary_visible = False
    helper_self_compaction_visible = False

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.model = None  # type: ignore[assignment]
        self.client: _RecordingPiRpcClient | None = None
        self.harness: HarnessAdapter = None  # type: ignore[assignment]
        self.expected_version = pc.EXPECTED_VERSION
        self.context_window = pc.CONTEXT_WINDOW
        self.self_compacts_at: int | None = None
        self.model_id = pc.MODEL_ID
        self.helper_model_id: str | None = None
        self.helper_context_window: int | None = None
        self.compact_timeout_s: float | None = RPC_TIMEOUT_S
        self.sessions: list[str] = []
        self.admit_log: list[dict[str, Any]] = []
        self._home: pc.PiHome | None = None
        self._lead_session = ""
        self._row = 0

    # ── lifecycle ───────────────────────────────────────────────────────────

    def _open_pi(
        self,
        home: pc.PiHome,
        *,
        extension_path: Path | None = None,
        windows: dict[str, int] | None = None,
    ) -> tuple[_RecordingPiRpcClient, _PiConformanceHarness]:
        transport = PiProcessTransport(
            env=home.env(),
            extension_path=extension_path or EXTENSION_INDEX,
            model=pc.MODEL,
            cwd=home.workdir,
        )
        client = _RecordingPiRpcClient(
            transport,
            window=self.context_window,
            windows=windows,
            timeout_s=RPC_TIMEOUT_S,
        )
        return client, _PiConformanceHarness(client)

    def _close_current(self) -> None:
        harness = self.harness
        self.harness = None  # type: ignore[assignment]
        if harness is not None:
            with contextlib.suppress(Exception):
                if hasattr(harness, "close"):
                    harness.close()  # type: ignore[attr-defined]
        self.client = None
        self._lead_session = ""

    def start(self) -> None:
        self.model = PretendModel().start()
        self._home = pc.PiHome(self.root / "main", self.model.base_url)
        self._home.prepare()
        binary, version = pc.check_pi_version(self._home)
        print(f"pi binary: {binary}")
        print(f"pi --version: {version}")
        print(f"pretend model: {self.model.base_url}")
        print(f"temp root: {self.root}")
        self.expected_version = version
        self.client, self.harness = self._open_pi(self._home)
        self.client.start()
        self.self_compacts_at = self.harness.statement.self_compacts_at

    def stop(self) -> None:
        self._close_current()
        model, self.model = self.model, None  # type: ignore[assignment]
        if model is not None:
            with contextlib.suppress(Exception):
                model.stop()

    def prepare_row(self, number: int) -> None:
        """Helper rows get a fresh pretend model + isolated Pi home + process.

        A fresh pair keeps each helper row isolated: no helper records, session
        history or pending process from an earlier row can bleed into it.
        """
        self._row = number
        if number < 12:
            return
        self._close_current()
        if self.model is not None:
            self.model.stop()
        self.model = PretendModel().start()
        self._home = pc.PiHome(self.root / f"row{number}", self.model.base_url)
        self._home.prepare()
        self.client, self.harness = self._open_pi(self._home)
        self.client.start()
        self.sessions = []
        self._lead_session = ""
        self.self_compacts_at = self.harness.statement.self_compacts_at

    def settle(self) -> None:
        super().settle()
        for sid in list(self.sessions):
            with contextlib.suppress(Exception):
                self.wait_idle(sid, timeout_s=5.0)

    # ── sessions / turns ────────────────────────────────────────────────────

    def new_session(self, title: str) -> str:
        # Pi has one open session per RPC process: open() starts a new session
        # (new_session RPC) and the old session id is no longer addressable.
        sid = self.harness.open(title)
        self.sessions = [sid]
        self._lead_session = sid
        return sid

    def helper_tool_call(
        self, description: str, prompt: str, **kw: Any
    ) -> dict[str, Any]:
        """One Pi ``subagent`` tool call in single mode.

        ``description`` has no field in Pi's subagent tool (its helper name is the
        task's first 60 chars); ``prompt`` is the task verbatim (rows carry the
        ``[H<N>]`` routing tag at its start).
        """
        agent = str(kw.pop("agent", "worker"))
        if kw:
            raise TypeError(
                f"Pi single-mode subagent accepts only agent/task; unexpected "
                f"kwargs: {sorted(kw)}"
            )
        arguments = {"agent": agent, "task": prompt}
        return {"name": self.helper_tool_name, "arguments": arguments}

    def helper_id_from_request(self, body: dict[str, Any]) -> str:
        return ""

    # ── harness expectations (Pi's own values) ──────────────────────────────

    def expected_helper_name(self, description: str, prompt: str) -> str:
        """Pi names a helper by its task: first 60 chars, whitespace collapsed."""
        return short_name(prompt)

    def expected_helper_refusals(self) -> list[str]:
        """Pi's refusal when a helper calls the subagent tool it does not have."""
        return ["Tool subagent not found"]

    def compaction_primer(self) -> dict[str, Any]:
        # Pi's manual compact() needs something to summarize: its cut point keeps
        # recent messages once they reach keepRecentTokens (20000 tokens ≈ 80k
        # chars, chars/4), walking backward, so the last assistant answer must
        # alone exceed that line for the cut to land on the answer (the 100k
        # user prompt is what gets summarized), yet stay below the 100k prompt
        # so the post-compaction request is genuinely smaller than the
        # pre-compaction one (row 6). Pi's own auto-compaction line is 245,760
        # prompt tokens (window 262,144 - 16,384 reserve). The content stays
        # large while rows 6/7/8/10 keep their scripted usage; row 18 scripts
        # the helper's own turn above the auto-compaction line.
        return {
            "long_prompt": "P" * 100000,
            "long_answer": "A" * 90000,
            "self_compact_tokens": 250000,
        }

    def compact_retry_count(self) -> int:
        """Pi settings.json runs retry.maxRetries=2 (two 401s then the answer)."""
        return 2

    def session_busy(self, session: str) -> bool:
        try:
            return self.harness.state(session) != "idle"
        except PiSessionMismatch:
            # A stale session id is not the open Pi session: it is not working.
            return False
        except Exception:  # noqa: BLE001 - conservative on a failed read
            return True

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
        """Wait for the Pi family to be idle; stall on silence only by CANT.

        Pi reports a helper's activity only when a message FINISHES (its extension
        reads only ``message_end``), so a helper streaming one long answer and a
        helper that has gone silent produce exactly the same RPC stream: no
        events and no ``moved`` movement. With a stall limit set, returning
        ``stalled`` would falsely fail a streaming helper, so the wait raises
        :class:`RowCant` with the observed silence as proof.

        ``helper_ids`` and ``compaction_watermark`` are accepted for contract
        parity; the Pi session is one RPC stream and its helpers come from
        ``harness.helpers`` directly.
        """
        _ = (progress_interval_s, helper_ids, compaction_watermark)
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        started = time.monotonic()
        last_progress = started
        events_mark = (
            self.client.last_event_monotonic() if self.client is not None else 0.0
        )
        moved_mark = 0
        with contextlib.suppress(Exception):
            moved_mark = max(
                (h.moved or 0 for h in self.harness.helpers(session)), default=0
            )
        while True:
            now = time.monotonic()
            state = "busy"
            with contextlib.suppress(Exception):
                state = self.harness.state(session)
            if state == "idle":
                return True, "idle"
            helpers = []
            with contextlib.suppress(Exception):
                helpers = self.harness.helpers(session)
            events_now = (
                self.client.last_event_monotonic() if self.client is not None else 0.0
            )
            moved_now = max((h.moved or 0 for h in helpers), default=0)
            if events_now > events_mark:
                events_mark = events_now
                last_progress = now
            if moved_now > moved_mark:
                moved_mark = moved_now
                last_progress = now
            if stall_timeout_s is not None and now - last_progress >= stall_timeout_s:
                observed = [(h.name, h.state) for h in helpers]
                raise RowCant(
                    "Pi emits no helper update until a message ends, so a "
                    f"{stall_timeout_s:.1f}s stall wait cannot tell a streaming "
                    "helper from a silent one: no Pi event for "
                    f"{now - last_progress:.1f}s while helpers={observed}"
                )
            if deadline is not None and now >= deadline:
                return False, "timeout"
            time.sleep(0.05)

    # ── observation hooks ───────────────────────────────────────────────────

    @staticmethod
    def _texts(content: Any) -> list[str]:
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

    @classmethod
    def _tool_part(
        cls, name: str, arguments: Any, result: dict[str, Any] | None
    ) -> dict[str, Any]:
        state: dict[str, Any] = {
            "status": "running",
            "input": arguments if isinstance(arguments, dict) else {},
            "output": None,
            "error": None,
            "metadata": {},
            "time": {},
        }
        if result is not None:
            text = "\n".join(cls._texts(result.get("content")))
            is_error = bool(result.get("isError"))
            state["status"] = "error" if is_error else "completed"
            state["output"] = None if is_error else text
            state["error"] = text if is_error else None
        return {"type": "tool", "tool": name, "state": state}

    @classmethod
    def _translate_messages(cls, raw: list) -> list[dict[str, Any]]:
        """Pi AgentMessage list -> the neutral ``{info, parts}`` transcript shape."""
        results_by_call: dict[str, dict[str, Any]] = {}
        for message in raw:
            if isinstance(message, dict) and message.get("role") == "toolResult":
                call_id = message.get("toolCallId")
                if isinstance(call_id, str):
                    results_by_call[call_id] = message
        out: list[dict[str, Any]] = []
        for message in raw:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "system":
                out.append({"info": {"role": "system"}, "parts": []})
                continue
            if role == "toolResult":
                continue  # merged into the assistant message's toolCall part
            if role == "compactionSummary":
                out.append(
                    {
                        "info": {
                            "role": "assistant",
                            "summary": True,
                            "finish": "stop",
                            "error": None,
                            "tokens": {"total": None},
                        },
                        "parts": [
                            {"type": "text", "text": message.get("summary") or ""}
                        ],
                    }
                )
                continue
            if role == "assistant":
                usage = message.get("usage") or {}
                total = usage.get("totalTokens") if isinstance(usage, dict) else None
                stop_reason = message.get("stopReason")
                info = {
                    "role": "assistant",
                    "tokens": {"total": total},
                    "finish": _FINISH.get(stop_reason, stop_reason),
                    "error": message.get("errorMessage") or None,
                }
                parts: list[dict[str, Any]] = []
                for block in message.get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        parts.append({"type": "text", "text": block.get("text") or ""})
                    elif block.get("type") == "toolCall":
                        call_id = block.get("id")
                        parts.append(
                            cls._tool_part(
                                str(block.get("name") or ""),
                                block.get("arguments") or {},
                                results_by_call.get(call_id)
                                if isinstance(call_id, str)
                                else None,
                            )
                        )
                out.append({"info": info, "parts": parts})
                continue
            parts = [
                {"type": "text", "text": text}
                for text in cls._texts(message.get("content"))
            ]
            out.append({"info": {"role": role or "unknown"}, "parts": parts})
        return out

    def read_messages(self, session: str) -> list:
        """Neutral transcript of the lead, or of a helper by its helper id."""
        if self.client is None:
            return []
        if session == self._lead_session:
            with contextlib.suppress(Exception):
                data = self.client.request("get_messages")
                messages = data.get("messages")
                if isinstance(messages, list):
                    return self._translate_messages(messages)
            return []
        raw = self.client.helper_messages.get(session)
        return self._translate_messages(raw) if raw else []

    def children(self, session: str) -> list[str]:
        """Pi has no children list; the helper ids stand in while the session is the lead."""
        if session != self._lead_session:
            return []
        with contextlib.suppress(Exception):
            return [helper.id for helper in self.harness.helpers(session)]
        return []

    def read_window(self) -> int | None:
        if self.sessions:
            with contextlib.suppress(Exception):
                size = self.harness.context(self.sessions[-1]).size
                if size:
                    return size
        return self.context_window

    def read_version(self) -> str | None:
        with contextlib.suppress(Exception):
            return self.harness.statement.version
        return None

    def served_model_address(self) -> str:
        return urlsplit(self.model.base_url).netloc

    def open_compaction_counter(self, session: str) -> CompactionCounter:
        if self.client is None:
            raise PiRpcError("Pi client is not open")
        return _EventCompactionCounter(self.client)

    def completed_compactions_since(self, session: str, watermark: int) -> int:
        """Pi gives no transcript message index for a compaction; count receipts.

        The counter starts when the session is opened and counts completed
        ``compaction_end`` events on the RPC stream; ``watermark`` is ignored
        because Pi has no per-message compaction marker to compare it with.
        """
        _ = (session, watermark)
        return self.client.completed_compactions() if self.client is not None else 0

    @contextlib.contextmanager
    def inject_compact_timeout(self, seconds: float) -> Iterator[None]:
        """Temporarily lower the RPC request timeout (Pi's only compact-answer limit)."""
        if self.client is None:
            yield
            return
        with self.client.temporary_request_timeout(seconds):
            yield

    @contextlib.contextmanager
    def no_helpers_serve(self) -> Iterator[PiDriver]:
        """A lead Pi process without the subagent extension (row 12).

        Starts a second isolated process whose ``-e`` extension registers no tool,
        so the model is never offered ``subagent``.
        """
        nohelpers_root = self.root / f"row{self._row}-nohelpers"
        home = pc.PiHome(nohelpers_root, self.model.base_url)
        home.prepare()
        noop = pc.build_noop_extension(nohelpers_root)
        client, harness = self._open_pi(home, extension_path=noop)
        client.start()
        previous = (self.client, self.harness, self._lead_session)
        previous_sessions = list(self.sessions)
        self.client, self.harness, self._lead_session = client, harness, ""
        self.sessions = []
        try:
            yield self
        finally:
            self.client, self.harness, self._lead_session = previous
            extra_sessions = list(self.sessions)
            self.sessions = previous_sessions
            with contextlib.suppress(Exception):
                for sid in extra_sessions:
                    with contextlib.suppress(Exception):
                        if harness.state(sid) != "idle":
                            harness.abort(sid)
            with contextlib.suppress(Exception):
                harness.close()

    @staticmethod
    def _write_model_agent(home: pc.PiHome, model: str) -> None:
        """Overwrite the home's ``worker.md`` with a copy carrying ``model:``.

        Pi discovers user agents at ``$PI_CODING_AGENT_DIR/agents`` on every
        subagent tool call and passes ``agent.model`` as the helper's
        ``--model``; without the line the helper inherits the lead's model.
        Written after the process starts because ``PiProcessTransport.start``
        installs the stripped agent files into the same directory.
        """
        source = EXTENSION_DIR / "agents" / "worker.md"
        lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
        end = next(
            (index for index in range(1, len(lines)) if lines[index].strip() == "---"),
            None,
        )
        if not lines or lines[0].strip() != "---" or end is None:
            raise PiRpcError(f"{source}: no frontmatter block")
        frontmatter = [
            line for line in lines[1:end] if not line.lstrip().startswith("model:")
        ]
        frontmatter.append(f"model: {model}\n")
        content = "".join([lines[0], *frontmatter, *lines[end:]])
        dest = home.agent_dir / "agents" / "worker.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    @contextlib.contextmanager
    def multi_model_serve(
        self, helper_model_id: str, helper_context_window: int
    ) -> Iterator[PiDriver]:
        """Row 34: lead on ``testmodel``, helpers on a smaller second model.

        Starts a fresh pretend model serving both models (the lead's window
        for ``testmodel`` and ``helper_context_window`` for
        ``helper_model_id``) and a fresh isolated Pi home + process whose
        ``worker`` agent file names ``pretend/<helper_model_id>`` as its
        ``model:``. The previous model/client/harness/lead are restored on
        exit, the extra sessions are dropped, and the alternate client and
        model are always stopped.
        """
        qualified = f"{pc.PROVIDER_ID}/{helper_model_id}"
        model = PretendModel(
            models={
                pc.MODEL_ID: self.context_window,
                helper_model_id: helper_context_window,
            }
        ).start()
        home = pc.PiHome(
            self.root / f"row{self._row}-multimodel",
            model.base_url,
            helper_model_id=helper_model_id,
            helper_window=helper_context_window,
        )
        home.prepare()
        client, harness = self._open_pi(
            home,
            windows={
                pc.MODEL: self.context_window,
                qualified: helper_context_window,
            },
        )
        try:
            client.start()
            self._write_model_agent(home, qualified)
        except Exception:
            with contextlib.suppress(Exception):
                client.close()
            with contextlib.suppress(Exception):
                model.stop()
            raise
        previous = (self.model, self.client, self.harness, self._lead_session)
        previous_sessions = list(self.sessions)
        self.model, self.client, self.harness, self._lead_session = (
            model,
            client,
            harness,
            "",
        )
        self.sessions = []
        self.helper_model_id = helper_model_id
        self.helper_context_window = helper_context_window
        try:
            yield self
        finally:
            self.helper_model_id = None
            self.helper_context_window = None
            self.model, self.client, self.harness, self._lead_session = previous
            extra_sessions = list(self.sessions)
            self.sessions = previous_sessions
            with contextlib.suppress(Exception):
                for sid in extra_sessions:
                    with contextlib.suppress(Exception):
                        if harness.state(sid) != "idle":
                            harness.abort(sid)
            with contextlib.suppress(Exception):
                harness.close()
            with contextlib.suppress(Exception):
                model.stop()

    def save_helper_fixture(
        self, number: int, lines: list[dict[str, Any]]
    ) -> str | None:
        fixtures_dir = SCRIPT_DIR / "fixtures"
        fixtures_dir.mkdir(parents=True, exist_ok=True)
        path = fixtures_dir / f"row{number}-helper.jsonl"
        payload = "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)
        path.write_text(payload, encoding="utf-8")
        return str(path)

    def print_extra(self, results: list[Any]) -> None:
        print()
        print("=" * 100)
        print("PI 1.12.0 NOTES")
        print("=" * 100)
        print(
            "Single-mode subagent tool calls from one assistant message run concurrently "
            "(Pi executes tool calls with Promise.all), so rows 14/15/17/23/28 use the "
            "single {agent, task} form."
        )
        print(
            "Pi's subagent tool has no description field: the helper name is the first "
            "60 chars of the task, which carries the row's [H<N>] routing tag."
        )
        print(
            "Pi ignores abort-time background commands started with '&' (untracked once "
            "the bash tool exits); its extension only forwards finished messages, so a "
            "streaming helper shows no update until message_end."
        )
        print("=" * 100)


__all__ = [
    "PiDriver",
    "RowCant",
]

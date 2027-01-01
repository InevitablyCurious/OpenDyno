"""Hermes 1.1.2 conformance driver.

Implements the harness-neutral :class:`tests.conformance.shared.driver.BaseDriver`
hooks over the REAL Hermes 1.1.2 container (``DockerCell`` +
``DockerHermesTransport`` + the in-image ``hermes-driver.mjs``), pointed at the
shared host scripted pretend model through the cell's egress sidecar.

What the driver encodes about Hermes 1.1.2 (from the verified capability chart):

* Helpers are ``delegate_task`` tool calls: one call carries ``tasks`` with each
  task's ``goal``/``context``; the ``goal`` text carries the row's ``[H<N>]``
  routing tag so the host pretend model keys each helper conversation. Hermes's
  delegate_task gate refuses any task goal shorter than 10 characters, so a
  short prompt is expanded with the description (``expected_helper_name``
  mirrors it).
* Hermes names a helper by its goal (whitespace collapsed, 60 characters).
* ``terminal`` is the shell tool; ``stop_one_supported`` is True
  (``subagent.interrupt``); helpers are ``lead-waits`` (one level).
* No helper reuse, no event reconnect, no external hold, no multi-model serve,
  no visible compaction summary, no visible helper self-compaction, self
  compaction is never (``self_compacts_at = None``).
* Hermes manual compress is message-count-gated (a noop below ~8 messages), a
  helper reports only at step boundaries, model requests carry no session id, a
  helper's transcript is empty by design, and the lead transcript carries one
  assistant message per turn (summed usage), not per request.
* A 401 refusal ends the helper at once (refuse-at-once: ``compact_retry_count``
  0).
* The relay carries only the lead's transcript; a helper id reads as empty.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for _entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import hermes_config as hc

import harness.adapters.hermes_client as hermes_client_module
from harness.adapters.hermes_client import (
    DEFAULT_TOOLSETS,
    HELPER_NAME_MAX,
    DockerHermesTransport,
    HermesRpcClient,
)
from harness.adapters.hermes_harness import HermesHarness
from harness.egress import model_upstream
from harness.harness_contract import HarnessAdapter
from tests.conformance.shared.driver import BaseDriver, CompactionCounter

_VERSION_RE = re.compile(r"v(\d+\.\d+\.\d+)")


def _parse_version(text: str) -> str | None:
    """``Hermes Agent v1.1.2 (…)`` -> ``1.1.2``."""
    match = _VERSION_RE.search(text or "")
    return match.group(1) if match else None


class _ZeroCompactionCounter:
    """Hermes reports no self-compaction events; the counter always reads 0."""

    def compacted_count(self) -> int:
        return 0

    def close(self) -> None:
        return None


class HermesDriver(BaseDriver):
    """Hermes 1.1.2 behind the harness-neutral conformance driver."""

    harness_name = "hermes"
    helper_tool_name = "delegate_task"
    shell_tool_name = "terminal"
    # Hermes's delegate_task gate rejects any task goal shorter than this
    # ("Task N goal is too short"); a conformance prompt is often a bare tag.
    HELPER_GOAL_MIN = 10
    stop_one_supported = True
    helper_reuse_supported = False
    event_reconnect_supported = False
    external_hold = False
    multi_model_supported = False
    compaction_summary_visible = False
    helper_self_compaction_visible = False
    compact_reaches_model = False
    helper_stream_progress_visible = False
    session_id_on_model_requests = False
    helper_transcript_visible = False
    transcript_per_request = False
    helper_nesting_supported = False
    compact_timeout_s = 660.0
    expected_version = hc.EXPECTED_VERSION
    context_window = hc.CONTEXT_WINDOW
    self_compacts_at = None
    model_id = hc.MODEL_ID

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.model = None  # type: ignore[assignment]
        self.client: HermesRpcClient | None = None
        self.harness: HarnessAdapter = None  # type: ignore[assignment]
        self.expected_version = hc.EXPECTED_VERSION
        self.context_window = hc.CONTEXT_WINDOW
        self.self_compacts_at: int | None = None
        self.model_id = hc.MODEL_ID
        self.helper_model_id: str | None = None
        self.helper_context_window: int | None = None
        self.sessions: list[str] = []
        self.admit_log: list[dict[str, Any]] = []
        self._cell: hc.CellHarness | None = None
        self._lead_session = ""

    # ── lifecycle ───────────────────────────────────────────────────────────

    def _make_harness(self, rpc: HermesRpcClient) -> HermesHarness:
        push_port = self._cell.push_port if self._cell is not None else 4547
        return HermesHarness(
            rpc,
            version=hc.EXPECTED_VERSION,
            model=hc.MODEL_ID,
            helpers_model=hc.MODEL_ID,
            context_length=hc.CONTEXT_WINDOW,
            push_port=push_port,
            max_concurrent_children=hc.MAX_CONCURRENT_CHILDREN,
        )

    def _open_client(self, toolsets: Sequence[str] | None = None) -> None:
        if self._cell is None:
            raise RuntimeError("the Hermes cell is not started")
        transport = DockerHermesTransport(
            self._cell.exec_argv,
            cwd="/work",
            driver_path=hc.DRIVER_CONTAINER_PATH,
        )
        rpc = HermesRpcClient(
            transport,
            window=self.context_window,
            toolsets=toolsets,
        )
        rpc.start()
        self.client = rpc
        self.harness = self._make_harness(rpc)

    def _close_client(self) -> None:
        harness, self.harness = self.harness, None  # type: ignore[assignment]
        self.client = None
        if harness is not None:
            with contextlib.suppress(Exception):
                harness.close()
        self.sessions = []
        self._lead_session = ""

    def start(self) -> None:
        self._cell = hc.CellHarness(self.root)
        self._cell.start()
        self.model = self._cell.model  # type: ignore[assignment]
        assert self.model is not None
        image = self._cell.config.image if self._cell.config is not None else ""
        print(f"hermes image: {image}")
        print(f"hermes container: {self._cell.container_name}")
        print(f"egress sidecar: {self._cell.egress_host}")
        print(f"pretend model: {self.model.base_url}")
        print(f"temp root: {self.root}")
        self._open_client()
        assert self.client is not None
        raw_version = self.client.version()
        version = _parse_version(raw_version)
        print(f"hermes --version: {raw_version}")
        if version != hc.EXPECTED_VERSION:
            raise SystemExit(
                f"expected Hermes {hc.EXPECTED_VERSION}, container reports "
                f"{raw_version!r}"
            )
        self.expected_version = version
        self.self_compacts_at = self.harness.statement.self_compacts_at

    def stop(self) -> None:
        self._close_client()
        cell, self._cell = self._cell, None
        self.model = None  # type: ignore[assignment]
        self.harness = None  # type: ignore[assignment]
        if cell is not None:
            with contextlib.suppress(Exception):
                cell.close()

    def settle(self) -> None:
        super().settle()
        for sid in list(self.sessions):
            with contextlib.suppress(Exception):
                self.wait_idle(sid, timeout_s=5.0)

    # ── sessions / turns ────────────────────────────────────────────────────

    def new_session(self, title: str) -> str:
        # HermesRpcClient holds one open lead session per client; open() creates
        # a new session and resets the client's transcript/helpers/usage state.
        sid = self.harness.open(title)
        self.sessions = [sid]
        self._lead_session = sid
        return sid

    def _helper_goal(self, description: str, prompt: str) -> str:
        """The task goal Hermes accepts: the prompt, expanded with the
        description when it is shorter than Hermes's 10-character goal gate."""
        goal = prompt.strip()
        if len(goal) < self.HELPER_GOAL_MIN:
            goal = f"{goal} ({description})"
        return goal

    def helper_tool_call(
        self, description: str, prompt: str, **kw: Any
    ) -> dict[str, Any]:
        """One Hermes ``delegate_task`` call with a single task.

        ``goal`` carries ``prompt`` verbatim (the rows put the ``[H<N>]`` routing
        tag at its start, so the host pretend model keys this helper's requests
        under that tag); ``context`` carries the description.
        """
        if kw:
            raise TypeError(
                "Hermes delegate_task accepts only description/prompt; "
                f"unexpected kwargs: {sorted(kw)}"
            )
        return {
            "name": self.helper_tool_name,
            "arguments": {
                "tasks": [
                    {
                        "goal": self._helper_goal(description, prompt),
                        "context": description,
                    }
                ],
            },
        }

    def helper_tool_calls(self, specs: list[tuple[str, str]]) -> list[dict[str, Any]]:
        """One ``delegate_task`` call carrying every task in the batch."""
        return [
            {
                "name": self.helper_tool_name,
                "arguments": {
                    "tasks": [
                        {
                            "goal": self._helper_goal(description, prompt),
                            "context": description,
                        }
                        for description, prompt in specs
                    ],
                },
            }
        ]

    # ── harness expectations (Hermes's own values) ──────────────────────────

    def expected_helper_name(self, description: str, prompt: str) -> str:
        """Hermes names a helper by its goal: one line, cut to 60 characters."""
        return " ".join(self._helper_goal(description, prompt).split())[
            :HELPER_NAME_MAX
        ]

    def expected_helper_refusals(self) -> list[str]:
        """Hermes's refusal when a helper calls the delegate_task tool it lacks."""
        return ["Tool 'delegate_task' does not exist"]

    def compaction_primer(self) -> dict[str, Any]:
        return {
            "long_prompt": "P" * 6000,
            "long_answer": "A" * 6000,
            "self_compact_tokens": 240000,
            "summary": "SHORT SUMMARY",
        }

    def compact_retry_count(self) -> int:
        """Hermes 401 ends at once (refuse-at-once); no retries."""
        return 0

    # ── observation hooks ───────────────────────────────────────────────────

    @staticmethod
    def _error_text(value: Any) -> str | None:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            message = value.get("message")
            if isinstance(message, str) and message:
                return message
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    @staticmethod
    def _neutral_parts(content: Any) -> list[dict[str, Any]]:
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        parts: list[dict[str, Any]] = []
        if not isinstance(content, list):
            return parts
        for block in content:
            if isinstance(block, str):
                parts.append({"type": "text", "text": block})
                continue
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                parts.append({"type": "text", "text": str(block.get("text") or "")})
            elif kind == "tool":
                name = block.get("tool") or block.get("name") or "tool"
                state = block.get("state")
                parts.append(
                    {
                        "type": "tool",
                        "tool": str(name),
                        "state": dict(state) if isinstance(state, dict) else {},
                    }
                )
            else:
                parts.append(dict(block))
        return parts

    @classmethod
    def _neutral_message(cls, raw: dict[str, Any]) -> dict[str, Any]:
        """One flat HermesRpcClient transcript row -> the neutral {info, parts}."""
        is_summary = raw.get("summary") is True or raw.get("type") == "summary"
        role = raw.get("role") or ("assistant" if is_summary else raw.get("type"))
        if not isinstance(role, str) or not role:
            role = "unknown"
        info: dict[str, Any] = {"role": role}
        if role == "assistant":
            tokens = raw.get("tokens")
            total: int | None = None
            if isinstance(tokens, dict) and tokens:
                total = 0
                for key in ("input", "output", "reasoning"):
                    value = tokens.get(key)
                    if isinstance(value, int) and not isinstance(value, bool):
                        total += value
            info["tokens"] = {"total": total}
            info["finish"] = raw.get("finish")
            info["error"] = cls._error_text(raw.get("error"))
        if is_summary:
            info["summary"] = True
        return {"info": info, "parts": cls._neutral_parts(raw.get("content"))}

    def read_messages(self, session: str) -> list:
        """Neutral transcript of the lead (helpers return [] on the relay)."""
        if self.client is None:
            return []
        try:
            raw = self.client.transcript(session)
        except Exception:  # noqa: BLE001 - a failed read is an empty transcript
            return []
        if not isinstance(raw, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                out.append(self._neutral_message(item))
        return out

    def children(self, session: str) -> list[str]:
        """Hermes's helper ids; only the open lead session has children."""
        if self.client is None or session != self._lead_session:
            return []
        with contextlib.suppress(Exception):
            return [helper.id for helper in self.harness.helpers(session)]
        return []

    def read_window(self) -> int | None:
        return hc.CONTEXT_WINDOW

    def read_version(self) -> str | None:
        return hc.EXPECTED_VERSION

    def served_model_address(self) -> str:
        """The host address the model SAW (rewritten by the egress sidecar)."""
        if self.model is None:
            return ""
        return urlsplit(model_upstream(self.model.base_url)).netloc

    def open_compaction_counter(self, session: str) -> CompactionCounter:
        _ = session
        return _ZeroCompactionCounter()

    def completed_compactions_since(self, session: str, watermark: int) -> int:
        _ = (session, watermark)
        return 0

    @contextlib.contextmanager
    def inject_compact_timeout(self, seconds: float) -> Iterator[None]:
        """Lower HermesRpcClient's compact-answer limit for row 8 only."""
        previous = hermes_client_module.COMPACT_TIMEOUT_S
        hermes_client_module.COMPACT_TIMEOUT_S = float(seconds)
        try:
            yield
        finally:
            hermes_client_module.COMPACT_TIMEOUT_S = previous

    def fresh_harness(self) -> HarnessAdapter:
        """Rebuild HermesHarness over the same RPC client."""
        if self.client is None:
            return self.harness
        return self._make_harness(self.client)

    @contextlib.contextmanager
    def no_helpers_serve(self) -> Iterator[HermesDriver]:
        """A lead whose session toolsets exclude ``delegation`` (row 12).

        Hermes offers ``delegate_task`` only when the session's toolset list
        includes ``delegation``. The in-container driver binds one push port per
        process, so the current transport is closed, a second transport/RPC is
        opened with the helpers-off toolsets, and a fresh default client is
        opened again when the row is done.
        """
        self._close_client()
        self._open_client(
            toolsets=[name for name in DEFAULT_TOOLSETS if name != "delegation"]
        )
        try:
            yield self
        finally:
            self._close_client()
            self._open_client()

    def print_extra(self, results: list[Any]) -> None:
        print()
        print("=" * 100)
        print("HERMES 1.1.2 NOTES")
        print("=" * 100)
        print(
            "Real Hermes 1.1.2 in a container, driven over DockerHermesTransport + "
            "hermes-driver.mjs; the host PretendModel is reached through the egress "
            "sidecar as the model address (Host header: host.docker.internal:<port>)."
        )
        print(
            "Helpers are delegate_task tasks[].goal (carries the [H<N>] routing tag); "
            "the helper name is the goal's first 60 characters."
        )
        print(
            "Hermes self-compaction is off (self_compactions() == []); a manual "
            "compact is session.mutate compress (in place, same session id)."
        )
        print("=" * 100)


__all__ = [
    "HermesDriver",
]

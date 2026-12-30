"""opencode 1.18.20 conformance driver.

Implements the harness-neutral :class:`tests.conformance.shared.driver.BaseDriver`
hooks over the real opencode binary (``opencode serve`` via
:class:`harness.serve_client.ServeClient` + :class:`OpencodeHarness`) and the
shared scripted pretend model. Everything is isolated under the temp root the
shared suite passes in: no control plane, board, proxies, oMLX or containers.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import opencode_config as oc

import harness.serve_client as serve_client_module
from harness.adapters.opencode_harness import OpencodeHarness
from harness.harness_contract import HarnessAdapter
from harness.serve_client import ServeClient, ServeClientError
from tests.conformance.shared.driver import BaseDriver, CompactionCounter
from tests.conformance.shared.pretend_model import PretendModel

EXPECTED_VERSION = "1.18.20"
DEFAULT_TASK_PERMISSION = "allow"
# Row 21: opencode's task tool writes `<task id="ses_...">` in the result text;
# the scripted second round reads that id back to reuse the same helper.
TASK_ID_RE = re.compile(r'<task id=\\*"(ses_[A-Za-z0-9]+)')


def _get_json(url: str, path: str, timeout: float = 5.0) -> Any:
    with urllib.request.urlopen(url.rstrip("/") + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_json(url: str, path: str, body: dict[str, Any], timeout: float = 5.0) -> int:
    request = urllib.request.Request(
        url.rstrip("/") + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return int(resp.status)


class OpencodeDriver(BaseDriver):
    """opencode 1.18.20 behind the harness-neutral conformance driver."""

    helper_tool_name = "task"
    harness_name = "opencode"
    stop_one_supported = True
    helper_reuse_supported = True
    event_reconnect_supported = True
    external_hold = True
    # opencode 1.18.20 keeps ``subagent_depth: 1``: a helper asking for a
    # helper is refused with "Subagent depth limit reached".
    helper_nesting_supported = False

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.model = None  # type: ignore[assignment]
        self.client: ServeClient | None = None
        self.harness = None  # type: ignore[assignment]
        self.expected_version = EXPECTED_VERSION
        self.context_window = oc.CONTEXT_WINDOW
        self.self_compacts_at: int | None = None
        self.model_id = oc.MODEL_ID
        self.helper_model_id: str | None = None
        self.helper_context_window: int | None = None
        self.compact_timeout_s: float | None = serve_client_module.SUMMARIZE_TIMEOUT_S
        self.sessions: list[str] = []
        self.admit_log: list[dict[str, Any]] = []
        self._srv: oc.OpencodeServeProcess | None = None
        self._serve_count = 0
        self._current_lead = ""
        self._replied_asks: set[str] = set()
        self._admitted_at: list[float] = []
        self._admit_started = 0.0
        self._event_stream: Any = None

    # ── lifecycle ───────────────────────────────────────────────────────────

    def _point_env_at_model(self) -> None:
        # The pretend server stands in for the model proxy too: its model list
        # is where harness.model_limits reads the window.
        os.environ["BENCH_CONTROL_PROXY_URL"] = self.model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"

    def _open_serve(
        self, root: Path, task_permission: str, *, announce: bool = False
    ) -> tuple[oc.OpencodeServeProcess, ServeClient, OpencodeHarness, str]:
        srv = oc.OpencodeServeProcess(
            root, self.model.base_url, task_permission=task_permission
        )
        setup_t0 = time.monotonic()
        serve_url = srv.start()
        setup_elapsed = time.monotonic() - setup_t0
        client = ServeClient(serve_url, timeout=30.0, poll_interval=0.05)
        if announce:
            health = client.health()
            print(
                f"opencode serve: {serve_url} health={json.dumps(health)} "
                f"startup={setup_elapsed:.1f}s",
                flush=True,
            )
        harness = OpencodeHarness(client, model=oc.MODEL, version=self.expected_version)
        return srv, client, harness, serve_url

    def start(self) -> None:
        version_output = subprocess.run(
            [str(oc.OPENCODE_BIN), "--version"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if version_output != EXPECTED_VERSION:
            raise SystemExit(
                f"expected opencode {EXPECTED_VERSION}, binary reports {version_output!r} "
                f"({oc.OPENCODE_BIN})"
            )
        print(f"opencode binary: {oc.OPENCODE_BIN}")
        print(f"opencode --version: {version_output}")
        self.expected_version = version_output
        self.model = PretendModel().start()
        self._point_env_at_model()
        print(f"pretend model: {self.model.base_url}")
        print(f"temp root: {self.root}")
        self._srv, self.client, self.harness, _ = self._open_serve(
            self.root / "main-serve", DEFAULT_TASK_PERMISSION, announce=True
        )
        self.self_compacts_at = self.harness.statement.self_compacts_at

    def stop(self) -> None:
        self._close_event_stream()
        srv, self._srv = self._srv, None
        if srv is not None:
            with contextlib.suppress(Exception):
                srv.stop()
        model, self.model = self.model, None  # type: ignore[assignment]
        if model is not None:
            with contextlib.suppress(Exception):
                model.stop()

    def prepare_row(self, number: int) -> None:
        """Helper rows get a fresh pretend model + serve each.

        opencode 1.18.20 slows down (and leaks memory) once helper sessions
        accumulate on one serve, and a fresh pair keeps each helper row
        isolated and deterministic.
        """
        if number < 12:
            return
        self._close_event_stream()
        if self._srv is not None:
            self._srv.stop()
            self._srv = None
        if self.model is not None:
            self.model.stop()
        self.model = PretendModel().start()
        self._point_env_at_model()
        self._srv, self.client, self.harness, _ = self._open_serve(
            self.root / f"main-serve-row{number}", DEFAULT_TASK_PERMISSION
        )
        self.sessions = []
        self._current_lead = ""
        self.self_compacts_at = self.harness.statement.self_compacts_at

    # ── sessions / turns ────────────────────────────────────────────────────

    def new_session(self, title: str) -> str:
        sid = self.harness.open(title)
        self.sessions.append(sid)
        self._current_lead = sid
        return sid

    def helper_tool_call(
        self,
        description: str,
        prompt: str,
        *,
        subagent_type: str = "general",
        **extra: Any,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "description": description,
            "prompt": prompt,
            "subagent_type": subagent_type,
        }
        arguments.update(extra)
        return {"name": self.helper_tool_name, "arguments": arguments}

    def helper_id_from_request(self, body: dict[str, Any]) -> str:
        match = TASK_ID_RE.search(json.dumps(body.get("messages") or []))
        return match.group(1) if match else ""

    # ── harness expectations (opencode's own values) ────────────────────────

    def expected_helper_name(self, description: str, prompt: str) -> str:
        """opencode names a helper from the tool call's description field."""
        return description

    def expected_helper_refusals(self) -> list[str]:
        """opencode's refusal texts when a helper asks for a helper of its own."""
        return ["unavailable tool 'task'", "depth limit"]

    def compaction_primer(self) -> dict[str, Any]:
        return {
            "long_prompt": "P" * 6000,
            "long_answer": "A" * 6000,
            "self_compact_tokens": 240000,
        }

    def compact_retry_count(self) -> int:
        return 2

    def session_busy(self, session: str) -> bool:
        try:
            return self.client.session_busy(session)
        except ServeClientError:
            return True

    def wait_busy(self, session: str, timeout_s: float = 10.0) -> bool:
        """Confirm the serve picked the prompt up (busy only shows then)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.client.session_busy(session):
                    return True
            except ServeClientError:
                pass
            time.sleep(0.05)
        return False

    def wait_idle(self, session: str, timeout_s: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if not self.client.session_busy(session):
                    return True
            except ServeClientError:
                pass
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
        return self.client.wait_idle_detailed(
            session,
            timeout_s=timeout_s,
            stall_timeout_s=stall_timeout_s,
            progress_interval_s=progress_interval_s,
            helper_ids=helper_ids,
            compaction_watermark=compaction_watermark,
        )

    # ── observation hooks ───────────────────────────────────────────────────

    def read_messages(self, session: str) -> list:
        return self.client.get_messages(session)

    def children(self, session: str) -> list[str]:
        return self.client.children(session)

    def read_window(self) -> int | None:
        return self.harness.window_probe()

    def read_version(self) -> str | None:
        return self.harness.version_probe()

    def served_model_address(self) -> str:
        return urlsplit(self.model.base_url).netloc

    def open_events(self) -> None:
        self._event_stream = urllib.request.urlopen(
            self.client.base_url + "/event", timeout=30.0
        )

    def _close_event_stream(self) -> None:
        stream, self._event_stream = self._event_stream, None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.close()

    def cut_events(self) -> None:
        self._close_event_stream()

    def fresh_harness(self) -> HarnessAdapter:
        reconnected = urllib.request.urlopen(
            self.client.base_url + "/event", timeout=5.0
        )
        reconnected.close()
        self.client = ServeClient(
            self.client.base_url, timeout=30.0, poll_interval=0.05
        )
        self.harness = OpencodeHarness(
            self.client, model=oc.MODEL, version=self.expected_version
        )
        return self.harness

    def open_compaction_counter(self, session: str) -> CompactionCounter:
        return self.client.open_delta_counter(session)

    def completed_compactions_since(self, session: str, watermark: int) -> int:
        return self.client.completed_compactions_since(session, watermark)

    @contextlib.contextmanager
    def inject_compact_timeout(self, seconds: float) -> Iterator[None]:
        old_limit = serve_client_module.SUMMARIZE_TIMEOUT_S
        serve_client_module.SUMMARIZE_TIMEOUT_S = seconds
        try:
            yield
        finally:
            serve_client_module.SUMMARIZE_TIMEOUT_S = old_limit

    @contextlib.contextmanager
    def _alternate_serve(self, task_permission: str, label: str) -> Iterator[None]:
        """Spin a second isolated serve (rows 12/27 permission settings)."""
        self._serve_count += 1
        srv = oc.OpencodeServeProcess(
            self.root / f"{label}-serve-{self._serve_count}",
            self.model.base_url,
            task_permission=task_permission,
        )
        try:
            url = srv.start()
            client = ServeClient(url, timeout=30.0, poll_interval=0.05)
            harness = OpencodeHarness(
                client, model=oc.MODEL, version=self.expected_version
            )
            previous = (self.client, self.harness, self._current_lead)
            session_mark = len(self.sessions)
            self.client, self.harness, self._current_lead = client, harness, ""
            try:
                yield
            finally:
                self.client, self.harness, self._current_lead = previous
                extra_sessions = self.sessions[session_mark:]
                del self.sessions[session_mark:]
                with contextlib.suppress(Exception):
                    for sid in extra_sessions:
                        with contextlib.suppress(Exception):
                            if client.session_busy(sid):
                                client.abort(sid)
        finally:
            srv.stop()

    @contextlib.contextmanager
    def no_helpers_serve(self) -> Iterator[OpencodeDriver]:
        with self._alternate_serve("deny", "row12-deny"):
            yield self

    def pending_helper_asks(self) -> list[dict[str, Any]]:
        asks = _get_json(self.client.base_url, "/permission")
        if not isinstance(asks, list):
            return []
        out: list[dict[str, Any]] = []
        for ask in asks:
            if not isinstance(ask, dict) or ask.get("id") in self._replied_asks:
                continue
            metadata = ask.get("metadata") or {}
            description = (
                str(metadata.get("description"))
                if isinstance(metadata, dict)
                else "None"
            )
            out.append({"id": ask.get("id"), "description": description})
        return out

    def working_helpers(self, session: str) -> int:
        status_map = _get_json(self.client.base_url, "/session/status")
        if not isinstance(status_map, dict):
            return 0
        children = self.client.children(session)
        return sum(
            1
            for child in children
            if (status_map.get(child) or {}).get("type") in ("busy", "retry")
        )

    def admit_helpers(self, *, cap: int) -> None:
        pending = self.pending_helper_asks()
        if not pending:
            return
        working = self.working_helpers(self._current_lead)
        fresh = sum(1 for t in self._admitted_at if time.monotonic() - t < 0.3)
        if working + fresh >= cap:
            return
        ask = pending[0]
        status = _post_json(
            self.client.base_url,
            f"/permission/{ask['id']}/reply",
            {"reply": "once"},
        )
        self._replied_asks.add(str(ask["id"]))
        now = time.monotonic()
        self._admitted_at.append(now)
        self.admit_log.append(
            {
                "id": ask["id"],
                "description": ask.get("description"),
                "status": status,
                "working": working,
                "at": round(now - self._admit_started, 2),
            }
        )

    @contextlib.contextmanager
    def held_serve(self) -> Iterator[OpencodeDriver]:
        self._replied_asks.clear()
        self._admitted_at.clear()
        self.admit_log.clear()
        self._admit_started = time.monotonic()
        with self._alternate_serve("ask", "row27-ask"):
            yield self

    @contextlib.contextmanager
    def multi_model_serve(
        self, helper_model_id: str, helper_context_window: int
    ) -> Iterator[OpencodeDriver]:
        """Row 34: lead on ``testmodel``, helpers on a smaller second model.

        Starts a fresh pretend model serving both models (the lead's window
        for ``oc.MODEL_ID`` and ``helper_context_window`` for
        ``helper_model_id``), points the control-proxy env at it, and spins an
        isolated serve whose ``general`` agent (the helper subagent type) uses
        ``helper_model_id``. The previous model/client/harness/lead are
        restored on exit, the extra sessions are dropped, and the alternate
        serve + model are always stopped.
        """
        self._serve_count += 1
        previous = (self.model, self.client, self.harness, self._current_lead)
        session_mark = len(self.sessions)
        model = PretendModel(
            models={
                oc.MODEL_ID: self.context_window,
                helper_model_id: helper_context_window,
            }
        ).start()
        srv = oc.OpencodeServeProcess(
            self.root / f"row34-multi-model-serve-{self._serve_count}",
            model.base_url,
            task_permission=DEFAULT_TASK_PERMISSION,
            helper_model_id=helper_model_id,
            helper_window=helper_context_window,
        )
        try:
            url = srv.start()
            client = ServeClient(url, timeout=30.0, poll_interval=0.05)
            harness = OpencodeHarness(
                client, model=oc.MODEL, version=self.expected_version
            )
            self.model = model
            self._point_env_at_model()
            self.client, self.harness, self._current_lead = client, harness, ""
            self.helper_model_id = helper_model_id
            self.helper_context_window = helper_context_window
            try:
                yield self
            finally:
                extra_sessions = self.sessions[session_mark:]
                del self.sessions[session_mark:]
                with contextlib.suppress(Exception):
                    for sid in extra_sessions:
                        with contextlib.suppress(Exception):
                            if client.session_busy(sid):
                                client.abort(sid)
                self.helper_model_id = None
                self.helper_context_window = None
                self.model, self.client, self.harness, self._current_lead = previous
                self._point_env_at_model()
        finally:
            with contextlib.suppress(Exception):
                srv.stop()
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
        row6 = next((r for r in results if getattr(r, "number", None) == 6), None)
        print()
        print("=" * 100)
        print("ASSUMPTION 2 EVIDENCE (asked vs self compaction marker)")
        print("=" * 100)
        if row6 is None:
            print("row 6 did not run")
            return
        print("row 6 evidence: " + row6.evidence)
        print(
            "Interpretation: opencode sends session.compacted for an asked compaction too, "
            "so that event can't tell the two apart. Its transcript can: the marker message's "
            "compaction part says auto=false for an asked one and auto=true for its own."
        )
        print("=" * 100)


__all__ = [
    "DEFAULT_TASK_PERMISSION",
    "EXPECTED_VERSION",
    "TASK_ID_RE",
    "OpencodeDriver",
]

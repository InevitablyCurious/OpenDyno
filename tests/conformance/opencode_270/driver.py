"""opencode 2.7.0 conformance driver.

Implements the harness-neutral :class:`tests.conformance.shared.driver.BaseDriver`
hooks over the real opencode 2.7.0 binary (``opencode serve`` via
:class:`harness.serve_client.ServeClient` + :class:`OpencodeHarness`) and the
shared scripted pretend model. Everything is isolated under the temp root the
shared suite passes in: no control plane, board, proxies, oMLX or containers.

opencode 2.7.0 requires HTTP Basic auth (user ``opencode``, password from
``OPENCODE_SERVER_PASSWORD``) on every door, and its API lives under
``/api/*`` with ``{"data": ...}`` wrappers.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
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

import harness.adapters.opencode_harness as opencode_harness_module
import harness.serve_client as serve_client_module
from harness.adapters.opencode_harness import OpencodeHarness
from harness.harness_contract import HarnessAdapter
from harness.serve_client import ServeClient, ServeClientError
from harness.serve_transport import (
    _basic_auth,
    unwrap_data,
)
from tests.conformance.shared.driver import BaseDriver, CompactionCounter
from tests.conformance.shared.host_kill import kill_on_this_machine
from tests.conformance.shared.pretend_model import PretendModel

EXPECTED_VERSION = "2.7.0"
DEFAULT_TASK_PERMISSION = "allow"
# Row 21: the subagent tool writes `<task id="ses_...">` in the result text;
# the scripted second round reads that id back to reuse the same helper.
TASK_ID_RE = re.compile(r'<task id=\\*"(ses_[A-Za-z0-9]+)')
# 2.7.0's subagent tool result names the child session it started/reused:
# "The subagent is working in the background (sessionID: ses_...)."
SESSION_ID_RE = re.compile(r'sessionID[:=]\s*\\*"?(ses_[A-Za-z0-9]+)')
_MESSAGE_PAGE_LIMIT = 50
_MAX_MESSAGE_PAGES = 1000
# opencode 2.7.0 rejects a compaction summary that lacks any "##" section
# heading of its required template ("Compaction summary did not match the
# required template"), so the scripted model's compaction answer carries them.
COMPACTION_SUMMARY_TEMPLATE = (
    "## Objective\n"
    "- conformance compaction\n"
    "## Requirements\n"
    "- (none)\n"
    "## Decisions\n"
    "- (none)\n"
    "## Work State\n"
    "### Completed\n"
    "- (none)\n"
    "### Active\n"
    "- (none)\n"
    "### Blocked\n"
    "- (none)\n"
    "## Next Move\n"
    "1. (none)\n"
    "## Relevant Files\n"
    "- (none)\n"
)


class _ConformanceServeClient(ServeClient):
    """The shared client, for an opencode that runs on this machine: its process
    numbers are this machine's, so it may end the commands an abort leaves behind."""

    def __init__(self, base_url: str, **kwargs: Any) -> None:
        super().__init__(base_url, kill_pid=kill_on_this_machine, **kwargs)


def _parse_version(output: str) -> str:
    """``opencode v2.7.0`` (or bare ``2.7.0``) -> ``2.7.0``."""
    text = output.strip()
    if text.lower().startswith("opencode"):
        text = text[len("opencode") :].strip()
    if text.lower().startswith("v"):
        text = text[1:]
    return text.strip()


def _headers(password: str | None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if password:
        headers["Authorization"] = _basic_auth(password)
    return headers


def _get_json(
    url: str, path: str, *, password: str | None = None, timeout: float = 5.0
) -> Any:
    request = urllib.request.Request(
        url.rstrip("/") + path,
        headers=_headers(password),
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_json(
    url: str,
    path: str,
    body: dict[str, Any],
    *,
    password: str | None = None,
    timeout: float = 5.0,
) -> int:
    request = urllib.request.Request(
        url.rstrip("/") + path,
        data=json.dumps(body).encode("utf-8"),
        headers=_headers(password),
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return int(resp.status)


class OpencodeDriver(BaseDriver):
    """opencode 2.7.0 behind the harness-neutral conformance driver."""

    helper_tool_name = "subagent"
    harness_name = "opencode"
    stop_one_supported = True
    helper_reuse_supported = True
    event_reconnect_supported = True
    external_hold = True
    # opencode 2.7.0 starts helpers in their own child sessions and lets a
    # helper start helpers of its own (two levels).
    helper_nesting_supported = True
    # A successful asked compaction adds one transcript message (the
    # ``type == "compaction"`` receipt).
    compaction_added_message_count = 1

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
        self.compact_timeout_s: float | None = serve_client_module.COMPACT_TIMEOUT_S
        self.sessions: list[str] = []
        self.admit_log: list[dict[str, Any]] = []
        self._srv: oc.OpencodeServeProcess | None = None
        self._serve_count = 0
        self._current_lead = ""
        self._password = ""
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
        client = _ConformanceServeClient(
            serve_url,
            timeout=30.0,
            poll_interval=0.05,
            password=srv.password,
        )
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
        version = _parse_version(version_output)
        if version != EXPECTED_VERSION:
            raise SystemExit(
                f"expected opencode {EXPECTED_VERSION}, binary reports {version_output!r} "
                f"({oc.OPENCODE_BIN})"
            )
        print(f"opencode binary: {oc.OPENCODE_BIN}")
        print(f"opencode --version: {version_output}")
        self.expected_version = version
        self.model = PretendModel().start()
        self._point_env_at_model()
        print(f"pretend model: {self.model.base_url}")
        print(f"temp root: {self.root}")
        self._srv, self.client, self.harness, _ = self._open_serve(
            self.root / "main-serve", DEFAULT_TASK_PERMISSION, announce=True
        )
        self._password = self._srv.password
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

        A fresh pair keeps each helper row isolated and deterministic.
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
        self._password = self._srv.password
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
        # opencode 2.7.0's helper tool is ``subagent`` (agent, description,
        # prompt); ``subagent_type`` is kept for the shared helper_tool_call
        # signature. A follow-up to the same helper passes the shared row's
        # ``task_id`` as 2.7.0's ``sessionID`` argument (the tool's schema is
        # additionalProperties:false, and its reuse field is ``sessionID``).
        task_id = extra.pop("task_id", None)
        arguments: dict[str, Any] = {
            "agent": subagent_type,
            "description": description,
            "prompt": prompt,
        }
        if task_id:
            arguments["sessionID"] = task_id
        arguments.update(extra)
        return {"name": self.helper_tool_name, "arguments": arguments}

    def helper_id_from_request(self, body: dict[str, Any]) -> str:
        text = json.dumps(body.get("messages") or [])
        match = TASK_ID_RE.search(text)
        if match:
            return match.group(1)
        # 2.7.0's subagent result text names the child: "... (sessionID: ses_...)".
        match = SESSION_ID_RE.search(text)
        return match.group(1) if match else ""

    # ── harness expectations (opencode's own values) ────────────────────────

    def expected_helper_name(self, description: str, prompt: str) -> str:
        """opencode names a helper from the tool call's description field."""
        return description

    def expected_helper_refusals(self) -> list[str]:
        """opencode's refusal texts when a helper asks for a helper of its own."""
        return ["unavailable tool 'subagent'", "depth limit"]

    def compaction_primer(self) -> dict[str, Any]:
        return {
            "long_prompt": "P" * 6000,
            "long_answer": "A" * 6000,
            "self_compact_tokens": 240000,
            "summary": COMPACTION_SUMMARY_TEMPLATE,
        }

    def compact_retry_count(self) -> int:
        """2.7.0 does NOT retry a 401/400 model refusal.

        It ends the turn at once with a ``provider.auth`` / ``provider.
        invalid-request`` assistant error, so its retry policy makes zero
        attempts (a retried 401 is not a 2.7.0 behaviour; 5xx/timeout errors
        are the retried class).
        """
        return 0

    def background_shell_tool_call(self, command: str, pidfile: Path) -> dict[str, Any]:
        """2.7.0's own background shell, not a shell ``&``.

        A ``&`` child is orphaned when its foreground shell exits and the
        engine forgets it entirely (no job, no shellID, no pid) — so a harness
        could never write it down or kill it. ``background: true`` makes 2.7.0
        supervise the whole process (job ``kind=shell status=running`` with a
        ``shellID`` and pid) until it ends. The command writes its own pid
        (``$$``) before ``exec`` so the pidfile names the running process.
        """
        return {
            "name": self.shell_tool_name,
            "arguments": {
                "command": f"sh -c 'echo $$ > {pidfile}; exec {command}'",
                "background": True,
                "timeout": 600000,
            },
        }

    def session_busy(self, session: str) -> bool:
        try:
            return self.client.session_busy(session)
        except ServeClientError:
            return True

    def wait_busy(
        self, session: str, timeout_s: float = 10.0, *, since: int | None = None
    ) -> bool:
        """Wait for the serve to pick the prompt up; ``since`` counts an immediate answer.

        A refusal (400/401) can end the turn before the first busy poll sees
        it; :meth:`ServeClient.wait_busy` then treats a NEW assistant message
        after ``since`` as the pickup.
        """
        return self.client.wait_busy(session, timeout_s=timeout_s, since=since)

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

    def wait_family_idle(self, session: str, timeout_s: float = 30.0) -> bool:
        """Wait until the lead and every helper's TURN is quiet.

        ``state()`` also counts a leftover background shell job as busy; a
        settled turn can still leave one behind (row 25). So this waits on the
        sessions themselves (``session_busy`` of the lead and every durable
        descendant), with a short settle re-check so a helper's wake of the
        lead is observed before returning.
        """
        deadline = time.monotonic() + timeout_s

        def _quiet() -> bool:
            try:
                family = [session, *self.client.descendants(session)]
                return not any(self.client.session_busy(sid) for sid in family)
            except ServeClientError:
                return False

        while time.monotonic() < deadline:
            if _quiet():
                time.sleep(0.2)
                if _quiet():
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
        return self.client.wait_idle_detailed(
            session,
            timeout_s=timeout_s,
            stall_timeout_s=stall_timeout_s,
            progress_interval_s=progress_interval_s,
            helper_ids=helper_ids,
            compaction_watermark=compaction_watermark,
        )

    # ── observation hooks ───────────────────────────────────────────────────

    @staticmethod
    def _tokens_total(tokens: Any) -> int | None:
        """Sum of opencode 2.7.0's five token categories, or None."""
        if isinstance(tokens, bool):
            return None
        if isinstance(tokens, int):
            return tokens
        if not isinstance(tokens, dict):
            return None
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        total = 0
        for value in (
            tokens.get("input"),
            tokens.get("output"),
            tokens.get("reasoning"),
            cache.get("read"),
            cache.get("write"),
        ):
            if isinstance(value, int) and not isinstance(value, bool):
                total += value
        return total

    @classmethod
    def _tool_part(cls, block: dict[str, Any]) -> dict[str, Any]:
        """A flat 2.7.0 tool content entry -> the neutral tool part shape."""
        raw_state = block.get("state") if isinstance(block.get("state"), dict) else {}
        input_box = raw_state.get("input")
        metadata = raw_state.get("metadata")
        error = raw_state.get("error")
        if isinstance(error, dict):
            error = error.get("message") or json.dumps(error)
        texts: list[str] = []
        content = raw_state.get("content")
        if isinstance(content, list):
            for piece in content:
                if isinstance(piece, dict) and piece.get("type") == "text":
                    text = piece.get("text")
                    if isinstance(text, str):
                        texts.append(text)
        output = "\n".join(texts) if texts else raw_state.get("output")
        time_box = block.get("time") if isinstance(block.get("time"), dict) else {}
        return {
            "type": "tool",
            "tool": block.get("name"),
            "state": {
                "status": raw_state.get("status"),
                "input": input_box if isinstance(input_box, dict) else {},
                "output": output,
                "error": error,
                "metadata": metadata if isinstance(metadata, dict) else {},
                "time": {
                    "start": time_box.get("created")
                    if time_box.get("created") is not None
                    else time_box.get("ran"),
                    "end": time_box.get("completed"),
                },
            },
        }

    @classmethod
    def _translate_messages(cls, raw: list) -> list[dict[str, Any]]:
        """opencode 2.7.0 flat messages -> the neutral ``{info, parts}`` shape.

        ``idle`` entries are execution markers, not transcript turns, so they
        are skipped (the neutral transcript holds only conversation messages).
        """
        out: list[dict[str, Any]] = []
        for message in raw:
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            if kind == "idle":
                continue
            if kind == "compaction":
                completed = message.get("status") == "completed"
                out.append(
                    {
                        "info": {
                            "role": "assistant",
                            "summary": True,
                            "finish": "stop" if completed else "error",
                            "error": None if completed else message.get("error"),
                            "tokens": {
                                "total": cls._tokens_total(message.get("tokens"))
                            },
                        },
                        "parts": [
                            {"type": "text", "text": message.get("summary") or ""}
                        ],
                    }
                )
                continue
            if kind == "assistant":
                parts: list[dict[str, Any]] = []
                content = message.get("content")
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        block_type = block.get("type")
                        if block_type == "text":
                            parts.append(
                                {"type": "text", "text": block.get("text") or ""}
                            )
                        elif block_type == "reasoning":
                            parts.append(
                                {
                                    "type": "reasoning",
                                    "text": block.get("text") or "",
                                }
                            )
                        elif block_type == "tool":
                            parts.append(cls._tool_part(block))
                out.append(
                    {
                        "info": {
                            "role": "assistant",
                            "summary": None,
                            "finish": message.get("finish"),
                            "error": message.get("error"),
                            "tokens": {
                                "total": cls._tokens_total(message.get("tokens"))
                            },
                        },
                        "parts": parts,
                    }
                )
                continue
            if kind == "user":
                text = message.get("text")
                if not isinstance(text, str):
                    payload = message.get("payload")
                    text = payload.get("text") if isinstance(payload, dict) else None
                out.append(
                    {
                        "info": {"role": "user"},
                        "parts": [
                            {
                                "type": "text",
                                "text": text if isinstance(text, str) else "",
                            }
                        ],
                    }
                )
                continue
            out.append({"info": {"role": kind}, "parts": []})
        return out

    def read_messages(self, session: str) -> list:
        return self._translate_messages(self.client.get_messages(session))

    def children(self, session: str) -> list[str]:
        return self.client.children(session)

    def read_window(self) -> int | None:
        return self.harness.window_probe()

    def read_version(self) -> str | None:
        return self.harness.version_probe()

    def served_model_address(self) -> str:
        return urlsplit(self.model.base_url).netloc

    def open_events(self) -> None:
        request = urllib.request.Request(
            self.client.base_url + "/api/event",
            headers=_headers(self._password),
            method="GET",
        )
        self._event_stream = urllib.request.urlopen(request, timeout=30.0)

    def _close_event_stream(self) -> None:
        stream, self._event_stream = self._event_stream, None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.close()

    def cut_events(self) -> None:
        self._close_event_stream()

    def fresh_harness(self) -> HarnessAdapter:
        request = urllib.request.Request(
            self.client.base_url + "/api/event",
            headers=_headers(self._password),
            method="GET",
        )
        reconnected = urllib.request.urlopen(request, timeout=5.0)
        reconnected.close()
        self.client = _ConformanceServeClient(
            self.client.base_url,
            timeout=30.0,
            poll_interval=0.05,
            password=self._password,
        )
        self.harness = OpencodeHarness(
            self.client, model=oc.MODEL, version=self.expected_version
        )
        return self.harness

    def open_compaction_counter(self, session: str) -> CompactionCounter:
        return self.client.open_delta_counter(session)

    def completed_compactions_since(self, session: str, watermark: int) -> int:
        """Count completed compactions after ``watermark`` in the neutral transcript."""
        messages = self._translate_messages(self.client.get_messages(session))
        return sum(
            1
            for message in messages[watermark:]
            if (message.get("info") or {}).get("summary") is True
            and (message.get("info") or {}).get("finish") == "stop"
        )

    @contextlib.contextmanager
    def inject_compact_timeout(self, seconds: float) -> Iterator[None]:
        # The adapter imported COMPACT_TIMEOUT_S by value, so the polling loop
        # in OpencodeHarness.compact reads its own module global; patch both
        # the serve client's POST bound and the adapter's wait bound.
        old_limit = serve_client_module.COMPACT_TIMEOUT_S
        old_harness_limit = opencode_harness_module.COMPACT_TIMEOUT_S
        serve_client_module.COMPACT_TIMEOUT_S = seconds
        opencode_harness_module.COMPACT_TIMEOUT_S = seconds
        try:
            yield
        finally:
            serve_client_module.COMPACT_TIMEOUT_S = old_limit
            opencode_harness_module.COMPACT_TIMEOUT_S = old_harness_limit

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
            client = _ConformanceServeClient(
                url, timeout=30.0, poll_interval=0.05, password=srv.password
            )
            harness = OpencodeHarness(
                client, model=oc.MODEL, version=self.expected_version
            )
            previous = (self.client, self.harness, self._current_lead, self._password)
            session_mark = len(self.sessions)
            self.client, self.harness, self._current_lead, self._password = (
                client,
                harness,
                "",
                srv.password,
            )
            try:
                yield
            finally:
                self.client, self.harness, self._current_lead, self._password = previous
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
        payload = _get_json(
            self.client.base_url,
            "/api/permission/request",
            password=self._password,
        )
        asks = unwrap_data(payload)
        if not isinstance(asks, list):
            return []
        out: list[dict[str, Any]] = []
        for ask in asks:
            if not isinstance(ask, dict) or ask.get("id") in self._replied_asks:
                continue
            metadata = ask.get("metadata") or {}
            if isinstance(metadata, dict) and metadata.get("description") is not None:
                description = str(metadata["description"])
            else:
                resources = ask.get("resources")
                if resources:
                    description = json.dumps(resources, ensure_ascii=False)
                else:
                    description = str(ask.get("action") or "None")
            out.append(
                {
                    "id": ask.get("id"),
                    "sessionID": ask.get("sessionID"),
                    "description": description,
                }
            )
        return out

    def working_helpers(self, session: str) -> int:
        payload = _get_json(
            self.client.base_url,
            "/api/session/active",
            password=self._password,
        )
        active = unwrap_data(payload)
        if not isinstance(active, dict):
            return 0
        children = self.client.children(session)
        return sum(1 for child in children if child in active)

    def admit_helpers(self, *, cap: int) -> None:
        pending = self.pending_helper_asks()
        if not pending:
            return
        working = self.working_helpers(self._current_lead)
        fresh = sum(1 for t in self._admitted_at if time.monotonic() - t < 0.3)
        if working + fresh >= cap:
            return
        ask = pending[0]
        sid = str(ask.get("sessionID") or self._current_lead)
        rid = str(ask["id"])
        status = _post_json(
            self.client.base_url,
            f"/api/session/{urllib.parse.quote(sid, safe='')}"
            f"/permission/{urllib.parse.quote(rid, safe='')}/reply",
            {"decision": "once"},
            password=self._password,
        )
        self._replied_asks.add(rid)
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
        previous = (
            self.model,
            self.client,
            self.harness,
            self._current_lead,
            self._password,
        )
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
            client = _ConformanceServeClient(
                url, timeout=30.0, poll_interval=0.05, password=srv.password
            )
            harness = OpencodeHarness(
                client, model=oc.MODEL, version=self.expected_version
            )
            self.model = model
            self._point_env_at_model()
            self.client, self.harness, self._current_lead, self._password = (
                client,
                harness,
                "",
                srv.password,
            )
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
                (
                    self.model,
                    self.client,
                    self.harness,
                    self._current_lead,
                    self._password,
                ) = previous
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
            "Interpretation: opencode 2.7.0 records each compaction as its own "
            "transcript message (type='compaction') carrying reason='manual' for "
            "an asked one and reason='auto' for its own."
        )
        print("=" * 100)


__all__ = [
    "COMPACTION_SUMMARY_TEMPLATE",
    "DEFAULT_TASK_PERMISSION",
    "EXPECTED_VERSION",
    "SESSION_ID_RE",
    "TASK_ID_RE",
    "OpencodeDriver",
]

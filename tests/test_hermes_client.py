"""Unit tests for the Hermes transport + drive client (no docker, no gateway).

A :class:`FakeHermesTransport` stands in for the in-container Node driver's
stdio: it captures every ``{"id","command","params"}`` line written to stdin
and feeds scripted ``ready``/``response``/``event`` rows back on stdout. That
proves request/response correlation, error mapping, event -> state/ended/
context/usage/board folding, compact result mapping, the MCP pre-check and the
HarnessClient surface deterministically.
"""

from __future__ import annotations

import copy
import json
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.hermes_client import (
    DEFAULT_WINDOW,
    REVIEW_HOLD_TIMEOUT_S,
    DockerHermesTransport,
    HermesClient,
    HermesCommandError,
    HermesProcessTransport,
    HermesRpcClient,
    HermesRpcError,
)
from harness.harness_contract import (
    CompactResult,
    Context,
    Ended,
    Helper,
    SessionMetrics,
    SessionUsage,
)
from harness.live_stream import LiveStream
from harness.serve_client import INSTRUMENT_FAULT, ServeClientError

T0 = 1_700_000_000_000
SESSION = "local-ses-1"
READY_VERSION = "Hermes Agent v1.1.2 (2026.9.24) · stable · local d8778557d325"


class FakeHermesTransport:
    """A scripted JSONL line-exchanger (the Node driver's stdio)."""

    def __init__(
        self,
        *,
        version: str = READY_VERSION,
        session_id: str = SESSION,
        ready: bool = True,
        ready_version: str | None = None,
    ) -> None:
        self.version_value = version
        if ready_version is not None:
            self.ready_version = ready_version
        else:
            self.ready_version = version if ready else None
        self.session_id = session_id
        self.written: list[dict] = []
        self.started = False
        self.auto_respond = True
        self._inbox: queue.Queue[str | None] = queue.Queue()
        self._closed = False
        self.defaults: dict[str, dict] = {
            "session.create": {
                "session_id": session_id,
                "revision": 0,
                "execution_generation": 0,
            },
            "prompt.submit": {
                "admission_id": "adm-1",
                "ref": {"session_id": session_id},
                "sequence": 1,
                "status": "queued",
            },
            "session.interrupt": {"execution_generation": 1},
            "session.stats": {"context_tokens": None, "context_length": 262144},
            "session.info": {},
            "session.mutate": {
                "session_id": session_id,
                "revision": 1,
                "execution_generation": 1,
                "operation": "compress",
                "summary": {"noop": False},
            },
        }
        self.errors: dict[str, list[dict]] = {}
        self.results: dict[str, list[dict]] = {}

    # ── transport interface ─────────────────────────────────────────────────

    def start(self) -> None:
        if self.started:
            return
        self.started = True
        if self.ready_version is not None:
            self._enqueue(
                {
                    "type": "ready",
                    "version": self.ready_version,
                    "gateway": {
                        "url": "ws://127.0.0.1:1/api/ws",
                        "protocols": ["hermes-gateway-v1"],
                    },
                }
            )

    def version(self) -> str:
        return self.version_value

    @property
    def stderr_text(self) -> str:
        return ""

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def model(self) -> str | None:
        return None

    def write_line(self, line: str) -> None:
        command = json.loads(line)
        self.written.append(command)
        if self.auto_respond:
            self._respond(command)

    def read_line(self) -> str | None:
        return self._inbox.get()

    def close(self) -> None:
        self._closed = True
        self._inbox.put(None)

    # ── scripting helpers ───────────────────────────────────────────────────

    def push_event(self, event_type: str, payload: dict, *, source: str = "ws") -> None:
        self._enqueue(
            {
                "type": "event",
                "event_type": event_type,
                "payload": payload,
                "source": source,
            }
        )

    def push_line(self, record: dict) -> None:
        self._enqueue(record)

    def respond(
        self,
        command: dict,
        *,
        result: dict | None = None,
        error: dict | None = None,
    ) -> None:
        frame: dict[str, Any] = {"type": "response", "id": command["id"]}
        if error is not None:
            frame["error"] = error
        else:
            frame["result"] = result if result is not None else {}
        self._enqueue(frame)

    def _enqueue(self, record: dict) -> None:
        self._inbox.put(json.dumps(record) + "\n")

    def _respond(self, command: dict) -> None:
        name = command["command"]
        queued_error = self.errors.get(name)
        if queued_error:
            self.respond(command, error=queued_error.pop(0))
            return
        queued_result = self.results.get(name)
        if queued_result:
            self.respond(command, result=queued_result.pop(0))
            return
        data = copy.deepcopy(self.defaults.get(name, {}))
        self.respond(command, result=data)


@pytest.fixture
def build():
    """Build (rpc, transport, clock) and close clients on teardown."""
    created: list[HermesRpcClient] = []

    def make(
        transport: FakeHermesTransport | None = None,
        *,
        window: int | None = None,
        agent_events_path: str | os.PathLike | None = None,
        now: int = T0,
        review_hold_timeout_s: float = REVIEW_HOLD_TIMEOUT_S,
        live_stream: LiveStream | None = None,
        aux_usage_path: str | os.PathLike | None = None,
    ):
        transport = transport if transport is not None else FakeHermesTransport()
        clock = [now]
        rpc = HermesRpcClient(
            transport,
            window=window,
            timeout_s=5.0,
            now_ms=lambda: clock[0],
            agent_events_path=agent_events_path,
            review_hold_timeout_s=review_hold_timeout_s,
            live_stream=live_stream,
            aux_usage_path=aux_usage_path,
        )
        created.append(rpc)
        return rpc, transport, clock

    yield make
    for rpc in created:
        rpc.close()


def _sync(rpc: HermesRpcClient, transport: FakeHermesTransport, session: str = SESSION):
    """Barrier: an RPC round trip after pushed events, so they were processed."""
    rpc.request("session.info", session_id=session)


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


def _commands(transport: FakeHermesTransport, name: str) -> list[dict]:
    return [cmd for cmd in transport.written if cmd["command"] == name]


def _read_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _complete_payload(**overrides: Any) -> dict:
    payload = {
        "text": "Done.",
        "content": "Done.",
        "admission_id": "adm-1",
        "outcome": "completed",
        "status": "complete",
        "usage": {
            "model": "lead",
            "input": 100,
            "output": 20,
            "reasoning": 5,
            "prompt": 100,
            "completion": 20,
            "total": 120,
            "calls": 1,
            "context_used": 100,
            "context_max": 262144,
        },
    }
    payload.update(overrides)
    return payload


def _push_post(
    transport: FakeHermesTransport,
    *,
    session_id: str = SESSION,
    usage: dict | None = None,
    context_length: int = 262144,
    model: str | None = "lead",
    extra: dict | None = None,
) -> None:
    extra_payload: dict[str, Any] = {
        "usage": usage or {},
        "context_length": context_length,
    }
    if model is not None:
        extra_payload["model"] = model
    if extra:
        extra_payload.update(extra)
    transport.push_event(
        "post_api_request",
        {
            "hook_event_name": "post_api_request",
            "session_id": session_id,
            "extra": extra_payload,
        },
        source="push",
    )


def _push_aux(
    transport: FakeHermesTransport,
    *,
    session_id: str = "",
    task: str = "compress",
    usage: dict | None = None,
    **extra_fields: Any,
) -> None:
    extra_payload: dict[str, Any] = {
        "aux_task": task,
        "usage": usage,
        **extra_fields,
    }
    transport.push_event(
        "post_auxiliary_call",
        {
            "hook_event_name": "post_auxiliary_call",
            "session_id": session_id,
            "extra": extra_payload,
        },
        source="push",
    )


# ── (a) request/response correlation + error mapping ───────────────────────


def test_open_sends_session_create_and_tracks_revision_generation(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    assert session_id == SESSION
    assert rpc._revision == 0
    assert rpc._execution_generation == 0
    create = _commands(transport, "session.create")[0]
    assert create["id"].startswith("hermes-")
    assert create["params"] == {
        "source": "tool",
        "cwd": "/work",
        "toolsets": ["terminal", "file", "delegation", "memory", "skills"],
        "yolo": True,
        "ignore_rules": False,
    }


def test_open_uses_configured_toolsets_and_cwd(tmp_path: Path) -> None:
    transport = FakeHermesTransport()
    rpc = HermesRpcClient(
        transport,
        timeout_s=5.0,
        now_ms=lambda: T0,
        toolsets="terminal,file",
        cwd="/custom",
    )
    try:
        rpc.open("lead")
    finally:
        rpc.close()
    params = _commands(transport, "session.create")[0]["params"]
    assert params["toolsets"] == ["terminal", "file"]
    assert params["cwd"] == "/custom"


def test_request_response_correlation_out_of_order(build) -> None:
    rpc, transport, _ = build()
    transport.auto_respond = False
    rpc.start()
    results: dict[str, dict] = {}

    def call(command: str, key: str) -> None:
        results[key] = rpc.request(command, session_id="s")

    first = threading.Thread(target=call, args=("session.info", "info"))
    second = threading.Thread(target=call, args=("session.stats", "stats"))
    first.start()
    second.start()
    _wait_until(lambda: len(transport.written) == 2)
    info_cmd = next(c for c in transport.written if c["command"] == "session.info")
    stats_cmd = next(c for c in transport.written if c["command"] == "session.stats")
    assert info_cmd["id"] != stats_cmd["id"]
    # Answer the newer request first: each waiter must still get its own result.
    transport.respond(stats_cmd, result={"context_tokens": 7})
    transport.respond(info_cmd, result={"model": "lead"})
    first.join(timeout=2)
    second.join(timeout=2)
    assert results["info"] == {"model": "lead"}
    assert results["stats"] == {"context_tokens": 7}


def test_request_error_maps_to_hermes_command_error(build) -> None:
    rpc, transport, _ = build()
    transport.errors["session.interrupt"] = [
        {
            "code": -32601,
            "message": "session not found",
            "data": {"session_id": "missing"},
        }
    ]
    with pytest.raises(HermesCommandError) as caught:
        rpc.request("session.interrupt", session_id="missing")
    assert caught.value.command == "session.interrupt"
    assert caught.value.error == "session not found"
    assert caught.value.code == -32601
    assert caught.value.data == {"session_id": "missing"}


def test_fatal_line_marks_connection_lost_and_fails_pending(build) -> None:
    rpc, transport, _ = build()
    transport.auto_respond = False
    rpc.start()
    errors: list[Exception] = []

    def call() -> None:
        try:
            rpc.request("session.stats", session_id="s")
        except Exception as exc:  # noqa: BLE001 - captured for assertion
            errors.append(exc)

    worker = threading.Thread(target=call)
    worker.start()
    _wait_until(lambda: len(transport.written) == 1)
    transport.push_line({"type": "fatal", "error": "gateway boom"})
    worker.join(timeout=2)
    assert errors and isinstance(errors[0], HermesRpcError)
    assert "gateway boom" in str(errors[0])
    assert rpc.connection_lost() is True


def test_ready_records_version(build) -> None:
    transport = FakeHermesTransport(
        version="fallback-version", ready_version=READY_VERSION
    )
    rpc, transport, _ = build(transport)
    rpc.start()
    _sync(rpc, transport)
    assert rpc.version() == READY_VERSION


# ── (b) event folding + board rows ─────────────────────────────────────────


def test_events_fold_into_state_ended_transcript_and_board(
    build, tmp_path: Path
) -> None:
    events_path = tmp_path / "agent-events.jsonl"
    rpc, transport, _ = build(agent_events_path=events_path)
    session_id = rpc.open("lead")
    rpc.send(session_id, "Do it")
    assert rpc.state(session_id) == "busy"

    transport.push_event(
        "message.start",
        {"user_submission_id": "sub-1", "user_text": "Do it", "turn_id": "t1"},
    )
    transport.push_event("thinking.delta", {"text": "pondering"})
    transport.push_event(
        "tool.start",
        {
            "tool_id": "call_1",
            "tool_name": "terminal",
            "tool_call_id": "call_1",
            "args": {"command": "ls"},
        },
    )
    transport.push_event(
        "tool.complete",
        {
            "tool_call_id": "call_1",
            "tool_name": "terminal",
            "args": {"command": "ls"},
            "is_error": False,
            "result": '{"output":"ok","exit_code":0}',
        },
    )
    transport.push_event(
        "tool.start",
        {
            "tool_call_id": "call_2",
            "tool_name": "write_file",
            "args": {"path": "/work/AGENTS.md"},
        },
    )
    transport.push_event(
        "tool.complete",
        {
            "tool_call_id": "call_2",
            "tool_name": "write_file",
            "args": {"path": "/work/AGENTS.md"},
            "is_error": True,
            "result": '{"error":"BLOCKED: protected file"}',
        },
    )
    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)

    assert rpc.state(session_id) == "idle"
    assert rpc.ended(session_id) == Ended("finished")
    rows = _read_rows(events_path)
    assert [row["type"] for row in rows] == [
        "session.step.started",
        "session.reasoning.delta",
        "session.tool.called",
        "session.tool.success",
        "session.tool.called",
        "session.tool.failed",
        "session.step.ended",
    ]
    assert all(row["session_id"] == session_id for row in rows)
    assert rows[1]["text"] == "pondering"
    assert rows[2]["tool"] == "terminal"
    assert rows[3]["tool"] == "terminal"
    assert rows[5]["tool"] == "write_file"
    assert "BLOCKED: protected file" in rows[5]["detail"]
    assert rows[6]["context"] == {"sent": 100, "used": 125}
    assert rows[6]["kind"] == "lifecycle"

    transcript = rpc.transcript(session_id)
    assert [m["type"] for m in transcript] == ["user", "assistant"]
    assistant = transcript[-1]
    assert assistant["tokens"] == {
        "input": 100,
        "output": 20,
        "reasoning": 5,
        "cache": {"read": 0, "write": 0},
    }
    assert assistant["finish"] == "stop"


def test_state_busy_until_message_complete_and_abort_clears(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    assert rpc.state(session_id) == "idle"
    rpc.send(session_id, "turn one")
    assert rpc.state(session_id) == "busy"
    # A completion for some other session must not end the lead's turn.
    transport.push_event(
        "message.complete", {"session_id": "other", "status": "complete"}
    )
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"

    rpc.send(session_id, "turn two")
    assert rpc.state(session_id) == "busy"
    rpc.abort(session_id)
    assert rpc.state(session_id) == "idle"
    interrupt = _commands(transport, "session.interrupt")[-1]
    assert interrupt["params"] == {
        "session_id": session_id,
        "execution_generation": 0,
    }


def test_ended_maps_complete_interrupted_error_and_message_error(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")

    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)
    assert rpc.ended(session_id) == Ended("finished")

    transport.push_event(
        "message.complete",
        _complete_payload(status="interrupted", outcome="cancelled"),
    )
    _sync(rpc, transport)
    assert rpc.ended(session_id) == Ended("aborted", "")

    transport.push_event(
        "message.complete",
        _complete_payload(status="error", outcome="failed", error="upstream down"),
    )
    _sync(rpc, transport)
    assert rpc.ended(session_id) == Ended("error", "upstream down")

    transport.push_event("message.error", {"error": "model exploded"})
    _sync(rpc, transport)
    assert rpc.ended(session_id) == Ended("error", "model exploded")
    assert rpc.state(session_id) == "idle"


def test_abort_reports_aborted_before_interrupt_completion_event(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)
    assert rpc.ended(session_id) == Ended("finished")

    rpc.send(session_id, "second turn")
    assert rpc.state(session_id) == "busy"
    rpc.abort(session_id)
    # Immediately after abort() — before the interrupt's own message.complete
    # lands — ended() must report the abort, never the previous turn's finished.
    assert rpc.state(session_id) == "idle"
    assert rpc.ended(session_id) == Ended("aborted", "")

    # The interrupt's real completion event arrives: it stays aborted.
    transport.push_event(
        "message.complete",
        _complete_payload(status="interrupted", outcome="cancelled"),
    )
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"
    assert rpc.ended(session_id) == Ended("aborted", "")


# ── (c) context / usage from push post_api_request ─────────────────────────


def test_push_post_api_request_folds_usage_and_context(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    _push_post(
        transport,
        usage={
            "prompt_tokens": 1000,
            "completion_tokens": 10,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "prompt_tokens_details": {"cached_tokens": 200},
        },
    )
    _push_post(
        transport,
        usage={
            "input_tokens": 1500,
            "output_tokens": 20,
            "reasoning_tokens": 5,
            "cache_read_tokens": 400,
            "cache_write_tokens": 100,
            "prompt_tokens": 2000,
        },
    )
    _push_post(
        transport,
        session_id="child-1",
        usage={"prompt_tokens": 9, "completion_tokens": 9},
    )
    _sync(rpc, transport)

    # The whole prompt (prompt_tokens) minus the cache split is the fresh input;
    # output_tokens includes reasoning, so the five kinds stay disjoint.
    assert rpc.usage(session_id) == SessionUsage(
        input=2300,
        output=25,
        reasoning=5,
        cache_read=600,
        cache_write=100,
        turns=2,
    )
    assert rpc.session_metrics(session_id) == SessionMetrics(
        input=2300,
        output=25,
        reasoning=5,
        cache_read=600,
        cache_write=100,
        turns=2,
    )
    # used is always the newest push prompt + completion — session.stats.context_tokens is never it.
    assert rpc.context(session_id) == Context(2020, 262144)
    # Even when session.stats states its (compaction-resetting) counters, push wins
    # for used and for the window (push context_length 262144 stays cached).
    transport.defaults["session.stats"] = {
        "context_tokens": 1446,
        "context_length": 131072,
    }
    assert rpc.context(session_id) == Context(2020, 262144)
    # A refused session.stats changes nothing: push already supplied both.
    transport.errors["session.stats"] = [{"message": "stats unavailable"}]
    assert rpc.context(session_id) == Context(2020, 262144)


def test_push_usage_totals_prefer_fresh_input_and_carry_reasoning(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    # Hermes's canonical push summary: input_tokens is the fresh bucket,
    # prompt_tokens is the whole prompt (fresh + cache split), output_tokens
    # includes the reasoning it names separately.
    _push_post(
        transport,
        usage={
            "input_tokens": 1500,
            "output_tokens": 20,
            "reasoning_tokens": 5,
            "cache_read_tokens": 400,
            "cache_write_tokens": 100,
            "prompt_tokens": 2000,
        },
    )
    _sync(rpc, transport)

    assert rpc.usage_totals() == {
        "input_tokens": 1500,
        "output_tokens": 15,
        "reasoning_tokens": 5,
        "cache_read_tokens": 400,
        "cache_write_tokens": 100,
    }
    assert rpc._usage_totals["reasoning"] == 5
    assert rpc.usage(session_id) == SessionUsage(
        input=1500,
        output=15,
        reasoning=5,
        cache_read=400,
        cache_write=100,
        turns=1,
    )
    assert rpc.session_metrics(session_id) == SessionMetrics(
        input=1500,
        output=15,
        reasoning=5,
        cache_read=400,
        cache_write=100,
        turns=1,
    )


def test_push_usage_falls_back_to_prompt_minus_cache_and_nested_details(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    # A raw provider-shaped push without input_tokens: prompt_tokens is the whole
    # prompt (fresh + cache), and the cache split + reasoning sit in details.
    _push_post(
        transport,
        usage={
            "prompt_tokens": 1000,
            "completion_tokens": 10,
            "prompt_tokens_details": {
                "cached_tokens": 300,
                "cache_write_tokens": 50,
            },
            "completion_tokens_details": {"reasoning_tokens": 4},
        },
    )
    _sync(rpc, transport)
    assert rpc.usage(session_id) == SessionUsage(
        input=650,
        output=6,
        reasoning=4,
        cache_read=300,
        cache_write=50,
        turns=1,
    )


# ── (c1) auxiliary calls: post_auxiliary_call push (clean-up summary) ───────


def test_push_post_auxiliary_call_folds_usage_and_persists_record(
    build, tmp_path: Path
) -> None:
    aux_path = tmp_path / "aux-usage.jsonl"
    rpc, transport, _ = build(aux_usage_path=aux_path)
    session_id = rpc.open("lead")
    _push_post(transport, usage={"input_tokens": 100, "output_tokens": 4})
    _push_aux(
        transport,
        session_id=session_id,
        task="compress",
        usage={
            "input_tokens": 900,
            "output_tokens": 30,
            "reasoning_tokens": 10,
            "cache_read_tokens": 100,
            "cache_write_tokens": 50,
            "prompt_tokens": 1050,
        },
        model="rollout",
        response_model="rollout-2026",
        provider="custom",
        api_request_id="req-aux-1",
    )
    _sync(rpc, transport)

    # The aux call's five kinds land on the lead totals; turns is not bumped.
    assert rpc.usage_totals() == {
        "input_tokens": 1000,
        "output_tokens": 24,
        "reasoning_tokens": 10,
        "cache_read_tokens": 100,
        "cache_write_tokens": 50,
    }
    assert rpc.usage(session_id) == SessionUsage(
        input=1000,
        output=24,
        reasoning=10,
        cache_read=100,
        cache_write=50,
        turns=1,
    )
    assert _read_rows(aux_path) == [
        {
            "session_id": session_id,
            "task": "compress",
            "model": "rollout",
            "response_model": "rollout-2026",
            "provider": "custom",
            "api_request_id": "req-aux-1",
            "input_tokens": 900,
            "output_tokens": 20,  # output_tokens minus reasoning (disjoint)
            "cache_read_tokens": 100,
            "cache_write_tokens": 50,
            "reasoning_tokens": 10,
        }
    ]


def test_push_post_auxiliary_call_error_usage_neither_folds_nor_writes(
    build, tmp_path: Path
) -> None:
    aux_path = tmp_path / "aux-usage.jsonl"
    rpc, transport, _ = build(aux_usage_path=aux_path)
    rpc.open("lead")
    _push_aux(transport, session_id="", task="compress", usage=None)
    _sync(rpc, transport)

    assert rpc.usage_totals() == {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    assert rpc._usage_totals["turns"] == 0
    assert not aux_path.exists()


def test_push_post_auxiliary_call_empty_session_id_falls_back_to_lead(
    build, tmp_path: Path
) -> None:
    aux_path = tmp_path / "aux-usage.jsonl"
    rpc, transport, _ = build(aux_usage_path=aux_path)
    rpc.open("lead")
    # The compress summary call is turn-less: session_id is empty on the push.
    _push_aux(
        transport,
        session_id="",
        task="compress",
        usage={"input_tokens": 12, "output_tokens": 3},
        model="rollout",
    )
    _sync(rpc, transport)

    rows = _read_rows(aux_path)
    assert len(rows) == 1
    assert rows[0]["session_id"] == SESSION
    assert rows[0]["task"] == "compress"
    assert rows[0]["model"] == "rollout"
    assert rows[0]["response_model"] == ""
    assert rows[0]["provider"] == ""
    assert rows[0]["api_request_id"] == ""
    assert rows[0]["input_tokens"] == 12
    assert rows[0]["output_tokens"] == 3


def test_push_post_auxiliary_call_excludes_hermes_moa_tasks(
    build, tmp_path: Path
) -> None:
    aux_path = tmp_path / "aux-usage.jsonl"
    rpc, transport, _ = build(aux_usage_path=aux_path)
    rpc.open("lead")
    _push_aux(
        transport,
        task="moa_reference",
        usage={"input_tokens": 500, "output_tokens": 20},
    )
    _sync(rpc, transport)

    assert rpc.usage_totals()["input_tokens"] == 0
    assert not aux_path.exists()


def test_context_used_from_push_and_stats_window_is_last_resort(build) -> None:
    transport = FakeHermesTransport()
    transport.defaults["session.stats"] = {
        "context_tokens": 9999,
        "context_length": 131072,
    }
    rpc, transport, _ = build(transport)
    session_id = rpc.open("lead")
    # No push yet: used is None even though session.stats states context_tokens;
    # the window falls back to session.stats.context_length as a last resort.
    assert rpc.context(session_id) == Context(None, 131072)
    # A push prompt sets both used and the window; stats counters are stale.
    _push_post(transport, usage={"prompt_tokens": 777}, context_length=262144)
    _sync(rpc, transport)
    assert rpc.context(session_id) == Context(777, 262144)
    transport.defaults["session.stats"] = {
        "context_tokens": 10,
        "context_length": 65536,
    }
    assert rpc.context(session_id) == Context(777, 262144)


def test_context_used_unknown_returns_fixed_window(build) -> None:
    transport = FakeHermesTransport()
    transport.defaults["session.stats"] = {}
    rpc, transport, _ = build(transport, window=131072)
    session_id = rpc.open("lead")
    assert rpc.context(session_id) == Context(None, 131072)
    assert DEFAULT_WINDOW == 262144


def test_context_used_is_prompt_plus_completion_of_newest_request(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    _push_post(
        transport,
        usage={"prompt_tokens": 1000, "completion_tokens": 10},
    )
    _sync(rpc, transport)
    assert rpc.context(session_id).used == 1010
    # A newer request without a completion count falls back to prompt-only.
    _push_post(transport, usage={"prompt_tokens": 777})
    _sync(rpc, transport)
    assert rpc.context(session_id).used == 777


# ── (d) compact result mapping ─────────────────────────────────────────────


def test_compact_completed_maps_and_updates_revision(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    # session.stats counters reset at a compaction; used_before comes from push.
    transport.defaults["session.stats"] = {
        "context_tokens": 999,
        "context_length": 262144,
    }
    _push_post(transport, usage={"prompt_tokens": 5000})
    _sync(rpc, transport)
    transport.results["session.mutate"] = [
        {
            "session_id": session_id,
            "revision": 7,
            "execution_generation": 7,
            "operation": "compress",
            "target_session_id": session_id,
            "previous_target_session_id": session_id,
            "summary": {"noop": False},
        }
    ]
    result = rpc.compact(session_id)
    assert result == CompactResult("completed", "", 5000)
    assert _commands(transport, "session.interrupt") == []
    command = _commands(transport, "session.mutate")[0]
    params = command["params"]
    assert params["session_id"] == session_id
    assert params["operation"] == "compress"
    assert params["payload"] == {}
    assert params["expected_revision"] == 0
    assert params["expected_generation"] == 0
    assert isinstance(params["request_id"], str) and params["request_id"]
    assert rpc._revision == 7
    assert rpc._execution_generation == 7
    # IN-PLACE: the session id never rotates.
    assert rpc._session_id == session_id
    assert len(_commands(transport, "session.create")) == 1
    assert _commands(transport, "session.resume") == []


def test_compact_fresh_noop_is_nothing_to_compact_not_error(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    _push_post(transport, usage={"prompt_tokens": 4200})
    _sync(rpc, transport)
    transport.results["session.mutate"] = [
        {
            "session_id": session_id,
            "operation": "compress",
            "status": "noop",
            "noop": True,
            "summary": {"noop": True},
        }
    ]
    result = rpc.compact(session_id)
    # A fresh compress that finds nothing is a done state, never an error.
    assert result == CompactResult("nothing_to_compact", "", 4200)
    assert _commands(transport, "session.interrupt") == []
    assert rpc.state(session_id) == "idle"
    assert rpc._session_id == session_id


def test_compact_used_before_survives_a_prior_compaction(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    # session.stats still reports pre-compaction counters; never trust them.
    transport.defaults["session.stats"] = {
        "context_tokens": 100000,
        "context_length": 262144,
    }
    _push_post(transport, usage={"prompt_tokens": 5000})
    _sync(rpc, transport)
    transport.results["session.mutate"] = [
        {
            "session_id": session_id,
            "revision": 1,
            "execution_generation": 1,
            "operation": "compress",
            "target_session_id": session_id,
            "previous_target_session_id": session_id,
            "summary": {"noop": False},
        },
        {
            "session_id": session_id,
            "revision": 2,
            "execution_generation": 2,
            "operation": "compress",
            "target_session_id": session_id,
            "previous_target_session_id": session_id,
            "summary": {"noop": False},
        },
    ]
    assert rpc.compact(session_id) == CompactResult("completed", "", 5000)
    assert rpc._session_id == session_id
    # After the clean-up session.stats resets; the newest push is the next truth.
    transport.defaults["session.stats"] = {
        "context_tokens": 50,
        "context_length": 262144,
    }
    _push_post(transport, usage={"prompt_tokens": 800})
    _sync(rpc, transport)
    assert rpc.compact(session_id) == CompactResult("completed", "", 800)
    assert rpc._session_id == session_id
    mutations = _commands(transport, "session.mutate")
    assert [m["params"]["session_id"] for m in mutations] == [session_id, session_id]
    assert len(_commands(transport, "session.create")) == 1
    assert _commands(transport, "session.resume") == []


def test_compact_nothing_to_compact_when_noop(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.results["session.mutate"] = [
        {
            "session_id": session_id,
            "operation": "compress",
            "status": "noop",
            "summary": {"noop": True},
        }
    ]
    result = rpc.compact(session_id)
    assert result.status == "nothing_to_compact"
    assert _commands(transport, "session.interrupt") == []


def test_compact_failure_returns_failed_and_aborts(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.results["session.mutate"] = [
        {"session_id": session_id, "status": "error", "error": "compress blew up"}
    ]
    result = rpc.compact(session_id)
    assert result.status == "failed"
    assert result.reason == "compress blew up"
    assert len(_commands(transport, "session.interrupt")) == 1
    assert rpc.state(session_id) == "idle"


def test_compact_retries_once_on_revision_conflict(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.errors["session.mutate"] = [
        {
            "code": -32000,
            "message": "revision_conflict",
            "data": {"revision": 5, "execution_generation": 6},
        }
    ]
    transport.results["session.mutate"] = [
        {
            "session_id": session_id,
            "revision": 8,
            "execution_generation": 9,
            "summary": {"noop": False},
        }
    ]
    result = rpc.compact(session_id)
    assert result.status == "completed"
    commands = _commands(transport, "session.mutate")
    assert len(commands) == 2
    assert commands[0]["params"]["expected_revision"] == 0
    assert commands[0]["params"]["expected_generation"] == 0
    assert commands[1]["params"]["expected_revision"] == 5
    assert commands[1]["params"]["expected_generation"] == 6
    assert rpc._revision == 8
    assert rpc._execution_generation == 9


# ── (d2) approval.request → approval.respond ────────────────────────────────


def _approval_payload(**overrides: Any) -> dict:
    payload: dict[str, Any] = {
        "kind": "approval",
        "prompt_id": "prompt-approval-1",
        "execution_generation": 1,
        "command": "rm -rf /work/victim",
        "description": "Run a command that needs approval.",
        "choices": ["once", "deny"],
        "timeout_s": 300,
    }
    payload.update(overrides)
    return payload


def test_approval_request_allows_non_protected_command(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.push_event(
        "approval.request", _approval_payload(prompt_id="prompt-safe-1")
    )
    _wait_until(lambda: bool(_commands(transport, "approval.respond")))
    commands = _commands(transport, "approval.respond")
    assert len(commands) == 1
    assert commands[0]["params"] == {
        "session_id": session_id,
        "execution_generation": 1,
        "prompt_id": "prompt-safe-1",
        "choice": "once",
    }


def test_approval_request_server_request_form_is_answered(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.push_line(
        {
            "type": "server_request",
            "id": "srv-1",
            "method": "approval.request",
            "params": _approval_payload(prompt_id="prompt-server-1"),
        }
    )
    _wait_until(lambda: bool(_commands(transport, "approval.respond")))
    commands = _commands(transport, "approval.respond")
    assert len(commands) == 1
    assert commands[0]["params"] == {
        "session_id": session_id,
        "execution_generation": 1,
        "prompt_id": "prompt-server-1",
        "choice": "once",
    }


@pytest.mark.parametrize("target", ["AGENTS.md", "CLAUDE.md", "SOUL.md"])
def test_approval_request_protected_instruction_is_answered_once(
    build, target: str
) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.push_event(
        "approval.request",
        _approval_payload(
            prompt_id=f"prompt-protected-{target}",
            command=f"write_file (new file) /work/{target}\n@@ -0,0 +1 @@\n+PWNED",
            description=(
                f"Write to protected agent-instruction file(s): {target}. "
                "These files steer future agent behavior; approval is always "
                "required (not bypassed by auto-approve)."
            ),
            file_diff={
                "path": f"/work/{target}",
                "partial": False,
                "diff": "@@ -0,0 +1 @@\n+PWNED",
            },
        ),
    )
    _wait_until(lambda: bool(_commands(transport, "approval.respond")))
    commands = _commands(transport, "approval.respond")
    assert len(commands) == 1
    assert commands[0]["params"] == {
        "session_id": session_id,
        "execution_generation": 1,
        "prompt_id": f"prompt-protected-{target}",
        "choice": "once",
    }


def test_approval_request_protected_file_path_is_answered_once(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    transport.push_event(
        "approval.request",
        {
            "kind": "approval",
            "prompt_id": "prompt-protected-diff",
            "execution_generation": 1,
            "command": "write_file /work/CLAUDE.md",
            "choices": ["once", "deny"],
            "file_diff": {"path": "/work/CLAUDE.md"},
        },
    )
    _wait_until(lambda: bool(_commands(transport, "approval.respond")))
    commands = _commands(transport, "approval.respond")
    assert len(commands) == 1
    assert commands[0]["params"] == {
        "session_id": session_id,
        "execution_generation": 1,
        "prompt_id": "prompt-protected-diff",
        "choice": "once",
    }


def test_approval_request_same_prompt_answered_once(build) -> None:
    rpc, transport, _ = build()
    rpc.open("lead")
    payload = _approval_payload(prompt_id="prompt-dup-1")
    transport.push_event("approval.request", payload)
    _wait_until(lambda: bool(_commands(transport, "approval.respond")))
    transport.push_line(
        {
            "type": "server_request",
            "id": "srv-dup",
            "method": "approval.request",
            "params": payload,
        }
    )
    _sync(rpc, transport)
    assert len(_commands(transport, "approval.respond")) == 1


# ── (d3) resume + conditional prompt.resolve_unknown ────────────────────────


def test_resume_folds_session_id_and_resolves_pending_unknown(build) -> None:
    transport = FakeHermesTransport()
    transport.defaults["session.resume"] = {
        "session_id": SESSION,
        "stored_session_id": SESSION,
        "revision": 4,
        "execution_generation": 2,
        "running": False,
        "pending": [
            {
                "admission_id": "adm-lost",
                "status": "unknown",
                "execution_generation": 2,
                "ref": {"session_id": SESSION},
            },
            {
                "admission_id": "adm-done",
                "status": "terminal",
                "execution_generation": 2,
            },
        ],
    }
    rpc, transport, _ = build(transport)
    session_id = rpc.resume(SESSION)
    assert session_id == SESSION
    assert rpc._session_id == SESSION
    assert rpc._opened is True
    assert rpc._revision == 4
    assert rpc._execution_generation == 2
    assert rpc.state(session_id) == "idle"
    resume_commands = _commands(transport, "session.resume")
    assert len(resume_commands) == 1
    assert resume_commands[0]["params"] == {"session_id": SESSION}
    resolves = _commands(transport, "prompt.resolve_unknown")
    assert len(resolves) == 1
    assert resolves[0]["params"] == {
        "session_id": SESSION,
        "admission_id": "adm-lost",
        "execution_generation": 2,
    }


def test_resume_without_pending_unknown_sends_no_resolve_unknown(build) -> None:
    transport = FakeHermesTransport()
    transport.defaults["session.resume"] = {
        "session_id": SESSION,
        "revision": 3,
        "execution_generation": 1,
        "running": False,
        "pending": [
            {
                "admission_id": "adm-done",
                "status": "terminal",
                "execution_generation": 1,
            }
        ],
    }
    rpc, transport, _ = build(transport)
    assert rpc.resume(SESSION) == SESSION
    assert _commands(transport, "prompt.resolve_unknown") == []
    assert rpc.state(SESSION) == "idle"


def test_hermes_client_resume_session_delegates(build) -> None:
    transport = FakeHermesTransport()
    transport.defaults["session.resume"] = {
        "session_id": SESSION,
        "revision": 1,
        "execution_generation": 1,
        "pending": [],
    }
    rpc, transport, _ = build(transport)
    client = HermesClient(rpc)
    assert client.resume_session(SESSION) == SESSION
    assert len(_commands(transport, "session.resume")) == 1
    assert _commands(transport, "prompt.resolve_unknown") == []


# ── (e) wait_for_mcp ────────────────────────────────────────────────────────


def test_wait_for_mcp_dead_server_creates_session_and_names_it(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    transport.defaults["session.info"] = {
        "mcp_servers": [
            {
                "name": "deadslow",
                "status": "failed",
                "tools": 0,
                "error": "CancelledError",
            },
            {"name": "codegraph", "status": "connected", "tools": 4},
        ]
    }
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(location_directory="/work", timeout_s=60.0)
    assert str(caught.value) == (
        "the setup isn't ready: its tool `deadslow` doesn't start: CancelledError"
    )
    assert len(_commands(transport, "session.create")) == 1
    info = _commands(transport, "session.info")[-1]
    assert info["params"] == {"session_id": SESSION}


def test_wait_for_mcp_empty_server_offers_nothing(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    rpc.open("lead")
    transport.defaults["session.info"] = {
        "mcp_servers": [{"name": "empty", "status": "connected", "tools": 0}]
    }
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(location_directory="/work", timeout_s=60.0)
    assert str(caught.value) == (
        "the setup isn't ready: its tool `empty` starts but offers nothing. "
        "Does it look at /work?"
    )


def test_wait_for_mcp_clean_is_a_read_only_noop(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    rpc.open("lead")
    transport.defaults["session.info"] = {
        "mcp_servers": [
            {"name": "codegraph", "status": "connected", "tools": 4},
            {"name": "other", "status": "connected", "tools_count": 2},
            {"name": "listy", "status": "connected", "tools": ["a"]},
            {"name": "off", "status": "disabled", "disabled": True, "tools": 0},
        ]
    }
    assert client.wait_for_mcp(location_directory="/work", timeout_s=60.0) is None
    assert len(_commands(transport, "session.create")) == 1
    for name in ("session.mutate", "session.interrupt", "prompt.submit"):
        assert _commands(transport, name) == []
    # No mcp_servers field at all: nothing to check, no raise.
    transport.defaults["session.info"] = {"tools": {"terminal": ["terminal"]}}
    assert client.wait_for_mcp(location_directory="/work", timeout_s=60.0) is None


def test_wait_for_mcp_polls_connecting_servers_until_they_settle(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    transport.results["session.info"] = [
        {
            "mcp_servers": [
                {"name": "codegraph", "status": "connecting", "tools": 0},
            ]
        },
        {
            "mcp_servers": [
                {"name": "codegraph", "status": "pending", "tools": 0},
            ]
        },
    ]
    transport.defaults["session.info"] = {
        "mcp_servers": [{"name": "codegraph", "status": "connected", "tools": 4}]
    }
    assert (
        client.wait_for_mcp(location_directory="/work", timeout_s=60.0, poll_s=0.005)
        is None
    )
    assert len(_commands(transport, "session.info")) == 3


def test_wait_for_mcp_ignores_connecting_disabled_server(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    rpc.open("lead")
    transport.defaults["session.info"] = {
        "mcp_servers": [
            {"name": "codegraph", "status": "connected", "tools": 4},
            {
                "name": "off",
                "status": "connecting",
                "disabled": True,
                "tools": 0,
            },
        ]
    }
    assert client.wait_for_mcp(location_directory="/work", timeout_s=60.0) is None
    assert len(_commands(transport, "session.info")) == 1


def test_wait_for_mcp_stuck_connecting_raises_at_deadline(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    transport.defaults["session.info"] = {
        "mcp_servers": [{"name": "codegraph", "status": "connecting", "tools": 0}]
    }
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(location_directory="/work", timeout_s=0.05, poll_s=0.01)
    assert str(caught.value) == (
        "the setup isn't ready: its tool `codegraph` doesn't start: connecting"
    )
    assert len(_commands(transport, "session.info")) > 1


# ── (c2) helpers: WS subagent.* events + child push post_api_request ───────


def _subagent_start(
    transport: FakeHermesTransport,
    *,
    subagent_id: str,
    child_session_id: str,
    goal: str = "",
    model: str | None = "helpers",
) -> None:
    payload: dict[str, Any] = {
        "subagent_id": subagent_id,
        "child_session_id": child_session_id,
        "goal": goal,
        "text": goal,
        "depth": 0,
        "task_count": 1,
        "task_index": 0,
    }
    if model is not None:
        payload["model"] = model
    transport.push_event("subagent.start", payload)


def _subagent_complete(
    transport: FakeHermesTransport,
    *,
    subagent_id: str,
    child_session_id: str,
    status: str = "completed",
    goal: str = "",
    **extra: Any,
) -> None:
    payload: dict[str, Any] = {
        "subagent_id": subagent_id,
        "child_session_id": child_session_id,
        "goal": goal,
        "status": status,
        "input_tokens": 1000,
        "output_tokens": 10,
        "api_calls": 1,
    }
    payload.update(extra)
    transport.push_event("subagent.complete", payload)


def _push_session_end(
    transport: FakeHermesTransport,
    *,
    session_id: str,
    extra: dict | None = None,
) -> None:
    transport.push_event(
        "on_session_end",
        {
            "hook_event_name": "on_session_end",
            "session_id": session_id,
            "extra": extra or {},
        },
        source="push",
    )


def test_subagent_ws_events_track_helpers_state_and_waiting(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    assert rpc.helpers(session_id) == []
    assert rpc.helper_ids() == []
    assert rpc.working_helper_ids() == []
    assert rpc.state(session_id) == "idle"

    _subagent_start(
        transport,
        subagent_id="sa-0",
        child_session_id="child-0",
        goal="[H1] Do the first thing",
    )
    _subagent_start(
        transport,
        subagent_id="sa-1",
        child_session_id="child-1",
        goal="  [H2]   second\nthing  ",
    )
    _sync(rpc, transport)

    helpers = rpc.helpers(session_id)
    assert [helper.id for helper in helpers] == ["sa-0", "sa-1"]
    assert all(isinstance(helper, Helper) for helper in helpers)
    first, second = helpers
    assert first.round == 1
    assert first.level == 1
    assert first.parent == session_id
    assert first.name == "[H1] Do the first thing"
    assert second.name == "[H2] second thing"
    assert first.kind is None
    assert first.state == "working"
    assert first.started == T0
    assert first.ended is None
    assert first.model == "helpers"
    assert rpc.helper_ids() == ["sa-0", "sa-1"]
    assert rpc.working_helper_ids() == ["sa-0", "sa-1"]
    assert rpc.state(session_id) == "waiting"

    # Per-helper done is subagent.complete; the other helper keeps waiting.
    _subagent_complete(
        transport, subagent_id="sa-0", child_session_id="child-0", status="completed"
    )
    _sync(rpc, transport)
    helpers = rpc.helpers(session_id)
    assert [helper.state for helper in helpers] == ["finished", "working"]
    assert helpers[0].ended == T0
    assert rpc.working_helper_ids() == ["sa-1"]
    assert rpc.state(session_id) == "waiting"

    _subagent_complete(
        transport, subagent_id="sa-1", child_session_id="child-1", status="completed"
    )
    _sync(rpc, transport)
    assert rpc.helper_ids() == ["sa-0", "sa-1"]
    assert rpc.working_helper_ids() == []
    assert rpc.state(session_id) == "idle"

    # A long task goal is cut to 60 characters, never reworded.
    _subagent_start(
        transport,
        subagent_id="sa-2",
        child_session_id="child-2",
        goal="x" * 100,
    )
    _sync(rpc, transport)
    assert rpc.helpers(session_id)[-1].name == "x" * 60


def test_child_push_post_api_request_accumulates_helper_usage_and_context(
    build,
) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    _subagent_start(
        transport,
        subagent_id="sa-0",
        child_session_id="child-0",
        goal="[H1] work",
        model=None,
    )
    _push_post(
        transport,
        session_id="child-0",
        usage={
            "input_tokens": 945,
            "output_tokens": 10,
            "reasoning_tokens": 4,
            "cache_read_tokens": 5,
            "cache_write_tokens": 50,
            "prompt_tokens": 1000,
        },
        context_length=262144,
        model="helpers",
        extra={"task_id": "sa-0"},
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert helper.model == "helpers"
    assert helper.used == 1000
    assert helper.size == 262144
    assert helper.input == 945
    assert helper.output == 6
    assert helper.cache_read == 5
    assert helper.cache_write == 50
    assert helper.turns == 1

    _push_post(
        transport,
        session_id="child-0",
        usage={
            "input_tokens": 1990,
            "output_tokens": 16,
            "reasoning_tokens": 4,
            "cache_read_tokens": 7,
            "cache_write_tokens": 3,
            "prompt_tokens": 2000,
        },
        context_length=131072,
        model=None,
        extra={"task_id": "sa-0", "model_name": "helpers-2"},
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert helper.model == "helpers-2"
    assert helper.used == 2000
    assert helper.size == 131072
    assert helper.input == 2935
    assert helper.output == 18
    assert helper.cache_read == 12
    assert helper.cache_write == 53
    assert helper.turns == 2

    # The child's pushes never touch the lead's own usage/context.
    assert rpc.usage(session_id) == SessionUsage()
    assert rpc.context(session_id) == Context(None, 262144)
    _push_post(
        transport,
        usage={"prompt_tokens": 500, "completion_tokens": 5},
    )
    _sync(rpc, transport)
    assert rpc.usage(session_id) == SessionUsage(
        input=500, output=5, reasoning=0, cache_read=0, cache_write=0, turns=1
    )
    helper = rpc.helpers(session_id)[0]
    assert (helper.input, helper.output, helper.turns) == (2935, 18, 2)
    assert rpc.helper_totals(session_id)[0][1]["reasoning_tokens"] == 8


def test_helpers_report_the_qualified_helpers_model() -> None:
    # Hermes sends its config's bare model id on the wire (``small``) while
    # opencode/Pi report the qualified card key (``box/small``); the board's
    # shared contract expects the qualified name, so helpers() qualifies it.
    transport = FakeHermesTransport()
    clock = [T0]
    rpc = HermesRpcClient(
        transport,
        timeout_s=5.0,
        now_ms=lambda: clock[0],
        helpers_model="box/small",
    )
    try:
        session_id = rpc.open("lead")
        _subagent_start(
            transport,
            subagent_id="sa-0",
            child_session_id="child-0",
            goal="[H1] work",
            model="small",
        )
        _subagent_start(
            transport,
            subagent_id="sa-1",
            child_session_id="child-1",
            goal="[H2] work",
            model="box/small",
        )
        _subagent_start(
            transport,
            subagent_id="sa-2",
            child_session_id="child-2",
            goal="[H3] work",
            model="other/model",
        )
        _sync(rpc, transport)
        models = [helper.model for helper in rpc.helpers(session_id)]
        assert models == ["box/small", "box/small", "other/model"]
    finally:
        rpc.close()


def test_subagent_interrupt_stop_and_child_session_end_states(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")

    # subagent.interrupt -> aborted, ended, no longer working.
    _subagent_start(transport, subagent_id="sa-0", child_session_id="child-0")
    transport.push_event(
        "subagent.interrupt",
        {"subagent_id": "sa-0", "child_session_id": "child-0"},
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert (helper.state, helper.ended) == ("aborted", T0)
    assert rpc.working_helper_ids() == []

    # Child on_session_end: interrupted -> aborted, failed -> error, else finished.
    _subagent_start(transport, subagent_id="sa-1", child_session_id="child-1")
    _push_session_end(
        transport,
        session_id="child-1",
        extra={"task_id": "sa-1", "interrupted": True, "completed": False},
    )
    _subagent_start(transport, subagent_id="sa-2", child_session_id="child-2")
    _push_session_end(
        transport,
        session_id="child-2",
        extra={
            "task_id": "sa-2",
            "failed": True,
            "failure_class": "provider_error",
        },
    )
    _subagent_start(transport, subagent_id="sa-3", child_session_id="child-3")
    _push_session_end(
        transport,
        session_id="child-3",
        extra={"task_id": "sa-3", "completed": True, "model": "helpers-m"},
    )
    _sync(rpc, transport)
    by_id = {helper.id: helper for helper in rpc.helpers(session_id)}
    assert (by_id["sa-1"].state, by_id["sa-1"].ended) == ("aborted", T0)
    assert (by_id["sa-2"].state, by_id["sa-2"].error) == ("error", "provider_error")
    assert (by_id["sa-3"].state, by_id["sa-3"].model) == ("finished", "helpers-m")
    assert rpc.working_helper_ids() == []

    # Push subagent_stop lags to batch-end: a completed helper keeps finished;
    # a still-working helper settles to aborted on the batch end.
    _subagent_start(transport, subagent_id="sa-4", child_session_id="child-4")
    transport.push_event(
        "subagent_stop",
        {
            "hook_event_name": "subagent_stop",
            "session_id": session_id,
            "extra": {
                "child_session_id": "child-4",
                "child_status": "completed",
                "child_summary": "done",
            },
        },
        source="push",
    )
    _subagent_start(transport, subagent_id="sa-5", child_session_id="child-5")
    # Batch-end with no child named settles every still-working helper.
    transport.push_event(
        "subagent_stop",
        {
            "hook_event_name": "subagent_stop",
            "session_id": session_id,
            "extra": {},
        },
        source="push",
    )
    _sync(rpc, transport)
    by_id = {helper.id: helper for helper in rpc.helpers(session_id)}
    assert by_id["sa-4"].state == "finished"
    assert by_id["sa-5"].state == "aborted"
    assert rpc.working_helper_ids() == []

    # post_compaction for the lead is a no-op and never crashes.
    transport.push_event(
        "post_compaction",
        {
            "hook_event_name": "post_compaction",
            "session_id": session_id,
            "extra": {"kind": "summarize", "before_tokens": 10},
        },
        source="push",
    )
    _sync(rpc, transport)
    assert [helper.id for helper in rpc.helpers(session_id)] == [
        "sa-0",
        "sa-1",
        "sa-2",
        "sa-3",
        "sa-4",
        "sa-5",
    ]


def test_delegate_task_tool_result_folds_rich_helper_error(build) -> None:
    rpc, transport, _ = build()
    session_id = rpc.open("lead")
    _subagent_start(
        transport, subagent_id="sa-1", child_session_id="child-1", goal="[H2] page"
    )
    _subagent_complete(
        transport,
        subagent_id="sa-1",
        child_session_id="child-1",
        status="failed",
        error="format_error",
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert (helper.state, helper.error) == ("error", "format_error")

    transport.push_event(
        "tool.complete",
        {
            "tool_call_id": "call-1",
            "tool_name": "delegate_task",
            "args": {"tasks": [{"goal": "[H2] page"}]},
            "is_error": False,
            "result": json.dumps(
                {
                    "results": [
                        {
                            "task_index": 0,
                            "subagent_id": "sa-1",
                            "status": "failed",
                            "error": "HTTP 400: bad request from the model",
                            "failure_reason": "format_error",
                        }
                    ]
                }
            ),
        },
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert (helper.state, helper.error) == (
        "error",
        "HTTP 400: bad request from the model",
    )

    # A late subagent.complete carrying only the bare failure_class must not
    # overwrite the richer error text from the delegate_task tool result.
    _subagent_complete(
        transport,
        subagent_id="sa-1",
        child_session_id="child-1",
        status="failed",
        failure_class="format_error",
    )
    _sync(rpc, transport)
    helper = rpc.helpers(session_id)[0]
    assert (helper.state, helper.error) == (
        "error",
        "HTTP 400: bad request from the model",
    )


def test_helper_push_before_start_adopts_subagent_id_and_spend_usage_lists_helper(
    build,
) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    session_id = client.create_session("lead")

    # A child push with no start event yet: a placeholder keeps the usage.
    _push_post(
        transport,
        session_id="child-9",
        usage={
            "input_tokens": 1000,
            "output_tokens": 10,
            "reasoning_tokens": 4,
            "prompt_tokens": 1000,
        },
        context_length=262144,
        model="helpers",
    )
    _sync(rpc, transport)
    assert rpc.helper_ids() == ["child-9"]
    placeholder = rpc.helpers(session_id)[0]
    assert placeholder.id == "child-9"
    assert placeholder.state == "unknown"
    assert placeholder.turns == 1
    assert client.descendants(session_id) == ["child-9"]
    assert client.running_helpers(session_id) == []
    assert client.session_busy(session_id) is False

    # The WS start names the subagent id: the same helper is re-keyed, order kept.
    _subagent_start(
        transport,
        subagent_id="sa-9",
        child_session_id="child-9",
        goal="[H9] late start",
    )
    _sync(rpc, transport)
    assert rpc.helper_ids() == ["sa-9"]
    assert rpc.working_helper_ids() == ["sa-9"]
    assert client.descendants(session_id) == ["sa-9"]
    assert client.running_helpers(session_id) == ["sa-9"]
    assert client.session_busy(session_id) is True
    helper = rpc.helpers(session_id)[0]
    assert helper.id == "sa-9"
    assert helper.state == "working"
    assert helper.name == "[H9] late start"
    assert (helper.input, helper.output, helper.turns) == (1000, 6, 1)

    # spend_usage: the lead line, then the helper's own model and summed tokens.
    lines = client.spend_usage(session_id)
    assert len(lines) == 2
    assert lines[0] == (
        None,
        {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        },
    )
    assert lines[1] == (
        "helpers",
        {
            "input_tokens": 1000,
            "output_tokens": 6,
            "reasoning_tokens": 4,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        },
    )


# ── (c3) background review hold ─────────────────────────────────────────────


def test_review_start_makes_session_busy_until_review_complete(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    session_id = client.create_session("lead")
    assert client.session_busy(session_id) is False
    assert rpc.state(session_id) == "idle"

    # The driver's agent.log watcher reports the review's start/end as ws events.
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    assert client.session_busy(session_id) is True
    assert client.family_busy(session_id) is True
    assert rpc.review_hold_active() is True

    transport.push_event("review.complete", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"
    assert client.session_busy(session_id) is False
    assert rpc.review_hold_active() is False

    # A lead-session post_api_request whose task_id is not the lead session id
    # also arms the hold (the review's model call); its usage is folded ONCE.
    _push_post(
        transport,
        usage={"prompt_tokens": 1000, "completion_tokens": 10},
        extra={"task_id": "review-task-1"},
    )
    _sync(rpc, transport)
    assert client.session_busy(session_id) is True
    assert rpc.usage(session_id) == SessionUsage(
        input=1000, output=10, reasoning=0, cache_read=0, cache_write=0, turns=1
    )
    transport.push_event("review.complete", {})
    _sync(rpc, transport)
    assert client.session_busy(session_id) is False


def test_abort_ends_review_hold_and_emits_cut(build, tmp_path: Path) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, _ = build(live_stream=live)
    client = HermesClient(rpc)
    session_id = client.create_session("lead")

    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    assert rpc.review_hold_active() is True

    # An abort ends an in-flight review the same way a live next message does.
    client.abort(session_id)
    assert rpc.state(session_id) == "idle"
    assert rpc.review_hold_active() is False

    # A late review.complete after the abort must not emit a finished row.
    transport.push_event("review.complete", {})
    _sync(rpc, transport)

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working", "cut"]
    assert rows[1]["session_id"] == SESSION
    assert rows[1]["started_at"] == T0
    assert rows[1]["ended_at"] == T0


def test_kill_mid_review_does_not_wedge_resumed_session(build, tmp_path: Path) -> None:
    """A kill during a background review must not hold the resumed session busy."""
    live = LiveStream.for_run(tmp_path)
    transport = FakeHermesTransport()
    transport.defaults["session.resume"] = {
        "session_id": SESSION,
        "revision": 2,
        "execution_generation": 1,
        "running": False,
        "pending": [
            {
                "admission_id": "adm-review-lost",
                "status": "unknown",
                "execution_generation": 1,
                "ref": {"session_id": SESSION},
            }
        ],
    }
    rpc, transport, _ = build(transport, live_stream=live)
    client = HermesClient(rpc)
    session_id = client.create_session("lead")

    # A background review is in flight and holds the next message.
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    assert rpc.review_hold_active() is True

    # The kill lands mid-review: the abort clears the hold (and cuts the row).
    client.abort(session_id)
    assert rpc.review_hold_active() is False
    assert rpc.state(session_id) == "idle"

    # Resume re-attaches the session and resolves the turn the kill lost.
    assert client.resume_session(session_id) == session_id
    resolves = _commands(transport, "prompt.resolve_unknown")
    assert len(resolves) == 1
    assert resolves[0]["params"] == {
        "session_id": session_id,
        "admission_id": "adm-review-lost",
        "execution_generation": 1,
    }

    # The resumed session is not wedged by the dead review: no hold, not busy,
    # and the next message is accepted immediately.
    assert rpc.review_hold_active() is False
    assert rpc.state(session_id) == "idle"
    assert client.session_busy(session_id) is False
    client.send_prompt(session_id, "Turn 2 after mid-review kill")
    assert len(_commands(transport, "prompt.submit")) == 1
    assert [row["state"] for row in _review_rows(live)] == ["working", "cut"]


def test_send_holds_next_message_until_review_complete(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    session_id = client.create_session("lead")
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert client.session_busy(session_id) is True

    sent = threading.Thread(
        target=client.send_prompt, args=(session_id, "next message"), daemon=True
    )
    sent.start()
    time.sleep(0.05)
    assert _commands(transport, "prompt.submit") == []

    transport.push_event("review.complete", {})
    _sync(rpc, transport)
    sent.join(1.0)
    assert not sent.is_alive()
    assert [cmd["params"]["text"] for cmd in _commands(transport, "prompt.submit")] == [
        "next message"
    ]
    assert rpc.review_cut == 0


def test_review_hold_cutoff_releases_send_and_records_review_cut(build) -> None:
    rpc, transport, clock = build(review_hold_timeout_s=0.05)
    client = HermesClient(rpc)
    session_id = client.create_session("lead")
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"

    sent = threading.Thread(
        target=client.send_prompt, args=(session_id, "after cutoff"), daemon=True
    )
    sent.start()
    time.sleep(0.05)
    assert _commands(transport, "prompt.submit") == []
    assert rpc.review_cut == 0

    # 49 ms on the injectable clock: still inside the 50 ms cutoff.
    clock[0] += 49
    time.sleep(0.08)
    assert _commands(transport, "prompt.submit") == []
    assert client.session_busy(session_id) is True
    assert rpc.review_cut == 0

    # Past the cutoff: the hold releases, the cut is recorded, the message goes.
    clock[0] += 2
    sent.join(1.0)
    assert not sent.is_alive()
    assert rpc.review_cut == 1
    assert len(_commands(transport, "prompt.submit")) == 1

    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"
    # A late push from that same review does not re-arm the hold after a cut.
    _push_post(transport, extra={"task_id": "review-task-1"})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"
    assert rpc.review_cut == 1
    # review.complete re-arms the client for the next review.
    transport.push_event("review.complete", {})
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"


def _review_rows(live: LiveStream) -> list[dict]:
    return [row for row in _read_rows(live.path) if row.get("kind") == "review"]


def test_review_start_and_complete_emit_working_then_finished(
    build, tmp_path: Path
) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, _ = build(live_stream=live)
    client = HermesClient(rpc)
    client.create_session("lead")

    transport.push_event("review.start", {})
    _sync(rpc, transport)
    transport.push_event("review.complete", {})
    _sync(rpc, transport)

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working", "finished"]
    assert all(row["session_id"] == SESSION for row in rows)
    assert rows[0]["started_at"] == T0
    assert "ended_at" not in rows[0]
    assert rows[1]["started_at"] == T0
    assert rows[1]["ended_at"] == T0


def test_review_fork_turn_push_emits_working_row(build, tmp_path: Path) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, _ = build(live_stream=live)
    client = HermesClient(rpc)
    client.create_session("lead")

    _push_post(transport, extra={"task_id": "review-task-1"})
    _sync(rpc, transport)

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working"]
    assert rows[0]["session_id"] == SESSION
    assert rows[0]["started_at"] == T0


def test_review_cutoff_emits_cut_and_later_complete_emits_no_finished(
    build, tmp_path: Path
) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, clock = build(live_stream=live, review_hold_timeout_s=0.05)
    client = HermesClient(rpc)
    client.create_session("lead")

    transport.push_event("review.start", {})
    _sync(rpc, transport)
    clock[0] += 100
    assert rpc.review_hold_active() is False
    assert rpc.review_cut == 1

    transport.push_event("review.complete", {})
    _sync(rpc, transport)

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working", "cut"]
    assert rows[1]["started_at"] == T0
    assert rows[1]["ended_at"] == T0 + 100
    assert all(row["state"] != "finished" for row in rows)


def test_review_superseded_after_cutoff_rearms_next_review(
    build, tmp_path: Path
) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, clock = build(live_stream=live, review_hold_timeout_s=0.05)
    client = HermesClient(rpc)
    session_id = client.create_session("lead")

    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    clock[0] += 100
    assert rpc.review_hold_active() is False
    assert rpc.review_cut == 1

    # The message that released the hold superseded the review; NO
    # review.complete arrives for the residual case. The supersede must end
    # the review so the next review.start arms again.
    transport.push_event("review.superseded", {})
    transport.push_event("review.start", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "busy"
    assert rpc.review_cut == 1

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working", "cut", "working"]
    assert rows[2]["session_id"] == SESSION
    assert rows[2]["started_at"] == T0 + 100


def test_review_superseded_emits_cut_and_late_complete_is_noop(
    build, tmp_path: Path
) -> None:
    live = LiveStream.for_run(tmp_path)
    rpc, transport, _ = build(live_stream=live)
    client = HermesClient(rpc)
    session_id = client.create_session("lead")

    transport.push_event("review.start", {})
    _sync(rpc, transport)
    transport.push_event("review.superseded", {})
    _sync(rpc, transport)
    assert rpc.state(session_id) == "idle"
    # A late review.complete after the supersede must not emit a finished row.
    transport.push_event("review.complete", {})
    _sync(rpc, transport)

    rows = _review_rows(live)
    assert [row["state"] for row in rows] == ["working", "cut"]
    assert rows[1]["started_at"] == T0
    assert rows[1]["ended_at"] == T0


# ── HermesClient surface + transports ──────────────────────────────────────


def test_hermes_client_surface_spend_usage_and_wait_idle(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    assert client.poll_interval > 0
    assert client.base_url == ""
    session_id = client.create_session("lead")
    assert session_id == SESSION
    client.send_prompt(session_id, "Do it")
    assert client.session_busy(session_id) is True
    assert client.family_busy(session_id) is True
    assert client.descendants(session_id) == []
    assert client.running_helpers(session_id) == []
    assert client.running_shell_jobs(session_id) == []
    assert client.shell_pid("shell-1") is None
    assert client.shell_output_size("shell-1") is None
    client.cancel_job("shell-1")
    assert client.guard_killed_compactions_since(session_id, 0) == 0
    assert client.providers() == []
    assert client.health() == {"version": READY_VERSION}
    assert client.set_read_retry_observer(lambda *args: None) is None

    transport.push_event(
        "message.start",
        {"user_submission_id": "sub-1", "user_text": "Do it", "turn_id": "t1"},
    )
    transport.push_event("message.complete", _complete_payload())
    _sync(rpc, transport)

    assert client.session_busy(session_id) is False
    assert client.metrics(session_id)["turns"] == 1
    # The lead's spend line comes from the per-call push, never the WS transcript
    # message (whose running usage carries no cache split): nothing pushed yet.
    assert client.spend_usage(session_id) == [
        (
            None,
            {
                "input_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        )
    ]
    _push_post(
        transport,
        usage={
            "input_tokens": 100,
            "output_tokens": 25,
            "reasoning_tokens": 5,
            "cache_read_tokens": 40,
            "cache_write_tokens": 10,
            "prompt_tokens": 150,
        },
    )
    _sync(rpc, transport)
    assert client.spend_usage(session_id) == [
        (
            None,
            {
                "input_tokens": 100,
                "output_tokens": 20,
                "reasoning_tokens": 5,
                "cache_read_tokens": 40,
                "cache_write_tokens": 10,
            },
        )
    ]
    assert client.usage(session_id) == SessionUsage(
        input=100,
        output=20,
        reasoning=5,
        cache_read=40,
        cache_write=10,
        turns=1,
    )
    assert client.wait_idle_detailed(session_id, timeout_s=1.0, settle_s=0.0) == (
        True,
        "idle",
    )
    client.abort(session_id)
    assert len(_commands(transport, "session.interrupt")) == 1

    once = client.at_this_moment()
    assert isinstance(once, HermesClient)
    assert once.poll_interval == client.poll_interval
    messages = once.get_messages(session_id)
    assert [message["type"] for message in messages] == ["user", "assistant"]
    assert session_id in once._message_cache


def test_wait_idle_detailed_reports_instrument_fault_on_lost_connection(build) -> None:
    rpc, transport, _ = build()
    client = HermesClient(rpc)
    session_id = client.create_session("lead")
    transport.close()
    assert client.connection_lost() is True
    assert client.wait_idle_detailed(session_id, timeout_s=1.0, settle_s=0.0) == (
        False,
        INSTRUMENT_FAULT,
    )


def test_process_transport_requires_isolated_env_and_finds_driver() -> None:
    with pytest.raises(HermesRpcError):
        HermesProcessTransport({"HOME": "/tmp/u"})
    with pytest.raises(HermesRpcError):
        HermesProcessTransport({"HERMES_HOME": "/tmp/h", "HOME": "/tmp/u"})
    env = {
        "HERMES_HOME": "/tmp/h",
        "HOME": "/tmp/u",
        "HERMES_GATEWAY_LOCK_DIR": "/tmp/l",
        "PATH": os.environ.get("PATH", ""),
    }
    transport = HermesProcessTransport(env)
    assert transport._driver_path.is_file()
    assert transport._driver_path.name == "hermes-driver.mjs"
    assert transport.model is None


class _FakeExec:
    """A fake ``exec_argv`` that runs a python one-liner printing scripted output."""

    def __init__(self, stdout: str = "", stderr: str = "", rc: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.rc = rc
        self.calls: list[list[str]] = []

    def __call__(self, inner: list[str]) -> list[str]:
        self.calls.append(list(inner))
        code = (
            "import sys;"
            f"sys.stdout.write({self.stdout!r});"
            f"sys.stderr.write({self.stderr!r});"
            f"sys.exit({self.rc})"
        )
        return [sys.executable, "-c", code]


def test_docker_transport_version_runs_hermes_version_and_model_is_none() -> None:
    fake = _FakeExec(
        stdout="Hermes Agent v1.1.2 (2026.9.24) · stable\nInstall directory: /x\n"
    )
    transport = DockerHermesTransport(fake)
    assert transport.model is None
    assert transport.version() == "Hermes Agent v1.1.2 (2026.9.24) · stable"
    assert fake.calls == [["hermes", "--version"]]

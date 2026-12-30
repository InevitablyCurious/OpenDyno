"""Unit and integration tests for the Pi 1.12.0 harness adapter.

Most tests build a :class:`PiHarness` around a :class:`FakeTransport`, a
scripted line-exchanger standing in for a real ``pi --mode rpc`` process's
stdio. That proves the event -> Helper translation, state/ended/context
classification and the clear_queue-then-abort ordering deterministically, with
no model and no subprocess.

The last test is an optional smoke that spawns the real installed ``pi``
against a trivial loopback pretend model. It skips with a loud pytest message
when no pi binary is on PATH.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.adapters.pi_harness import (
    EXTENSION_DIR,
    EXTENSION_INDEX,
    PiBinaryMissing,
    PiCommandError,
    PiHarness,
    PiProcessTransport,
    PiRpcClient,
    PiRpcError,
    PiSessionMismatch,
    read_max_concurrency,
    resolve_pi_binary,
)
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    SELF_UNREPORTED,
    CompactResult,
    Context,
    Ended,
)
from harness.harness_contract import (
    Helper as ContractHelper,
)

SIZE = 262_144
T0 = 1_700_000_000_000


class FakeTransport:
    """A scripted JSONL line-exchanger (the Pi RPC process's stdio)."""

    extension_path = EXTENSION_INDEX

    def __init__(self, *, version: str = "1.12.0", session_id: str = "ses_pi_1"):
        self.version_value = version
        self.session_id = session_id
        self.written: list[dict] = []
        self.started = False
        self._inbox: queue.Queue[str | None] = queue.Queue()
        self.state_data = {
            "isStreaming": False,
            "isCompacting": False,
            "pendingMessageCount": 0,
            "sessionId": session_id,
            "messageCount": 0,
        }
        self.stats_data: dict = {
            "sessionId": session_id,
            "contextUsage": {
                "tokens": 1234,
                "contextWindow": SIZE,
                "percent": 0.47,
            },
        }
        self.messages: list[dict] = []
        self.compact_result: dict = {
            "summary": "short",
            "firstKeptEntryId": "entry-1",
            "tokensBefore": 150_000,
            "estimatedTokensAfter": 32_000,
        }
        self.fail_commands: dict[str, str] = {}
        self.extra_on_command = None

    # ── transport interface ─────────────────────────────────────────────────

    def start(self) -> None:
        self.started = True

    def version(self) -> str:
        return self.version_value

    @property
    def stderr_text(self) -> str:
        return ""

    def write_line(self, line: str) -> None:
        command = json.loads(line)
        self.written.append(command)
        kind = command["type"]
        if kind in self.fail_commands:
            self._enqueue(self._response(command, success=False))
            return
        if self.extra_on_command is not None:
            self.extra_on_command(command)
        data = self._data_for(kind)
        self._enqueue(self._response(command, data=data))

    def read_line(self) -> str | None:
        return self._inbox.get()

    def close(self) -> None:
        self._inbox.put(None)

    # ── scripting helpers ───────────────────────────────────────────────────

    def push(self, record: dict) -> None:
        self._inbox.put(json.dumps(record) + "\n")

    def _enqueue(self, record: dict) -> None:
        self._inbox.put(json.dumps(record) + "\n")

    def _response(self, command: dict, *, data=None, success: bool = True) -> dict:
        response = {
            "id": command.get("id"),
            "type": "response",
            "command": command["type"],
            "success": success,
        }
        if success:
            if data is not None:
                response["data"] = data
        else:
            response["error"] = self.fail_commands.get(
                command["type"], "planned failure"
            )
        return response

    def _data_for(self, kind: str):
        if kind == "get_state":
            return dict(self.state_data)
        if kind == "get_session_stats":
            return dict(self.stats_data)
        if kind == "get_messages":
            return {"messages": list(self.messages)}
        if kind == "prompt":
            return {"disposition": "started"}
        if kind == "new_session":
            return {"cancelled": False}
        if kind == "clear_queue":
            return {"steering": [], "followUp": []}
        if kind == "compact":
            return dict(self.compact_result)
        return None


@pytest.fixture
def pi():
    """Build (harness, client, transport, clock) and close clients on teardown."""
    created: list[PiRpcClient] = []

    def build(transport=None, *, window: int | None = SIZE, extension_path=None):
        transport = transport if transport is not None else FakeTransport()
        clock = [T0]
        client = PiRpcClient(
            transport,
            window=window,
            timeout_s=5.0,
            now_ms=lambda: clock[0],
            extension_path=extension_path,
        )
        created.append(client)
        return PiHarness(client), client, transport, clock

    yield build
    for client in created:
        client.close()


def _sync(client: PiRpcClient) -> None:
    """Barrier: an RPC round trip after pushed events, so they were processed."""
    client.request("get_state")


def _start_event(call_id: str, args: dict) -> dict:
    return {
        "type": "tool_execution_start",
        "toolCallId": call_id,
        "toolName": "subagent",
        "args": args,
    }


def _result(status: str = "running", **overrides):
    result = {
        "agent": "worker",
        "agentSource": "user",
        "task": "[H1] write one.txt",
        "status": status,
        "exitCode": None,
        "messages": [],
        "stderr": "",
        "usage": {
            "input": 10,
            "output": 5,
            "cacheRead": 0,
            "cacheWrite": 0,
            "cost": 0.0,
            "contextTokens": 0,
            "turns": 0,
        },
        "model": "pretend/testmodel",
    }
    result.update(overrides)
    return result


def _update_event(call_id: str, results: list, args: dict | None = None) -> dict:
    return {
        "type": "tool_execution_update",
        "toolCallId": call_id,
        "toolName": "subagent",
        "args": args or {"agent": "worker", "task": "[H1] write one.txt"},
        "partialResult": {
            "content": [],
            "details": {"mode": "single", "results": results, "isError": False},
        },
    }


def _end_event(
    call_id: str,
    results: list,
    *,
    is_error: bool = False,
    duration_ms: int | None = None,
) -> dict:
    event = {
        "type": "tool_execution_end",
        "toolCallId": call_id,
        "toolName": "subagent",
        "result": {
            "content": [],
            "details": {"mode": "single", "results": results, "isError": is_error},
        },
        "isError": is_error,
    }
    if duration_ms is not None:
        event["durationMs"] = duration_ms
    return event


def _assistant(stop: str | None = None, error: str | None = None) -> dict:
    message: dict = {"role": "assistant", "content": []}
    if stop is not None:
        message["stopReason"] = stop
    if error is not None:
        message["errorMessage"] = error
    return message


# ── statement & extension copy ──────────────────────────────────────────────


def test_statement_declares_pi_capabilities(pi):
    harness, _, _, _ = pi()
    statement = harness.statement
    assert statement.name == "pi"
    assert statement.version == "1.12.0"
    assert statement.reports_size is True
    assert statement.can_compact is True
    assert statement.self_compaction == SELF_UNREPORTED
    assert statement.self_compacts_at is None
    assert statement.helpers == "joined"
    assert statement.helpers_at_once == 3
    assert statement.helper_context == "live"
    assert statement.helper_view == "none"


def test_statement_version_comes_from_the_transport_binary(pi):
    harness, _, _, _ = pi(FakeTransport(version="1.12.0-local"))
    assert harness.statement.version == "1.12.0-local"


def test_statement_works_without_a_client_when_version_is_given():
    harness = PiHarness(None, version="1.12.0")
    assert harness.statement.version == "1.12.0"
    assert harness.statement.helpers_at_once == 3
    with pytest.raises(PiRpcError):
        harness.state("ses")
    harness.close()


def test_helpers_at_once_is_read_from_the_extension_file(pi, tmp_path):
    assert read_max_concurrency() == 3
    custom = tmp_path / "index.ts"
    custom.write_text("const MAX_CONCURRENCY = 5;\n", encoding="utf-8")
    harness, _, _, _ = pi(extension_path=custom)
    assert harness.statement.helpers_at_once == 5

    missing = tmp_path / "no-constant.ts"
    missing.write_text("const MAX_PARALLEL_TASKS = 3;\n", encoding="utf-8")
    with pytest.raises(PiRpcError):
        read_max_concurrency(missing)
    with pytest.raises(PiRpcError):
        read_max_concurrency(tmp_path / "absent.ts")


def test_adapter_owned_extension_copy_has_three_limits_and_no_model_lines():
    index = (EXTENSION_DIR / "index.ts").read_text(encoding="utf-8")
    assert "const MAX_PARALLEL_TASKS = 3;" in index
    assert "const MAX_CONCURRENCY = 3;" in index
    assert (EXTENSION_DIR / "agents.ts").is_file()
    agents = sorted((EXTENSION_DIR / "agents").glob("*.md"))
    assert [path.stem for path in agents] == [
        "planner",
        "reviewer",
        "scout",
        "worker",
    ]
    for path in agents:
        lines = path.read_text(encoding="utf-8").splitlines()
        # Helpers must inherit the lead's model: no sample model names left.
        assert not any(line.startswith("model:") for line in lines), path
    # The prompts/ folder belongs to the example README, not agents.ts.
    assert not (EXTENSION_DIR / "prompts").exists()


# ── open / send / state ─────────────────────────────────────────────────────


def test_open_gets_the_session_id_and_names_it(pi):
    harness, _, transport, _ = pi()
    session = harness.open("my title")
    assert session == "ses_pi_1"
    assert [c["type"] for c in transport.written] == ["get_state", "set_session_name"]
    assert transport.written[1]["name"] == "my title"
    assert transport.started is True


def test_send_prompts_and_requires_the_open_session(pi):
    harness, _, transport, _ = pi()
    with pytest.raises(PiRpcError):
        harness.send("ses_pi_1", "too early")
    session = harness.open("t")
    harness.send(session, "hello")
    assert transport.written[-1]["type"] == "prompt"
    assert transport.written[-1]["message"] == "hello"
    with pytest.raises(PiSessionMismatch):
        harness.send("ses_other", "hello")


def test_second_open_starts_a_new_session_and_resets_tracking(pi):
    harness, client, transport, _ = pi()

    def on_command(command: dict) -> None:
        if command["type"] == "new_session":
            transport.session_id = "ses_pi_2"
            transport.state_data["sessionId"] = "ses_pi_2"
            transport.stats_data["sessionId"] = "ses_pi_2"

    session = harness.open("first")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "old"}))
    _sync(client)
    assert harness.helpers(session)
    transport.extra_on_command = on_command
    assert harness.open("second") == "ses_pi_2"
    assert harness.helpers("ses_pi_2") == []
    with pytest.raises(PiSessionMismatch):
        harness.helpers("ses_pi_1")


@pytest.mark.parametrize(
    ("state_changes", "expected"),
    [
        ({"isStreaming": True}, "busy"),
        ({"isCompacting": True}, "busy"),
        ({"pendingMessageCount": 1}, "busy"),
        ({"pendingMessageCount": 0}, "idle"),
    ],
)
def test_state_reads_get_state_flags(pi, state_changes, expected):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.state_data.update(state_changes)
    assert harness.state(session) == expected


def test_state_is_waiting_while_subagent_tool_runs_and_lead_is_quiet(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "do it"}))
    assert harness.state(session) == "waiting"
    with pytest.raises(PiSessionMismatch):
        harness.state("ses_other")

    # The lead streaming means busy, not waiting.
    transport.state_data["isStreaming"] = True
    assert harness.state(session) == "busy"
    transport.state_data["isStreaming"] = False
    # A queued message means the lead is not quiet either.
    transport.state_data["pendingMessageCount"] = 2
    assert harness.state(session) == "busy"
    transport.state_data["pendingMessageCount"] = 0

    transport.push(
        _end_event(
            "call_1",
            [_result("completed", usage={"contextTokens": 500})],
        )
    )
    assert harness.state(session) == "idle"


def test_non_subagent_tool_execution_does_not_make_the_lead_waiting(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.push(
        {
            "type": "tool_execution_start",
            "toolCallId": "call_bash",
            "toolName": "bash",
            "args": {"command": "ls"},
        }
    )
    assert harness.state(session) == "idle"


def test_get_state_for_another_session_is_refused(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.state_data["sessionId"] = "ses_other"
    with pytest.raises(PiSessionMismatch):
        harness.state(session)


# ── ended ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        ([_assistant("stop")], Ended("finished")),
        ([_assistant("length")], Ended("finished")),
        ([_assistant("toolUse")], Ended("finished")),
        ([_assistant("error", "provider down")], Ended("error", "provider down")),
        (
            [_assistant("aborted", "Request was aborted")],
            Ended("aborted", "Request was aborted"),
        ),
        ([_assistant("aborted")], Ended("aborted", "")),
        ([{"role": "user", "content": "hi"}], Ended("error", "no assistant message")),
        ([], Ended("error", "no assistant message")),
    ],
)
def test_ended_classifies_the_last_assistant_message(pi, messages, expected):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.messages = [{"role": "user", "content": "hi"}, *messages]
    assert harness.ended(session) == expected


def test_ended_aborted_from_agent_settled_and_reset_by_next_send(pi):
    harness, client, transport, _ = pi()
    session = harness.open("t")
    transport.messages = [_assistant("stop")]
    transport.push({"type": "agent_settled", "aborted": True})
    _sync(client)
    assert harness.ended(session) == Ended("aborted", "")

    # The next prompt starts a fresh run; the old settle no longer applies.
    harness.send(session, "again")
    transport.messages = [_assistant("stop")]
    assert harness.ended(session) == Ended("finished")


def test_ended_aborted_settle_keeps_error_text_of_aborted_turn(pi):
    harness, client, transport, _ = pi()
    session = harness.open("t")
    transport.messages = [_assistant("aborted", "Request was aborted")]
    transport.push({"type": "agent_settled", "aborted": True})
    _sync(client)
    assert harness.ended(session) == Ended("aborted", "Request was aborted")


# ── context ─────────────────────────────────────────────────────────────────


def test_context_uses_session_stats_context_usage(pi):
    harness, _, _, _ = pi()
    session = harness.open("t")
    assert harness.context(session) == Context(used=1234, size=SIZE)


def test_context_null_tokens_after_compaction_is_unknown(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.stats_data["contextUsage"] = {
        "tokens": None,
        "contextWindow": SIZE,
        "percent": None,
    }
    assert harness.context(session) == Context(used=None, size=SIZE)


def test_context_missing_usage_reports_configured_window_or_unknown(pi):
    harness, _, transport, _ = pi(window=SIZE)
    session = harness.open("t")
    transport.stats_data.pop("contextUsage")
    assert harness.context(session) == Context(used=None, size=SIZE)

    harness2, _, transport2, _ = pi(window=None)
    session2 = harness2.open("t")
    transport2.stats_data.pop("contextUsage")
    assert harness2.context(session2) == Context(used=None, size=None)


def test_context_refuses_a_stats_answer_for_another_session(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.stats_data["sessionId"] = "ses_other"
    with pytest.raises(PiSessionMismatch):
        harness.context(session)


# ── compact ─────────────────────────────────────────────────────────────────


def test_compact_completed_reads_tokens_before_in_one_attempt(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    result = harness.compact(session)
    assert result == CompactResult("completed", "", 150_000)
    kinds = [c["type"] for c in transport.written]
    assert kinds.count("compact") == 1
    assert "abort" not in kinds


def test_compact_failure_reports_reason_and_never_retries(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.fail_commands["compact"] = "Compaction failed: provider down"
    result = harness.compact(session)
    assert result == CompactResult("failed", "Compaction failed: provider down", 1234)
    kinds = [c["type"] for c in transport.written]
    assert kinds.count("compact") == 1
    assert "abort" not in kinds


# ── self compactions ────────────────────────────────────────────────────────


def test_self_compactions_is_always_empty_and_never_asks_pi(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    before = len(transport.written)
    assert harness.self_compactions(session) == []
    assert len(transport.written) == before
    with pytest.raises(PiSessionMismatch):
        harness.self_compactions("ses_other")


# ── helpers: event -> Helper translation ────────────────────────────────────


def test_single_helper_lifecycle_from_start_update_to_end(pi):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    start = clock[0]
    transport.push(
        _start_event("call_7", {"agent": "worker", "task": "[H1] write one.txt"})
    )
    _sync(client)
    helpers = harness.helpers(session)
    assert len(helpers) == 1
    helper = helpers[0]
    assert isinstance(helper, ContractHelper)
    # Pi has no helper id: made from toolCallId + place in the results list.
    assert helper.id == "call_7#0"
    assert helper.round == 1
    assert helper.parent is None
    assert helper.name == "[H1] write one.txt"
    assert helper.kind == "worker"
    assert helper.state == HELPER_WORKING
    assert helper.started == start
    assert helper.moved == start
    assert helper.ended is None
    assert helper.used is None
    assert helper.size == SIZE
    assert helper.error is None

    # A finished message: contextTokens is the LAST request, never a sum.
    clock[0] = start + 500
    running = _result(
        "running",
        messages=[{"role": "assistant", "content": []}],
        usage={
            "input": 999_999,
            "output": 888_888,
            "cacheRead": 777_777,
            "cacheWrite": 0,
            "cost": 9.9,
            "contextTokens": 777,
            "turns": 3,
        },
    )
    transport.push(_update_event("call_7", [running]))
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.state == HELPER_WORKING
    assert helper.used == 777
    assert helper.moved == start + 500
    assert helper.ended is None

    # The same update again: nothing moved, so moved stays put.
    clock[0] = start + 900
    transport.push(_update_event("call_7", [running]))
    _sync(client)
    assert harness.helpers(session)[0].moved == start + 500

    # Done: five finished messages and the final last-request size.
    clock[0] = start + 1_500
    done = _result(
        "completed",
        messages=[{"role": "assistant", "content": []}] * 5,
        usage={
            "input": 5_000_000,
            "output": 100,
            "cacheRead": 0,
            "cacheWrite": 0,
            "cost": 0.4,
            "contextTokens": 1234,
            "turns": 5,
        },
    )
    transport.push(_update_event("call_7", [done]))
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.state == HELPER_FINISHED
    assert helper.used == 1234
    assert helper.ended == start + 1_500
    assert helper.moved == start + 1_500

    # tool_execution_end keeps the terminal record and frees the waiting state.
    transport.push(_end_event("call_7", [done], duration_ms=1200))
    _sync(client)
    assert harness.helpers(session) == [helper]
    assert harness.state(session) == "idle"


@pytest.mark.parametrize(
    ("status", "error_message", "expected_state", "expected_error"),
    [
        ("pending", None, HELPER_WORKING, None),
        ("running", None, HELPER_WORKING, None),
        ("completed", None, HELPER_FINISHED, None),
        (
            "failed",
            "Subagent exited with code 1",
            HELPER_ERROR,
            "Subagent exited with code 1",
        ),
        ("aborted", "Subagent was aborted", HELPER_ABORTED, "Subagent was aborted"),
        ("mystery", None, HELPER_UNKNOWN, None),
    ],
)
def test_helper_status_words_map_to_contract_states(
    pi, status, error_message, expected_state, expected_error
):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "work"}))
    result = _result(status)
    if error_message is not None:
        result["errorMessage"] = error_message
    transport.push(_update_event("call_1", [result]))
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.state == expected_state
    assert helper.error == expected_error
    if expected_state == HELPER_WORKING:
        assert helper.ended is None
    else:
        assert helper.ended == clock[0]


def test_helper_name_is_one_line_cut_to_sixty_chars(pi):
    harness, client, transport, _ = pi()
    session = harness.open("t")
    task = "  line one\nline two " + "x" * 80
    transport.push(_start_event("call_1", {"agent": "worker", "task": task}))
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.name == " ".join(task.split())[:60]
    assert len(helper.name) <= 60


def test_parallel_helpers_get_ids_from_call_and_place_and_keep_the_whole_list(pi):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    args = {
        "tasks": [
            {"agent": "worker", "task": "task A"},
            {"agent": "scout", "task": "task B"},
            {"agent": "planner", "task": "task C"},
        ]
    }
    transport.push(_start_event("call_9", args))
    _sync(client)
    helpers = harness.helpers(session)
    assert [h.id for h in helpers] == ["call_9#0", "call_9#1", "call_9#2"]
    assert [h.name for h in helpers] == ["task A", "task B", "task C"]
    assert [h.kind for h in helpers] == ["worker", "scout", "planner"]
    assert all(h.state == HELPER_WORKING for h in helpers)
    assert all(h.used is None for h in helpers)

    clock[0] += 10
    results = [
        {
            "agent": "worker",
            "task": "task A",
            "status": "completed",
            "messages": [{}, {}],
            "usage": {"contextTokens": 100},
        },
        {
            "agent": "scout",
            "task": "task B",
            "status": "failed",
            "messages": [{}],
            "usage": {"contextTokens": 200},
            "errorMessage": "boom",
        },
        {
            "agent": "planner",
            "task": "task C",
            "status": "running",
            "messages": [],
            "usage": {"contextTokens": 300},
        },
    ]
    transport.push(_update_event("call_9", results, args=args))
    _sync(client)
    helpers = harness.helpers(session)
    assert [h.state for h in helpers] == [
        HELPER_FINISHED,
        HELPER_ERROR,
        HELPER_WORKING,
    ]
    assert [h.used for h in helpers] == [100, 200, 300]
    assert helpers[1].error == "boom"
    assert helpers[0].ended == clock[0]
    assert helpers[1].ended == clock[0]
    assert helpers[2].ended is None

    transport.push(_end_event("call_9", results, is_error=True, duration_ms=50))
    _sync(client)
    assert [h.id for h in harness.helpers(session)] == [
        "call_9#0",
        "call_9#1",
        "call_9#2",
    ]
    assert harness.state(session) == "idle"


def test_chain_helpers_are_tracked_by_place(pi):
    harness, client, transport, _ = pi()
    session = harness.open("t")
    args = {
        "chain": [
            {"agent": "scout", "task": "find it"},
            {"agent": "worker", "task": "use {previous}"},
        ]
    }
    transport.push(_start_event("call_c", args))
    _sync(client)
    transport.push(
        _update_event(
            "call_c",
            [
                {
                    "agent": "scout",
                    "task": "find it",
                    "status": "completed",
                    "messages": [{}],
                    "usage": {"contextTokens": 444},
                },
                {
                    "agent": "worker",
                    "task": "use the found thing",
                    "status": "pending",
                    "messages": [],
                    "usage": {"contextTokens": 0},
                },
            ],
            args=args,
        )
    )
    _sync(client)
    helpers = harness.helpers(session)
    assert [h.id for h in helpers] == ["call_c#0", "call_c#1"]
    assert helpers[0].state == HELPER_FINISHED
    assert helpers[0].used == 444
    assert helpers[1].state == HELPER_WORKING
    assert helpers[1].used is None
    assert helpers[1].name == "use the found thing"


def test_new_tool_calls_append_helpers_and_old_ones_stay(pi):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "one"}))
    transport.push(_end_event("call_1", [_result("completed", task="one")]))
    _sync(client)
    clock[0] += 1000
    transport.push(_start_event("call_2", {"agent": "scout", "task": "two"}))
    _sync(client)
    helpers = harness.helpers(session)
    assert [h.id for h in helpers] == ["call_1#0", "call_2#0"]
    assert helpers[0].state == HELPER_FINISHED
    assert helpers[1].state == HELPER_WORKING
    assert helpers[1].round == 1


def test_reusing_a_tool_call_id_is_the_next_round_of_the_same_helper(pi):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "one"}))
    transport.push(_end_event("call_1", [_result("completed", task="one")]))
    _sync(client)
    clock[0] += 5000
    transport.push(_start_event("call_1", {"agent": "worker", "task": "two"}))
    _sync(client)
    helpers = harness.helpers(session)
    assert [(h.id, h.round) for h in helpers] == [("call_1#0", 2)]
    assert helpers[0].state == HELPER_WORKING
    assert helpers[0].name == "two"
    assert helpers[0].started == clock[0]
    assert helpers[0].ended is None
    assert helpers[0].used is None


def test_helper_size_comes_from_stats_when_no_window_was_configured(pi):
    harness, client, transport, _ = pi(window=None)
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "work"}))
    _sync(client)
    before = len(transport.written)
    helper = harness.helpers(session)[0]
    assert helper.size == SIZE
    assert any(c["type"] == "get_session_stats" for c in transport.written[before:])


def test_helpers_refuses_another_session(pi):
    harness, _, _, _ = pi()
    harness.open("t")
    with pytest.raises(PiSessionMismatch):
        harness.helpers("ses_other")


def test_agent_settled_aborted_marks_still_working_helper_aborted(pi):
    harness, client, transport, clock = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "work"}))
    assert harness.state(session) == "waiting"
    clock[0] += 200
    transport.push({"type": "agent_settled", "aborted": True})
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.state == HELPER_ABORTED
    assert helper.ended == clock[0]
    assert harness.state(session) == "idle"


def test_a_cleared_queue_does_not_leave_a_finished_helper_working(pi):
    harness, client, transport, _ = pi()
    session = harness.open("t")
    transport.push(_start_event("call_1", {"agent": "worker", "task": "work"}))
    transport.push(_update_event("call_1", [_result("aborted", errorMessage="x")]))
    transport.push({"type": "agent_settled", "aborted": True})
    _sync(client)
    helper = harness.helpers(session)[0]
    assert helper.state == HELPER_ABORTED
    assert helper.error == "x"


# ── abort ordering & stop_helper ────────────────────────────────────────────


def test_abort_sends_clear_queue_then_abort(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    harness.abort(session)
    kinds = [c["type"] for c in transport.written]
    assert kinds[-2:] == ["clear_queue", "abort"]


def test_abort_stops_loudly_if_clear_queue_fails(pi):
    harness, _, transport, _ = pi()
    session = harness.open("t")
    transport.fail_commands["clear_queue"] = "queue stuck"
    with pytest.raises(PiCommandError):
        harness.abort(session)
    assert "abort" not in [c["type"] for c in transport.written]


def test_stop_helper_is_declared_unsupported(pi):
    harness, _, _, _ = pi()
    session = harness.open("t")
    with pytest.raises(NotImplementedError):
        harness.stop_helper(session, "call_1#0")


# ── process transport guards ────────────────────────────────────────────────


def test_process_transport_refuses_non_isolated_env():
    with pytest.raises(PiRpcError):
        PiProcessTransport(env={"PATH": "/usr/bin"})
    with pytest.raises(PiRpcError):
        PiProcessTransport(env={"PATH": "/usr/bin", "HOME": "/tmp/x"})
    with pytest.raises(PiRpcError):
        PiProcessTransport(env={"PATH": "/usr/bin", "PI_CODING_AGENT_DIR": "/tmp/x"})


def test_resolve_pi_binary_fails_loudly_when_missing():
    with pytest.raises(PiBinaryMissing):
        resolve_pi_binary({"PATH": "/nonexistent-pi-dir"})


def test_process_transport_installs_agents_into_isolated_agent_dir(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "PI_CODING_AGENT_DIR": str(tmp_path / "pi"),
    }
    transport = PiProcessTransport(env=env)
    transport._install_agents()
    installed = sorted((tmp_path / "pi" / "agents").glob("*.md"))
    assert [p.name for p in installed] == [
        "planner.md",
        "reviewer.md",
        "scout.md",
        "worker.md",
    ]
    for path in installed:
        assert "model:" not in path.read_text(encoding="utf-8")


def test_extension_path_missing_fails_loudly(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "PI_CODING_AGENT_DIR": str(tmp_path / "pi"),
    }
    with pytest.raises(PiRpcError):
        PiProcessTransport(env=env, extension_path=tmp_path / "missing.ts")


# ── optional smoke: the real installed pi against a pretend model ───────────


_SMOKE_CALL_ID = "call_smoke_1"


class _PretendModel:
    """A tiny loopback OpenAI-completions server for the real-pi smoke test.

    First lead request gets a ``subagent`` tool call; the helper's request has
    ``[H1]`` in its first user message and gets "helper done"; the lead's next
    request carries the tool result and gets "pong".
    """

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.helper_calls = 0
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    body = {}
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    self.send_response(404)
                    self.end_headers()
                    return
                chunks = outer._reply(body)
                sse = (
                    "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
                    + "data: [DONE]\n\n"
                )
                payload = sse.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def _reply(self, body: dict) -> list[dict]:
        with self._lock:
            self.requests.append(body)
            messages = body.get("messages") or []
            first_user = ""
            for message in messages:
                if message.get("role") == "user":
                    first_user = json.dumps(message.get("content"))
                    break
            has_tool_result = any(m.get("role") == "tool" for m in messages)
            tool_names = set()
            for tool in body.get("tools") or []:
                function = tool.get("function") if isinstance(tool, dict) else None
                if isinstance(function, dict):
                    tool_names.add(function.get("name"))
            if "[H1]" in first_user:
                self.helper_calls += 1
                return self._text_chunks("helper done")
            if "subagent" in tool_names and not has_tool_result:
                return self._tool_call_chunks(
                    "subagent", {"agent": "worker", "task": "[H1] say hi"}
                )
            return self._text_chunks("pong")

    @staticmethod
    def _envelope(choices: list[dict], usage: dict | None = None) -> dict:
        chunk = {
            "id": "chatcmpl-smoke",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "testmodel",
            "choices": choices,
        }
        if usage is not None:
            chunk["usage"] = usage
        return chunk

    def _text_chunks(self, text: str) -> list[dict]:
        usage = {"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42}
        return [
            self._envelope(
                [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": text},
                        "finish_reason": None,
                    }
                ]
            ),
            self._envelope([{"index": 0, "delta": {}, "finish_reason": "stop"}]),
            self._envelope([], usage),
        ]

    def _tool_call_chunks(self, name: str, args: dict) -> list[dict]:
        usage = {"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42}
        return [
            self._envelope(
                [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": _SMOKE_CALL_ID,
                                    "type": "function",
                                    "function": {"name": name, "arguments": ""},
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ]
            ),
            self._envelope(
                [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": json.dumps(args)},
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            ),
            self._envelope([{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]),
            self._envelope([], usage),
        ]


def test_smoke_real_pi_spawns_extension_and_helper_against_pretend_model(tmp_path):
    pi_binary = shutil.which("pi", path=os.environ.get("PATH", ""))
    if pi_binary is None:
        pytest.skip(
            "pi binary not found on PATH — real Pi smoke test was NOT run "
            "(install Pi 1.12.0 or set PATH to run it)"
        )

    temp_home = tmp_path / "home"
    temp_home.mkdir(mode=0o700)
    agent_dir = tmp_path / "pi"
    agent_dir.mkdir(mode=0o700)
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    # The user-local pi wrapper resolves its program through $HOME/.pi; point
    # that program path at the installed package, never at real config/sessions.
    installed_program = Path.home() / ".pi" / "pi-coding-agent"
    if installed_program.is_dir():
        (temp_home / ".pi").mkdir(mode=0o700)
        (temp_home / ".pi" / "pi-coding-agent").symlink_to(installed_program)
    # The wrapper also forces -e $HOME/.pi/subagent-ext/index.ts; give it a
    # no-op stub so the isolated HOME loads cleanly without the real extension.
    wrapper_ext = temp_home / ".pi" / "subagent-ext"
    wrapper_ext.mkdir(mode=0o700, exist_ok=True)
    (wrapper_ext / "index.ts").write_text(
        "export default function () {}\n", encoding="utf-8"
    )

    server = _PretendModel()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(temp_home),
        "PI_CODING_AGENT_DIR": str(agent_dir),
        "PI_OFFLINE": "1",
    }
    if os.environ.get("TMPDIR"):
        env["TMPDIR"] = os.environ["TMPDIR"]
    models = {
        "providers": {
            "pretend": {
                "baseUrl": f"http://127.0.0.1:{server.port}/v1",
                "api": "openai-completions",
                "apiKey": "pretend",
                "compat": {
                    "sendSessionAffinityHeaders": True,
                    "sessionAffinityFormat": "openrouter",
                },
                "models": [
                    {
                        "id": "testmodel",
                        "contextWindow": SIZE,
                        "maxTokens": 32_000,
                    }
                ],
            }
        }
    }
    (agent_dir / "models.json").write_text(json.dumps(models), encoding="utf-8")
    (agent_dir / "settings.json").write_text(
        json.dumps({"retry": {"maxRetries": 0}}), encoding="utf-8"
    )
    transport = PiProcessTransport(
        env=env,
        extension_path=EXTENSION_INDEX,
        model="pretend/testmodel",
        cwd=work,
    )
    client = PiRpcClient(transport, timeout_s=45.0)
    harness = PiHarness(client)
    try:
        session = harness.open("pi smoke")
        assert session
        harness.send(session, "delegate please")
        deadline = time.time() + 45
        helpers = []
        ended = None
        state = ""
        while time.time() < deadline:
            state = harness.state(session)
            helpers = harness.helpers(session)
            ended = harness.ended(session)
            if (
                state == "idle"
                and helpers
                and helpers[0].state == HELPER_FINISHED
                and ended.status == "finished"
            ):
                break
            if helpers and helpers[0].state in (HELPER_ERROR, HELPER_ABORTED):
                pytest.fail(
                    f"smoke helper ended {helpers[0].state}: {helpers[0].error!r}; "
                    f"ended={ended}, requests={len(server.requests)}"
                )
            time.sleep(0.05)
        else:
            pytest.fail(
                f"real pi smoke timed out: state={state}, ended={ended}, "
                f"helpers={helpers}, requests={len(server.requests)}"
            )

        assert [h.id for h in helpers] == [f"{_SMOKE_CALL_ID}#0"]
        helper = helpers[0]
        assert helper.state == HELPER_FINISHED
        assert helper.kind == "worker"
        assert helper.name == "[H1] say hi"
        assert helper.parent is None
        assert helper.used is not None and helper.used > 0
        assert helper.size == SIZE
        assert helper.ended is not None
        assert server.helper_calls == 1

        context = harness.context(session)
        assert context.size == SIZE
        assert context.used is not None and context.used > 0
        assert harness.self_compactions(session) == []
    finally:
        harness.close()
        server.close()

"""Pi's RPC stream writes the run's neutral agent-event rows itself.

A Pi cell has no opencode serve and no SSE subscription, so the harness reads
Pi's RPC stdio events host-side and appends the same neutral BoardEvent rows
``control/events.mjs::mapEvent`` writes for opencode into the run's
``agent-events.jsonl``:

* ``session.step.started`` / ``session.step.ended`` (with
  ``context: {sent, used}`` — the arithmetic of ``control/events.mjs::contextOf``),
* ``session.tool.called`` / ``session.tool.success`` / ``session.tool.failed``,
* ``session.reasoning.delta``.

The board's existing consumers (``timeline.mjs`` for the PROGRESS context curve;
``/api/events`` for tool/thinking rows) read that file unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

from harness.adapters.harness_factory import build_harness
from harness.adapters.pi_harness import PiRpcClient
from harness.agent_events import (
    AGENT_EVENTS_FILENAME,
    agent_events_path_for_cell,
)
from harness.model_card import use_card
from tests._model_card import TEST_MODEL, make_card
from tests.test_pi_harness import SIZE, T0, FakeTransport

# Every field control/events.mjs::mapEvent writes, plus the writer's seq.
BASE_KEYS = {
    "id",
    "kind",
    "type",
    "at",
    "session_id",
    "tool",
    "file",
    "name",
    "detail",
    "text",
    "truncated",
    "seq",
}


def _read_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _sync(client: PiRpcClient) -> None:
    """Barrier: an RPC round trip after pushed events, so they were processed."""
    client.request("get_state")


def _usage(**overrides) -> dict:
    usage = {
        "input": 1000,
        "output": 200,
        "reasoning": 50,
        "cacheRead": 400,
        "cacheWrite": 100,
        "totalTokens": 1750,
    }
    usage.update(overrides)
    return usage


def _assistant(usage: dict | None = None, **extra) -> dict:
    message = {
        "role": "assistant",
        "content": [],
        "usage": usage if usage is not None else _usage(),
        "stopReason": "stop",
    }
    message.update(extra)
    return message


def _script_lead_turn(transport: FakeTransport) -> None:
    """One lead turn: a thinking delta, a tool that succeeds, one that fails."""
    transport.push({"type": "turn_start"})
    transport.push(
        {
            "type": "message_update",
            "usage": _usage(),
            "assistantMessageEvent": {
                "type": "thinking_delta",
                "contentIndex": 0,
                "delta": "thinking about it",
            },
        }
    )
    transport.push(
        {
            "type": "tool_execution_start",
            "toolCallId": "call_1",
            "toolName": "bash",
            "args": {"command": "ls -la"},
        }
    )
    transport.push(
        {
            "type": "tool_execution_end",
            "toolCallId": "call_1",
            "toolName": "bash",
            "result": {"content": [{"type": "text", "text": "ok"}], "isError": False},
            "isError": False,
        }
    )
    transport.push(
        {
            "type": "tool_execution_start",
            "toolCallId": "call_2",
            "toolName": "edit",
            "args": {"path": "board.py"},
        }
    )
    transport.push(
        {
            "type": "tool_execution_end",
            "toolCallId": "call_2",
            "toolName": "edit",
            "result": {
                "content": [{"type": "text", "text": "permission denied"}],
                "isError": True,
            },
            "isError": True,
        }
    )
    transport.push(
        {
            "type": "turn_end",
            "message": _assistant(),
            "toolResults": [],
        }
    )


def test_pi_rpc_writes_neutral_agent_events_rows(tmp_path: Path) -> None:
    path = tmp_path / AGENT_EVENTS_FILENAME
    transport = FakeTransport()
    rpc = PiRpcClient(
        transport,
        window=SIZE,
        timeout_s=5.0,
        now_ms=lambda: T0,
        agent_events_path=path,
    )
    try:
        assert rpc.open("t") == "ses_pi_1"
        _script_lead_turn(transport)
        _sync(rpc)
    finally:
        rpc.close()

    rows = _read_rows(path)
    types = [row["type"] for row in rows]
    assert types == [
        "session.step.started",
        "session.reasoning.delta",
        "session.tool.called",
        "session.tool.success",
        "session.tool.called",
        "session.tool.failed",
        "session.step.ended",
    ]

    by_type: dict[str, list[dict]] = {}
    for row in rows:
        by_type.setdefault(row["type"], []).append(row)

    started = by_type["session.step.started"][0]
    assert set(started) == BASE_KEYS
    assert started["kind"] == "lifecycle"
    assert started["session_id"] == "ses_pi_1"
    assert started["at"] == T0
    assert started["name"] == "step"
    assert started["detail"] == "step started"
    assert started["text"] is None
    assert started["truncated"] is False

    ended = by_type["session.step.ended"][0]
    assert set(ended) == BASE_KEYS | {"context"}
    assert ended["kind"] == "lifecycle"
    assert ended["session_id"] == "ses_pi_1"
    assert ended["name"] == "step"
    # sent = input + cache.read + cache.write = 1000 + 400 + 100
    # used = sent + (output - reasoning) + reasoning = 1500 + 150 + 50
    assert ended["context"] == {"sent": 1500, "used": 1700}
    assert ended["detail"] == "in 1000 · out 150 · reason 50"
    assert ended["text"] == "in 1000 · out 150 · reason 50"
    assert ended["truncated"] is False

    thinking = by_type["session.reasoning.delta"][0]
    assert set(thinking) == BASE_KEYS
    assert thinking["kind"] == "thinking"
    assert thinking["name"] == "thinking"
    assert thinking["detail"] == "thinking about it"
    assert thinking["text"] == "thinking about it"
    assert thinking["tool"] is None

    called = by_type["session.tool.called"][0]
    assert set(called) == BASE_KEYS
    assert called["kind"] == "tool"
    assert called["tool"] == "bash"
    assert called["name"] == "bash"
    assert called["detail"] == "ls -la"
    assert called["text"] == "ls -la"

    success = by_type["session.tool.success"][0]
    assert success["kind"] == "tool"
    assert success["tool"] == "bash"
    assert success["name"] == "bash"
    assert success["detail"] == "status completed · ls -la"

    failed = by_type["session.tool.failed"][0]
    assert set(failed) == BASE_KEYS
    assert failed["kind"] == "error"
    assert failed["tool"] == "edit"
    assert failed["name"] == "edit"
    assert failed["detail"] == "permission denied"
    assert failed["text"] == "permission denied"

    # Every row carries a unique id and a monotonic seq, as control's ring does.
    assert len({row["id"] for row in rows}) == len(rows)
    assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))


def test_pi_reasoning_delta_is_clipped_like_the_mapper(tmp_path: Path) -> None:
    path = tmp_path / AGENT_EVENTS_FILENAME
    transport = FakeTransport()
    rpc = PiRpcClient(
        transport,
        timeout_s=5.0,
        now_ms=lambda: T0,
        agent_events_path=path,
    )
    try:
        rpc.open("t")
        long_delta = "x" * 450
        transport.push(
            {
                "type": "message_update",
                "usage": _usage(),
                "assistantMessageEvent": {
                    "type": "thinking_delta",
                    "contentIndex": 0,
                    "delta": long_delta,
                },
            }
        )
        _sync(rpc)
    finally:
        rpc.close()

    rows = _read_rows(path)
    assert len(rows) == 1
    assert rows[0]["type"] == "session.reasoning.delta"
    assert rows[0]["truncated"] is True
    assert len(rows[0]["text"]) == 400
    assert rows[0]["text"] == "x" * 400


def test_pi_without_the_path_writes_nothing(tmp_path: Path) -> None:
    transport = FakeTransport()
    rpc = PiRpcClient(transport, timeout_s=5.0, now_ms=lambda: T0)
    try:
        rpc.open("t")
        _script_lead_turn(transport)
        _sync(rpc)
    finally:
        rpc.close()
    assert rpc._event_sink.enabled is False
    assert _read_rows(tmp_path / AGENT_EVENTS_FILENAME) == []


def test_agent_events_path_for_cell_resolves_the_campaign_not_the_cell(
    tmp_path: Path,
) -> None:
    campaign = tmp_path / "runs" / "1798650404" / "cloud" / "big" / "run-3"
    cell = campaign / "variantA" / "cell-0000"
    assert agent_events_path_for_cell(cell) == campaign / AGENT_EVENTS_FILENAME
    # A flat/scratch dir (a test's tmp run_dir) has no campaign to resolve.
    assert agent_events_path_for_cell(tmp_path / "run-a") is None


def test_build_harness_passes_the_events_path_to_pi_only(tmp_path: Path) -> None:
    use_card(make_card(context=131_072))
    path = tmp_path / AGENT_EVENTS_FILENAME
    client, harness = build_harness(
        "pi",
        exec_argv=lambda inner: ["docker", "exec", "-i", "cell", *inner],
        model=TEST_MODEL,
        extension_paths=(),
        agent_events_path=path,
    )
    try:
        assert harness.statement.name == "pi"
        assert client._rpc._event_sink.enabled is True
        assert client._rpc._event_sink.path == path
    finally:
        harness.close()

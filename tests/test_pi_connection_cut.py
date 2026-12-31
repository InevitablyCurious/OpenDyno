"""A broken Pi RPC stdio connection ends the run as an instrument fault.

Pi's events and drive come over ONE RPC stdio stream. If that pipe breaks
mid-run, the wait must not poll forever: the reader thread's EOF marks the
connection lost, ``wait_idle_detailed`` returns ``(False, "instrument_fault")``
and the drive maps that reason onto ``killed_reason = "instrument_fault"`` so
the run ends instead of hanging. No docker, no real container, no real pi.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.pi_client import PiClient
from harness.adapters.pi_harness import PiRpcClient, PiRpcError
from harness.serve_client import INSTRUMENT_FAULT
from tests._serve_drive_fakes import (
    _FakeCell,
    _FakeServeClient,
    _make_runner,
)
from tests.test_pi_harness import SIZE, T0, FakeTransport


class _BrokenWriteTransport(FakeTransport):
    """A fake whose stdio write starts failing on demand."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_writes = False

    def write_line(self, line: str) -> None:
        if self.fail_writes:
            raise PiRpcError("could not write to pi: Broken pipe")
        super().write_line(line)


def _rpc(transport: FakeTransport | None = None) -> tuple[PiRpcClient, FakeTransport]:
    transport = transport if transport is not None else FakeTransport()
    rpc = PiRpcClient(
        transport,
        window=SIZE,
        timeout_s=5.0,
        now_ms=lambda: T0,
    )
    return rpc, transport


def _wait_until(predicate, timeout_s: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_a_healthy_pipe_is_not_connection_lost() -> None:
    rpc, _transport = _rpc()
    rpc.open("t")
    assert rpc.connection_lost() is False
    assert PiClient(rpc).connection_lost() is False
    rpc.close()


def test_mid_wait_eof_marks_connection_lost_and_returns_instrument_fault() -> None:
    rpc, transport = _rpc()
    rpc.open("t")
    transport.state_data["isStreaming"] = True  # the family is busy
    client = PiClient(rpc)
    client.poll_interval = 0.01
    result: list[tuple[bool, str]] = []

    def _wait() -> None:
        result.append(client.wait_idle_detailed("ses_pi_1", timeout_s=None))

    waiter = threading.Thread(target=_wait, daemon=True)
    marker = len(transport.written)
    waiter.start()
    # Wait until the busy probe actually ran, then break the pipe mid-wait.

    def _probe_ran() -> bool:
        return any(
            command.get("type") == "get_state"
            for command in list(transport.written[marker:])
        )

    assert _wait_until(_probe_ran), "wait never polled the RPC"
    transport.close()  # the reader thread now hits EOF on read_line
    assert _wait_until(rpc.connection_lost), "EOF did not mark connection_lost"
    waiter.join(timeout=2.0)
    assert not waiter.is_alive(), "wait_idle_detailed hung on a dead RPC pipe"
    assert result == [(False, INSTRUMENT_FAULT)]
    assert client.connection_lost() is True
    rpc.close()


def test_a_write_failure_marks_connection_lost() -> None:
    transport = _BrokenWriteTransport()
    rpc, _ = _rpc(transport)
    rpc.open("t")
    assert rpc.connection_lost() is False
    transport.fail_writes = True
    with pytest.raises(PiRpcError):
        rpc.request("get_state")
    assert rpc.connection_lost() is True
    rpc.close()


def test_wait_busy_returns_false_at_once_when_connection_lost() -> None:
    rpc, transport = _rpc()
    rpc.open("t")
    client = PiClient(rpc)
    client.poll_interval = 0.01
    transport.close()
    assert _wait_until(rpc.connection_lost)
    started = time.monotonic()
    assert client.wait_busy("ses_pi_1", timeout_s=30.0) is False
    assert time.monotonic() - started < 2.0
    rpc.close()


def _stats_metrics() -> dict[str, Any]:
    return {
        "turns": 1,
        "input_tokens": 1,
        "output_tokens": 1,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
    }


def test_the_drive_ends_with_instrument_fault_when_the_wait_reports_it(
    tmp_path: Path,
) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_result = _stats_metrics()
    client.wait_script = [(False, INSTRUMENT_FAULT)]
    stats = runner._run_serve(
        active_cell=_FakeCell(),
        client=client,
        session_id="s",
        prompt="fix",
        run_label="cell",
        phase="feedback-2",
    )
    assert stats.killed_reason == INSTRUMENT_FAULT
    assert stats.exit_code == 1
    assert len(client.sent_prompts) == 1
    assert client.aborted_sessions == [], "a dead pipe cannot be aborted"


def test_the_drive_ends_with_instrument_fault_when_wait_busy_sees_a_lost_pipe(
    tmp_path: Path,
) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.busy_result = False
    client.connection_lost = lambda: True  # type: ignore[method-assign]
    stats = runner._run_serve(
        active_cell=_FakeCell(),
        client=client,
        session_id="s",
        prompt="fix",
        run_label="cell",
        phase="initial-chunk-1",
    )
    assert stats.killed_reason == INSTRUMENT_FAULT
    assert stats.exit_code == 1
    assert len(client.sent_prompts) == 1

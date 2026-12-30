"""A new build phase starts compacted; inside a phase only above the line.

The operator, 2026-12-28: the 70% line is for troubleshooting messages, and a new build
phase always gets a clean start. From 12-26 the line held for every phase, so in run
1798470448 three phases in a row began 63 to 65% full; two of them ran over in the middle
of the build and the agent had to summarize its own half-done work.

The parts are cut where the rule cuts them: what the message is (it opens a phase, or it
is one more message inside it), how full the session is, and whether compaction is on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.compaction_rule import should_compact
from harness.live_stream import LiveStream
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)

WINDOW = 262_144
AT_LINE = 183_500  # 70% of the window, rounded down
FULL = {"one token": 1, "a tenth": 26_000, "just under": AT_LINE - 1, "at": AT_LINE}
OVER = {"one over": AT_LINE + 1, "the whole window": WINDOW}


@pytest.mark.parametrize("used", [*FULL.values(), *OVER.values()])
def test_a_new_phase_compacts_however_little_is_in_the_session(used) -> None:
    assert should_compact(used, WINDOW, 70, new_phase=True) is True
    assert should_compact(used, None, 70, new_phase=True) is True


@pytest.mark.parametrize("used", FULL.values())
def test_inside_a_phase_nothing_is_compacted_up_to_the_line(used) -> None:
    assert should_compact(used, WINDOW, 70) is False


@pytest.mark.parametrize("used", OVER.values())
def test_inside_a_phase_the_line_still_holds(used) -> None:
    assert should_compact(used, WINDOW, 70) is True


@pytest.mark.parametrize("new_phase", [True, False])
@pytest.mark.parametrize("used", [None, 0, -1])
def test_an_empty_session_has_nothing_to_compact(used, new_phase) -> None:
    assert should_compact(used, WINDOW, 70, new_phase=new_phase) is False


@pytest.mark.parametrize("new_phase", [True, False])
def test_off_is_never(new_phase) -> None:
    assert should_compact(WINDOW, WINDOW, None, new_phase=new_phase) is False


# ── the real sends ──────────────────────────────────────────────────────────


def _session(tmp_path: Path, used: int | None, line: int | None = 70):
    runner = _make_runner(tmp_path, compact_line=line)
    runner._live = LiveStream(tmp_path / "live.jsonl", run_id="r")
    client = _FakeServeClient()
    if used is not None:
        client._messages.append(
            {
                "info": {
                    "role": "assistant",
                    "finish": "stop",
                    "tokens": {"total": used},
                },
                "parts": [],
            }
        )
    return runner, client


def _build(runner, client, states=("a", "b")):
    """One build step, its code reading as `states` before it and after each drive."""
    drives, left = len(states) - 1, list(states)
    client.metrics_script = [dict(_ZERO_METRICS)] + [
        _metrics(n, 10 * n, 5 * n)
        for d in range(1, drives + 1)
        for n in ((d, d) if d < drives else (d,))
    ]
    runner._run_opencode_serve_chunked(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses",
        prompts=["PHASE 5: the bar"],
        phase_index=5,
        run_label="cell",
        code_state=lambda: left.pop(0),
    )


def _order(client):
    return [c for c in client.call_sequence if c in ("summarize", "send_prompt")]


def _records(tmp_path: Path):
    lines = (tmp_path / "live.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    return [
        (r["size_before"], r["line"], r["new_phase"])
        for r in rows
        if r["kind"] == "compaction"
    ]


@pytest.mark.parametrize("used", [26_000, AT_LINE, 200_000])
def test_a_build_step_is_sent_into_a_compacted_session(tmp_path, used) -> None:
    runner, client = _session(tmp_path, used)
    _build(runner, client)
    assert _order(client) == ["summarize", "send_prompt"]
    assert _records(tmp_path) == [(used, 70, True)]


def test_the_runs_first_message_has_nothing_before_it(tmp_path) -> None:
    runner, client = _session(tmp_path, None)
    _build(runner, client)
    assert _order(client) == ["send_prompt"]


@pytest.mark.parametrize(
    ("read", "again"),
    [
        (60_000, ["send_prompt"]),
        (AT_LINE, ["send_prompt"]),
        (200_000, ["summarize", "send_prompt"]),
    ],
)
def test_a_step_handed_over_again_is_the_same_phase(tmp_path, read, again) -> None:
    """It keeps what the agent has read, unless that is over the line."""
    runner, client = _session(tmp_path, 26_000)
    client.assistant_terminal_script = [{"tokens": {"total": read}}]
    _build(runner, client, ("a", "a", "b"))
    assert _order(client) == ["summarize", "send_prompt", *again]


@pytest.mark.parametrize(
    ("used", "calls"),
    [(26_000, ["send_prompt"]), (200_000, ["summarize", "send_prompt"])],
)
@pytest.mark.parametrize("phase", ["feedback-3", "rollback-3", "restore-3"])
def test_a_problem_to_fix_goes_by_the_line(tmp_path, phase, used, calls) -> None:
    runner, client = _session(tmp_path, used)
    client.metrics_script = [dict(_ZERO_METRICS), _metrics(2, 10, 5)]
    runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses",
        prompt="1) the dice are faint",
        run_label="cell",
        phase=phase,
        attempt=3,
    )
    assert _order(client) == calls


def test_off_leaves_a_new_phase_alone_too(tmp_path) -> None:
    runner, client = _session(tmp_path, 200_000, line=None)
    _build(runner, client)
    assert _order(client) == ["send_prompt"]

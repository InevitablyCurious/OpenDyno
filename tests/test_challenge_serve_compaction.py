"""Compaction at the send point: once before the send when over the line.

The harness no longer compacts at a build chunk boundary (``_compact_after_chunk``
and ``_compact_after_drive`` are deleted). Every scoring drive passes through
``_run_opencode_serve``, which checks the END-OF-TURN fill against the
configured compaction line (``_compact_line``; ``None`` = off) BEFORE any
prompt goes out. Over the line -> one ``ServeClient.compact`` (the adapter
drives the 2.7.0 ``POST /api/session/{sid}/compact`` and waits for the receipt);
at or below the line, unknown size, or off -> nothing. The rewrite BLOCKS the
harness until its compaction message completes, so the next prompt lands in the
compacted window.

What the harness still ACTS on is the relay loop guard killing a compaction.
opencode auto-retries those, so one kill is a self-sustaining storm: the drive
fails fast (``compaction_loop_killed``) instead of nudging a session that will
only compact again. The fail-fast branch is gated on the compaction line being
armed (``_compact_line`` not ``None``).

The other half of the rule is the split worth guarding: a DRIVE never compacts
after its last turn. The one check is at the send point; nothing runs once the
send and wait complete. Shared fakes: tests/_serve_drive_fakes.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.live_stream import LiveStream
from harness.serve_client import ServeClient
from tests._serve_drive_fakes import (
    _LOOP_SIG,
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_feedback_attempt_kwargs,
    _make_runner,
    _metrics,
)

# 70% of qwen3.6-35b-a3b-bench's 262144-token window: one token over the line
# is 183501; 200_000 is plainly over.
_OVER_LINE = 200_000


def _assistant_with_tokens(total: int) -> dict[str, Any]:
    """A finished assistant message as opencode 2.7.0 persists its size."""
    return {
        "type": "assistant",
        "finish": "stop",
        "tokens": {"total": total},
        "content": [],
    }


# ── THE SEND-POINT CHECK ────────────────────────────────────────────────────


def test_the_harness_compacts_once_before_the_send_when_over_the_line(
    tmp_path: Path,
) -> None:
    """One compact BEFORE the prompt, in order, and the receipt says so.

    Both ends are pinned here — the WRITE (one ``compact``) and its POSITION
    (the call sequence puts it before ``send_prompt``), plus the completion
    proof: the session carries one finished compaction afterwards.
    """
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _metrics(2, 10, 5),  # end of the drive
    ]
    lines: list[str] = []
    runner._progress = lines.append  # type: ignore[method-assign]

    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_cc",
        prompt="CHUNK ONE",
        run_label="cell-cc",
        phase="initial-chunk-1",
    )

    assert stats.exit_code == 0
    assert stats.turns == 2, "the compaction is a write, not a metered turn"
    assert client.compact_calls == ["ses_cc"]
    assert client.call_sequence.index("compact") < client.call_sequence.index(
        "send_prompt"
    ), "the compaction must happen before the message goes out"
    said = [line for line in lines if "step=self-compact" in line]
    assert said == [
        "PROGRESS run_label=cell-cc step=self-compact status=compacted line=70 "
        f"size_before={_OVER_LINE} attempts=1"
    ]
    # And it LANDED on the transcript — one finished compaction.
    assert client.completed_compactions_since("ses_cc", 0) == 1


class _NothingToCompactServeClient(_FakeServeClient):
    """opencode 2.7.0's 'Nothing to compact yet' receipt: the POST succeeds and
    the transcript records a failed compaction carrying that exact message."""

    def compact(self, session_id: str) -> None:
        self.call_sequence.append("compact")
        self.compact_calls.append(session_id)
        self._messages.append(
            {
                "type": "compaction",
                "status": "failed",
                "reason": "manual",
                "error": {
                    "type": "compaction.failed",
                    "message": "Nothing to compact yet",
                },
            }
        )


def test_nothing_to_compact_is_a_no_op_and_the_message_still_goes_out(
    tmp_path: Path,
) -> None:
    """A 'Nothing to compact yet' outcome is NOT a compaction failure: the
    drive does not wait-for-service, does not raise CompactionFailureError, and
    the prompt goes out uncompacted. The live compaction record says not_needed."""
    runner = _make_runner(tmp_path, compact_line=70)
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="r-nothing")
    client = _NothingToCompactServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _metrics(2, 10, 5),
    ]

    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_nothing",
        prompt="CHUNK ONE",
        run_label="cell-nothing",
        phase="initial-chunk-1",
    )

    assert stats.exit_code == 0
    assert client.compact_calls == ["ses_nothing"], "one call, no retry"
    assert len(client.sent_prompts) == 1, "the message still goes out"
    rows = [
        json.loads(line)
        for line in live_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    compaction_rows = [r for r in rows if r.get("kind") == "compaction"]
    assert len(compaction_rows) == 1
    assert compaction_rows[0]["status"] == "not_needed"
    assert compaction_rows[0]["who"] == "opendyno"


def test_a_run_without_the_line_never_summarizes(tmp_path: Path) -> None:
    """No line (off) means no write — even with an over-line fill sitting in
    the transcript. The OFF path is what every cell that declined compaction
    runs, so it must stay byte-for-byte the drive it always was: the check is
    skipped entirely, nothing reads or writes."""
    runner = _make_runner(tmp_path)
    assert runner._compact_line is None, "compaction defaults OFF"
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _metrics(2, 10, 5),
    ]

    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_off",
        prompt="CHUNK ONE",
        run_label="cell-off",
        phase="initial-chunk-1",
    )

    assert stats.exit_code == 0
    assert client.compact_calls == []
    assert client.completed_compactions_since("ses_off", 0) == 0
    assert len(client.sent_prompts) == 1


def test_a_chunk_that_ran_out_of_room_is_not_compacted(tmp_path: Path) -> None:
    """A context too large to compact has nothing to compact.

    ``ContextOverflowError`` is the one genuine ending left: the request cannot
    be shrunk, so a ``summarize`` at that point would be a write into a session
    that can no longer take one. The build stops where it ran out. The
    send-point check sees an empty transcript (unknown fill) and does nothing.
    """
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client.assistant_terminal_script = [
        {
            "info_error": "This model's maximum context length is 262144 tokens.",
            "error_name": "ContextOverflowError",
        }
    ]
    client.metrics_script = [
        dict(_ZERO_METRICS),  # chunk-1 baseline
        _metrics(2, 10, 5),  # chunk-1 end
    ]

    stats = runner._run_opencode_serve_chunked(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_overflow",
        prompts=["CHUNK ONE", "CHUNK TWO"],
        run_label="cell-overflow",
    )

    assert stats.exit_code == 0
    assert stats.context_exhausted is True
    assert stats.killed_reason == "context_exhausted"
    assert client.compact_calls == []
    assert len(client.sent_prompts) == 1, "the next chunk never starts"


@pytest.mark.parametrize("compact_line", [None, 70])
def test_a_repair_drive_never_compacts_on_an_unknown_fill(
    tmp_path: Path, compact_line: int | None
) -> None:
    """A repair drive's fill is unknown (a fresh session), so it never compacts
    before its first prompt — whatever the line says. The harness's compaction
    is a send-point check inside the real drive, never a post-drive hook and
    never a prompt instruction.
    """
    runner = _make_runner(tmp_path, compact_line=compact_line)
    client = _FakeServeClient()
    runner._serve_client = client
    runner._cell_session_id = "ses_repair"
    # Each finished turn carries a real (under-line) size, so the second drive
    # sees a KNOWN fill rather than a broken transcript.
    client.assistant_terminal_script = [
        {"tokens": {"total": 1_000}},
        {"tokens": {"total": 1_000}},
    ]
    # Two reads per phase (baseline, then end-of-phase), two phases.
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _metrics(1, 5, 2),
        _metrics(1, 5, 2),
        _metrics(2, 9, 4),
    ]

    cell = _FakeCell()
    for phase in ("feedback-1", "feedback-2"):
        runner._run_cell_attempt(
            **_make_feedback_attempt_kwargs(
                feedback_text=f"repair text for {phase}",
                phase=phase,
                kill_hook=cell.kill_worker_processes,
                active_cell=cell,
            )
        )

    assert client.compact_calls == [], (
        f"compact_line={compact_line!r}: a fresh repair session has an unknown "
        "fill, so the send-point check never compacts"
    )
    for _, text in client.sent_prompts:
        assert "okp_compact_session" not in text, (
            "the repair phase must never ask for compaction"
        )
        assert "CHUNK FINISHED" not in text, (
            "the deleted completion marker must not reappear in any prompt"
        )


# ── THE ONE COMPACTION FAILURE THE HARNESS STILL ACTS ON ────────────────────


def test_a_guard_killed_compaction_fails_fast(tmp_path: Path) -> None:
    """FAIL-FAST (run 1788451466): a compaction the relay loop guard killed.

    opencode AUTO-RETRIES a loop-killed compaction, so this is not one lost
    rewrite — it is a storm. Nudging around it is exactly the 10-minute hang
    (compact-1 ok, compact-2 relay_loop_detected xN, nudged to the budget), and
    a nudge does not fire a compaction anyway. The drive aborts named. Gated on
    the compaction line being armed (``_compact_line`` not None).
    """
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _metrics(2, 10, 5),
    ]
    original_send = client.send_prompt

    def _killed_send(session_id: str, prompt: str) -> None:
        original_send(session_id, prompt)
        # The kill lands on the transcript during the drive's own turn — the
        # pre-drive classification watermark sees it.
        client._messages.append(
            {
                "type": "compaction",
                "status": "failed",
                "reason": "auto",
                "error": {"type": "UnknownError", "message": _LOOP_SIG},
            }
        )

    client.send_prompt = _killed_send  # type: ignore[method-assign]

    stats = runner._run_opencode_serve_chunked(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_loopkill",
        prompts=["ONLY CHUNK"],
        run_label="cell-loopkill",
    )

    assert stats.exit_code == 1
    assert stats.killed_reason == "compaction_loop_killed"
    assert stats.recovery_nudges == 0, (
        "the build-turn nudge path must not be consulted for a compaction kill"
    )
    assert client.compact_calls == [], (
        "the send point saw an empty transcript (unknown fill); the kill landed "
        "inside the drive itself"
    )


# ── THE COMPLETION PREDICATE ────────────────────────────────────────────────
#
# A compaction counts as FINISHED only when the transcript says so: a 2.7.0
# ``compaction`` message carrying ``status == "completed"``. A killed or
# failed rewrite leaves ``status == "failed"`` (or no status at all), and an
# assistant message with ``agent == "compaction"`` is not a compaction
# message and never counts.
#
# WHY THE STATUS IS REQUIRED: a compaction killed by the process group never
# completed, so an error-only receipt counted 68 killed compactions as
# successes in run 1788415430.


def _client_reading(messages: list[dict[str, Any]]) -> ServeClient:
    """The REAL predicate over a transcript built in the test."""
    client = ServeClient(base_url="http://unused")
    client.get_messages = lambda session_id: list(messages)  # type: ignore[method-assign]
    return client


@pytest.mark.parametrize(
    ("message", "counted"),
    [
        ({"type": "compaction", "status": "completed", "reason": "auto"}, 1),
        # A process-group kill: the rewrite never completed, so no status.
        ({"type": "compaction", "reason": "auto"}, 0),
        # A relay kill: the failed status and error stay in the transcript.
        (
            {
                "type": "compaction",
                "status": "failed",
                "reason": "auto",
                "error": {"type": "UnknownError", "message": _LOOP_SIG},
            },
            0,
        ),
        # `agent=compaction` on an assistant message is not a compaction.
        ({"type": "assistant", "agent": "compaction", "finish": "stop"}, 0),
    ],
    ids=["finished", "killed-no-status", "errored", "agent-arm-is-gone"],
)
def test_completed_compactions_counts_only_a_finished_compaction(
    message: dict[str, Any], counted: int
) -> None:
    assert _client_reading([message]).completed_compactions_since("s", 0) == counted


def test_the_watermark_excludes_compactions_before_it() -> None:
    """A compaction from an EARLIER chunk is not this chunk's evidence."""
    client = _client_reading(
        [
            {"type": "user"},
            {"type": "compaction", "status": "completed", "reason": "auto"},
        ]
    )
    assert client.completed_compactions_since("s", 0) == 1
    assert client.completed_compactions_since("s", 2) == 0
    assert client.completed_compactions_since("s", 1) == 1

"""The compaction rule at the send point of the real serve drive.

``_run_opencode_serve`` judges the END-OF-TURN context fill against the
configured compaction line BEFORE any prompt goes out:

* the harness gives the size of the newest completed request (``context()``): a
  number, unknown, or a finished turn with no size at all, which stops the run as
  ``turn_size_missing``;
* ``compact_if_needed`` compacts strictly above the line and tries a failed one
  once more;
* ``_compact_before_send`` writes the live ``compaction`` record when it is over
  and raises ``CompactionFailureError("compaction_failed")`` after a second
  failure, never sending the message.

The two-compactions-before-grade rule counts ONLY the engine's OWN unasked
compactions (``session.compaction.ended`` events on the wait's DeltaCounter),
never OpenDyno's asked ``compact``. Shared fakes: tests/_serve_drive_fakes.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import harness.adapters.challenge.serve as serve_mod
import harness.adapters.opencode_harness as opencode_mod
from harness.adapters.challenge.exceptions import CompactionFailureError
from harness.compaction_driver import CompactionOutcome, compact_with_retry
from harness.harness_contract import CompactResult
from harness.live_stream import LiveStream
from harness.serve_client import ServeClient, ServeClientError
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)

# 70% of qwen3.6-35b-a3b-bench's 262144-token window: the line is 183500.8, so
# 200_000 is plainly over it.
_OVER_LINE = 200_000


def _assistant_with_tokens(total: int) -> dict[str, Any]:
    """A finished assistant message carrying the size opencode 2.7.0 persisted."""
    return {
        "type": "assistant",
        "finish": "stop",
        "tokens": {"total": total},
        "content": [],
    }


def _records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _compaction_rows(path: Path) -> list[dict[str, Any]]:
    return [row for row in _records(path) if row.get("kind") == "compaction"]


def _drive(
    runner: Any,
    client: _FakeServeClient,
    tmp_path: Path,
    *,
    phase: str = "feedback-1",
    session_id: str = "ses_rule",
) -> tuple[Any, Path]:
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="r-rule")
    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id=session_id,
        prompt="do the work",
        run_label="cell-rule",
        phase=phase,
        attempt=1,
    )
    return stats, live_path


def _script_clean_drive(client: _FakeServeClient) -> None:
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _metrics(2, 10, 5),  # end of the drive
    ]


# ── COMPACTS BEFORE THE SEND WHEN OVER THE LINE ─────────────────────────────


def test_compacts_before_send_when_over_line(tmp_path: Path) -> None:
    """Over the line -> compact BEFORE send_prompt, and the live record
    says who/status/size_before/line/duration_ms."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert client.compact_calls == ["ses_rule"]
    seq = client.call_sequence
    assert seq.index("compact") < seq.index("send_prompt"), (
        f"the compaction must precede the send, got {seq}"
    )

    rows = _compaction_rows(live_path)
    assert len(rows) == 1, f"expected one live compaction record, got {rows}"
    row = rows[0]
    assert row["who"] == "opendyno"
    assert row["status"] == "done"
    assert row["size_before"] == _OVER_LINE
    assert row["line"] == 70
    assert isinstance(row["duration_ms"], int) and row["duration_ms"] >= 0


# ── NO COMPACTION UNDER OR AT THE LINE / OFF ────────────────────────────────


@pytest.mark.parametrize(
    ("context", "used"),
    [
        (262_144, 1_000),  # far below the line
        (262_144, 183_500),  # the floor of 70% of 262144 — still below the line
        (10_000, 7_000),  # EXACTLY 70% — equality does not compact
    ],
    ids=["far-below", "floor-of-line", "exactly-at-line"],
)
def test_no_compaction_under_or_at_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    context: int,
    used: int,
) -> None:
    """Strictly more than the line compacts; at or below does not."""
    for module in (serve_mod, opencode_mod):
        monkeypatch.setattr(
            module, "model_limits", lambda model: {"context": context, "output": 1024}
        )
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(used))
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert client.compact_calls == []
    assert len(client.sent_prompts) == 1, "the prompt still goes out"
    assert _compaction_rows(live_path) == []


def test_off_never_compacts(tmp_path: Path) -> None:
    """``compact_line=None`` (off) skips the check entirely, even over line."""
    runner = _make_runner(tmp_path, compact_line=None)
    assert runner._compact_line is None
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(250_000))
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert client.compact_calls == []
    assert len(client.sent_prompts) == 1
    assert _compaction_rows(live_path) == []


# ── UNKNOWN SIZE SENDS; BROKEN SIZE STOPS THE RUN ──────────────────────────


@pytest.mark.parametrize(
    "preloaded",
    [
        [],
        [
            {
                "type": "compaction",
                "status": "completed",
                "reason": "manual",
                "time": {"created": 1_000, "completed": 251_000},
            }
        ],
    ],
    ids=["fresh-session", "newest-is-summary"],
)
def test_unknown_size_sends(tmp_path: Path, preloaded: list[dict[str, Any]]) -> None:
    """An unknown fill is not a reason to summarize: the prompt goes out."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.extend(preloaded)
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert client.compact_calls == []
    assert len(client.sent_prompts) == 1
    assert _compaction_rows(live_path) == []


def test_broken_contract_stops_run(tmp_path: Path) -> None:
    """A finished non-summary turn with no positive size is a broken
    transcript contract: never send blind."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(0))
    _script_clean_drive(client)

    with pytest.raises(CompactionFailureError) as excinfo:
        _drive(runner, client, tmp_path)

    assert excinfo.value.reason == "turn_size_missing"
    assert client.compact_calls == []
    assert client.sent_prompts == [], "the prompt must never be sent"


# ── RETRY ONCE THEN SUCCEED / FAIL TWICE AND ABORT ─────────────────────────


def test_compaction_retry_then_success(tmp_path: Path) -> None:
    """One failed summarize is retried once; the drive completes."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    client.compact_failures = [ServeClientError("first compact failed")]
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert len(client.compact_calls) == 2, "one failure, one retry"
    # The failed one is aborted first, so the second doesn't join its loop.
    assert client.call_sequence[:3] == ["compact", "abort", "compact"]
    rows = _compaction_rows(live_path)
    assert len(rows) == 1
    assert rows[0]["status"] == "done"
    assert rows[0]["who"] == "opendyno"
    assert len(client.sent_prompts) == 1


def test_compaction_fails_twice_aborts_run(tmp_path: Path) -> None:
    """Two failures raise ``CompactionFailureError("compaction_failed")`` and
    the prompt is NEVER sent; the live record says failed."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    client.compact_failures = [
        ServeClientError("first compact failed"),
        ServeClientError("second compact failed"),
    ]
    _script_clean_drive(client)

    with pytest.raises(CompactionFailureError) as excinfo:
        _drive(runner, client, tmp_path)

    assert excinfo.value.reason == "compaction_failed"
    assert str(excinfo.value) == "compaction_failed"
    assert client.compact_calls == ["ses_rule"] * 2
    assert client.sent_prompts == [], "a failed compaction never sends"
    assert client.call_sequence == ["compact", "abort"] * 2

    live_path = tmp_path / "live.jsonl"
    rows = _compaction_rows(live_path)
    assert len(rows) == 1
    assert rows[0]["who"] == "opendyno"
    assert rows[0]["status"] == "failed"
    assert rows[0]["size_before"] == _OVER_LINE
    assert rows[0]["line"] == 70
    assert isinstance(rows[0]["duration_ms"], int) and rows[0]["duration_ms"] >= 0


# ── NOTHING TO COMPACT IS A NO-OP, NOT A FAILURE ───────────────────────────


class _ScriptedCompactHarness:
    """A minimal harness whose compact() answers from a script."""

    def __init__(self, results: list[CompactResult | Exception]) -> None:
        self.results = list(results)
        self.compact_calls: list[str] = []

    def compact(self, session: str) -> CompactResult:
        self.compact_calls.append(session)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_compact_with_retry_does_not_retry_nothing_to_compact():
    """A no-op compaction is terminal-success: 1 compact() call, 0 retries."""
    harness = _ScriptedCompactHarness(
        [CompactResult("nothing_to_compact", "nothing to compact", _OVER_LINE)]
    )
    outcome = compact_with_retry(harness, "ses_rule")
    assert outcome == CompactionOutcome(
        "nothing_to_compact", 1, "nothing to compact", _OVER_LINE
    )
    assert harness.compact_calls == ["ses_rule"]


def test_compact_with_retry_retries_a_real_failure_once():
    """A real failed compaction is still retried exactly once."""
    harness = _ScriptedCompactHarness(
        [
            CompactResult(
                "failed",
                "Compaction summary did not match the required template",
                _OVER_LINE,
            ),
            CompactResult("completed", "", _OVER_LINE),
        ]
    )
    outcome = compact_with_retry(harness, "ses_rule")
    assert outcome == CompactionOutcome("completed", 2, "", _OVER_LINE)
    assert harness.compact_calls == ["ses_rule", "ses_rule"]


def test_compact_with_retry_stops_after_two_real_failures():
    """Never more than one retry: two real failures end failed at attempts=2."""
    harness = _ScriptedCompactHarness(
        [
            CompactResult("failed", "first failed", _OVER_LINE),
            CompactResult("failed", "second failed", _OVER_LINE),
        ]
    )
    outcome = compact_with_retry(harness, "ses_rule")
    assert outcome == CompactionOutcome("failed", 2, "second failed", _OVER_LINE)
    assert harness.compact_calls == ["ses_rule", "ses_rule"]


# ── TWO SELF COMPACTIONS BEFORE A GRADE ────────────────────────────────────


def test_two_self_compactions_end_turn_one_does_not() -> None:
    """ONE self-compaction is healthy recovery; TWO before a grade is stuck.

    ``_compaction_abort_due`` reads the wait's DeltaCounter (the engine's own
    ``session.compaction.ended`` events); OpenDyno's asked compact runs between
    waits and can never be counted here.
    """
    assert ServeClient._compaction_abort_due(lambda: 0) is False
    assert ServeClient._compaction_abort_due(lambda: 1) is False
    assert ServeClient._compaction_abort_due(lambda: 2) is True
    assert ServeClient._compaction_abort_due(lambda: 3) is True


# ── NO COMPACTION AFTER THE LAST TURN ──────────────────────────────────────


def test_no_compaction_after_last_turn(tmp_path: Path) -> None:
    """The one check is at the send point: nothing follows the send + wait."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(_OVER_LINE))
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    assert client.call_sequence == [
        "compact",
        "send_prompt",
        "wait_busy",
        "wait_idle_detailed",
    ]
    assert len(client.compact_calls) == 1, "exactly the pre-send compaction"
    assert len(_compaction_rows(live_path)) == 1

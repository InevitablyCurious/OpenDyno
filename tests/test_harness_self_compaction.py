"""The compactions the harness made by itself, on the live record.

After every wait ``_run_opencode_serve`` asks the harness for the compactions it
made by itself and writes one ``compaction`` record with ``who="harness"`` for
each it hasn't written yet. Size and time are the harness's own; ``line`` is the
percentage in force, ``null`` when the rule is off, and the key is always there.

``phase.start`` also carries ``phase_total`` (the plan declares 14) and
``context_window``.

Shared fakes: tests/_serve_drive_fakes.py, whose ``compactions_per_send`` writes
opencode's own transcript shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness.live_stream import LiveStream
from harness.prompt_pack import PromptPack
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    TASK_DIR,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)


def _assistant_with_tokens(total: int) -> dict[str, Any]:
    """A finished assistant message carrying the size opencode persisted."""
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


def _script_clean_drive(client: _FakeServeClient) -> None:
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _metrics(2, 10, 5),  # end of the drive
    ]


def _drive(
    runner: Any,
    client: _FakeServeClient,
    tmp_path: Path,
    *,
    phase: str = "feedback-1",
    session_id: str = "ses_self",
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


# ── HARNESS SELF-COMPACTION RECORD, RULE ON ────────────────────────────────


def test_harness_self_compaction_record_when_rule_on(tmp_path: Path) -> None:
    """A model self-compaction under the rule's line still gets a live record,
    and NO asked ``opendyno`` compaction fires because 50000 is below 70%."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(50000))
    client.compactions_per_send = [1]
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    rows = _compaction_rows(live_path)
    assert len(rows) == 1, f"expected one harness compaction record, got {rows}"
    row = rows[0]
    assert row["who"] == "harness"
    assert all(r["who"] != "opendyno" for r in rows)
    assert row["status"] == "done"
    assert row["size_before"] == 50000
    assert row["line"] == 70
    # opencode's own clock (the fake's summary ran from 1,000 to 251,000 ms),
    # not the time since the turn began.
    assert row["duration_ms"] == 250_000


# ── HARNESS SELF-COMPACTION RECORD, RULE OFF ───────────────────────────────


def test_harness_self_compaction_record_when_rule_off(tmp_path: Path) -> None:
    """With the rule off the live record carries ``line: null`` -- the key is
    PRESENT (a meaningful "off" state), never absent."""
    runner = _make_runner(tmp_path, compact_line=None)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(250000))
    client.compactions_per_send = [1]
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    rows = _compaction_rows(live_path)
    assert len(rows) == 1, f"expected one harness compaction record, got {rows}"
    row = rows[0]
    assert row["who"] == "harness"
    assert "line" in row and row["line"] is None
    assert row["status"] == "done"
    assert row["size_before"] == 250_000
    assert row["duration_ms"] == 250_000


# ── THE RECORD LANDS AFTER THE TURN, NOT BEFORE THE PROMPT ─────────────────


def test_harness_self_compaction_record_written_after_it_is_over(
    tmp_path: Path,
) -> None:
    """The record is written when the compaction is over (after the turn's
    wait), so its epoch-ms ``ts`` is never earlier than the ``phase.start``
    the drive opened with."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(50000))
    client.compactions_per_send = [1]
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    records = _records(live_path)
    compaction = [r for r in records if r.get("kind") == "compaction"]
    phase_start = [r for r in records if r.get("kind") == "phase.start"]
    assert len(compaction) == 1, f"expected one compaction record, got {compaction}"
    assert phase_start, f"expected a phase.start record, got {records}"
    assert isinstance(compaction[0]["ts"], int)
    assert isinstance(phase_start[0]["ts"], int)
    assert compaction[0]["ts"] >= phase_start[0]["ts"]


def test_each_one_is_recorded_once_across_drives(tmp_path: Path) -> None:
    """The next drive of the same session doesn't write the first one's again,
    and the one OpenDyno asked for is never written as the harness's."""
    runner = _make_runner(tmp_path, compact_line=70)
    client = _FakeServeClient()
    client._messages.append(_assistant_with_tokens(200_000))  # over: we compact
    client.compactions_per_send = [1, 0]
    # Every finished assistant message carries its token counts in 2.7.0; the
    # second drive reads the first drive's response, so keep its size below the
    # line (5000 < 70% of 262144) and only the pre-seeded 200_000 turn compacts.
    client.assistant_terminal_script = [
        {"tokens": {"total": 5_000}},
        {"tokens": {"total": 5_000}},
    ]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _metrics(2, 10, 5),
        _metrics(2, 10, 5),
        _metrics(4, 20, 10),
    ]

    _drive(runner, client, tmp_path)
    _stats, live_path = _drive(runner, client, tmp_path, phase="feedback-2")

    rows = _compaction_rows(live_path)
    assert [r["who"] for r in rows] == ["opendyno", "harness"]


# ── PHASE PLAN / phase_total ───────────────────────────────────────────────


def test_backgammon_phase_total_is_fourteen() -> None:
    """The backgammon phase plan declares 14 phases (the number phase.start
    reports as ``phase_total``)."""
    pack = PromptPack(TASK_DIR / "prompts")
    assert len(pack.phases()) == 14


def test_phase_start_carries_phase_total(tmp_path: Path) -> None:
    """``phase.start`` names the whole number of phases in the run's plan."""
    runner = _make_runner(tmp_path)
    runner._phase_total = 14
    client = _FakeServeClient()
    _script_clean_drive(client)

    stats, live_path = _drive(runner, client, tmp_path)

    assert stats.exit_code == 0
    phase_start = [r for r in _records(live_path) if r.get("kind") == "phase.start"]
    assert phase_start, "expected a phase.start record on the live stream"
    assert phase_start[0]["phase_total"] == 14
    assert phase_start[0]["context_window"] == 262_144

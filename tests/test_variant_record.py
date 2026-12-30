"""The per-cell variant record (harness/adapters/challenge/variant_record.py)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from harness.adapters.challenge.variant_record import (
    VARIANT_RECORD_FILENAME,
    VariantRecordMixin,
    compaction_timestamps,
    first_prompt_tokens,
    read_variant_route,
    tool_calls_by_name,
)
from harness.adapters.docker_worker import LOOP_KILL_MARKER_DIRNAME, BakedPlugin
from harness.variant_hooks import (
    ENV_VARIANT_COST_CMD,
    ENV_VARIANT_READY_CMD,
    VariantNotReady,
)


def _create_schema(conn: sqlite3.Connection) -> None:
    """The 2.7.0 session DB tables these readers touch."""
    conn.execute(
        "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, "
        "type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, "
        "data TEXT)"
    )
    conn.execute(
        "CREATE TABLE session_part (message_id TEXT, session_id TEXT, "
        "ordinal INTEGER, type TEXT, call_id TEXT, time_created INTEGER, "
        "time_updated INTEGER, data TEXT)"
    )


def _session_db(
    run_dir: Path, messages: list[tuple[str, dict]], parts: list[dict]
) -> Path:
    db = run_dir / "session-db" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        _create_schema(conn)
        for i, (mtype, data) in enumerate(messages):
            conn.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"msg_{i}",
                    "ses_1",
                    mtype,
                    i,
                    100 + i,
                    100 + i,
                    json.dumps(data),
                ),
            )
        for i, data in enumerate(parts):
            conn.execute(
                "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "msg_1",
                    "ses_1",
                    i,
                    data.get("type", ""),
                    data.get("call_id"),
                    100 + i,
                    100 + i,
                    json.dumps(data),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db


MESSAGES = [
    ("user", {"time": "2026-09-03T00:00:00Z", "text": "hi"}),
    (
        "assistant",
        {
            "tokens": {
                "input": 0,
                "output": 0,
                "reasoning": 0,
                "cache": {"read": 0, "write": 0},
            }
        },
    ),
    (
        "assistant",
        {
            "tokens": {
                "input": 120,
                "output": 20,
                "reasoning": 5,
                "cache": {"read": 9000, "write": 30},
            }
        },
    ),
    (
        "assistant",
        {
            "tokens": {
                "input": 999,
                "output": 1,
                "reasoning": 0,
                "cache": {"read": 99999, "write": 0},
            }
        },
    ),
]
PARTS = [
    {"type": "text", "text": "hi"},
    {"type": "tool", "id": "t1", "call_id": "c1", "name": "shell", "executed": True},
    {
        "type": "tool",
        "id": "t2",
        "call_id": "c2",
        "name": "websearch",
        "executed": True,
    },
    {"type": "tool", "id": "t3", "call_id": "c3", "name": "shell", "executed": True},
]


def test_the_first_prompt_is_the_first_request_that_reported_tokens(
    tmp_path: Path,
) -> None:
    db = _session_db(tmp_path, MESSAGES, PARTS)
    assert first_prompt_tokens(db) == 120 + 9000 + 30


def test_tool_calls_are_counted_by_name(tmp_path: Path) -> None:
    db = _session_db(tmp_path, MESSAGES, PARTS)
    assert tool_calls_by_name(db) == {"shell": 2, "websearch": 1}


def test_a_missing_session_db_reads_as_unknown_not_zero(tmp_path: Path) -> None:
    db = tmp_path / "session-db" / "opencode.db"
    assert first_prompt_tokens(db) is None
    assert tool_calls_by_name(db) is None
    assert compaction_timestamps(db) is None


def test_the_sidecar_traffic_count_is_read_from_the_marker_dir(tmp_path: Path) -> None:
    assert read_variant_route(tmp_path) is None
    markers = tmp_path / LOOP_KILL_MARKER_DIRNAME
    markers.mkdir()
    (markers / "variant-route.json").write_text('{"requests": 4, "unreachable": 0}')
    assert read_variant_route(tmp_path) == {"requests": 4, "unreachable": 0}


class _Cell(VariantRecordMixin):
    def __init__(self, variant: str) -> None:
        self.variant = variant
        self.progress: list[str] = []
        self._progress = self.progress.append
        self._baked_plugin = BakedPlugin(
            entry="/opt/bench-plugin/dist/index.js",
            identity="@honcho-ai/opencode-honcho@0.2.1",
        )


@pytest.fixture
def counters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "counters.json"
    path.write_text('{"input_tokens": 1000, "output_tokens": 100}')
    monkeypatch.setenv(ENV_VARIANT_READY_CMD, "true")
    monkeypatch.setenv(ENV_VARIANT_COST_CMD, f"cat {path}")
    return path


def test_a_variant_b_cell_records_waits_cost_route_and_delivery(
    tmp_path: Path, counters: Path
) -> None:
    run_dir = tmp_path / "cell-0001"
    cell = _Cell("b")
    cell._variant_begin(run_label="cell-0001")
    # The cell runs: the plugin talks to its server, the server spends tokens.
    _session_db(run_dir, MESSAGES, PARTS)
    cell._variant_config = {"upstream": "http://host.docker.internal:8000"}
    (run_dir / LOOP_KILL_MARKER_DIRNAME).mkdir()
    (run_dir / LOOP_KILL_MARKER_DIRNAME / "variant-route.json").write_text(
        '{"requests": 7, "unreachable": 0, "answered": {"2xx": 7}}'
    )
    counters.write_text('{"input_tokens": 4000, "output_tokens": 350}')
    cell._variant_finish(run_label="cell-0001", run_dir=run_dir)

    record = json.loads((run_dir / VARIANT_RECORD_FILENAME).read_text())
    assert record["variant"] == "b"
    assert record["plugin"] == "@honcho-ai/opencode-honcho@0.2.1"
    assert record["variant_config"] == {"upstream": "http://host.docker.internal:8000"}
    assert record["first_prompt_tokens"] == 9150
    assert record["tool_calls"] == {"shell": 2, "websearch": 1}
    assert record["variant_route"]["requests"] == 7
    assert record["ready_before"]["ready"] is True
    assert record["ready_after"]["ready"] is True
    assert record["cost"] == {"counters": {"input_tokens": 3000, "output_tokens": 250}}
    assert any("step=variant-record" in line for line in cell.progress)


def test_a_variant_a_cell_records_delivery_only(tmp_path: Path, counters: Path) -> None:
    run_dir = tmp_path / "cell-0002"
    cell = _Cell("a")
    cell._variant_begin(run_label="cell-0002")
    _session_db(run_dir, MESSAGES, PARTS)
    cell._variant_finish(run_label="cell-0002", run_dir=run_dir)

    record = json.loads((run_dir / VARIANT_RECORD_FILENAME).read_text())
    assert record == {
        "variant": "a",
        "first_prompt_tokens": 9150,
        "tool_calls": {"shell": 2, "websearch": 1},
    }


def test_a_busy_variant_stops_the_cell_before_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_VARIANT_READY_CMD, "false")
    monkeypatch.setattr("harness.variant_hooks.READY_POLL_S", 0.0)
    monkeypatch.setenv("BENCH_VARIANT_READY_TIMEOUT_S", "0.01")
    with pytest.raises(VariantNotReady):
        _Cell("b")._variant_begin(run_label="busy")


def _two_session_db(run_dir: Path) -> Path:
    """One DB with the LEAD's session and a HELPER's, the helper first in time.

    The helper's first request (51 tokens) precedes the lead's (9150), so an
    unfiltered read would report the helper's figure as the cell's. Each session
    also has one completed compaction and one failed one: only the completed
    compaction is a receipt.
    """
    db = run_dir / "session-db" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        _create_schema(conn)
        messages = [
            (
                "ses_helper",
                "assistant",
                10,
                {
                    "tokens": {
                        "input": 50,
                        "output": 3,
                        "reasoning": 0,
                        "cache": {"read": 1, "write": 0},
                    }
                },
            ),
            (
                "ses_helper",
                "compaction",
                15,
                {"status": "completed", "reason": "auto", "summary": "s"},
            ),
            (
                "ses_helper",
                "compaction",
                16,
                {"status": "failed", "reason": "auto", "error": "killed"},
            ),
            (
                "ses_lead",
                "assistant",
                20,
                {
                    "tokens": {
                        "input": 120,
                        "output": 10,
                        "reasoning": 2,
                        "cache": {"read": 9000, "write": 30},
                    }
                },
            ),
            (
                "ses_lead",
                "compaction",
                30,
                {"status": "completed", "reason": "manual", "summary": "s"},
            ),
            (
                "ses_lead",
                "compaction",
                31,
                {"status": "failed", "reason": "manual", "error": "killed"},
            ),
        ]
        for i, (sid, mtype, ts, data) in enumerate(messages):
            conn.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"msg_{i}", sid, mtype, i, ts, ts, json.dumps(data)),
            )
        parts = [
            ("ses_helper", 10, {"type": "tool", "name": "shell", "call_id": "c1"}),
            ("ses_helper", 11, {"type": "tool", "name": "subagent", "call_id": "c2"}),
            ("ses_lead", 20, {"type": "tool", "name": "shell", "call_id": "c3"}),
            ("ses_lead", 21, {"type": "tool", "name": "read", "call_id": "c4"}),
        ]
        for i, (sid, ts, data) in enumerate(parts):
            conn.execute(
                "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "msg_0",
                    sid,
                    i,
                    data["type"],
                    data["call_id"],
                    ts,
                    ts,
                    json.dumps(data),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db


def test_per_session_queries_filter_to_the_lead(tmp_path: Path) -> None:
    """First prompt, tool calls and compactions read the lead's session only."""
    db = _two_session_db(tmp_path)

    assert first_prompt_tokens(db, session_id="ses_lead") == 9_150
    assert first_prompt_tokens(db, session_id="ses_helper") == 51
    # Omitted: the whole-DB default every other caller keeps.
    assert first_prompt_tokens(db) == 51

    assert tool_calls_by_name(db, session_id="ses_lead") == {"read": 1, "shell": 1}
    assert tool_calls_by_name(db, session_id="ses_helper") == {
        "shell": 1,
        "subagent": 1,
    }
    assert tool_calls_by_name(db) == {"read": 1, "shell": 2, "subagent": 1}

    # A helper's compaction is not the lead's; failed ones are never receipts.
    assert compaction_timestamps(db, session_id="ses_lead") == [30]
    assert compaction_timestamps(db, session_id="ses_helper") == [15]
    assert compaction_timestamps(db) == [15, 30]


def test_a_cell_records_the_leads_first_prompt_and_tools_not_a_helpers(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "cell-0003"
    cell = _Cell("a")
    cell._variant_begin(run_label="cell-0003")
    _two_session_db(run_dir)
    cell._variant_finish(run_label="cell-0003", run_dir=run_dir, session_id="ses_lead")

    record = json.loads((run_dir / VARIANT_RECORD_FILENAME).read_text())
    assert record == {
        "variant": "a",
        "first_prompt_tokens": 9_150,
        "tool_calls": {"read": 1, "shell": 1},
    }

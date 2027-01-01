"""The Hermes cost reader: Hermes's OWN state.db -> the same cost shape.

Hermes 1.1.2 keeps its authoritative usage ledger in
``hermes-home/state.db``'s ``session_model_usage`` table: one row per
``(session, model, provider, base_url, billing_mode, task)`` with the five
token counters and the API-call count. These tests pin the billing rule that
ledger is read with: all five kinds are DISJOINT (Hermes's ``reasoning_tokens``
is a subset of ``output_tokens``, so answers are the output remainder and
thinking is reported apart), every task row is billed and attributed to the
session that made it, the ``sessions`` roll-up is never also summed, a resumed
cell's ``hermes-baseline.json`` delta is subtracted, compactions come from the
live stream, and an exported cell with no state.db falls back to ``agent.log``
with its ``cache=``/``write=`` counters subtracted back out of the prompt.

The state.db and log fixtures are synthetic; every value above is asserted
exactly.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from run_cumulative.cost_from_hermes import (
    derive_cost_from_hermes,
    write_hermes_baseline,
)

from tests import cost_fixture

LEAD_SESSION = "local-lead"
HELPER_A = "20270101_005116_0a75e5"
HELPER_B = "20270101_005116_991894"
LEAD_MODEL = "cloud/big"
SMALL_MODEL = "box/small"
CLOUD_URL = "http://egress:4545/cloud/v1"
BOX_URL = "http://egress:4546/box/v1"


def _write_live(run_dir: Path, events: list[dict[str, Any]]) -> None:
    cost_fixture.write_live(run_dir, events)


def _cell_start(*, session_id: str = LEAD_SESSION) -> dict[str, Any]:
    return {
        "v": 1,
        "ts": 1_000,
        "kind": "cell.start",
        "session_id": session_id,
        "model": LEAD_MODEL,
    }


def _usage(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "session_id": LEAD_SESSION,
        "model": "big",
        "billing_provider": "custom",
        "billing_base_url": CLOUD_URL,
        "billing_mode": "",
        "task": "",
        "api_call_count": 1,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
    }
    row.update(over)
    return row


def _session(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": LEAD_SESSION,
        "model": "big",
        "parent_session_id": None,
        "source": "tool",
        "api_call_count": 1,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
    }
    row.update(over)
    return row


def _make_state_db(
    run_dir: Path,
    usage_rows: list[dict[str, Any]],
    session_rows: list[dict[str, Any]],
) -> Path:
    """A Hermes-shaped state.db with the two read tables and the fixture rows."""
    db = run_dir / "hermes-home" / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE sessions ("
        "id TEXT, model TEXT, parent_session_id TEXT, source TEXT, "
        "api_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
        "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
        "reasoning_tokens INTEGER)"
    )
    con.execute(
        "CREATE TABLE session_model_usage ("
        "session_id TEXT, model TEXT, billing_provider TEXT, "
        "billing_base_url TEXT, billing_mode TEXT, task TEXT, "
        "api_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
        "cache_read_tokens INTEGER, cache_write_tokens INTEGER, "
        "reasoning_tokens INTEGER, "
        "PRIMARY KEY (session_id, model, billing_provider, billing_base_url, "
        "billing_mode, task))"
    )
    for row in session_rows:
        con.execute(
            "INSERT INTO sessions (id, model, parent_session_id, source, "
            "api_call_count, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, reasoning_tokens) VALUES (:id, :model, "
            ":parent_session_id, :source, :api_call_count, :input_tokens, "
            ":output_tokens, :cache_read_tokens, :cache_write_tokens, "
            ":reasoning_tokens)",
            row,
        )
    for row in usage_rows:
        con.execute(
            "INSERT INTO session_model_usage (session_id, model, "
            "billing_provider, billing_base_url, billing_mode, task, "
            "api_call_count, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, reasoning_tokens) VALUES (:session_id, "
            ":model, :billing_provider, :billing_base_url, :billing_mode, "
            ":task, :api_call_count, :input_tokens, :output_tokens, "
            ":cache_read_tokens, :cache_write_tokens, :reasoning_tokens)",
            row,
        )
    con.commit()
    con.close()
    return db


def _aux_record(**over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "session_id": LEAD_SESSION,
        "task": "compression",
        "model": "big",
        "response_model": "big",
        "provider": "custom",
        "api_request_id": "aux-1",
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
    }
    record.update(over)
    return record


def _write_aux(
    run_dir: Path,
    records: list[dict[str, Any]],
    extra_lines: list[str] | None = None,
) -> None:
    lines = [json.dumps(record) for record in records]
    if extra_lines:
        lines.extend(extra_lines)
    (run_dir / "aux-usage.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _total(run_dir: Path) -> dict[str, Any]:
    record = derive_cost_from_hermes(run_dir)
    return record["phases"]["total"]


def test_state_db_bills_all_five_disjoint_kinds_tasks_and_helpers(
    tmp_path: Path,
) -> None:
    """state.db is the bill: disjoint kinds, every task row, helpers, one compaction."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(
        run_dir,
        [
            _cell_start(),
            {"v": 1, "ts": 5_000, "kind": "compaction", "phase_index": 0},
            {"v": 1, "ts": 61_000, "kind": "cell.end"},
        ],
    )
    # Lead main loop (100 output of which 40 is reasoning -> 60 answers + 40
    # thinking), one helper, and the lead's background_review aux task.
    _make_state_db(
        run_dir,
        usage_rows=[
            _usage(
                api_call_count=3,
                input_tokens=10_000,
                output_tokens=100,
                cache_read_tokens=4_000,
                cache_write_tokens=500,
                reasoning_tokens=40,
            ),
            _usage(
                session_id=HELPER_A,
                model="small",
                billing_provider="box",
                billing_base_url=BOX_URL,
                api_call_count=2,
                input_tokens=1_000,
                output_tokens=200,
                cache_write_tokens=100,
            ),
            _usage(
                task="background_review",
                api_call_count=1,
                input_tokens=500,
                output_tokens=50,
                reasoning_tokens=10,
            ),
        ],
        # The sessions roll-up repeats the same spend; it must NOT be summed too.
        session_rows=[
            _session(
                api_call_count=4,
                input_tokens=10_500,
                output_tokens=150,
                cache_read_tokens=4_000,
                cache_write_tokens=500,
                reasoning_tokens=50,
            ),
            _session(
                id=HELPER_A,
                model="small",
                parent_session_id=LEAD_SESSION,
                source="subagent",
                api_call_count=2,
                input_tokens=1_000,
                output_tokens=200,
                cache_write_tokens=100,
            ),
        ],
    )

    total = _total(run_dir)
    assert total["input_tokens"] == 11_500
    # Answers are output minus reasoning; thinking is carried apart (50).
    assert total["output_tokens"] == 300
    assert total["reasoning_tokens"] == 50
    assert total["cache_read_tokens"] == 4_000
    assert total["cache_write_tokens"] == 600
    assert total["turns"] == 6
    assert total["compactions"] == 1

    assert set(total["agents"]) == {"lead", f"helper:{HELPER_A}"}
    assert total["agents"]["lead"]["turns"] == 4
    assert total["agents"]["lead"]["input_tokens"] == 10_500
    assert total["agents"]["lead"]["output_tokens"] == 100
    assert total["agents"]["lead"]["reasoning_tokens"] == 50
    assert total["agents"][f"helper:{HELPER_A}"]["turns"] == 2

    # Models are qualified so _priced can find the cards; the aux review row is
    # the lead's model.
    assert set(total["models"]) == {LEAD_MODEL, SMALL_MODEL}
    assert total["models"][LEAD_MODEL]["turns"] == 4
    assert total["models"][LEAD_MODEL]["output_tokens"] == 100
    assert total["models"][LEAD_MODEL]["reasoning_tokens"] == 50
    assert total["models"][SMALL_MODEL]["turns"] == 2


def test_baseline_delta_charges_only_resumed_work(tmp_path: Path) -> None:
    """hermes-baseline.json subtracts by PK; a zero-delta row is dropped."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    db = _make_state_db(
        run_dir,
        usage_rows=[
            _usage(
                api_call_count=2,
                input_tokens=4_000,
                output_tokens=80,
                cache_read_tokens=1_000,
                cache_write_tokens=100,
                reasoning_tokens=20,
            ),
            _usage(
                session_id=HELPER_A,
                model="small",
                billing_provider="box",
                billing_base_url=BOX_URL,
                api_call_count=1,
                input_tokens=500,
                output_tokens=50,
            ),
            _usage(task="title_generation", input_tokens=100, output_tokens=10),
        ],
        session_rows=[],
    )
    baseline = run_dir / "hermes-baseline.json"
    write_hermes_baseline(db, baseline)
    assert len(json.loads(baseline.read_text(encoding="utf-8"))) == 2 + 1

    # The resumed work grows two rows and leaves title_generation untouched; a
    # new helper session starts after the resume.
    con = sqlite3.connect(db)
    con.execute(
        "UPDATE session_model_usage SET api_call_count = 4, input_tokens = 7_000, "
        "output_tokens = 140, cache_read_tokens = 2_000, "
        "cache_write_tokens = 300, reasoning_tokens = 60 "
        "WHERE session_id = ? AND task = ''",
        (LEAD_SESSION,),
    )
    con.execute(
        "UPDATE session_model_usage SET api_call_count = 3, input_tokens = 1_200, "
        "output_tokens = 150 WHERE session_id = ? AND task = ''",
        (HELPER_A,),
    )
    con.execute(
        "INSERT INTO session_model_usage (session_id, model, billing_provider, "
        "billing_base_url, billing_mode, task, api_call_count, input_tokens, "
        "output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens) "
        "VALUES (?, 'small', 'box', ?, '', '', 1, 300, 30, 0, 0, 0)",
        (HELPER_B, BOX_URL),
    )
    con.commit()
    con.close()

    total = _total(run_dir)
    # Lead delta: 7,000-4,000 fresh, and answers 80-60 = 20 (final output 140
    # minus 60 reasoning = 80; baseline 80 minus 20 = 60); helper A's 700 fresh
    # and 100 output; new helper B's 300 fresh and 30 output.
    assert total["input_tokens"] == 3_000 + 700 + 300
    assert total["output_tokens"] == 20 + 100 + 30
    assert total["reasoning_tokens"] == 60 - 20
    assert total["cache_read_tokens"] == 1_000
    assert total["cache_write_tokens"] == 200
    assert total["turns"] == 2 + 2 + 1
    assert total["compactions"] == 0

    # title_generation's delta is nothing: dropped, so the lead holds only the
    # main loop's two resumed turns.
    assert set(total["agents"]) == {"lead", f"helper:{HELPER_A}", f"helper:{HELPER_B}"}
    assert total["agents"]["lead"]["turns"] == 2
    assert set(total["models"]) == {LEAD_MODEL, SMALL_MODEL}
    assert total["models"][LEAD_MODEL]["turns"] == 2
    assert total["models"][SMALL_MODEL]["turns"] == 3


def test_agent_log_fallback_splits_cache_and_write_out_of_the_prompt(
    tmp_path: Path,
) -> None:
    """No state.db: the log's whole-prompt in= is split into fresh/cached/writes."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    log = run_dir / "hermes-home" / "logs" / "agent.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        (
            "2027-01-01 10:23:16,118 INFO [local-lead] "
            "agent.conversation_loop: API call #1: model=big provider=custom "
            "in=40940 out=100 total=41040 latency=0.0s "
            "cache=23833/40940 (58%) write=500 id=chatcmpl-1"
        ),
        (
            "2027-01-01 10:23:16,212 INFO [20270101_005116_0a75e5] "
            "agent.conversation_loop: API call #1: model=small provider=box "
            "in=1000 out=100 total=1100 latency=4.0s id=c2"
        ),
    ]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    total = _total(run_dir)
    assert total["input_tokens"] == (40_940 - 23_833 - 500) + 1_000
    assert total["cache_read_tokens"] == 23_833
    assert total["cache_write_tokens"] == 500
    assert total["output_tokens"] == 100 + 100
    assert total["reasoning_tokens"] == 0
    assert total["turns"] == 2
    assert total["compactions"] == 0
    assert set(total["agents"]) == {"lead", f"helper:{HELPER_A}"}
    assert set(total["models"]) == {LEAD_MODEL, SMALL_MODEL}


def test_no_state_db_and_no_log_invents_no_bill(tmp_path: Path) -> None:
    """No usage source -> absent, never zero."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    record = derive_cost_from_hermes(run_dir)
    assert record["phases"] == {}
    assert record["paused_seconds"] == 0.0


def test_aux_usage_bills_compression_dedupes_state_db_and_skips_moa(
    tmp_path: Path,
) -> None:
    """aux-usage.jsonl adds the clean-up summary; state.db tasks are deduped."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    _make_state_db(
        run_dir,
        usage_rows=[
            _usage(
                api_call_count=1,
                input_tokens=10_000,
                output_tokens=100,
                reasoning_tokens=40,
            ),
            _usage(task="title_generation", input_tokens=100, output_tokens=10),
        ],
        session_rows=[],
    )
    _write_aux(
        run_dir,
        [
            # The clean-up summary: an aux call Hermes never writes to state.db.
            # Its output is ALREADY disjoint (90 answers + 30 reasoning), so it
            # is billed as-is, one turn per record.
            _aux_record(
                input_tokens=7_000,
                output_tokens=90,
                reasoning_tokens=30,
                cache_read_tokens=1_000,
                cache_write_tokens=200,
            ),
            # title_generation IS in state.db for the same lead model: skipped.
            _aux_record(task="title_generation", input_tokens=999, output_tokens=99),
            # MoA roles are not per-call aux spend: excluded.
            _aux_record(task="moa_reference", input_tokens=888, output_tokens=88),
            _aux_record(task="moa_aggregator", input_tokens=777, output_tokens=77),
            # A helper's aux call names its real provider, so it is qualified
            # and attributed to the helper session.
            _aux_record(
                session_id=HELPER_A,
                model="small",
                response_model="small",
                provider="box",
                input_tokens=500,
                output_tokens=50,
            ),
        ],
        # A blank line and a malformed line are tolerated, never raised.
        extra_lines=["", "{not json"],
    )

    total = _total(run_dir)
    # state.db: 10,000 + 100 fresh; aux: 7,000 lead + 500 helper.
    assert total["input_tokens"] == 10_000 + 100 + 7_000 + 500
    # state.db answers: 100 - 40 = 60, plus title_generation's 10; aux output
    # is already disjoint: 90 lead + 50 helper.
    assert total["output_tokens"] == 60 + 10 + 90 + 50
    assert total["reasoning_tokens"] == 40 + 30
    assert total["cache_read_tokens"] == 1_000
    assert total["cache_write_tokens"] == 200
    assert total["turns"] == 1 + 1 + 1 + 1
    assert total["compactions"] == 0

    assert set(total["agents"]) == {"lead", f"helper:{HELPER_A}"}
    assert total["agents"]["lead"]["turns"] == 3
    assert total["agents"]["lead"]["input_tokens"] == 10_000 + 100 + 7_000
    assert total["agents"]["lead"]["output_tokens"] == 60 + 10 + 90
    assert total["agents"]["lead"]["reasoning_tokens"] == 40 + 30
    assert total["agents"][f"helper:{HELPER_A}"]["turns"] == 1
    assert total["agents"][f"helper:{HELPER_A}"]["input_tokens"] == 500

    assert set(total["models"]) == {LEAD_MODEL, SMALL_MODEL}
    assert total["models"][LEAD_MODEL]["turns"] == 3
    assert total["models"][LEAD_MODEL]["input_tokens"] == 10_000 + 100 + 7_000
    assert total["models"][SMALL_MODEL]["turns"] == 1
    assert total["models"][SMALL_MODEL]["input_tokens"] == 500


def test_aux_usage_is_absorbed_on_the_agent_log_fallback_path(
    tmp_path: Path,
) -> None:
    """aux-usage.jsonl is independent of state.db: always folded into the bill."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    log = run_dir / "hermes-home" / "logs" / "agent.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        "2027-01-01 10:23:16,118 INFO [local-lead] "
        "agent.conversation_loop: API call #1: model=big provider=custom "
        "in=1000 out=100 total=1100 latency=0.0s id=c1\n",
        encoding="utf-8",
    )
    _write_aux(
        run_dir,
        [
            _aux_record(
                input_tokens=3_000,
                output_tokens=60,
                reasoning_tokens=20,
                cache_read_tokens=400,
            ),
        ],
    )

    total = _total(run_dir)
    assert total["input_tokens"] == 1_000 + 3_000
    assert total["output_tokens"] == 100 + 60
    assert total["reasoning_tokens"] == 20
    assert total["cache_read_tokens"] == 400
    assert total["turns"] == 2
    assert total["agents"]["lead"]["turns"] == 2
    assert total["agents"]["lead"]["input_tokens"] == 4_000
    assert set(total["models"]) == {LEAD_MODEL}
    assert total["models"][LEAD_MODEL]["turns"] == 2


def test_aux_usage_is_not_baseline_subtracted_on_resume(tmp_path: Path) -> None:
    """aux-usage.jsonl is per-cell: resumed work absorbs it in FULL, no baseline."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_live(run_dir, [_cell_start(), {"v": 1, "ts": 61_000, "kind": "cell.end"}])
    # PRE-resume state.db: the lead's main loop has already done 3 calls.
    db = _make_state_db(
        run_dir,
        usage_rows=[
            _usage(
                api_call_count=3,
                input_tokens=300,
                output_tokens=30,
                reasoning_tokens=6,
            ),
        ],
        session_rows=[],
    )
    write_hermes_baseline(db, run_dir / "hermes-baseline.json")

    # POST-resume state.db: the SAME row grew to 5 calls / 500 in / 50 out.
    con = sqlite3.connect(db)
    con.execute(
        "UPDATE session_model_usage SET api_call_count = 5, input_tokens = 500, "
        "output_tokens = 50, reasoning_tokens = 10 "
        "WHERE session_id = ? AND task = ''",
        (LEAD_SESSION,),
    )
    con.commit()
    con.close()

    # The cell's own aux spend: per-cell, never restored on resume, so there is
    # nothing to subtract — it is added in full alongside the state.db delta.
    _write_aux(
        run_dir,
        [
            _aux_record(
                task="compression",
                input_tokens=100,
                output_tokens=30,
                cache_read_tokens=900,
                reasoning_tokens=10,
            ),
        ],
    )

    total = _total(run_dir)
    # state.db delta only: 2 calls; 500-300 in; answers (50-10)-(30-6)=16;
    # reasoning 10-6=4; no cache. aux in FULL: 1 call; 100 in; 30 answers; 10
    # reasoning; 900 cache read.
    assert total["turns"] == (5 - 3) + 1
    assert total["input_tokens"] == (500 - 300) + 100
    assert total["output_tokens"] == (50 - 10) - (30 - 6) + 30
    assert total["reasoning_tokens"] == (10 - 6) + 10
    assert total["cache_read_tokens"] == 900
    assert total["cache_write_tokens"] == 0
    assert total["compactions"] == 0

    assert set(total["agents"]) == {"lead"}
    assert total["agents"]["lead"]["turns"] == (5 - 3) + 1
    assert total["agents"]["lead"]["input_tokens"] == (500 - 300) + 100
    assert total["agents"]["lead"]["output_tokens"] == 46
    assert total["agents"]["lead"]["reasoning_tokens"] == 14
    assert total["agents"]["lead"]["cache_read_tokens"] == 900
    assert set(total["models"]) == {LEAD_MODEL}
    assert total["models"][LEAD_MODEL]["turns"] == (5 - 3) + 1
    assert total["models"][LEAD_MODEL]["cache_read_tokens"] == 900

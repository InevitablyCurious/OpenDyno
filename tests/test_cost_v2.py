"""The v2 cost record's WIRE contract: identity, measured wall, price, nulls.

WHY A THIRD COST FILE. ``test_cost_record.py`` follows a cell through the
writer's endings (the artifact always lands, absent never becomes zero) and
``test_cost_labels.py`` pins the derivation's phase arithmetic (labels decide,
build + troubleshooting recombine into the roll-ups). Both predate SCHEMA 2 and
say nothing about the fields v2 added: ``schema_version``, ``system_epoch``,
``price`` / ``cost_usd``, and the twice-measured wall. A ledger consumer reads
those, so each invariant gets its own test here rather than a wider assertion in
a file about something else.

THE ONE AXIS. ``measured_wall_seconds`` is the clock MINUS operator pauses, and
the compaction positions are offsets on THAT axis, not on the raw clock. A
position that kept the pause would point at a different moment than the phase
walls it is plotted beside, so :func:`test_compaction_positions_on_measured_axis`
measures a cell with a known 10s hold: a raw offset would read 29.0s and the
contract is 19.0s.

NULL IS NOT ZERO. A model whose price nobody gave has no dollars and an unrecorded
field has no value; both are ``None``. ``0`` would read as "priced at nothing" / "measured as
nothing" in every aggregate, which is a measurement nobody took.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

from tests import cost_fixture
from tests._model_card import make_card

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from run_cumulative import runner as runner_mod
from run_cumulative.cost_from_disk import derive_cost_from_disk, derive_cost_meta

#: A model served on this machine.
LOCAL_MODEL = "local-llm-proxy/qwen3.6-35b-a3b-bench"
#: Phase 4 of the real plan — the first layer. The index is the label's.
LAYER_INDEX = 4
LAYER_PHASE = "Layer 1 — board and controls"


def test_compaction_positions_on_measured_axis(tmp_path: Path) -> None:
    """A compaction lands inside its phase ON THE PAUSE-EXCLUDED AXIS.

    The stream holds one 10s pause (3000 → 13000) and the compaction happens at
    30000, i.e. 29s after ``cell.start`` on the raw clock. On the measured axis
    that is 19s — the hold is time the cell did not spend working, so subtracting
    it is what lets a position be compared with the phase walls, which are net of
    the same holds. The record also carries the cell's identity and both walls,
    because a reader needs them to know WHICH instrument and model produced it.
    """
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    cost_fixture.write_live(
        run_dir,
        [
            {"v": 1, "ts": 1_000, "kind": "cell.start", "model": LOCAL_MODEL},
            {
                "v": 1,
                "ts": 2_000,
                "kind": "phase.start",
                "phase_index": LAYER_INDEX,
                "phase_name": LAYER_PHASE,
                "phase_kind": "build",
                "phase_layer": 1,
            },
            {"v": 1, "ts": 3_000, "kind": "pause.start"},
            {"v": 1, "ts": 13_000, "kind": "pause.end"},
            {
                "v": 1,
                "ts": 30_000,
                "kind": "compaction",
                "phase_index": LAYER_INDEX,
                "phase_name": LAYER_PHASE,
                "phase_kind": "build",
            },
            {
                "v": 1,
                "ts": 160_000,
                "kind": "cell.end",
                "terminal_reason": "stopped",
            },
        ],
    )

    meta = derive_cost_meta(run_dir)
    assert meta["compactions"]["count"] == 1
    (position,) = meta["compactions"]["positions"]
    assert position["phase_index"] == LAYER_INDEX
    assert position["phase_kind"] == "build"
    assert position["ts"] == 30_000
    # (30000 - 1000 - 10000) / 1000: the 10s hold is removed from the axis.
    assert position["measured_offset_s"] == 19.0

    # The clock ran 159s; the cell worked 149s of it.
    assert meta["cell_wall_seconds"] == 159.0
    assert meta["measured_wall_seconds"] == 149.0

    # Identity is read off the record that published it, never inferred.
    assert meta["model"] == LOCAL_MODEL
    assert meta["provider"] == "local-llm-proxy"
    assert meta["terminal_reason"] == "stopped"


def test_the_price_is_the_cards_and_not_known_is_none(tmp_path: Path) -> None:
    """The record states the price it was worked out with, so a price that changes
    later never rewrites it. A card without one leaves both ``None``."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    cost_fixture.write_live(
        run_dir,
        [
            {"v": 1, "ts": 1_000, "kind": "cell.start", "model": LOCAL_MODEL},
            {
                "v": 1,
                "ts": 61_000,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
            },
        ],
    )

    def record(card: Any) -> dict[str, Any]:
        return runner_mod._cost_record(
            outcome="passed",
            run_dir=run_dir,
            void={"is_void": False, "reason": None},
            card=card,
        )

    unknown = record(make_card(LOCAL_MODEL))
    assert unknown["cost_usd"] is None
    assert set(unknown["price"].values()) == {None}
    assert unknown["schema_version"] == 2
    assert unknown["system_epoch"] == "2026-11-08"
    assert unknown["provider"] == "local-llm-proxy"
    priced = record(make_card(LOCAL_MODEL, price={"in": 3, "out": 15}))
    assert priced["price"] == {
        "in": 3.0,
        "out": 15.0,
        "cache_read": None,
        "cache_write": None,
    }


def test_every_bucket_costs_what_its_models_cost_together() -> None:
    """One model without a known price leaves the bucket's cost open: a total that
    quietly left a model out would read as cheaper than it was."""
    card = make_card(LOCAL_MODEL, price={"in": 1, "out": 10, "cache_read": 0.1})
    lead = {
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "reasoning_tokens": 100_000,
        "cache_read_tokens": 10_000_000,
        "cache_write_tokens": 0,
        "turns": 3,
    }
    known = {"turns": 3, "models": {LOCAL_MODEL: lead}}
    other = {"turns": 4, "models": {LOCAL_MODEL: lead, "somewhere/else": lead}}
    untouched = {"wall_seconds": 5.0}
    phases = runner_mod._priced(
        {
            "build": known,
            "troubleshooting": untouched,
            "total": other,
            "by_phase": {"1": {"name": "Rules", "build": known}},
        },
        card,
    )
    assert phases["build"]["cost_usd"] == pytest.approx(1 + 2 + 1)
    assert phases["build"]["models"][LOCAL_MODEL]["price"]["in"] == 1.0
    assert phases["build"]["turns"] == 3
    assert phases["troubleshooting"] == untouched
    assert phases["total"]["cost_usd"] is None
    assert phases["total"]["models"][LOCAL_MODEL]["cost_usd"] == pytest.approx(4)
    assert phases["total"]["models"]["somewhere/else"]["cost_usd"] is None
    assert phases["by_phase"]["1"]["name"] == "Rules"
    assert phases["by_phase"]["1"]["build"]["cost_usd"] == pytest.approx(4)
    free = make_card(LOCAL_MODEL, price={"in": 0, "out": 0})
    assert runner_mod._priced({"total": known}, free)["total"]["cost_usd"] == 0


def test_a_v2_record_always_carries_all_fourteen_keys(tmp_path: Path) -> None:
    """The v2 shape is FIXED: every key is present even when its value is null.

    A missing key means "not observed" to one reader and "this schema has no such
    field" to another; the schema version is what tells them apart, so a v2
    record states its nulls instead of relying on absence.
    """
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    record = runner_mod._cost_record(
        outcome="crashed",
        run_dir=run_dir,
        void={"is_void": True, "reason": "crashed"},
        card=None,
    )
    assert set(record) == {
        "schema_version",
        "system_epoch",
        "model",
        "provider",
        "outcome",
        "terminal_reason",
        "void",
        "cell_wall_seconds",
        "measured_wall_seconds",
        "paused_seconds",
        "price",
        "cost_usd",
        "phases",
        "compactions",
    }


def test_unknown_values_are_null_not_zero(tmp_path: Path) -> None:
    """A field the stream never recorded is ``None``; only a count is really 0.

    Empty cell dir: no model, provider, terminal reason, wall or pause was
    observed, and a local cell has no dollars. Each of those is ``None`` — a
    ``0`` would be indistinguishable from "measured as zero" in every aggregate.
    ``compactions.count`` is the one genuine zero: no compaction record exists.
    """
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()

    record = runner_mod._cost_record(
        outcome="crashed",
        run_dir=run_dir,
        void={"is_void": True, "reason": "crashed"},
        card=None,
    )
    assert record["model"] is None
    assert record["provider"] is None
    assert record["terminal_reason"] is None
    assert record["cell_wall_seconds"] is None
    assert record["measured_wall_seconds"] is None
    assert record["paused_seconds"] is None
    assert record["price"] is None
    assert record["cost_usd"] is None
    assert record["phases"] == {}
    assert record["compactions"] == {"count": 0, "positions": []}


def test_cost_meta_without_compaction_event_still_parses(tmp_path: Path) -> None:
    """A stream with no ``compaction`` record parses: the writer never needs one.

    The event was added with the v2 record, and the stream is appended while a
    cell runs, so an existing ``live.jsonl`` may simply contain none — a cell
    that never compacted, or a tail cut before the first one. Neither reader may
    depend on the event: both must produce their full shape, with the compaction
    list empty and the phases still derived.
    """
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    cost_fixture.write_live(
        run_dir,
        [
            {"v": 1, "ts": 1_000, "kind": "cell.start", "model": LOCAL_MODEL},
            {
                "v": 1,
                "ts": 2_000,
                "kind": "phase.start",
                "phase_index": LAYER_INDEX,
                "phase_name": LAYER_PHASE,
                "phase_kind": "build",
                "phase_layer": 1,
            },
            {
                "v": 1,
                "ts": 20_000,
                "kind": "attempt.end",
                "attempt": 1,
                "phase_index": LAYER_INDEX,
                "phase_name": LAYER_PHASE,
                "phase_kind": "build",
                "phase_layer": 1,
            },
            {
                "v": 1,
                "ts": 160_000,
                "kind": "cell.end",
                "terminal_reason": "stopped",
            },
        ],
    )

    meta = derive_cost_meta(run_dir)
    assert meta["compactions"] == {"count": 0, "positions": []}
    # The rest of the record is unaffected: identity and walls still resolve.
    assert meta["model"] == LOCAL_MODEL
    assert meta["cell_wall_seconds"] == 159.0

    derived = derive_cost_from_disk(run_dir)
    phases: dict[str, Any] = derived["phases"]
    assert str(LAYER_INDEX) in phases["by_phase"]
    # No session DB and no grade, so wall is the only thing observed — the
    # phase's two spans fold into its build, net of the (empty) pause booking.
    assert phases["by_phase"][str(LAYER_INDEX)]["build"]["wall_seconds"] == 158.0


# ── HELPERS: THE LEAD'S COUNTERS vs THE HELPERS' AGGREGATE ───────────────────
#
# A cell with helpers has the lead's session and each helper's in the same DB.
# The run's TOKEN sums stay across every session (helpers are billed into the
# total — "cost" keeps its meaning), while turns, context peak and compactions
# are the LEAD's alone and the helpers' aggregate is given apart under
# ``helpers``.

LEAD_SESSION = "ses_lead"
HELPER_SESSION = "ses_helper"
SPLIT_BASE_MS = 1_795_000_000_000
SPLIT_PHASE_INDEX = 1
SPLIT_PHASE_NAME = "Backend 1 — engine"


def _write_split_cell(
    run_dir: Path, *, lead_session_id: str | None = LEAD_SESSION
) -> None:
    """One phase with three lead messages and three helper messages.

    Lead: turn (435), compaction (106), turn (870) — peak 870, 2 turns,
    1 compaction. Helper: turn (2_175), compaction (154), turn (3_040); a size
    is the sum of all five kinds of tokens.
    """
    base = SPLIT_BASE_MS
    messages = [
        {
            "time_created": base + 10_000,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "tokens": cost_fixture.tokens(
                input_=100, output=20, reasoning=5, cache_read=300, cache_write=10
            ),
        },
        {
            "time_created": base + 20_000,
            "mode": "compaction",
            "summary": True,
            "session_id": LEAD_SESSION,
            "tokens": cost_fixture.tokens(
                input_=40, output=10, reasoning=2, cache_read=50, cache_write=4
            ),
        },
        {
            "time_created": base + 30_000,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "tokens": cost_fixture.tokens(
                input_=200, output=40, reasoning=10, cache_read=600, cache_write=20
            ),
        },
        {
            "time_created": base + 15_000,
            "mode": "build",
            "session_id": HELPER_SESSION,
            "tokens": cost_fixture.tokens(
                input_=500, output=100, reasoning=25, cache_read=1500, cache_write=50
            ),
        },
        {
            "time_created": base + 25_000,
            "mode": "compaction",
            "summary": True,
            "session_id": HELPER_SESSION,
            "tokens": cost_fixture.tokens(
                input_=60, output=15, reasoning=3, cache_read=70, cache_write=6
            ),
        },
        {
            "time_created": base + 35_000,
            "mode": "build",
            "session_id": HELPER_SESSION,
            "tokens": cost_fixture.tokens(
                input_=700, output=140, reasoning=30, cache_read=2100, cache_write=70
            ),
        },
    ]
    cost_fixture.write_session_db(run_dir, messages)
    cell_start: dict[str, Any] = {"v": 1, "ts": base, "kind": "cell.start"}
    if lead_session_id is not None:
        cell_start["session_id"] = lead_session_id
    cost_fixture.write_live(
        run_dir,
        [
            cell_start,
            cost_fixture.phase_start(
                SPLIT_PHASE_INDEX, SPLIT_PHASE_NAME, "build", base
            ),
            cost_fixture.attempt_end(
                1,
                SPLIT_PHASE_INDEX,
                SPLIT_PHASE_NAME,
                "build",
                base + 100_000,
                verdict="PASS",
            ),
            {
                "v": 1,
                "ts": base + 160_000,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
            },
        ],
    )
    cost_fixture.write_report(run_dir, 1, ["pass"])


def test_helpers_are_split_from_the_leads_turns_peak_and_compactions(
    tmp_path: Path,
) -> None:
    """Tokens stay whole-DB; turns, peak and compactions are the lead's alone."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_split_cell(run_dir)

    phases = derive_cost_from_disk(run_dir)["phases"]
    build = phases["by_phase"][str(SPLIT_PHASE_INDEX)]["build"]

    # TOKENS: whole-DB (lead + helper) — the original meaning is kept.
    assert build["input_tokens"] == 1_600
    assert build["output_tokens"] == 325
    assert build["reasoning_tokens"] == 75
    assert build["cache_read_tokens"] == 4_620
    assert build["cache_write_tokens"] == 160

    # LEAD-ONLY counters: the helper's turns and compaction are not the lead's,
    # and its 3_010-token request is not the lead's largest context.
    assert build["turns"] == 2
    assert build["compactions"] == 1
    assert build["context_peak"] == 870

    # THE HELPERS' AGGREGATE, given apart (tokens + turns).
    assert build["helpers"] == {
        "input_tokens": 1_260,
        "output_tokens": 255,
        "reasoning_tokens": 58,
        "cache_read_tokens": 3_670,
        "cache_write_tokens": 126,
        "turns": 2,
    }

    # The roll-ups fold the helpers' part the same way as the buckets.
    total = phases["total"]
    assert total["helpers"] == build["helpers"]
    assert total["turns"] == 2
    assert total["compactions"] == 1
    assert total["context_peak"] == 870
    assert total["input_tokens"] == 1_600


def test_a_legacy_cell_without_cell_start_session_reads_the_whole_db_as_lead(
    tmp_path: Path,
) -> None:
    """No ``cell.start.session_id``: degrade to whole-DB, never silently read zero."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_split_cell(run_dir, lead_session_id=None)

    build = derive_cost_from_disk(run_dir)["phases"]["by_phase"][
        str(SPLIT_PHASE_INDEX)
    ]["build"]
    # Every message is read as the lead (the pre-helpers meaning), not filtered
    # to an unknown id and not dropped.
    assert build["turns"] == 4
    assert build["compactions"] == 2
    assert build["context_peak"] == 3_040
    assert "helpers" not in build
    assert build["input_tokens"] == 1_600


def test_a_clean_up_with_nothing_to_sum_up_is_no_turn(tmp_path: Path) -> None:
    """2.7.0 writes "Nothing to compact yet" down as a failed compaction, though it
    never asked the model (trial 1798601854: 53 requests, 54 turns)."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_split_cell(run_dir, lead_session_id=LEAD_SESSION)

    def build() -> dict[str, Any]:
        phases = derive_cost_from_disk(run_dir)["phases"]["by_phase"]
        return phases[str(SPLIT_PHASE_INDEX)]["build"]

    before = build()
    conn = sqlite3.connect(run_dir / "session-db" / "opencode.db")
    stamp = conn.execute("SELECT max(time_created) FROM session_message").fetchone()[0]
    data = {
        "status": "failed",
        "reason": "manual",
        "error": {
            "type": "compaction.unavailable",
            "message": "Nothing to compact yet",
        },
    }
    conn.execute(
        "INSERT INTO session_message VALUES ('msg_none', ?, 'compaction', 99, ?, ?, ?)",
        (LEAD_SESSION, stamp, stamp, json.dumps(data)),
    )
    conn.commit()
    conn.close()
    assert build() == before


# ── PER-AGENT AND PER-MODEL SPLIT ────────────────────────────────────────────
#
# The flat token fields stay whole-DB, and the SAME requests are also split
# additively by agent (lead / helper:<session_id>) and by model. Neither view
# changes the flat sums or each other: the run total still counts every request
# exactly once. A model whose price is unknown (or local) carries price=null,
# never a zeroed row, and cost_usd is never emitted here.

SPLIT_LEAD_MODEL = "local-llm-proxy/lead-model"
MODEL_A = "z-ai/glm-5.2"
MODEL_B = "local-llm-proxy/qwen3.6-35b-a3b-bench"
PROVIDER_ONLY = "local-llm-proxy"


def _write_agent_model_cell(run_dir: Path) -> None:
    """One phase, build + troubleshooting, lead + helper, named models.

    Model identity is read from each message's 2.7.0 ``model`` dict as
    ``providerID/id`` (the legacy flat strings still resolve); a message that
    names none falls back to ``cell.start.model``.
    """
    base = SPLIT_BASE_MS
    messages = [
        {
            "time_created": base + 10_000,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "model": {"id": "glm-5.2", "providerID": "z-ai"},
            "tokens": cost_fixture.tokens(
                input_=100, output=20, reasoning=5, cache_read=300, cache_write=10
            ),
        },
        {
            "time_created": base + 15_000,
            "mode": "build",
            "session_id": HELPER_SESSION,
            "model": {
                "id": "qwen3.6-35b-a3b-bench",
                "providerID": "local-llm-proxy",
            },
            "tokens": cost_fixture.tokens(
                input_=500, output=100, reasoning=25, cache_read=1_500, cache_write=50
            ),
        },
        {
            "time_created": base + 20_000,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "tokens": cost_fixture.tokens(
                input_=40, output=10, reasoning=2, cache_read=50, cache_write=4
            ),
        },
        {
            "time_created": base + 110_000,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "model": {"id": "glm-5.2", "providerID": "z-ai"},
            "tokens": cost_fixture.tokens(
                input_=200, output=40, reasoning=10, cache_read=600, cache_write=20
            ),
        },
        {
            "time_created": base + 120_000,
            "mode": "build",
            "session_id": HELPER_SESSION,
            "providerID": PROVIDER_ONLY,
            "tokens": cost_fixture.tokens(
                input_=60, output=15, reasoning=3, cache_read=70, cache_write=6
            ),
        },
    ]
    cost_fixture.write_session_db(run_dir, messages)
    cost_fixture.write_live(
        run_dir,
        [
            {
                "v": 1,
                "ts": base,
                "kind": "cell.start",
                "session_id": LEAD_SESSION,
                "model": SPLIT_LEAD_MODEL,
            },
            cost_fixture.phase_start(
                SPLIT_PHASE_INDEX, SPLIT_PHASE_NAME, "build", base
            ),
            cost_fixture.attempt_end(
                1,
                SPLIT_PHASE_INDEX,
                SPLIT_PHASE_NAME,
                "build",
                base + 100_000,
                verdict="FAIL",
            ),
            cost_fixture.attempt_end(
                2,
                SPLIT_PHASE_INDEX,
                SPLIT_PHASE_NAME,
                "troubleshooting",
                base + 160_000,
                verdict="PASS",
            ),
            {
                "v": 1,
                "ts": base + 160_000,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
            },
        ],
    )
    cost_fixture.write_report(run_dir, 1, ["fail"])
    cost_fixture.write_report(run_dir, 2, ["pass"])


def test_agents_and_models_split_the_same_requests_additively(tmp_path: Path) -> None:
    """Per-agent and per-model buckets view the same requests as the flat sums.

    The flat token fields are unchanged (whole-DB), and the tokens attributed to
    ``agents`` and to ``models`` each re-sum to them exactly once. A message
    naming no model falls back to the cell's lead model; an agent seen on two
    models reports the first named one. Price is always null on this path.
    """
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_agent_model_cell(run_dir)

    phases = derive_cost_from_disk(run_dir)["phases"]
    build = phases["by_phase"][str(SPLIT_PHASE_INDEX)]["build"]
    troubleshooting = phases["by_phase"][str(SPLIT_PHASE_INDEX)]["troubleshooting"]

    # Flat sums: still whole-DB (lead + helper), unchanged.
    assert build["input_tokens"] == 640
    assert build["output_tokens"] == 130
    assert build["reasoning_tokens"] == 32
    assert build["cache_read_tokens"] == 1_850
    assert build["cache_write_tokens"] == 64

    assert build["agents"] == {
        "lead": {
            "model": MODEL_A,
            "input_tokens": 140,
            "output_tokens": 30,
            "reasoning_tokens": 7,
            "cache_read_tokens": 350,
            "cache_write_tokens": 14,
            "turns": 2,
        },
        f"helper:{HELPER_SESSION}": {
            "model": MODEL_B,
            "input_tokens": 500,
            "output_tokens": 100,
            "reasoning_tokens": 25,
            "cache_read_tokens": 1_500,
            "cache_write_tokens": 50,
            "turns": 1,
        },
    }
    assert build["models"] == {
        MODEL_A: {
            "input_tokens": 100,
            "output_tokens": 20,
            "reasoning_tokens": 5,
            "cache_read_tokens": 300,
            "cache_write_tokens": 10,
            "turns": 1,
            "agents": 1,
            "price": None,
        },
        MODEL_B: {
            "input_tokens": 500,
            "output_tokens": 100,
            "reasoning_tokens": 25,
            "cache_read_tokens": 1_500,
            "cache_write_tokens": 50,
            "turns": 1,
            "agents": 1,
            "price": None,
        },
        SPLIT_LEAD_MODEL: {
            "input_tokens": 40,
            "output_tokens": 10,
            "reasoning_tokens": 2,
            "cache_read_tokens": 50,
            "cache_write_tokens": 4,
            "turns": 1,
            "agents": 1,
            "price": None,
        },
    }

    assert troubleshooting["agents"] == {
        "lead": {
            "model": MODEL_A,
            "input_tokens": 200,
            "output_tokens": 40,
            "reasoning_tokens": 10,
            "cache_read_tokens": 600,
            "cache_write_tokens": 20,
            "turns": 1,
        },
        f"helper:{HELPER_SESSION}": {
            "model": PROVIDER_ONLY,
            "input_tokens": 60,
            "output_tokens": 15,
            "reasoning_tokens": 3,
            "cache_read_tokens": 70,
            "cache_write_tokens": 6,
            "turns": 1,
        },
    }
    assert troubleshooting["models"] == {
        MODEL_A: {
            "input_tokens": 200,
            "output_tokens": 40,
            "reasoning_tokens": 10,
            "cache_read_tokens": 600,
            "cache_write_tokens": 20,
            "turns": 1,
            "agents": 1,
            "price": None,
        },
        PROVIDER_ONLY: {
            "input_tokens": 60,
            "output_tokens": 15,
            "reasoning_tokens": 3,
            "cache_read_tokens": 70,
            "cache_write_tokens": 6,
            "turns": 1,
            "agents": 1,
            "price": None,
        },
    }

    # Every request counted exactly once in each split, for every category.
    token_fields = (
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
    )
    for bucket in (build, troubleshooting, phases["total"]):
        for field in token_fields:
            assert (
                sum(part[field] for part in bucket["agents"].values()) == bucket[field]
            )
            assert (
                sum(part[field] for part in bucket["models"].values()) == bucket[field]
            )

    # Roll-ups: agents sum by key; model agents are a UNION, so the lead on
    # MODEL_A in both build and troubleshooting is still ONE agent.
    total = phases["total"]
    assert total["agents"]["lead"] == {
        "model": MODEL_A,
        "input_tokens": 340,
        "output_tokens": 70,
        "reasoning_tokens": 17,
        "cache_read_tokens": 950,
        "cache_write_tokens": 34,
        "turns": 3,
    }
    assert total["models"][MODEL_A] == {
        "input_tokens": 300,
        "output_tokens": 60,
        "reasoning_tokens": 15,
        "cache_read_tokens": 900,
        "cache_write_tokens": 30,
        "turns": 2,
        "agents": 1,
        "price": None,
    }
    # A priced remote model still has price=null on the disk path (pricing is
    # deferred), and no bucket emits cost_usd.
    assert total["models"][MODEL_A]["price"] is None
    assert total["models"][MODEL_B]["price"] is None
    for bucket in (build, troubleshooting, phases["total"]):
        assert "cost_usd" not in bucket


def test_400_plus_messages_split_per_agent_and_model(tmp_path: Path) -> None:
    """A >400-message session DB derives every per-agent/per-model total."""
    from run_cumulative.cost_from_disk import _session_messages

    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    base = SPLIT_BASE_MS
    lead_messages = [
        {
            "time_created": base + 1_000 + index * 100,
            "mode": "build",
            "session_id": LEAD_SESSION,
            "model": {"id": "glm-5.2", "providerID": "z-ai"},
            "tokens": cost_fixture.tokens(
                input_=1, output=2, reasoning=3, cache_read=4, cache_write=5
            ),
        }
        for index in range(270)
    ]
    helper_messages = [
        {
            "time_created": base + 30_000 + index * 100,
            "mode": "build",
            "session_id": HELPER_SESSION,
            "model": {
                "id": "qwen3.6-35b-a3b-bench",
                "providerID": "local-llm-proxy",
            },
            "tokens": cost_fixture.tokens(
                input_=10, output=20, reasoning=30, cache_read=40, cache_write=50
            ),
        }
        for index in range(135)
    ]
    messages = sorted(
        lead_messages + helper_messages, key=lambda message: message["time_created"]
    )
    assert len(messages) == 405
    db = cost_fixture.write_session_db(run_dir, messages)
    cost_fixture.write_live(
        run_dir,
        [
            {
                "v": 1,
                "ts": base,
                "kind": "cell.start",
                "session_id": LEAD_SESSION,
                "model": SPLIT_LEAD_MODEL,
            },
            cost_fixture.phase_start(
                SPLIT_PHASE_INDEX, SPLIT_PHASE_NAME, "build", base
            ),
            cost_fixture.attempt_end(
                1,
                SPLIT_PHASE_INDEX,
                SPLIT_PHASE_NAME,
                "build",
                base + 100_000,
                verdict="PASS",
            ),
            {
                "v": 1,
                "ts": base + 160_000,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
            },
        ],
    )
    cost_fixture.write_report(run_dir, 1, ["pass"])

    assert len(_session_messages(db)) == 405
    phases = derive_cost_from_disk(run_dir)["phases"]
    build = phases["by_phase"][str(SPLIT_PHASE_INDEX)]["build"]

    # Flat sums across both sessions: 270 lead + 135 helper requests.
    assert build["input_tokens"] == 270 * 1 + 135 * 10
    assert build["output_tokens"] == 270 * 2 + 135 * 20
    assert build["reasoning_tokens"] == 270 * 3 + 135 * 30
    assert build["cache_read_tokens"] == 270 * 4 + 135 * 40
    assert build["cache_write_tokens"] == 270 * 5 + 135 * 50
    # Lead-only counters: turns and context peak (1+2+3+4+5 = 15).
    assert build["turns"] == 270
    assert build["compactions"] == 0
    assert build["context_peak"] == 15
    assert build["helpers"] == {
        "input_tokens": 135 * 10,
        "output_tokens": 135 * 20,
        "reasoning_tokens": 135 * 30,
        "cache_read_tokens": 135 * 40,
        "cache_write_tokens": 135 * 50,
        "turns": 135,
    }
    assert build["agents"] == {
        "lead": {
            "model": MODEL_A,
            "input_tokens": 270 * 1,
            "output_tokens": 270 * 2,
            "reasoning_tokens": 270 * 3,
            "cache_read_tokens": 270 * 4,
            "cache_write_tokens": 270 * 5,
            "turns": 270,
        },
        f"helper:{HELPER_SESSION}": {
            "model": MODEL_B,
            "input_tokens": 135 * 10,
            "output_tokens": 135 * 20,
            "reasoning_tokens": 135 * 30,
            "cache_read_tokens": 135 * 40,
            "cache_write_tokens": 135 * 50,
            "turns": 135,
        },
    }
    assert build["models"] == {
        MODEL_A: {
            "input_tokens": 270 * 1,
            "output_tokens": 270 * 2,
            "reasoning_tokens": 270 * 3,
            "cache_read_tokens": 270 * 4,
            "cache_write_tokens": 270 * 5,
            "turns": 270,
            "agents": 1,
            "price": None,
        },
        MODEL_B: {
            "input_tokens": 135 * 10,
            "output_tokens": 135 * 20,
            "reasoning_tokens": 135 * 30,
            "cache_read_tokens": 135 * 40,
            "cache_write_tokens": 135 * 50,
            "turns": 135,
            "agents": 1,
            "price": None,
        },
    }
    total = phases["total"]
    assert total["turns"] == 270
    assert total["context_peak"] == 15


# ── HERMES: THE BILL FROM ITS OWN AGENT LOG ──────────────────────────────────
#
# Hermes exports HERMES_HOME (session_export == "directory"), not an opencode
# DB or a Pi transcript. Its per-call usage is in hermes-home/logs/agent.log:
# one `API call #N: model=... provider=... in=... out=...` line per provider
# call, tagged with the [<session>] that made it. The lead's provider reads
# "custom" and is qualified with live.jsonl's cell.start.model provider;
# helpers carry their real provider (box).

HERMES_LEAD_SESSION = "local-lead"
HERMES_HELPER_A = "20270101_005116_0a75e5"
HERMES_HELPER_B = "20270101_005116_991894"
HERMES_LEAD_MODEL = "cloud/big"
HERMES_SMALL_MODEL = "box/small"


def _write_hermes_cell(run_dir: Path, *, with_log: bool = True) -> None:
    """3 lead calls (cloud/big) + 2 helper calls (box/small), one per helper."""
    cost_fixture.write_live(
        run_dir,
        [
            {
                "v": 1,
                "ts": 1_000,
                "kind": "cell.start",
                "session_id": HERMES_LEAD_SESSION,
                "model": HERMES_LEAD_MODEL,
            },
            {"v": 1, "ts": 3_000, "kind": "pause.start"},
            {"v": 1, "ts": 13_000, "kind": "pause.end"},
            {
                "v": 1,
                "ts": 61_000,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
            },
            {"v": 1, "ts": 61_500, "kind": "compaction"},
        ],
    )
    if not with_log:
        return
    log = run_dir / "hermes-home" / "logs" / "agent.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "2027-01-01 00:51:10,167 INFO hermes_cli.plugins: Plugin 'x' registered",
        (
            "2027-01-01 00:51:16,118 INFO [local-lead] agent.conversation_loop: "
            "API call #1: model=big provider=custom in=10000 out=100 total=10100 "
            "latency=0.0s id=c1"
        ),
        (
            "2027-01-01 00:51:16,212 INFO [20270101_005116_0a75e5] "
            "agent.conversation_loop: API call #1: model=small provider=box "
            "in=1000 out=100 total=1100 latency=4.0s id=c2"
        ),
        (
            "2027-01-01 00:51:16,214 INFO [20270101_005116_991894] "
            "agent.conversation_loop: API call #1: model=small provider=box "
            "in=1000 out=100 total=1100 latency=4.0s id=c3"
        ),
        (
            "2027-01-01 00:51:20,423 INFO [local-lead] agent.conversation_loop: "
            "API call #2: model=big provider=custom in=10000 out=100 total=10100 "
            "latency=0.0s id=c4"
        ),
        (
            "2027-01-01 00:51:21,531 INFO [local-lead] agent.conversation_loop: "
            "API call #3: model=big provider=custom in=10000 out=100 total=10100 "
            "latency=0.0s id=c5"
        ),
    ]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_cost_record_reads_the_hermes_agent_log_when_the_harness_exports_directory(
    tmp_path: Path,
) -> None:
    """_cost_record selects the Hermes reader by session_export == "directory"."""
    from harness.model_card import use_cards

    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_hermes_cell(run_dir)
    lead = make_card(HERMES_LEAD_MODEL, price={"in": 2.0, "out": 10.0})
    small = make_card(HERMES_SMALL_MODEL, price={"in": 0.1, "out": 0.4})
    use_cards(lead, [small])

    record = runner_mod._cost_record(
        outcome="passed",
        run_dir=run_dir,
        void={"is_void": False, "reason": None},
        card=lead,
        harness="hermes",
    )
    total = record["phases"]["total"]
    # 3 lead calls: 30000 in / 300 out; 2 helper calls: 2000 in / 200 out.
    assert total["input_tokens"] == 32_000
    assert total["output_tokens"] == 500
    assert total["reasoning_tokens"] == 0
    assert total["cache_read_tokens"] == 0
    assert total["cache_write_tokens"] == 0
    # One turn per API call (lead + both helpers), no separate helpers block.
    assert total["turns"] == 5
    assert "helpers" not in total
    assert total["compactions"] == 1
    assert record["compactions"]["count"] == 1
    # The models are qualified so _priced can find their cards.
    assert set(total["models"]) == {HERMES_LEAD_MODEL, HERMES_SMALL_MODEL}
    assert total["models"][HERMES_LEAD_MODEL]["turns"] == 3
    assert total["models"][HERMES_SMALL_MODEL]["turns"] == 2
    assert total["agents"]["lead"]["turns"] == 3
    assert total["agents"][f"helper:{HERMES_HELPER_A}"]["turns"] == 1
    assert total["agents"][f"helper:{HERMES_HELPER_B}"]["turns"] == 1
    # $0.06 + $0.003 + $0.0002 + $0.00008 = $0.06328.
    assert record["cost_usd"] == pytest.approx(0.06328, abs=1e-12)
    assert total["models"][HERMES_LEAD_MODEL]["cost_usd"] == pytest.approx(
        0.063, abs=1e-12
    )
    assert total["models"][HERMES_SMALL_MODEL]["cost_usd"] == pytest.approx(
        0.00028, abs=1e-12
    )
    # The results row's `tokens` is the five-kind sum.
    assert (
        sum(
            total[kind]
            for kind in (
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
            )
        )
        == 32_500
    )
    assert record["model"] == HERMES_LEAD_MODEL
    assert record["provider"] == "cloud"
    assert record["terminal_reason"] == "gates_green"
    assert record["cell_wall_seconds"] == 60.0
    assert record["measured_wall_seconds"] == 50.0
    assert record["paused_seconds"] == 10.0


def test_a_hermes_cell_with_no_agent_log_invents_no_bill(tmp_path: Path) -> None:
    """No exported agent.log -> absent, never zero."""
    from harness.model_card import use_cards

    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    _write_hermes_cell(run_dir, with_log=False)
    lead = make_card(HERMES_LEAD_MODEL, price={"in": 2.0, "out": 10.0})
    use_cards(lead, [make_card(HERMES_SMALL_MODEL, price={"in": 0.1, "out": 0.4})])
    record = runner_mod._cost_record(
        outcome="passed",
        run_dir=run_dir,
        void={"is_void": False, "reason": None},
        card=lead,
        harness="hermes",
    )
    assert record["phases"] == {}
    assert record["cost_usd"] is None

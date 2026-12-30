"""Builders for the on-disk artifacts ``derive_cost_from_disk`` reads.

WHY BUILD AT TEST TIME AND NOT COMMIT A FIXTURE. The cost record is derived
from three artifacts produced by three different components — an exported
sqlite session DB (the adapter), ``live.jsonl`` (the live streamer) and
``attempt-N-report.json`` (the grader). Committing a binary DB would pin today's
schema with nothing readable stating what a column means, so the DB is built
here the way ``tests/test_variant_record.py`` builds its own.

DELETE JOURNAL MODE IS PART OF THE FIXTURE, not an accident. ``cost_from_disk``
opens the DB ``mode=ro`` through a URI so a real export's last writes (still in
its WAL tail) are visible. A fixture that left its rows in a ``-wal`` sidecar
would pass only because this process still had the file open; committing in
DELETE mode puts every row in the main file, so the test proves the reader works
on a DB it did not write.

ANONYMIZED ON PURPOSE. Session id, directory, task and model are placeholders.
The wall anchors of the stopped-while-paused fixture are the real values
measured on run 1793876536, because the paused/wall arithmetic is the thing
those numbers exist to test.

EVERY LIVE RECORD HERE IS LABELLED. Cost reads which phase a round belonged to
off ``phase.start`` and ``attempt.end`` alone (``harness.prompt_pack.phase_label``
writes both), so a fixture that published an unlabelled ``attempt.end`` would
describe a pre-standard cell and derive no phases at all. The builders below
emit exactly the keys that function emits — ``phase_layer`` OMITTED for a
backend phase, never written as ``None``.

:func:`recombine_buckets` is the one ARITHMETIC this module owns: it is how the
roll-ups must relate to the per-phase buckets, so both cost test files assert
that relationship once instead of each spelling it out.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

#: Placeholder session id — never a real one.
SESSION_ID = "ses_anon"

#: Wall anchors of the real cell stopped inside an operator pause (run
#: 1793876536). ``STOPPED_PHASE_START_MS`` is that cell's first ``phase.start``,
#: ``BOUNDARY_MS`` is the phase's own ``attempt.end`` — the grade that reads its
#: build — and ``PAUSE_START_MS`` is a ``pause.start`` that never got its
#: ``pause.end`` because the operator killed the cell 140.793s later.
CELL_START_MS = 1_793_876_565_499
STOPPED_PHASE_START_MS = 1_793_876_565_502
BOUNDARY_MS = 1_793_882_346_476
PAUSE_START_MS = 1_793_882_346_528
CELL_END_MS = 1_793_882_487_321

#: The one phase that cell opened, and the identity every record about it
#: carries. A backend phase: no grader layer, so ``phase_layer`` is absent.
STOPPED_PHASE_INDEX = 1
STOPPED_PHASE_NAME = "Backend 1 — engine"

#: Context peak the stopped-while-paused fixture reports (its largest
#: assistant message), mirrored onto the live stream's own peak rows.
STOPPED_PEAK_TOKENS = 3_600


def tokens(
    *,
    input_: int,
    output: int,
    reasoning: int,
    cache_read: int,
    cache_write: int,
) -> dict[str, Any]:
    """A 2.7.0 ``tokens`` object: the five counts and NO ``total``.

    opencode 2.7.0 dropped ``tokens.total``. ``message_context_tokens`` sums
    input + output + cache.read + cache.write when the total is absent (the
    context size leaves reasoning out), while the cost sums keep ``reasoning``
    as its own field — so a fixture that invented a total would pin a peak no
    2.7.0 DB could produce.
    """
    return {
        "input": input_,
        "output": output,
        "reasoning": reasoning,
        "cache": {"read": cache_read, "write": cache_write},
    }


def _assistant_model(message: dict[str, Any]) -> dict[str, str] | None:
    """The 2.7.0 ``model`` dict a fixture message names, or ``None``.

    A fixture may pass the 2.7.0 shape directly (``model`` as a dict), or the
    legacy flat strings ``modelID`` / ``model`` / ``providerID``. A
    ``provider/model`` string becomes ``{"id", "providerID"}``; a bare value is
    kept as the legacy flat field by :func:`write_session_db` so the reader's
    string fallback stays exercised.
    """
    model = message.get("model")
    if isinstance(model, dict):
        return dict(model)
    for key in ("modelID", "model", "providerID"):
        value = message.get(key)
        if not isinstance(value, str) or not value:
            continue
        if "/" in value:
            provider, _, model_id = value.partition("/")
            return {"id": model_id, "providerID": provider}
        return None
    return None


def write_session_db(run_dir: Path, messages: Sequence[dict[str, Any]]) -> Path:
    """Write ``session-db/opencode.db`` in opencode 2.7.0's schema.

    Each message dict carries ``time_created``, ``mode``, ``tokens`` and
    optionally ``summary`` (a completed compaction), ``model`` / ``modelID`` /
    ``providerID`` and ``finish``. Assistant rows are written as
    ``session_message`` rows with ``type='assistant'``; a ``summary`` row is a
    completed compaction's own ``type='compaction'`` transcript message
    (``data.status='completed'``, ``data.reason='manual'``) — the shape
    ``compaction_timestamps`` reads.

    A message may also carry ``session_id`` to place it in a NON-LEAD session
    (a helper); omitted, it belongs to :data:`SESSION_ID`.
    """
    db = run_dir / "session-db" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute(
            "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, "
            "type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, "
            "data TEXT NOT NULL)"
        )
        for index, message in enumerate(messages):
            stamp = int(message["time_created"])
            row_session = str(message.get("session_id") or SESSION_ID)
            if message.get("summary"):
                row_type = "compaction"
                data: dict[str, Any] = {
                    "status": "completed",
                    "reason": "manual",
                    "summary": f"compaction {index}",
                    "tokens": message["tokens"],
                }
            else:
                row_type = "assistant"
                data = {
                    "time": {"created": stamp, "updated": stamp},
                    "agent": message.get("mode") or "build",
                    "finish": message.get("finish", "stop"),
                    "tokens": message["tokens"],
                }
                model = _assistant_model(message)
                if model is not None:
                    data["model"] = model
                else:
                    for key in ("modelID", "model", "providerID"):
                        value = message.get(key)
                        if isinstance(value, str) and value:
                            data[key] = value
                            break
            conn.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"msg_{index:03d}",
                    row_session,
                    row_type,
                    index,
                    stamp,
                    stamp,
                    json.dumps(data),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db


def write_live(run_dir: Path, events: Iterable[dict[str, Any]]) -> Path:
    """Write ``live.jsonl``, one compact JSON record per line."""
    path = run_dir / "live.jsonl"
    run_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )
    return path


def write_report(run_dir: Path, attempt: int, statuses: list[str]) -> Path:
    """Publish ``attempt-N-report.json`` whose gate rows carry ``statuses``.

    Rows are keyed ``id``, as the grader publishes them: the cost derivation
    reads ``status`` alone, so a fixture keyed differently would pass here and
    describe a report no grader ever wrote.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        {"id": f"g{index}", "status": status} for index, status in enumerate(statuses)
    ]
    path = run_dir / f"attempt-{attempt}-report.json"
    path.write_text(
        json.dumps({"gate_results": rows}),
        encoding="utf-8",
    )
    return path


def _label(index: int, name: str, kind: str, layer: int | None) -> dict[str, Any]:
    """A record's phase identity, in ``phase_label``'s wire shape.

    ``phase_layer`` is OMITTED, not ``None``, for a backend phase: the live
    stream drops ``None`` fields, so a written ``None`` would be a record no
    producer emits and a reader could not tell from "unrecorded".
    """
    label: dict[str, Any] = {
        "phase_index": index,
        "phase_name": name,
        "phase_kind": kind,
    }
    if layer is not None:
        label["phase_layer"] = layer
    return label


def phase_start(
    index: int, name: str, kind: str, ts: int, layer: int | None = None
) -> dict[str, Any]:
    """A ``phase.start``: the instant that phase's build drive began.

    This is the label cost opens a phase's span on — its build runs from here to
    its OWN first ``attempt.end``.
    """
    return {"v": 1, "ts": ts, "kind": "phase.start", **_label(index, name, kind, layer)}


def attempt_end(
    attempt: int,
    index: int,
    name: str,
    kind: str,
    ts: int,
    layer: int | None = None,
    verdict: str = "FAIL",
    context_peak: int | None = None,
) -> dict[str, Any]:
    """An ``attempt.end``: one grade, labelled with the phase and round it read.

    ``attempt`` is the cell-global counter and says NOTHING about which phase
    this graded — ``index`` and ``kind`` do, and cost reads only those.
    """
    event: dict[str, Any] = {
        "v": 1,
        "ts": ts,
        "kind": "attempt.end",
        "attempt": attempt,
        "verdict": verdict,
        **_label(index, name, kind, layer),
    }
    if context_peak is not None:
        event["context_peak"] = context_peak
    return event


#: Bucket fields that ADD when buckets are recombined. ``context_peak`` is
#: deliberately absent: peaks do not sum, they take the maximum.
_ADDITIVE = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "turns",
    "compactions",
    "wall_seconds",
)

#: Additive fields of a bucket's ``helpers`` part (the helpers' aggregate,
#: given apart from the lead's counters).
_HELPER_ADDITIVE = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "turns",
)


def recombine_buckets(phases: dict[str, Any], *kinds: str) -> dict[str, Any]:
    """The roll-up ``kinds`` MUST equal, computed from ``phases["by_phase"]``.

    Additive fields sum, ``context_peak`` takes the max (peaks do not add) and
    the grade counts add while ``last`` is the latest graded bucket's pass — the
    same fold ``cost_from_disk`` applies. ``kinds`` is applied OUTERMOST so the
    chronological order (builds before repairs, phase by phase) is the one the
    derivation folds, which is what makes ``grades.last`` the latest pass.
    """
    buckets = [
        entry[kind]
        for kind in kinds
        for entry in phases["by_phase"].values()
        if kind in entry
    ]
    assert buckets, f"no {kinds} bucket to recombine"
    combined: dict[str, Any] = {}
    for field in _ADDITIVE:
        values = [bucket[field] for bucket in buckets if field in bucket]
        if values:
            combined[field] = sum(values)
    helper_parts = [bucket["helpers"] for bucket in buckets if "helpers" in bucket]
    if helper_parts:
        helpers: dict[str, Any] = {}
        for field in _HELPER_ADDITIVE:
            values = [part[field] for part in helper_parts if field in part]
            if values:
                helpers[field] = sum(values)
        if helpers:
            combined["helpers"] = helpers
    agent_parts: dict[str, list[dict[str, Any]]] = {}
    model_parts: dict[str, list[dict[str, Any]]] = {}
    model_agents: dict[str, set[str]] = {}
    for bucket in buckets:
        for agent, part in (bucket.get("agents") or {}).items():
            agent_parts.setdefault(agent, []).append(part)
            model = part.get("model")
            if isinstance(model, str) and model:
                model_agents.setdefault(model, set()).add(agent)
        for model, part in (bucket.get("models") or {}).items():
            model_parts.setdefault(model, []).append(part)
    if agent_parts:
        agents: dict[str, Any] = {}
        for agent, parts in agent_parts.items():
            entry: dict[str, Any] = {"model": None}
            for part in parts:
                candidate = part.get("model")
                if entry["model"] is None and isinstance(candidate, str):
                    entry["model"] = candidate
            for field in _HELPER_ADDITIVE:
                values = [part[field] for part in parts if field in part]
                if values:
                    entry[field] = sum(values)
            agents[agent] = entry
        combined["agents"] = agents
    if model_parts:
        models: dict[str, Any] = {}
        for model, parts in model_parts.items():
            entry = {
                field: sum(part[field] for part in parts if field in part)
                for field in _HELPER_ADDITIVE
            }
            entry["agents"] = max(
                len(model_agents.get(model, ())),
                max(int(part.get("agents") or 0) for part in parts),
            )
            entry["price"] = None
            models[model] = entry
        combined["models"] = models
    peaks = [bucket["context_peak"] for bucket in buckets if "context_peak" in bucket]
    if peaks:
        combined["context_peak"] = max(peaks)
    graded = [bucket["grades"] for bucket in buckets if "grades" in bucket]
    if graded:
        combined["grades"] = {
            "count": sum(grade["count"] for grade in graded),
            "last": graded[-1]["last"],
        }
    return combined


# ── THE STOPPED-WHILE-PAUSED CELL ────────────────────────────────────────────
#
# ONE phase, opened, graded, then held. Three build turns and five completed
# compactions all land inside that phase's own build span
# (``STOPPED_PHASE_START_MS`` → its first ``attempt.end``), and the grade that
# reads them is the phase's only grade. Chosen so every figure the record
# asserts is small enough to read off the fixture: 2.7.0 context sizes
# 900/1800/440/3600/528/616/704/792 (reasoning is not part of the size).

STOPPED_WHILE_PAUSED_MESSAGES: tuple[dict[str, Any], ...] = (
    {
        "time_created": 1_793_876_600_000,
        "mode": "build",
        "tokens": tokens(
            input_=600, output=200, reasoning=100, cache_read=90, cache_write=10
        ),
    },
    {
        "time_created": 1_793_876_700_000,
        "mode": "build",
        "tokens": tokens(
            input_=1_200, output=400, reasoning=200, cache_read=180, cache_write=20
        ),
    },
    {
        "time_created": 1_793_876_800_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=300, output=100, reasoning=60, cache_read=30, cache_write=10
        ),
    },
    {
        "time_created": 1_793_877_000_000,
        "mode": "build",
        "tokens": tokens(
            input_=2_400, output=800, reasoning=400, cache_read=360, cache_write=40
        ),
    },
    {
        "time_created": 1_793_877_100_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=360, output=120, reasoning=72, cache_read=36, cache_write=12
        ),
    },
    {
        "time_created": 1_793_877_300_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=420, output=140, reasoning=84, cache_read=42, cache_write=14
        ),
    },
    {
        "time_created": 1_793_877_500_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=480, output=160, reasoning=96, cache_read=48, cache_write=16
        ),
    },
    {
        "time_created": 1_793_878_000_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=540, output=180, reasoning=108, cache_read=54, cache_write=18
        ),
    },
)


def write_stopped_while_paused(run_dir: Path) -> None:
    """The cell that published everything it had, then was stopped in a pause.

    Exactly the shape that used to lose its cost entirely: the session DB, the
    live stream and attempt 1's report all landed, then the operator killed the
    cell before any troubleshooting round and before the pause was released.
    """
    write_session_db(run_dir, STOPPED_WHILE_PAUSED_MESSAGES)
    write_live(
        run_dir,
        [
            {
                "v": 1,
                "ts": 1_793_876_560_032,
                "kind": "run.start",
                "task": "backgammon",
            },
            {
                "v": 1,
                "ts": CELL_START_MS,
                "kind": "cell.start",
                "session_id": SESSION_ID,
                "cell_seq": 0,
            },
            phase_start(
                STOPPED_PHASE_INDEX,
                STOPPED_PHASE_NAME,
                "build",
                STOPPED_PHASE_START_MS,
            ),
            attempt_end(
                1,
                STOPPED_PHASE_INDEX,
                STOPPED_PHASE_NAME,
                "build",
                BOUNDARY_MS,
                verdict="FAIL",
                context_peak=STOPPED_PEAK_TOKENS,
            ),
            {
                "v": 1,
                "ts": PAUSE_START_MS,
                "kind": "pause.start",
                "pause_kind": "round",
                "attempt": 1,
            },
            {
                "v": 1,
                "ts": CELL_END_MS,
                "kind": "cell.end",
                "terminal_reason": "stopped",
                "terminal_exception": "KeyboardInterrupt",
                "context_peak": STOPPED_PEAK_TOKENS,
            },
        ],
    )
    write_report(run_dir, 1, ["pass", "fail", "not_run"])


# ── A CELL THAT GOT THROUGH ITS BUILD AND INTO TROUBLESHOOTING ───────────────
#
# ONE LAYERED phase, built, graded, then repaired and graded again — the two
# intervals the record has to keep apart, both inside the same phase. Messages
# sit on both sides of the grade: two build turns and a build compaction before
# it, a repair turn and a repair compaction after it, and where a phase's repair
# rounds end is the cell's own end. Walls are round numbers (100s build, 60s
# troubleshooting) so a wrong fold shows up as an obviously wrong number.

PARTITION_START_MS = 1_793_000_000_000
PARTITION_BOUNDARY_MS = 1_793_000_100_000
PARTITION_END_MS = 1_793_000_160_000

#: Phase 4 of the real plan — the first layer. The index matters: a layer is
#: phase 4..7, and only ``phase_layer`` carries it, never the index.
PARTITION_PHASE_INDEX = 4
PARTITION_PHASE_NAME = "Layer 1 — board and controls"
PARTITION_PHASE_LAYER = 1

PARTITION_MESSAGES: tuple[dict[str, Any], ...] = (
    {
        "time_created": PARTITION_START_MS + 10_000,
        "mode": "build",
        "tokens": tokens(
            input_=600, output=200, reasoning=100, cache_read=90, cache_write=10
        ),
    },
    {
        "time_created": PARTITION_START_MS + 20_000,
        "mode": "build",
        "tokens": tokens(
            input_=1_200, output=400, reasoning=200, cache_read=180, cache_write=20
        ),
    },
    {
        "time_created": PARTITION_START_MS + 30_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=300, output=100, reasoning=60, cache_read=30, cache_write=10
        ),
    },
    {
        "time_created": PARTITION_BOUNDARY_MS + 10_000,
        "mode": "build",
        "tokens": tokens(
            input_=1_800, output=600, reasoning=300, cache_read=270, cache_write=30
        ),
    },
    {
        "time_created": PARTITION_BOUNDARY_MS + 20_000,
        "mode": "compaction",
        "summary": True,
        "tokens": tokens(
            input_=420, output=140, reasoning=84, cache_read=42, cache_write=14
        ),
    },
)


def write_partitioned(run_dir: Path) -> None:
    """A cell with a graded build and a graded troubleshooting round."""
    write_session_db(run_dir, PARTITION_MESSAGES)
    write_live(
        run_dir,
        [
            {
                "v": 1,
                "ts": PARTITION_START_MS,
                "kind": "cell.start",
                "session_id": SESSION_ID,
                "cell_seq": 0,
            },
            phase_start(
                PARTITION_PHASE_INDEX,
                PARTITION_PHASE_NAME,
                "build",
                PARTITION_START_MS,
                PARTITION_PHASE_LAYER,
            ),
            attempt_end(
                1,
                PARTITION_PHASE_INDEX,
                PARTITION_PHASE_NAME,
                "build",
                PARTITION_BOUNDARY_MS,
                PARTITION_PHASE_LAYER,
                verdict="FAIL",
                context_peak=1_800,
            ),
            attempt_end(
                2,
                PARTITION_PHASE_INDEX,
                PARTITION_PHASE_NAME,
                "troubleshooting",
                PARTITION_END_MS,
                PARTITION_PHASE_LAYER,
                verdict="PASS",
                context_peak=2_700,
            ),
            {
                "v": 1,
                "ts": PARTITION_END_MS,
                "kind": "cell.end",
                "terminal_reason": "gates_green",
                "context_peak": 2_700,
            },
        ],
    )
    write_report(run_dir, 1, ["pass", "fail", "not_run"])
    write_report(run_dir, 2, ["pass", "pass"])

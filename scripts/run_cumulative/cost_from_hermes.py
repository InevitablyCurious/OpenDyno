"""One Hermes cell's cost record, derived from Hermes's OWN state.db.

WHY A HERMES READER. :mod:`scripts.run_cumulative.cost_from_disk` reads
``session-db/opencode.db`` — a SQLite file opencode writes and Hermes never
does. Hermes's authoritative usage ledger is ``hermes-home/state.db``: its
``session_model_usage`` table holds one row per ``(session, model, provider,
base_url, billing_mode, task)`` carrying the five token counters and the
API-call count. The runner exports the whole HERMES_HOME tree to
``run_dir/hermes-home/`` (``session_export == "directory"``), and this module
derives the SAME output contract ``runner._cost_record`` / ``runner._priced``
consume from the opencode and Pi readers — one billing seam, three readers
selected by the harness's ``session_export`` capability flag.

WHAT IS BILLED (state.db, the authoritative source):

* Every ``session_model_usage`` row — ALL ``task`` values (``""`` the lead and
  helper main loop, ``"background_review"``, ``"title_generation"``, …): a
  review or auxiliary call is a provider call and is billed, attributed to the
  session that made it. The ``sessions`` table is NOT also summed: it is the
  same spend rolled up, and summing both would double-count.
* FIVE DISJOINT KINDS. Hermes's ``reasoning_tokens`` is a SUBSET of its
  ``output_tokens`` (OpenAI convention: completion tokens include reasoning),
  while the harness's five kinds are disjoint and
  :meth:`harness.model_card.Price.cost_usd` bills ``output + reasoning``. So
  ``output_tokens`` is shrunk to ``max(0, output - reasoning)`` — the answers —
  and the reasoning is reported apart as ``reasoning_tokens``; ``input_tokens``,
  ``cache_read_tokens`` and ``cache_write_tokens`` are the row's own columns,
  never folded together.
* ``turns`` is each row's ``api_call_count``.
* A row whose ``session_id`` is the lead's (``cell.start.session_id``) is
  attributed to ``lead``; any other session to ``helper:<session_id>``. A LEAD
  row names its configured provider as ``custom`` or ``opendyno`` — Hermes's
  own spelling for the lead's endpoint — and is qualified with the provider
  ``live.jsonl``'s ``cell.start.model`` published (``cloud/big``), so
  ``_priced`` can find the lead's model card. A helper row names its real
  provider (``box/small``).
* RESUMING A CELL: when ``hermes-baseline.json`` sits in the run dir (written
  by :func:`write_hermes_baseline` before the resumed work starts), each row's
  baseline counters are subtracted by the row's primary key before billing, so
  the resumed cell is charged only for what it spent itself; a row whose whole
  delta is nothing is dropped.
* ``compactions`` is the live stream's ``kind == "compaction"`` event count —
  the same count :func:`derive_cost_meta` reports.

FALLBACK. A missing or unreadable ``state.db`` (or one with no usage rows)
falls back to ``hermes-home/logs/agent.log``: one ``API call #N`` line per
provider call, tagged with the ``[<session>]`` that made it. That line's
``in=`` is the WHOLE prompt, so the fallback subtracts the line's optional
``cache=<hit>/<prompt>`` and ``write=<n>`` counters back out of
``input_tokens``; the log carries no reasoning field, so ``reasoning_tokens``
is ``0`` there. Lead/helper attribution and model qualification are shared
with the state.db path.

AUX USAGE. ``aux-usage.jsonl`` (beside the baseline in the cell dir) carries the
per-call aux summary usage Hermes's no-turn aux path never records in state.db
(the manual-compress summary). Each record is one provider call (``turns=1``)
with its five already-disjoint kinds, billed as-is; a ``(task, model)`` a
state.db row already bills is skipped, and MoA roles are excluded. It is read
on both the state.db and the agent.log-fallback paths and is never baselined.

TURNS INCLUDE HELPERS. ``total.turns`` is every API call's count, lead and
helper alike; the results row adds its own helper accounting on top, so this
reader emits NO separate ``helpers`` block.

ABSENT, NEVER ZERO — the same rule the opencode and Pi readers follow: no
state.db usage rows and no agent.log API-call line means no ``phases`` at all.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .cost_from_disk import (
    _LIVE_FILENAME,
    _first_text,
    _live_events,
    _timeline,
    derive_cost_meta,
)
from .cost_from_pi import _KIND_FIELDS, _PiTotals

#: Hermes's exported HERMES_HOME state DB, relative to the cell dir. The runner
#: copies the whole HERMES_HOME directory here, WAL companions alongside.
_HERMES_STATE_DB = Path("hermes-home") / "state.db"

#: Hermes's exported HERMES_HOME log, relative to the cell dir — the fallback
#: bill when state.db is unreadable or carries no usage rows.
_HERMES_AGENT_LOG = Path("hermes-home") / "logs" / "agent.log"

#: The baseline usage snapshot in the cell dir, written before a resumed run
#: starts work so the resumed cell is charged only for its own spend.
_HERMES_BASELINE = Path("hermes-baseline.json")

#: Per-call auxiliary usage the client captured separately, beside the
#: baseline in the cell dir: Hermes's no-turn aux path (the manual-compress
#: summary) never sets its accounting context, so its usage never reaches
#: state.db and must be folded in from here.
_HERMES_AUX_USAGE = Path("aux-usage.jsonl")

#: Hermes's MoA (mixture-of-agents) roles: not per-call aux spend to fold in.
_EXCLUDED_AUX_TASKS = frozenset({"moa_reference", "moa_aggregator"})

#: The providers Hermes reports for the LEAD's configured endpoint: the lead is
#: configured as a ``custom``/``opendyno`` provider, helpers carry their real
#: provider name (``box``).
_LEAD_PROVIDERS = frozenset({"custom", "opendyno"})

#: Hermes's own roll-up table, read only for the baseline snapshot contract.
_SESSIONS_SQL = (
    "SELECT id, model, parent_session_id, source, api_call_count, "
    "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
    "reasoning_tokens FROM sessions"
)

#: Hermes's authoritative usage ledger: one row per session/model/route/task.
_MODEL_USAGE_SQL = (
    "SELECT session_id, model, billing_provider, billing_base_url, "
    "billing_mode, task, api_call_count, input_tokens, output_tokens, "
    "cache_read_tokens, cache_write_tokens, reasoning_tokens "
    "FROM session_model_usage"
)

#: ``session_model_usage``'s primary key — the identity a baseline row is
#: matched on when subtracting what a resumed cell already did.
_USAGE_KEY_FIELDS = (
    "session_id",
    "model",
    "billing_provider",
    "billing_base_url",
    "billing_mode",
    "task",
)

#: One logged provider call: its model, its provider, its in/out tokens, and
#: the line's optional cache hit (``cache=<hit>/<prompt> (<pct>%)``) and
#: cache-write (``write=<n>``) counters.
_API_CALL_RE = re.compile(
    r"API call #\d+: model=(\S+) provider=(\S+) in=(\d+) out=(\d+)"
    r"(?: total=\d+)?(?: latency=\S+)?"
    r"(?: cache=(\d+)/\d+ \([^)]*\))?"
    r"(?: write=(\d+))?"
)

#: The ``[<session>]`` tag every agent log line carries before its module name.
_SESSION_TAG_RE = re.compile(r"\[([^\[\]]+)\]")


def _int(value: Any) -> int:
    """An int counter; ``0`` for a value the row never carried."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _state_db_rows(state_db_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Hermes's sessions and session_model_usage rows as dicts.

    ``{"sessions": [], "model_usage": []}`` when the DB is missing or
    unreadable — the caller then falls back to the agent log. Opened ``mode=ro``
    through the URI (never ``immutable=1``): the export's WAL companions sit
    alongside and SQLite applies their tail, so the final turns are not dropped.
    """
    rows: dict[str, list[dict[str, Any]]] = {"sessions": [], "model_usage": []}
    state_db_path = Path(state_db_path)
    if not state_db_path.is_file():
        return rows
    try:
        conn = sqlite3.connect(f"file:{state_db_path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return rows
    try:
        conn.row_factory = sqlite3.Row
        sessions = [dict(row) for row in conn.execute(_SESSIONS_SQL)]
        model_usage = [dict(row) for row in conn.execute(_MODEL_USAGE_SQL)]
    except sqlite3.Error:
        return rows
    finally:
        conn.close()
    return {"sessions": sessions, "model_usage": model_usage}


def write_hermes_baseline(state_db_path: Path, out_path: Path) -> None:
    """Snapshot state.db's ``session_model_usage`` rows as a JSON baseline.

    Written before a resumed cell starts work: :func:`derive_cost_from_hermes`
    subtracts these counters by primary key, so only the resumed work is billed.
    """
    model_usage = _state_db_rows(Path(state_db_path))["model_usage"]
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(model_usage, default=str), encoding="utf-8")


def _five_kinds(row: Mapping[str, Any]) -> dict[str, int]:
    """One Hermes usage row -> the harness's five DISJOINT token kinds.

    Hermes's ``reasoning_tokens`` is a SUBSET of ``output_tokens``; the harness
    bills ``output + reasoning``, so the answers are the output remainder and
    the thinking is carried apart — the same tokens are never counted twice.
    """
    output = _int(row.get("output_tokens"))
    reasoning = _int(row.get("reasoning_tokens"))
    return {
        "input_tokens": _int(row.get("input_tokens")),
        "output_tokens": max(0, output - reasoning),
        "reasoning_tokens": reasoning,
        "cache_read_tokens": _int(row.get("cache_read_tokens")),
        "cache_write_tokens": _int(row.get("cache_write_tokens")),
    }


def _usage_key(row: Mapping[str, Any]) -> tuple[str, ...]:
    """The row's primary-key identity, as :data:`_USAGE_KEY_FIELDS`."""
    return tuple(str(row.get(field, "")) for field in _USAGE_KEY_FIELDS)


def _read_baseline(path: Path) -> dict[tuple[str, ...], dict[str, Any]]:
    """Baseline usage rows keyed by primary key; ``{}`` when absent/unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, list):
        return {}
    return {_usage_key(row): row for row in raw if isinstance(row, dict)}


def _agent_for(
    *,
    session: str | None,
    provider: str,
    lead_session_id: str | None,
) -> str:
    """Which agent made one logged API call: the lead, or its helper session.

    The line's ``[<session>]`` bracket names the session; the lead is the one
    ``live.jsonl`` published in ``cell.start.session_id``. When the stream
    carries no lead session id the provider is the only evidence left, and the
    lead's provider spelling (:data:`_LEAD_PROVIDERS`) still separates them.
    """
    if session is not None and lead_session_id is not None:
        return "lead" if session == lead_session_id else f"helper:{session}"
    if provider in _LEAD_PROVIDERS:
        return "lead"
    return f"helper:{session or 'unknown'}"


def _model_key(
    *,
    model: str,
    provider: str,
    lead_provider: str | None,
) -> str:
    """The model's qualified ``provider/model`` name, as model cards reduce it.

    A lead call's ``provider`` is Hermes's configured-route spelling
    (``custom``/``opendyno``), not the card's provider; the lead's real
    provider comes from ``live.jsonl``'s ``cell.start.model``. A helper call
    already carries its own provider (``box``).
    """
    if provider in _LEAD_PROVIDERS:
        return f"{lead_provider}/{model}" if lead_provider else model
    return f"{provider}/{model}"


def _absorb_model_usage(
    totals: _PiTotals,
    rows: list[dict[str, Any]],
    *,
    baseline: dict[tuple[str, ...], dict[str, Any]],
    lead_provider: str | None,
    lead_session_id: str | None,
) -> None:
    """Fold every ``session_model_usage`` row (minus its baseline) into totals."""
    for row in rows:
        counts = _five_kinds(row)
        turns = _int(row.get("api_call_count"))
        base = baseline.get(_usage_key(row))
        if base is not None:
            base_counts = _five_kinds(base)
            for field in _KIND_FIELDS:
                counts[field] -= base_counts[field]
            turns -= _int(base.get("api_call_count"))
        if turns <= 0 and all(counts[field] <= 0 for field in _KIND_FIELDS):
            continue
        provider = str(row.get("billing_provider") or "")
        session = row.get("session_id")
        totals.absorb(
            agent=_agent_for(
                session=session if isinstance(session, str) else None,
                provider=provider,
                lead_session_id=lead_session_id,
            ),
            model=_model_key(
                model=str(row.get("model") or ""),
                provider=provider,
                lead_provider=lead_provider,
            ),
            counts=counts,
            turns=turns,
        )


def _absorb_agent_log(
    totals: _PiTotals,
    log_path: Path,
    *,
    lead_provider: str | None,
    lead_session_id: str | None,
) -> None:
    """Bill ``agent.log``'s per-call lines when state.db carried no usage rows.

    ``in=`` is the WHOLE prompt (fresh + cached + cache-written), so the line's
    optional ``cache=<hit>/<prompt>`` and ``write=<n>`` counters are subtracted
    back out of ``input_tokens``. The log has no reasoning field, so
    ``reasoning_tokens`` stays ``0``.
    """
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = _API_CALL_RE.search(line)
                if match is None:
                    continue
                model, provider, raw_in, raw_out, raw_cache, raw_write = match.groups()
                cache_read = int(raw_cache or 0)
                cache_write = int(raw_write or 0)
                tags = _SESSION_TAG_RE.findall(line[: match.start()])
                session = tags[-1] if tags else None
                counts = {field: 0 for field in _KIND_FIELDS}
                counts["input_tokens"] = int(raw_in) - cache_read - cache_write
                counts["output_tokens"] = int(raw_out)
                counts["cache_read_tokens"] = cache_read
                counts["cache_write_tokens"] = cache_write
                totals.absorb(
                    agent=_agent_for(
                        session=session,
                        provider=provider,
                        lead_session_id=lead_session_id,
                    ),
                    model=_model_key(
                        model=model,
                        provider=provider,
                        lead_provider=lead_provider,
                    ),
                    counts=counts,
                    turns=1,
                )
    except OSError:
        pass


def _absorb_aux_usage(
    totals: _PiTotals,
    run_dir: Path,
    *,
    lead_provider: str | None,
    lead_model: str | None,
    lead_session_id: str | None,
    state_usage_rows: list[dict[str, Any]],
) -> None:
    """Fold ``aux-usage.jsonl``'s per-call aux summary usage into totals.

    Hermes's no-turn aux path (the manual-compress summary) never sets its
    accounting context, so its usage never lands in ``state.db``; the client
    records each provider call in ``aux-usage.jsonl`` beside the baseline.
    Every record is one provider call (``turns=1``) whose five kinds are
    already disjoint (answers = output - reasoning), billed as-is. A record
    whose ``(task, model)`` a state.db row already bills is skipped, and MoA
    roles are not per-call aux spend and are excluded. The file is per-cell,
    never restored, so no baseline subtraction applies.
    """
    path = run_dir / _HERMES_AUX_USAGE
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    present = {
        (
            str(row.get("task") or ""),
            _model_key(
                model=str(row.get("model") or ""),
                provider=str(row.get("billing_provider") or ""),
                lead_provider=lead_provider,
            ),
        )
        for row in state_usage_rows
    }
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        task = str(record.get("task") or "")
        if task in _EXCLUDED_AUX_TASKS:
            continue
        provider = str(record.get("provider") or "")
        if provider in _LEAD_PROVIDERS:
            model_key = lead_model or ""
        else:
            model_key = f"{provider}/{record.get('response_model') or record.get('model') or ''}"
        if (task, model_key) in present:
            continue
        session = str(record.get("session_id") or "") or None
        totals.absorb(
            agent=_agent_for(
                session=session,
                provider=provider,
                lead_session_id=lead_session_id,
            ),
            model=model_key,
            counts={field: _int(record.get(field)) for field in _KIND_FIELDS},
            turns=1,
        )


def derive_cost_from_hermes(run_dir: Path) -> dict[str, Any]:
    """This Hermes cell's cost, derived from its exported state.db. NEVER raises.

    Returns ``{"phases": {...}, "paused_seconds": float | None}`` — the same
    contract :func:`scripts.run_cumulative.cost_from_disk.derive_cost_from_disk`
    and :func:`scripts.run_cumulative.cost_from_pi.derive_cost_from_pi` return.
    ``phases`` carries one ``total`` bucket (the five token kinds, turns,
    compactions, agents and models) when any usage was observed; an absent
    export or a source with no calls yields ``phases: {}``. No phase split is
    invented from labels: Hermes's billing rule is the whole cell.
    """
    run_dir = Path(run_dir)
    events = _live_events(run_dir / _LIVE_FILENAME)
    lead_model = _first_text(events, "cell.start", "model")
    lead_provider = None if lead_model is None else lead_model.partition("/")[0]
    lead_session_id = _first_text(events, "cell.start", "session_id")

    totals = _PiTotals()
    usage_rows = _state_db_rows(run_dir / _HERMES_STATE_DB)["model_usage"]
    if usage_rows:
        _absorb_model_usage(
            totals,
            usage_rows,
            baseline=_read_baseline(run_dir / _HERMES_BASELINE),
            lead_provider=lead_provider,
            lead_session_id=lead_session_id,
        )
    else:
        _absorb_agent_log(
            totals,
            run_dir / _HERMES_AGENT_LOG,
            lead_provider=lead_provider,
            lead_session_id=lead_session_id,
        )
    _absorb_aux_usage(
        totals,
        run_dir,
        lead_provider=lead_provider,
        lead_model=lead_model,
        lead_session_id=lead_session_id,
        state_usage_rows=usage_rows,
    )

    totals.compactions = sum(1 for event in events if event.get("kind") == "compaction")

    phases: dict[str, Any] = {}
    total = totals.to_dict()
    if total:
        phases["total"] = total

    timeline = _timeline(events)
    paused_seconds: float | None = None
    if timeline.start_ms is not None and timeline.end_ms is not None:
        paused_ms = sum(max(0, end - start) for start, end in timeline.pauses)
        paused_seconds = paused_ms / 1000.0
    return {"phases": phases, "paused_seconds": paused_seconds}


def derive_cost_meta_hermes(run_dir: Path) -> dict[str, Any]:
    """This Hermes cell's served identity, wall and compactions, from ``live.jsonl``.

    Hermes's live stream uses the same event schema opencode's does (``cell.start``
    carries the model, ``cell.end`` the terminal reason, ``pause.*`` the holds,
    ``compaction`` the compactions), so the derivation is the opencode reader's
    own — ONE owner for the wall arithmetic, never a second reading. NEVER
    raises.
    """
    return derive_cost_meta(Path(run_dir))

"""One Pi cell's cost record, derived from Pi's OWN on-disk session JSONL.

WHY A PI READER. :mod:`scripts.run_cumulative.cost_from_disk` reads
``session-db/opencode.db`` — a SQLite file opencode writes and Pi never does.
Pi 1.12.0 writes its session as a JSONL transcript: one header line plus one
entry per record. The runner exports that tree to ``run_dir/pi-session/``
(recursively), and this module derives the SAME output contract
``runner._cost_record`` / ``runner._priced`` already consume from the opencode
reader — one billing seam, two readers selected by the harness's
``session_export`` capability flag.

WHAT IS BILLED (Pi's own usage semantics, verified on the 1.12.0 package):

* Every LEAD assistant message (``entry.type == "message"``,
  ``message.role == "assistant"``) — one turn each. Its ``message.usage``
  carries ``input`` / ``output`` / ``cacheRead`` / ``cacheWrite`` (and
  ``reasoning``, see below).
* Every HELPER's usage, found in the LEAD's transcript: helpers run
  ``--no-session``, so no helper session file exists. Each helper's aggregate
  lands in the lead's ``subagent`` toolResult message entry at
  ``message.details.results[].usage`` (``input``, ``output``, ``cacheRead``,
  ``cacheWrite``, ``turns``), with its model at
  ``message.details.results[].model``.
* Every COMPACTION entry (``entry.type == "compaction"``) — a manual or auto
  compaction summarization is a real provider call, so its ``usage`` is billed
  on the lead's model like an assistant message's. It counts as a compaction,
  NEVER a turn, mirroring the opencode reader's ``type='compaction'`` row.

REASONING IS SPLIT OUT OF OUTPUT, NEVER COUNTED TWICE. Pi's ``usage.output``
ALREADY includes ``usage.reasoning`` (Pi's ``Usage`` type: "reasoning ... is a
subset of output"). The harness convention is disjoint: ``Price.cost_usd``
bills ``output_tokens + reasoning_tokens`` and the results row sums all five
token kinds, so the reader subtracts ``reasoning`` from ``output`` (guarded by
``output >= reasoning``) and reports answers in ``output_tokens``, thinking in
``reasoning_tokens`` — the five-kind sum stays what Pi billed.

TURNS INCLUDE HELPERS. ``total.turns`` is the lead's assistant messages plus
every helper result's ``usage.turns``. The results row adds
``total.helpers.turns`` on top, so this reader emits NO separate ``helpers``
block — that would count the helpers' turns twice.

ABSENT, NEVER ZERO — the same rule the opencode reader follows: no lead
session file means no ``phases`` at all, and an unobserved field is omitted.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .cost_from_disk import _LIVE_FILENAME, _live_events, _timeline, derive_cost_meta

#: The exported Pi session tree, relative to the cell dir. The runner copies
#: ``$PI_CODING_AGENT_DIR/sessions`` here recursively.
_PI_SESSION_DIRNAME = "pi-session"

#: The lead's tool that launches helpers (Pi's official subagent extension).
_SUBAGENT_TOOL = "subagent"

#: The five token kinds ``_PhaseTotals.to_dict()`` emits, in its order.
_KIND_FIELDS = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)


def _count(value: Any) -> int:
    """An int token/turn count; ``0`` for a value that was not carried."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _messages_reasoning(messages: Any) -> int:
    """Sum ``usage.reasoning`` over a helper result's own messages.

    Pi's subagent extension drops ``reasoning`` from its aggregate ``usage``
    (its UsageStats carries no reasoning field), but each helper message's own
    ``usage`` still carries it. Sum it here so the helper's thinking can be
    split out of its output.
    """
    if not isinstance(messages, list):
        return 0
    total = 0
    for entry in messages:
        if not isinstance(entry, Mapping):
            continue
        usage = entry.get("usage")
        if isinstance(usage, Mapping):
            total += _count(usage.get("reasoning"))
    return total


def _read_header(path: Path) -> dict[str, Any] | None:
    """The session header (the first JSON object line), or None."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    value = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                return value if isinstance(value, dict) else None
    except OSError:
        return None
    return None


def _read_records(path: Path) -> list[dict[str, Any]]:
    """Every well-formed JSON object line in a session file; never raises."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _lead_session_file(session_dir: Path) -> Path | None:
    """The LEAD's transcript in the exported Pi session tree, or None.

    The lead is the file whose header carries NO ``parentSession`` (a forked or
    branched session names its parent there). When several are parentless — or
    none is — the newest file is the lead.
    """
    if not session_dir.is_dir():
        return None
    files = [path for path in sorted(session_dir.rglob("*.jsonl")) if path.is_file()]
    if not files:
        return None
    headers = {path: _read_header(path) for path in files}
    session_files = [
        path
        for path in files
        if isinstance(headers[path], dict) and headers[path].get("type") == "session"
    ]
    pool = session_files or files
    parentless = [
        path
        for path in pool
        if not (isinstance(headers[path], dict) and headers[path].get("parentSession"))
    ]
    pool = parentless or pool
    return max(pool, key=lambda path: (_mtime(path), path.name))


def _usage_counts(usage: Mapping[str, Any]) -> dict[str, int]:
    """Pi ``usage`` -> the five token kinds, reasoning split out of output.

    Pi's ``reasoning`` is a SUBSET of ``output``; the harness convention is
    disjoint (``Price.cost_usd`` bills output + reasoning and the results row
    sums all five kinds), so subtract ``reasoning`` from ``output`` (answers
    only) while keeping ``reasoning_tokens`` as the thinking count. The guard
    mirrors ``harness.adapters.pi_client``: reasoning > output leaves output
    unchanged; negative reasoning clamps to 0.
    """
    output = _count(usage.get("output"))
    reasoning = max(0, _count(usage.get("reasoning")))
    if reasoning > 0 and output >= reasoning:
        output -= reasoning
    return {
        "input_tokens": _count(usage.get("input")),
        "output_tokens": output,
        "reasoning_tokens": reasoning,
        "cache_read_tokens": _count(usage.get("cacheRead")),
        "cache_write_tokens": _count(usage.get("cacheWrite")),
    }


def _lead_model_key(message: Mapping[str, Any]) -> str | None:
    """The lead message's ``provider/model`` — the model card's ``full_name``."""
    model = message.get("model")
    if not (isinstance(model, str) and model):
        return None
    provider = message.get("provider")
    if isinstance(provider, str) and provider:
        return f"{provider}/{model}"
    return model


def _helper_model_key(result: Mapping[str, Any]) -> str | None:
    """A helper result's model, as Pi reports it (``provider/model``)."""
    model = result.get("model")
    if isinstance(model, str) and model:
        return model
    return None


class _PiTotals:
    """Additive token, turn, agent and model counters for one Pi lead session."""

    __slots__ = (
        "_agents",
        "_counts",
        "_models",
        "compactions",
        "context_peak",
        "seen",
        "turns",
    )

    def __init__(self) -> None:
        self._counts = {field: 0 for field in _KIND_FIELDS}
        self.turns = 0
        self.compactions = 0
        self.context_peak: int | None = None
        self.seen = False
        self._agents: dict[str, dict[str, Any]] = {}
        self._models: dict[str, dict[str, Any]] = {}

    def _agent(self, agent: str, model: str | None) -> dict[str, Any]:
        entry = self._agents.get(agent)
        if entry is None:
            entry = {
                "model": None,
                **{field: 0 for field in _KIND_FIELDS},
                "turns": 0,
            }
            self._agents[agent] = entry
        if entry["model"] is None and model is not None:
            entry["model"] = model
        return entry

    def _model(self, model: str, agent: str) -> dict[str, Any]:
        entry = self._models.get(model)
        if entry is None:
            entry = {
                **{field: 0 for field in _KIND_FIELDS},
                "turns": 0,
                "agents": set(),
                "price": None,
            }
            self._models[model] = entry
        entry["agents"].add(agent)
        return entry

    def absorb(
        self,
        *,
        agent: str,
        model: str | None,
        counts: Mapping[str, int],
        turns: int,
    ) -> None:
        """Fold one lead message or helper result into every view of it.

        An entry with no tokens and no turns is not observed and changes
        nothing (the opencode reader's ``absorbed()`` rule).
        """
        if turns <= 0 and not any(counts.get(field) for field in _KIND_FIELDS):
            return
        self.seen = True
        for field in _KIND_FIELDS:
            self._counts[field] += counts[field]
        self.turns += turns
        agent_entry = self._agent(agent, model)
        for field in _KIND_FIELDS:
            agent_entry[field] += counts[field]
        agent_entry["turns"] += turns
        if model is None:
            return
        model_entry = self._model(model, agent)
        for field in _KIND_FIELDS:
            model_entry[field] += counts[field]
        model_entry["turns"] += turns

    def to_dict(self) -> dict[str, Any]:
        """Observed fields only; ``{}`` when nothing was observed."""
        if not self.seen:
            return {}
        observed: dict[str, Any] = {
            **self._counts,
            "turns": self.turns,
            "compactions": self.compactions,
        }
        if self.context_peak is not None:
            observed["context_peak"] = self.context_peak
        observed["agents"] = {
            agent: {
                "model": entry["model"],
                **{field: entry[field] for field in _KIND_FIELDS},
                "turns": entry["turns"],
            }
            for agent, entry in self._agents.items()
        }
        if self._models:
            observed["models"] = {
                model: {
                    **{field: entry[field] for field in _KIND_FIELDS},
                    "turns": entry["turns"],
                    "agents": len(entry["agents"]),
                    "price": entry["price"],
                }
                for model, entry in self._models.items()
            }
        return observed


def _absorb_lead(totals: _PiTotals, message: Mapping[str, Any]) -> None:
    """One lead assistant message: its five kinds, one turn, its own model."""
    usage = message.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    totals.absorb(
        agent="lead",
        model=_lead_model_key(message),
        counts=_usage_counts(usage),
        turns=1,
    )
    total_tokens = _count(usage.get("totalTokens"))
    if total_tokens > 0 and (
        totals.context_peak is None or total_tokens > totals.context_peak
    ):
        totals.context_peak = total_tokens


def _absorb_compaction(
    totals: _PiTotals, entry: Mapping[str, Any], *, model: str | None
) -> None:
    """One ``type:"compaction"`` entry: bill its usage, count a compaction, no turn.

    Pi's ``appendCompaction`` writes the summarization as its own entry carrying
    ``usage`` (a real provider call on the lead's model). Its five token kinds
    are billed like a lead assistant message's; the entry is a compaction and
    never a turn. An entry that states no usage still counts as a compaction.
    """
    usage = entry.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    totals.seen = True
    totals.compactions += 1
    totals.absorb(
        agent="lead",
        model=_lead_model_key(entry) or model,
        counts=_usage_counts(usage),
        turns=0,
    )
    total_tokens = _count(usage.get("totalTokens"))
    if total_tokens > 0 and (
        totals.context_peak is None or total_tokens > totals.context_peak
    ):
        totals.context_peak = total_tokens


def _absorb_helpers(
    totals: _PiTotals, message: Mapping[str, Any], call_id: str
) -> None:
    """Every helper result in one lead ``subagent`` toolResult entry."""
    details = message.get("details")
    if not isinstance(details, Mapping):
        return
    results = details.get("results")
    if not isinstance(results, list):
        return
    for place, result in enumerate(results):
        if not isinstance(result, Mapping):
            continue
        usage = result.get("usage")
        usage = usage if isinstance(usage, Mapping) else {}
        # Pi's subagent extension drops ``reasoning`` from its aggregate
        # ``usage`` (its UsageStats carries no reasoning field), so recover
        # the helper's thinking from its own messages, whose per-message
        # ``usage`` still carries it (Pi's reasoning is a subset of output).
        # Only recover when the aggregate left it unset, so a future
        # extension that reports reasoning is never double-counted.
        if _count(usage.get("reasoning")) == 0:
            reasoning = _messages_reasoning(result.get("messages"))
            if reasoning > 0:
                usage = {**usage, "reasoning": reasoning}
        totals.absorb(
            agent=f"helper:{call_id}#{place}",
            model=_helper_model_key(result),
            counts=_usage_counts(usage),
            turns=_count(usage.get("turns")),
        )


def derive_cost_from_pi(run_dir: Path) -> dict[str, Any]:
    """This Pi cell's cost, derived from its exported session JSONL. NEVER raises.

    Returns ``{"phases": {...}, "paused_seconds": float | None}`` — the same
    contract :func:`scripts.run_cumulative.cost_from_disk.derive_cost_from_disk`
    returns. ``phases`` carries one ``total`` bucket (the five token kinds,
    turns, compactions, context peak, agents and models) when any lead or helper
    usage was observed; an absent ``pi-session`` export or an empty transcript
    yields ``phases: {}``. No phase split is invented from labels: Pi's billing
    rule is the whole cell.
    """
    run_dir = Path(run_dir)
    lead_file = _lead_session_file(run_dir / _PI_SESSION_DIRNAME)
    records = _read_records(lead_file) if lead_file is not None else []

    totals = _PiTotals()
    # The lead's current model, from its last assistant message; a compaction
    # entry names no model of its own, so its usage is billed on this one.
    lead_model: str | None = None
    for record in records:
        kind = record.get("type")
        if kind == "compaction":
            _absorb_compaction(totals, record, model=lead_model)
            continue
        if kind != "message":
            continue
        message = record.get("message")
        if not isinstance(message, Mapping):
            continue
        role = message.get("role")
        if role == "assistant":
            model_key = _lead_model_key(message)
            if model_key is not None:
                lead_model = model_key
            _absorb_lead(totals, message)
        elif role == "toolResult" and message.get("toolName") == _SUBAGENT_TOOL:
            call_id = message.get("toolCallId")
            if not (isinstance(call_id, str) and call_id):
                entry_id = record.get("id")
                call_id = entry_id if isinstance(entry_id, str) and entry_id else "call"
            _absorb_helpers(totals, message, call_id)

    phases: dict[str, Any] = {}
    total = totals.to_dict()
    if total:
        phases["total"] = total

    events = _live_events(run_dir / _LIVE_FILENAME)
    timeline = _timeline(events)
    paused_seconds: float | None = None
    if timeline.start_ms is not None and timeline.end_ms is not None:
        paused_ms = sum(max(0, end - start) for start, end in timeline.pauses)
        paused_seconds = paused_ms / 1000.0
    return {"phases": phases, "paused_seconds": paused_seconds}


def derive_cost_meta_pi(run_dir: Path) -> dict[str, Any]:
    """This Pi cell's served identity, wall and compactions, from ``live.jsonl``.

    Pi's live stream uses the same event schema opencode's does (``cell.start``
    carries the model, ``cell.end`` the terminal reason, ``pause.*`` the holds,
    ``compaction`` the compactions), so the derivation is the opencode reader's
    own — ONE owner for the wall arithmetic, never a second reading. NEVER
    raises.
    """
    return derive_cost_meta(Path(run_dir))

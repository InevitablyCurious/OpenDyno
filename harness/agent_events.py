"""NEUTRAL AGENT-EVENT TRANSCRIPT — the run's ``agent-events.jsonl``.

WHY THIS EXISTS
---------------
The board's agent-event feed (``/api/events``) and its PROGRESS context curve
(``control/board/sources/timeline.mjs``) both read ONE run-level file,
``<run>/agent-events.jsonl``, written by ``control/agent-events.mjs`` from the
opencode SSE subscription. A harness with its own event stream and no opencode
serve (Pi's RPC stdio stream) has no control-side subscription, so the harness
writes the same neutral rows itself through this module.

SHAPE
-----
One JSON object per line, one :class:`harness.harness_contract.EventRecord` per
line — the exact BoardEvent shape ``control/events.mjs::mapEvent`` produces for
opencode (``id, kind, type, at, session_id, tool, file, name, detail, text,
truncated``, plus ``context`` on ``session.step.ended`` and a monotonic ``seq``),
so the board renders a Pi cell with the renderer it already uses for opencode.

The builders (:func:`step_started`, :func:`step_ended`, :func:`reasoning_delta`,
:func:`tool_called`, :func:`tool_succeeded`, :func:`tool_failed`) mirror
``mapEvent`` field for field: same kind, same text summary, same 400-char clip
rule, and :func:`context_of` is the same arithmetic as ``mapEvent``'s
``contextOf`` (``sent = input + cache.read + cache.write``;
``used = sent + output + reasoning``).

RULES (same as ``harness/live_stream.py``)
------------------------------------------
Telemetry never kills a run: every append is best-effort, a failed write is
counted and dropped, never raised. Append-only, one line per write, opened
``O_APPEND`` and flushed so concurrent cells of a campaign interleave whole
lines.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from harness.harness_contract import EventRecord

#: Mirrors ``control/agent-events.mjs::AGENT_EVENTS_FILENAME``.
AGENT_EVENTS_FILENAME = "agent-events.jsonl"
#: Mirrors ``control/contract.mjs::EVENT_TEXT_MAX``.
EVENT_TEXT_MAX = 400

#: Cells hang off the campaign as ``<campaign>/variant<X>/cell-NNNN``
#: (``control/runstate.mjs::cellDirForRun``); ``agentEventsPath(runsRoot,
#: runDir)`` joins the CAMPAIGN folder with the filename.
_VARIANT_DIR_RE = re.compile(r"^variant", re.IGNORECASE)
_CELL_DIR_RE = re.compile(r"^cell-\d+$")

#: The tool-input fields ``control/events.mjs::summariseInput`` keeps, in order.
_INPUT_KEYS = (
    "path",
    "command",
    "pattern",
    "query",
    "code",
    "oldString",
    "newString",
    "content",
    "id",
    "name",
    "description",
    "prompt",
)


# ── paths ────────────────────────────────────────────────────────────────────


def agent_events_path(run_root: str | os.PathLike[str]) -> Path:
    """``<run_root>/agent-events.jsonl`` — the path ``agentEventsPath`` joins."""
    return Path(run_root) / AGENT_EVENTS_FILENAME


def agent_events_path_for_cell(cell_run_dir: str | os.PathLike[str]) -> Path | None:
    """The run-level ``agent-events.jsonl`` from one cell's ``run_dir``, or None.

    A cell's run dir is ``<campaign>/variant<X>/cell-NNNN``; the control plane
    reads ``<campaign>/agent-events.jsonl``. Returns None when the path does not
    have that shape (a test or scratch directory), so a file is never written
    outside a real campaign layout.
    """
    cell = Path(cell_run_dir)
    if not _CELL_DIR_RE.match(cell.name):
        return None
    if not _VARIANT_DIR_RE.match(cell.parent.name):
        return None
    return agent_events_path(cell.parent.parent)


# ── mapping helpers (mirror control/events.mjs) ─────────────────────────────


def _clip_text(s) -> tuple[str | None, bool]:
    """``clipText``: truncate payload text and say whether it was cut."""
    t = "" if s is None else str(s)
    if not t:
        return None, False
    if len(t) <= EVENT_TEXT_MAX:
        return t, False
    return t[:EVENT_TEXT_MAX], True


def summarise_input(input_value) -> str | None:
    """``summariseInput``: one short field stands for the whole tool input."""
    if not isinstance(input_value, dict):
        return None
    for key in _INPUT_KEYS:
        v = input_value.get(key)
        if isinstance(v, str) and v:
            return v
    keys = list(input_value.keys())
    if not keys:
        return None
    return f"{len(keys)} arg" + ("" if len(keys) == 1 else "s")


def error_text(err) -> str | None:
    """``errorText``: a human string out of the upstream error shapes."""
    if not err:
        return None
    if isinstance(err, str):
        return err
    if not isinstance(err, dict):
        return None
    message = err.get("message")
    if message is None:
        data = err.get("data")
        if isinstance(data, dict):
            message = data.get("message")
    if message is not None and not isinstance(message, str):
        message = str(message)
    etype = err.get("type")
    etype = etype if isinstance(etype, str) and etype else None
    if message and etype:
        return f"{etype}: {message}"
    if message:
        return message
    if etype:
        return etype
    name = err.get("name")
    return name if isinstance(name, str) and name else None


def _number(value) -> int | float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return 0


def context_of(tokens) -> dict | None:
    """``contextOf``: how full the context was, in tokens.

    ``sent`` is what the step was given, ``used`` what it had grown to when the
    step ended. null when the step stated no size.
    """
    t = tokens if isinstance(tokens, dict) else {}
    cache = t.get("cache") if isinstance(t.get("cache"), dict) else {}
    sent = (
        _number(t.get("input"))
        + _number(cache.get("read"))
        + _number(cache.get("write"))
    )
    used = sent + _number(t.get("output")) + _number(t.get("reasoning"))
    return {"sent": sent, "used": used} if used > 0 else None


def _record(
    type_: str,
    kind: str,
    at: int,
    session_id: str | None,
    *,
    tool: str | None = None,
    name: str | None = None,
    detail: str | None = None,
    text: str | None = None,
    truncated: bool = False,
    context: dict | None = None,
) -> EventRecord:
    return EventRecord(
        id=f"evt_{uuid.uuid4().hex}",
        kind=kind,
        type=type_,
        at=int(at),
        session_id=session_id,
        tool=tool,
        file=None,
        name=name,
        detail=detail,
        text=text,
        truncated=truncated,
        context=context,
    )


# ── the neutral builders (mapEvent shapes, kind/type for kind/type) ─────────


def step_started(at: int, session_id: str | None) -> EventRecord:
    return _record(
        "session.step.started",
        "lifecycle",
        at,
        session_id,
        name="step",
        detail="step started",
    )


def step_ended(at: int, session_id: str | None, tokens) -> EventRecord:
    t = tokens if isinstance(tokens, dict) else {}
    bits = []
    for key, word in (("input", "in"), ("output", "out"), ("reasoning", "reason")):
        value = t.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            bits.append(f"{word} {value}")
    text, truncated = _clip_text(" · ".join(bits) or "step finished")
    return _record(
        "session.step.ended",
        "lifecycle",
        at,
        session_id,
        name="step",
        detail=text,
        text=text,
        truncated=truncated,
        context=context_of(t),
    )


def reasoning_delta(at: int, session_id: str | None, delta) -> EventRecord:
    text, truncated = _clip_text(delta)
    return _record(
        "session.reasoning.delta",
        "thinking",
        at,
        session_id,
        name="thinking",
        detail=text,
        text=text,
        truncated=truncated,
    )


def _tool_name(tool) -> str | None:
    return tool if isinstance(tool, str) else None


def tool_called(at: int, session_id: str | None, tool, input_value) -> EventRecord:
    name = _tool_name(tool)
    text, truncated = _clip_text(summarise_input(input_value))
    return _record(
        "session.tool.called",
        "tool",
        at,
        session_id,
        tool=name,
        name=name if name is not None else "tool",
        detail=text,
        text=text,
        truncated=truncated,
    )


def tool_succeeded(at: int, session_id: str | None, tool, input_value) -> EventRecord:
    name = _tool_name(tool)
    joined = " · ".join(
        part for part in ("status completed", summarise_input(input_value)) if part
    )
    text, truncated = _clip_text(joined)
    return _record(
        "session.tool.success",
        "tool",
        at,
        session_id,
        tool=name,
        name=name if name is not None else "tool",
        detail=text,
        text=text,
        truncated=truncated,
    )


def tool_failed(at: int, session_id: str | None, tool, error) -> EventRecord:
    name = _tool_name(tool)
    text, truncated = _clip_text(error_text(error) or "tool failed")
    return _record(
        "session.tool.failed",
        "error",
        at,
        session_id,
        tool=name,
        name=name if name is not None else "tool",
        detail=text,
        text=text,
        truncated=truncated,
    )


# ── the writer ───────────────────────────────────────────────────────────────


def event_row(record: EventRecord, *, seq: int | None = None) -> dict:
    """One ``agent-events.jsonl`` row for a neutral record (key shape exact)."""
    row = {
        "id": record.id,
        "kind": record.kind,
        "type": record.type,
        "at": record.at,
        "session_id": record.session_id,
        "tool": record.tool,
        "file": record.file,
        "name": record.name,
        "detail": record.detail,
        "text": record.text,
        "truncated": bool(record.truncated),
    }
    # `mapEvent` always states context on session.step.ended (null included).
    if record.context is not None or record.type == "session.step.ended":
        row["context"] = record.context
    if seq is not None:
        row["seq"] = seq
    return row


class AgentEventSink:
    """Append neutral BoardEvent rows to one run's ``agent-events.jsonl``.

    Best-effort, like ``LiveStream``: a failed write is counted and dropped,
    never raised. ``enabled`` is False when no path was supplied, so a harness
    built without the seam pays nothing and writes nothing.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path) if path else None
        self.written = 0
        self.dropped = 0
        self._seq = 0
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.path is not None

    @property
    def seq(self) -> int:
        return self._seq

    def emit(self, record: EventRecord | None) -> bool:
        """Append one row. Returns whether it landed. NEVER raises."""
        if record is None or self.path is None:
            return False
        with self._lock:
            next_seq = self._seq + 1
            row = event_row(record, seq=next_seq)
            try:
                line = json.dumps(row, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                self.dropped += 1
                return False
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
            except OSError:
                self.dropped += 1
                return False
            self._seq = next_seq
            self.written += 1
            return True


__all__ = [
    "AGENT_EVENTS_FILENAME",
    "EVENT_TEXT_MAX",
    "AgentEventSink",
    "agent_events_path",
    "agent_events_path_for_cell",
    "context_of",
    "error_text",
    "event_row",
    "reasoning_delta",
    "step_ended",
    "step_started",
    "summarise_input",
    "tool_called",
    "tool_failed",
    "tool_succeeded",
]

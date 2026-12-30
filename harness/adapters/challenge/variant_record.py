"""One record per cell of what the variant did, measured from outside the variant.

Written to ``<run_dir>/variant.json`` for every real cell:

- ``first_prompt_tokens``: the size of the cell's first model request (input +
  cache read + cache write of the first assistant message, as opencode counts
  it).
- ``tool_calls``: tool calls by name.

None of it changes how a cell runs or is graded; a value that could not be
read is null, never zero.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

VARIANT_RECORD_FILENAME = "variant.json"


def _rows(
    session_db: Path, sql: str, params: tuple[Any, ...] = ()
) -> list[tuple[Any, ...]] | None:
    """Rows from the exported session DB, read-only; None if it cannot be read."""
    if not session_db.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{session_db}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return None
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        _LOG.warning(
            "variant_record session db unreadable path=%s error_class=%s",
            session_db,
            exc.__class__.__name__,
        )
        return None
    finally:
        conn.close()


def _json(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def first_prompt_tokens(session_db: Path, session_id: str | None = None) -> int | None:
    """Tokens in the cell's first model request; None if none was recorded.

    ``session_id`` filters to ONE session (the LEAD's) so a helper's first
    request cannot be mistaken for the cell's; omitted reads the whole DB, the
    pre-helpers default every other caller keeps.
    """
    sql = "SELECT data FROM session_message WHERE type = 'assistant'"
    params: tuple[Any, ...] = ()
    if session_id is not None:
        sql += " AND session_id = ?"
        params = (session_id,)
    sql += " ORDER BY time_created ASC, rowid ASC"
    rows = _rows(session_db, sql, params)
    if rows is None:
        return None
    for (raw,) in rows:
        message = _json(raw)
        tokens = message.get("tokens")
        if not isinstance(tokens, dict):
            continue
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        prompt = sum(
            int(v or 0)
            for v in (tokens.get("input"), cache.get("read"), cache.get("write"))
        )
        if prompt > 0:  # an aborted request reports no tokens
            return prompt
    return None


def tool_calls_by_name(
    session_db: Path, session_id: str | None = None
) -> dict[str, int] | None:
    """Tool calls in the cell, by tool name; None if the DB cannot be read.

    ``session_id`` filters to ONE session (the LEAD's); omitted reads every
    session, the pre-helpers default.
    """
    sql = "SELECT data FROM session_part"
    params: tuple[Any, ...] = ()
    if session_id is not None:
        sql += " WHERE session_id = ?"
        params = (session_id,)
    rows = _rows(session_db, sql, params)
    if rows is None:
        return None
    counts: Counter[str] = Counter()
    for (raw,) in rows:
        part = _json(raw)
        if part.get("type") == "tool":
            counts[str(part.get("name") or "unknown")] += 1
    return dict(sorted(counts.items()))


def compaction_timestamps(
    session_db: Path, session_id: str | None = None
) -> list[int] | None:
    """ms-epoch ``time_created`` of every COMPLETED compaction; None if unreadable.

    WHY ``type = 'compaction'`` AND ``status = 'completed'`` and not the mere
    presence of a compaction message: a 2.7.0 compaction is its own transcript
    message with a ``status``, and a failed or killed rewrite carries
    ``status = 'failed'`` (with an ``error``). The only receipt a FINISHED one
    has is ``status = 'completed'`` — the same receipt
    ``ServeClient.completed_compactions_since`` counts live turns with
    (harness/serve_client.py:507).

    The timestamps, not a count, because the caller splits compactions across a
    cell's build and troubleshooting phases against a wall-clock boundary the
    adapter recorded, and only the DB can say which side each one fell on.

    ``session_id`` filters to ONE session (the LEAD's) so a helper that compacts
    itself is never counted as the lead; omitted reads every session.
    """
    sql = (
        "SELECT time_created FROM session_message "
        "WHERE type = 'compaction' "
        "AND json_extract(data, '$.status') = 'completed' "
    )
    params: tuple[Any, ...] = ()
    if session_id is not None:
        sql += "AND session_id = ? "
        params = (session_id,)
    sql += "ORDER BY time_created ASC, rowid ASC"
    rows = _rows(session_db, sql, params)
    if rows is None:
        return None
    stamps: list[int] = []
    for row in rows:
        try:
            stamps.append(int(row[0]))
        except (IndexError, TypeError, ValueError):
            # A null/garbled time_created is not a compaction we can place on a
            # phase; dropping it keeps the split honest rather than guessing.
            continue
    return stamps


class VariantRecordMixin:
    """Brackets a cell (ChallengeRunner.run_cell) with the variant measurements."""

    def _variant_begin(self, *, run_label: str) -> None:
        """Before the cell: open the record for this cell."""
        _ = run_label
        self._variant_record: dict[str, Any] = {"variant": self.variant}

    def _variant_finish(
        self,
        *,
        run_label: str,
        run_dir: Path,
        session_id: str | None = None,
    ) -> None:
        """After the cell: measure delivery for this cell.

        ``session_id`` is the LEAD's session id: the two per-session figures
        (first prompt, tool calls) are read for that session alone, so a helper's
        request or tool call is never recorded as the cell's. Omitted reads the
        whole DB, the pre-helpers behaviour.
        """
        record = getattr(self, "_variant_record", None)
        if record is None:
            return
        run_dir = Path(run_dir).expanduser().resolve()
        session_db = run_dir / "session-db" / "opencode.db"
        record["first_prompt_tokens"] = first_prompt_tokens(
            session_db, session_id=session_id
        )
        record["tool_calls"] = tool_calls_by_name(session_db, session_id=session_id)
        try:
            (run_dir / VARIANT_RECORD_FILENAME).write_text(
                json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            # The cell already ran and was graded; a lost record is reported,
            # never turned into a failed cell.
            self._progress(
                f"PROGRESS run_label={run_label} step=variant-record "
                f"error=write-failed detail={exc.__class__.__name__}"
            )
            return
        self._progress(
            f"PROGRESS run_label={run_label} step=variant-record "
            f"variant={self.variant} "
            f"first_prompt_tokens={record['first_prompt_tokens']}"
        )

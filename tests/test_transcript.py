"""Stream-lined Markdown session transcripts (harness.adapters.transcript).

Contract under test:
  - a synthetic session DB built on the REAL projection schema
    (session_v2/session_message/session_part) renders a transcript with
    user text verbatim, reasoning verbatim, and tool calls named with their
    input — while tool OUTPUT BODIES are stripped down to char count + exit
    code
  - non-transcriptable parts (step-start) are skipped silently
  - a missing DB is fail-open: returns "absent", never raises, and writes
    the honest one-line notice `_No session transcript available._`
  - the emitted transcript is valid Markdown: it starts with
    `# Session transcript` and every entry heading is `## <n>. <label>`
    with sequential numbering (no gaps)
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from harness.adapters.transcript import read_kept_entries, write_session_transcript

USER_VERBATIM = "USER-SENTINEL-7f3a please fix the login bug before Friday"
REASONING_VERBATIM = (
    "REASONING-SENTINEL-b21c the token expires at midnight UTC, "
    "so the refresh must happen first"
)
LONG_OUTPUT_BODY = "OUTPUT-SENTINEL-9d4e " * 300  # 6300 chars, never emitted
SHOULD_BE_SKIPPED = "STEPSTART-SENTINEL-c8d2 must never reach the transcript"

_ENTRY_HEADING = re.compile(r"^## (\d+)\. ")


def _make_session_db(db_path: Path) -> None:
    """Build a synthetic session DB on the opencode 2.7.0 schema.

    The transcript reads `session_message` rows in time/rowid order: a user
    message carries its prompt text in `data.text` and has NO parts, while
    an assistant message's content lives in `session_part` rows ordered by
    `ordinal`. All three tables (session_v2, session_message, session_part)
    with their ordering columns must exist.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT PRIMARY KEY, time_created INTEGER, directory TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, "
            "time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_part ("
            "message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, "
            "call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute(
            "INSERT INTO session_v2 VALUES (?, ?, ?)",
            ("ses_synth", 1, "/synthetic"),
        )
        messages = [
            (
                "msg_user",
                "user",
                1,
                100,
                {"time": {"created": 100}, "text": USER_VERBATIM},
            ),
            (
                "msg_reasoning",
                "assistant",
                2,
                200,
                {
                    "time": {"created": 200},
                    "agent": "build",
                    "model": {"id": "m", "providerID": "p"},
                    "content": [],
                    "finish": "stop",
                },
            ),
            (
                "msg_tool",
                "assistant",
                3,
                300,
                {
                    "time": {"created": 300},
                    "agent": "build",
                    "model": {"id": "m", "providerID": "p"},
                    "content": [],
                    "finish": "tool-calls",
                },
            ),
        ]
        for msg_id, mtype, ms_seq, created, data in messages:
            conn.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    msg_id,
                    "ses_synth",
                    mtype,
                    ms_seq,
                    created,
                    created,
                    json.dumps(data),
                ),
            )
        parts = [
            (
                "msg_reasoning",
                0,
                "reasoning",
                {"type": "reasoning", "text": REASONING_VERBATIM},
            ),
            (
                "msg_tool",
                0,
                "step-start",
                {"type": "step-start", "text": SHOULD_BE_SKIPPED},
            ),
            (
                "msg_tool",
                1,
                "tool",
                {
                    "type": "tool",
                    "id": "call_1",
                    "name": "shell",
                    "executed": False,
                    "state": {
                        "status": "completed",
                        "input": {"command": "echo hi"},
                        "content": [{"type": "text", "text": LONG_OUTPUT_BODY}],
                        "metadata": {"exit": 0},
                    },
                },
            ),
        ]
        for message_id, ordinal, ptype, data in parts:
            conn.execute(
                "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    "ses_synth",
                    ordinal,
                    ptype,
                    None,
                    300 + ordinal,
                    300 + ordinal,
                    json.dumps(data),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def test_synthetic_db_verbatim_named_stripped(tmp_path: Path) -> None:
    """(a) user/reasoning verbatim, tool named, tool output stripped."""
    db_path = tmp_path / "opencode.db"
    transcript_path = tmp_path / "transcript.md"
    _make_session_db(db_path)

    status = write_session_transcript(db_path, transcript_path)

    assert status == "ok"
    content = transcript_path.read_text(encoding="utf-8")
    # user text and reasoning survive verbatim, correctly labeled
    assert USER_VERBATIM in content
    assert REASONING_VERBATIM in content
    assert "## 1. User" in content
    assert "## 2. Reasoning" in content
    # the tool call is named and its input shown
    assert "tool: shell" in content
    assert '**input:** `{"command":"echo hi"}`' in content
    # the tool OUTPUT BODY is stripped: only size + exit code survive
    assert LONG_OUTPUT_BODY not in content
    assert "OUTPUT-SENTINEL-9d4e" not in content
    expected_output_line = f"**output:** {len(LONG_OUTPUT_BODY)} chars, exit 0"
    assert expected_output_line in content
    # non-transcriptable parts are skipped silently
    assert SHOULD_BE_SKIPPED not in content


def test_missing_db_writes_honest_notice(tmp_path: Path) -> None:
    """(b) missing DB -> "absent", does not raise, honest one-line notice."""
    transcript_path = tmp_path / "transcript.md"

    # fail-open: this call must NOT raise
    status = write_session_transcript(
        tmp_path / "nope" / "opencode.db", transcript_path
    )

    assert status == "absent"
    content = transcript_path.read_text(encoding="utf-8")
    assert "_No session transcript available._" in content


def test_transcript_is_valid_markdown(tmp_path: Path) -> None:
    """(c) header present, entry headings `## <n>. ` sequential, non-empty."""
    db_path = tmp_path / "opencode.db"
    transcript_path = tmp_path / "transcript.md"
    _make_session_db(db_path)

    status = write_session_transcript(db_path, transcript_path)
    assert status == "ok"

    content = transcript_path.read_text(encoding="utf-8")
    assert content  # non-empty
    assert content.startswith("# Session transcript")

    numbers: list[int] = []
    for line in content.splitlines():
        if line.startswith("## "):
            match = _ENTRY_HEADING.match(line)
            assert match is not None, f"malformed entry heading: {line!r}"
            numbers.append(int(match.group(1)))
    # sequential renumbering, no gaps: user, reasoning, tool (step-start
    # is skipped and does not consume a number)
    assert numbers == list(range(1, len(numbers) + 1))
    assert numbers == [1, 2, 3]


def _make_two_session_db(db_path: Path) -> None:
    """A lead session and a helper session in the same exported DB."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT PRIMARY KEY, time_created INTEGER, directory TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, "
            "time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_part ("
            "message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, "
            "call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute("INSERT INTO session_v2 VALUES (?, ?, ?)", ("ses_lead", 1, "/s"))
        conn.execute("INSERT INTO session_v2 VALUES (?, ?, ?)", ("ses_helper", 2, "/s"))
        turns = [
            (
                "ses_lead",
                "msg_lead_u",
                100,
                "user",
                {"time": {"created": 100}, "text": "LEAD-PROMPT"},
                None,
            ),
            (
                "ses_lead",
                "msg_lead_a",
                200,
                "assistant",
                {
                    "time": {"created": 200},
                    "agent": "build",
                    "model": {"id": "m", "providerID": "p"},
                    "content": [],
                    "finish": "stop",
                },
                {"type": "text", "text": "LEAD-ANSWER"},
            ),
            (
                "ses_helper",
                "msg_helper_u",
                300,
                "user",
                {"time": {"created": 300}, "text": "HELPER-PROMPT"},
                None,
            ),
            (
                "ses_helper",
                "msg_helper_a",
                400,
                "assistant",
                {
                    "time": {"created": 400},
                    "agent": "build",
                    "model": {"id": "m", "providerID": "p"},
                    "content": [],
                    "finish": "stop",
                },
                {"type": "text", "text": "HELPER-ANSWER"},
            ),
        ]
        seq_by_session: dict[str, int] = {}
        for sid, mid, created, mtype, mdata, part in turns:
            seq_by_session[sid] = seq_by_session.get(sid, 0) + 1
            conn.execute(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    mid,
                    sid,
                    mtype,
                    seq_by_session[sid],
                    created,
                    created,
                    json.dumps(mdata),
                ),
            )
            if part is not None:
                conn.execute(
                    "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        mid,
                        sid,
                        0,
                        part["type"],
                        None,
                        created + 1,
                        created + 1,
                        json.dumps(part),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def test_each_session_gets_its_own_heading(tmp_path: Path) -> None:
    """A lead session and a helper session are separated by a heading each."""
    db_path = tmp_path / "opencode.db"
    transcript_path = tmp_path / "transcript.md"
    _make_two_session_db(db_path)

    assert write_session_transcript(db_path, transcript_path) == "ok"
    content = transcript_path.read_text(encoding="utf-8")

    lead_heading = content.index("# session ses_lead")
    helper_heading = content.index("# session ses_helper")
    # Each heading heads its own session's entries, in session order.
    assert lead_heading < content.index("LEAD-PROMPT") < helper_heading
    assert helper_heading < content.index("HELPER-PROMPT")
    # One running sequence across sessions, not reset per session.
    assert "## 1. User" in content
    assert "## 3. User" in content

    # read_kept_entries stays flat for the mapping consumer, same running seq.
    entries = read_kept_entries(db_path)
    assert [entry["seq"] for entry in entries] == [1, 2, 3, 4]
    assert [entry["text"] for entry in entries] == [
        "LEAD-PROMPT",
        "LEAD-ANSWER",
        "HELPER-PROMPT",
        "HELPER-ANSWER",
    ]


def _make_large_session_db(db_path: Path, *, turns: int = 200) -> int:
    """Build a 2.7.0-schema DB with ``turns`` user/assistant pairs (400 msgs).

    Each assistant turn carries a text ``session_part`` and every fifth
    assistant turn also carries a tool part at ordinal 1. Returns the number
    of kept entries (user + assistant text + tool) the DB should produce.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT PRIMARY KEY, time_created INTEGER, directory TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_message ("
            "id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER, "
            "time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_part ("
            "message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, "
            "call_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)"
        )
        conn.execute(
            "INSERT INTO session_v2 VALUES (?, ?, ?)",
            ("ses_large", 1, "/large"),
        )
        message_rows = []
        part_rows = []
        seq = 0
        ts = 1_000
        for turn in range(1, turns + 1):
            seq += 1
            ts += 1
            message_rows.append(
                (
                    f"msg_u_{turn:03d}",
                    "ses_large",
                    "user",
                    seq,
                    ts,
                    ts,
                    json.dumps({"time": {"created": ts}, "text": f"USER-{turn:03d}"}),
                )
            )
            seq += 1
            ts += 1
            message_rows.append(
                (
                    f"msg_a_{turn:03d}",
                    "ses_large",
                    "assistant",
                    seq,
                    ts,
                    ts,
                    json.dumps(
                        {
                            "time": {"created": ts},
                            "agent": "build",
                            "model": {"id": "m", "providerID": "p"},
                            "content": [],
                            "finish": "stop",
                        }
                    ),
                )
            )
            part_rows.append(
                (
                    f"msg_a_{turn:03d}",
                    "ses_large",
                    0,
                    "text",
                    None,
                    ts + 1,
                    ts + 1,
                    json.dumps({"type": "text", "text": f"ASSISTANT-{turn:03d}"}),
                )
            )
            if turn % 5 == 0:
                part_rows.append(
                    (
                        f"msg_a_{turn:03d}",
                        "ses_large",
                        1,
                        "tool",
                        None,
                        ts + 2,
                        ts + 2,
                        json.dumps(
                            {
                                "type": "tool",
                                "id": f"call_{turn}",
                                "name": "shell",
                                "executed": False,
                                "state": {
                                    "status": "completed",
                                    "input": {"command": f"echo {turn}"},
                                    "content": [{"type": "text", "text": "x" * 10}],
                                    "metadata": {"exit": 0},
                                },
                            }
                        ),
                    )
                )
        conn.executemany(
            "INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", message_rows
        )
        conn.executemany(
            "INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)", part_rows
        )
        conn.commit()
    finally:
        conn.close()
    return turns + len(part_rows)


def test_400_message_ordering_and_transcript(tmp_path: Path) -> None:
    """400 messages: read_kept_entries order/labels and the transcript match."""
    db_path = tmp_path / "opencode.db"
    transcript_path = tmp_path / "transcript.md"
    expected = _make_large_session_db(db_path, turns=200)  # 400 messages
    assert expected == 440  # 200 user + 200 assistant text + 40 tool

    entries = read_kept_entries(db_path)
    assert len(entries) == expected
    assert [entry["seq"] for entry in entries] == list(range(1, expected + 1))

    text_entries = [entry for entry in entries if entry["type"] != "tool"]
    tool_entries = [entry for entry in entries if entry["type"] == "tool"]
    assert [entry["role"] for entry in text_entries if entry["role"]] == ["user"] * 200
    assert [entry["label"] for entry in text_entries] == ["User", "Assistant"] * 200
    assert [entry["text"] for entry in text_entries] == [
        value
        for turn in range(1, 201)
        for value in (f"USER-{turn:03d}", f"ASSISTANT-{turn:03d}")
    ]
    # Every fifth assistant turn's trailing entry is its tool call.
    assert len(tool_entries) == 40
    assert entries[10]["type"] == "tool"
    assert entries[10]["label"] is None
    assert [entry["part"]["name"] for entry in tool_entries] == ["shell"] * 40

    assert write_session_transcript(db_path, transcript_path) == "ok"
    content = transcript_path.read_text(encoding="utf-8")
    heading_numbers: list[int] = []
    for line in content.splitlines():
        if line.startswith("## "):
            match = _ENTRY_HEADING.match(line)
            assert match is not None, f"malformed entry heading: {line!r}"
            heading_numbers.append(int(match.group(1)))
    assert len(heading_numbers) == expected
    assert heading_numbers == list(range(1, expected + 1))
    assert content.count("## ") == expected

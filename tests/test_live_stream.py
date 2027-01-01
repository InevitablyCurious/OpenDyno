"""The live-stream contract (docs/live-stream.md).

These pin the promises a THIRD-PARTY backend is told it can rely on. Breaking
one of these breaks every backend that integrated against the spec, which is
the whole point of having a spec.
"""

import json
import time

from harness.live_stream import (
    CORE_KINDS,
    ENV_NS,
    ENV_PATH,
    HEARTBEAT_INTERVAL_S,
    HELPER_FIELDS,
    HELPER_STATES,
    REVIEW_FIELDS,
    REVIEW_STATES,
    SCHEMA_VERSION,
    STREAM_FILENAME,
    Heartbeat,
    LiveStream,
)


def _lines(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_stream_lives_beside_run_artifacts_not_in_a_backend_state_dir(tmp_path):
    # Rule 5: hosting this inside a backend's state dir makes the A variant
    # go dark, because OpenDyno leaves the variantA worktree deliberately unbound.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    assert s.path == tmp_path / STREAM_FILENAME


def test_envelope_shape_is_the_documented_one(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit("cell.start", cell_seq=0, session_id="ses_abc", variant="a")
    (rec,) = _lines(s.path)
    assert rec["v"] == SCHEMA_VERSION
    assert rec["kind"] == "cell.start"
    assert rec["run_id"] == "r1"
    assert rec["session_id"] == "ses_abc"
    assert isinstance(rec["ts"], int)


def test_none_fields_are_omitted_never_written_as_null(tmp_path):
    # Absence is its own state on the board; a null on the wire is
    # indistinguishable from "this producer does not set that field".
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit("cell.start", session_id="ses_abc", variant=None)
    (rec,) = _lines(s.path)
    assert "variant" not in rec


def test_compaction_line_null_is_preserved_not_dropped(tmp_path):
    # ONE exception to the null-dropping rule: on a "compaction" record a
    # null `line` means the compaction-line rule is OFF, a state distinct
    # from absence, so the key is always written.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit(
        "compaction",
        who="harness",
        status="done",
        size_before=50000,
        line=None,
        duration_ms=0,
    )
    (rec,) = _lines(s.path)
    assert "line" in rec and rec["line"] is None

    # The key's value passes through unchanged when the rule is on.
    b = LiveStream.for_run(tmp_path / "b", run_id="r1")
    b.emit("compaction", who="harness", status="done", line=70)
    (rec_b,) = _lines(b.path)
    assert rec_b["line"] == 70

    # The exception is scoped to compaction: any other kind still drops None.
    c = LiveStream.for_run(tmp_path / "c", run_id="r1")
    c.emit("cell.start", session_id="x", variant=None)
    (rec_c,) = _lines(c.path)
    assert "variant" not in rec_c


def test_cell_start_carries_the_serve_port(tmp_path):
    # The board discovers each cell's live-view host port from this record —
    # the manifest/status only land at cell END. These field NAMES are the
    # contract between the harness writer and the board's reader.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit(
        "cell.start",
        session_id="ses_abc",
        serve_host_port=18432,
        serve_url="http://127.0.0.1:18432",
    )
    (rec,) = _lines(s.path)
    assert rec["serve_host_port"] == 18432
    assert rec["serve_url"] == "http://127.0.0.1:18432"


def test_ext_payload_is_opaque_and_passes_through_untouched(tmp_path):
    # The modularity claim: the harness does not read, validate or reshape a
    # backend's data. Anything JSON-serialisable survives byte for byte.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    payload = {"marks": 3, "nested": {"a": [1, 2, {"b": None}]}, "unicode": "café"}
    s.ext("acme.recall", "recall.served", payload, session_id="ses_abc")
    (rec,) = _lines(s.path)
    assert rec["kind"] == "ext"
    assert rec["ns"] == "acme.recall"
    assert rec["type"] == "recall.served"
    assert rec["data"] == payload


def test_append_only_across_many_writes(tmp_path):
    # Rule 2: a reader that consumed N lines can consume from N+1 forever.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    for i in range(50):
        s.emit("gate.result", attempt=1, id=f"g{i}", status="pass")
    recs = _lines(s.path)
    assert len(recs) == 50
    assert [r["id"] for r in recs] == [f"g{i}" for i in range(50)]


def test_two_producers_interleave_whole_lines(tmp_path):
    # Rule 3: the harness and a backend hold separate handles to one file.
    harness = LiveStream.for_run(tmp_path, run_id="r1")
    backend = LiveStream(harness.path)
    for i in range(20):
        harness.emit("gate.result", id=f"g{i}", status="pass")
        backend.ext("acme.recall", "recall.served", {"i": i})
    recs = _lines(harness.path)  # every line parses => none were shredded
    assert len(recs) == 40
    assert sum(r["kind"] == "ext" for r in recs) == 20


def test_a_write_failure_is_dropped_never_raised(tmp_path):
    # Rule 1: telemetry must never kill a run.
    s = LiveStream(tmp_path / "nope" / "x")
    (tmp_path / "nope").write_text("i am a file, not a directory")
    assert s.emit("cell.start", session_id="ses_abc") is False
    assert s.dropped == 1
    assert s.ok is False


def test_unserialisable_payload_degrades_instead_of_losing_the_record(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    assert s.ext("acme.recall", "weird", {"path": tmp_path, "set": {1, 2}}) is True
    (rec,) = _lines(s.path)
    assert rec["ns"] == "acme.recall"


def test_backend_side_from_env_is_the_whole_integration_surface(tmp_path):
    target = tmp_path / STREAM_FILENAME
    backend = LiveStream.from_env({ENV_PATH: str(target)})
    assert backend is not None
    backend.ext("acme.recall", "recall.served", {"hits": 3})
    assert _lines(target)[0]["ns"] == "acme.recall"


def test_absent_env_means_no_telemetry_wanted_not_an_error(tmp_path):
    # A backend outside a benchmark run must carry on, never raise.
    assert LiveStream.from_env({}) is None


def test_env_export_carries_path_and_namespace(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    env = s.env("acme.plugin")
    assert env[ENV_PATH] == str(tmp_path / STREAM_FILENAME)
    assert env[ENV_NS] == "acme.plugin"
    assert LiveStream.from_env(env) is not None


def test_no_namespace_exports_path_only(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    assert ENV_NS not in s.env("")


# ── helper records ───────────────────────────────────────────────────────────
#
# RESEARCH-HELPERS D3: one line per helper round, the whole truth about that
# round. The helper's id must NEVER stand in `session_id`, or the board takes
# the helper for one of the run's own sessions.


def test_helper_is_a_core_kind():
    assert "helper" in CORE_KINDS
    assert set(HELPER_STATES) == {"working", "finished", "error", "aborted", "unknown"}
    assert "tokens" in HELPER_FIELDS


def test_review_is_a_core_kind():
    assert "review" in CORE_KINDS
    assert set(REVIEW_STATES) == {"working", "finished", "cut"}
    assert "session_id" in REVIEW_FIELDS


def test_review_record_shape_drops_none_fields(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit(
        "review",
        session_id="ses_lead",
        state="working",
        started_at=1798487940000,
        ended_at=None,
    )
    (rec,) = _lines(s.path)
    assert rec["kind"] == "review"
    assert rec["session_id"] == "ses_lead"
    assert rec["state"] == "working"
    assert rec["started_at"] == 1798487940000
    assert "ended_at" not in rec


def test_helper_record_keeps_lead_session_id_and_helper_id_apart(tmp_path):
    s = LiveStream.for_run(tmp_path, run_id="r1")
    tokens = {
        "input": 1200,
        "output": 340,
        "reasoning": 56,
        "cache_read": 789,
        "cache_write": 12,
        "turns": 3,
        "cost_usd": 0.0125,
    }
    s.emit(
        "helper",
        cell_seq=3,
        session_id="ses_lead",
        helper_id="ses_h",
        round=1,
        level=1,
        parent_id=None,
        name="Check the doubling cube",
        agent="general",
        model="deepseek/deepseek-v4.1-flash",
        state="working",
        started_at=1798487940000,
        ended_at=None,
        used=41250,
        size=262144,
        tokens=tokens,
        error=None,
        lead_waiting=True,
    )
    (rec,) = _lines(s.path)
    assert set(rec) == {
        "v",
        "ts",
        "kind",
        "run_id",
        "cell_seq",
        *HELPER_FIELDS,
    } - {"parent_id", "ended_at", "error"}
    assert rec["kind"] == "helper"
    assert rec["run_id"] == "r1"
    assert rec["cell_seq"] == 3
    assert rec["session_id"] == "ses_lead"
    assert rec["helper_id"] == "ses_h"
    assert rec["round"] == 1
    assert rec["level"] == 1
    assert rec["name"] == "Check the doubling cube"
    assert rec["agent"] == "general"
    assert rec["model"] == "deepseek/deepseek-v4.1-flash"
    assert rec["state"] == "working"
    assert rec["started_at"] == 1798487940000
    assert rec["used"] == 41250
    assert rec["size"] == 262144
    assert rec["tokens"] == tokens
    assert rec["lead_waiting"] is True


def test_helper_record_none_fields_are_dropped(tmp_path):
    # D3: what we don't know is null, and emit drops nulls — the key is absent.
    s = LiveStream.for_run(tmp_path, run_id="r1")
    s.emit(
        "helper",
        session_id="ses_lead",
        helper_id="ses_h",
        round=1,
        parent_id=None,
        ended_at=None,
        tokens=None,
        error=None,
        state="finished",
    )
    (rec,) = _lines(s.path)
    assert "parent_id" not in rec
    assert "ended_at" not in rec
    assert "error" not in rec
    assert "tokens" not in rec


# ── heartbeat ────────────────────────────────────────────────────────────────
#
# The one kind that is not a transition. Every other record marks something
# HAPPENING, and a wedged cell stops producing those — so a stream of them can
# say what occurred but never whether anything still is. Before this existed,
# four surfaces each invented a liveness proxy (log mtime, the serve event
# feed, a `ps` scan, the TUI mirror's child handle) and the log-mtime one put
# "CELL STALLED" in the header of a cell that was mid-turn.


def test_heartbeat_beats_on_wall_time_and_carries_the_phase(tmp_path):
    stream = LiveStream.for_run(tmp_path, run_id="r1")
    hb = Heartbeat(stream, interval_s=0.05, cell_seq=0)
    # TWO SPELLINGS OF ONE PHASE: the string the board regexes, and the
    # structured label from harness.prompt_pack.phase_label. Both ride every
    # beat after this call, so a reader can key on either.
    hb.set_phase(
        "initial-chunk-1",
        attempt=1,
        label={"phase_index": 1, "phase_name": "x", "phase_kind": "build"},
    )
    hb.start()
    try:
        _wait_for(lambda: len(_lines(tmp_path / STREAM_FILENAME)) >= 3)
    finally:
        hb.stop()

    beats = [r for r in _lines(tmp_path / STREAM_FILENAME) if r["kind"] == "heartbeat"]
    assert len(beats) >= 3, "a heartbeat must beat on a clock, not on work"
    assert beats[-1]["phase"] == "initial-chunk-1"
    # The phase string is the DRIVE phase; the label is the same phase's
    # structured identity, flattened in unchanged — never a second spelling.
    assert beats[-1]["phase_index"] == 1
    assert beats[-1]["phase_name"] == "x"
    assert beats[-1]["phase_kind"] == "build"
    assert beats[-1]["attempt"] == 1
    assert beats[-1]["cell_seq"] == 0
    # since_ms is monotonic: a reader uses it to tell a fresh cell from a long one.
    assert beats[-1]["since_ms"] >= beats[0]["since_ms"]


def test_the_first_beat_is_synchronous(tmp_path):
    # Waiting a full interval would leave a window at cell start where the
    # stream holds no heartbeat — indistinguishable, to a reader, from a
    # harness that never had one, which reads as "unknown" and blinds the board.
    stream = LiveStream.for_run(tmp_path, run_id="r1")
    hb = Heartbeat(stream, interval_s=3600)
    hb.start()
    try:
        assert len(_lines(tmp_path / STREAM_FILENAME)) == 1
    finally:
        hb.stop()


def test_stopping_is_immediate_and_final(tmp_path):
    # Nothing may beat after stop(): the harness writes `cell.end` right after,
    # and a late beat would tell a reader the cell is still going.
    stream = LiveStream.for_run(tmp_path, run_id="r1")
    hb = Heartbeat(stream, interval_s=0.05)
    hb.start()
    _wait_for(lambda: len(_lines(tmp_path / STREAM_FILENAME)) >= 2)
    hb.stop()
    settled = len(_lines(tmp_path / STREAM_FILENAME))
    time.sleep(0.25)
    assert len(_lines(tmp_path / STREAM_FILENAME)) == settled


def test_a_heartbeat_that_cannot_be_written_never_fails_the_cell(tmp_path):
    # DESIGN RULE 1. An unwritable stream stops the SIGNAL — which correctly
    # reads as a stall — and must never stop the RUN.
    # Genuinely unwritable: a FILE stands where the stream's parent directory
    # would have to be, so the mkdir the writer does on demand cannot succeed.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    stream = LiveStream(blocker / "nested" / STREAM_FILENAME)
    hb = Heartbeat(stream, interval_s=0.05)
    hb.start()
    time.sleep(0.15)
    hb.stop()  # no raise
    assert stream.ok is False, "the stream knows it is failing"
    assert stream.written == 0


def test_heartbeat_carries_lead_waiting_and_drops_it_when_unset(tmp_path):
    stream = LiveStream.for_run(tmp_path, run_id="r1")
    hb = Heartbeat(stream, interval_s=3600)
    # Nobody said: the key is absent (None is dropped by emit).
    hb.beat()
    # Waiting: True rides the beat.
    hb.set_lead_waiting(True)
    hb.beat()
    # Not waiting: False is a real answer, NOT absence — it must be written.
    hb.set_lead_waiting(False)
    hb.beat()
    # Reset to "nobody said": absent again.
    hb.set_lead_waiting(None)
    hb.beat()
    beats = _lines(tmp_path / STREAM_FILENAME)
    assert [b["kind"] for b in beats] == ["heartbeat"] * 4
    assert "lead_waiting" not in beats[0]
    assert beats[1]["lead_waiting"] is True
    assert beats[2]["lead_waiting"] is False
    assert "lead_waiting" not in beats[3]


def test_a_heartbeat_with_no_stream_is_inert(tmp_path):
    # An adapter that predates the live stream hands None; it must not crash.
    hb = Heartbeat(None, interval_s=0.01)
    hb.start()
    hb.set_phase("x")
    assert hb.beat() is False
    hb.stop()


def test_the_beat_thread_is_a_daemon_and_cannot_hold_the_process_open(tmp_path):
    stream = LiveStream.for_run(tmp_path, run_id="r1")
    hb = Heartbeat(stream, interval_s=0.05)
    hb.start()
    try:
        assert hb._thread is not None and hb._thread.daemon
    finally:
        hb.stop()


def test_the_interval_leaves_headroom_under_the_stall_threshold(tmp_path):
    # The board stalls a cell at 900s of silence. 15s beats is 60 missed beats,
    # so a slow disk or a GC pause cannot be mistaken for a wedge. If either
    # number moves, this is the assertion that says so.
    assert HEARTBEAT_INTERVAL_S <= 30.0
    assert 900 / HEARTBEAT_INTERVAL_S >= 20


def _wait_for(pred, timeout_s: float = 3.0) -> None:
    """Poll until `pred` holds. Beats are produced by a thread on a clock, so a
    fixed sleep would either be flaky or slow; this is neither."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached within timeout")

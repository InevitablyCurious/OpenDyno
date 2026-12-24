"""Grading-free unit tests for the fault-plant framework (v2 schema).

Covers word-boundary phrase matching, schema validation (including the board
`layer`/`baseline` fields), the board phase's exclusion from the engine+AI fast
tier, the port allocator's reserved block, xfail evaluation (FINDING vs XPASS vs
FAIL), the additive first/repeat merge, the no-earlier-stage-tells rule, the
per-row timeout + one-shot boot-flake retry policy, the two-phase (fast tier
then server tier) scheduler, and the scope-equivalence pin that
`BackendAdapter.select_checks` is `PromptPack.cumulative_checks` for every
phase — no grader, no node, well under a second.
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.prompt_pack import PromptPack
from tools.faults import adapters
from tools.faults import catalogue as cat
from tools.faults.adapters import BackendAdapter, PieceAdapter
from tools.faults.grade import _descendants, _kill_process_group_and_tree
from tools.faults.ports import RESERVED, free_blocks
from tools.faults.run import (
    STATUSES,
    _exit_code,
    _grade_all,
    _is_boot_flake,
    _is_boot_port_timeout,
    _phrase_in,
    _retry_allowed,
    _run_row_with_retry,
    _text_ok,
    _timeout_record,
    evaluate,
)

# --- matching semantics (F1) -------------------------------------------------


def test_single_word_needle_does_not_match_inside_longer_word():
    assert not _phrase_in("white", "hit")
    assert not _phrase_in("disagree", "agree")
    assert not _phrase_in("checkers", "checker")


def test_phrase_matches_as_whole():
    assert _phrase_in("white to play a 4 and 5", "white")
    assert _phrase_in("white to play a 4 and 5", "white to play")
    assert not _phrase_in("white to play a 4 and 5", "white to play a 4 and 6")


def test_case_insensitive_and_whitespace_normalised():
    assert _phrase_in("White to play a 4 and 5", "white to play")
    assert _phrase_in("white   to\nplay", "white to play")


def test_punctuation_anchors_still_match():
    assert _phrase_in("Their checks: the move-chooser picked it", "move-chooser")
    assert _phrase_in("POST /api/state", "/api/state")
    assert _phrase_in("offers the 6->2", "6->2")


def test_truncation_boundary():
    # a phrase ending exactly at the 400-char truncation (… suffix) still matches
    assert _phrase_in("the line was cut …frozen turn…", "frozen turn")
    # a phrase whose tail the cut removed does NOT match
    assert not _phrase_in("the line was cut …frozen turn…", "frozen turn with")


# --- first / repeat additive merge (F4) --------------------------------------


def test_first_repeat_do_not_leak():
    text = {
        "must": ["common"],
        "first": {"must": ["first only"]},
        "repeat": {"must": ["repeat only"]},
    }
    assert _text_ok(text, "common and first only", "common and repeat only").ok
    # a first-only fragment absent from repeat must still pass
    assert _text_ok(
        {"must": ["common"], "first": {"must": ["first only"]}},
        "common and first only",
        "common",
    ).ok
    # a repeat-only fragment absent from first must still pass
    assert _text_ok(
        {"must": ["common"], "repeat": {"must": ["repeat only"]}},
        "common",
        "common and repeat only",
    ).ok
    # but a first-only fragment required on first must fail when absent there
    assert not _text_ok(
        {"must": ["common"], "first": {"must": ["first only"]}},
        "common only",
        "common",
    ).ok


def test_additive_merge_applies_base_to_overridden_pass():
    res = _text_ok(
        {"must": ["base phrase"], "first": {"must": ["first extra"]}},
        "base phrase and first extra",
        "base phrase",
    )
    assert res.ok


def test_missing_phrase_is_named_in_problems():
    res = _text_ok({"must": ["frozen"]}, "wrong line", "wrong line")
    assert not res.ok
    assert any("frozen" in p and "missing" in p for p in res.problems)


# --- schema validation (F6) --------------------------------------------------


def _valid_row(**over):
    row = {
        "id": "T-1",
        "phase": "engine",
        "rule": "a rule",
        "side": "both",
        "spec": "",
        "plant": {"replace": [{"file": "src/game.ts", "old": "o", "new": "n"}]},
        "checks": 1,
        "expect": {"told": {"check": "G49", "stage": 11}, "text": {"must": ["x"]}},
    }
    row.update(over)
    return row


def test_v1_row_without_axis_still_valid():
    cat.validate_row(_valid_row())


def test_side_axis_requires_side():
    row = _valid_row()
    del row["side"]
    with pytest.raises(ValueError, match="side"):
        cat.validate_row(row)


def test_bad_axis_rejected():
    with pytest.raises(ValueError, match="axis"):
        cat.validate_row(_valid_row(axis="bogus"))


def test_difficulty_axis_requires_difficulty():
    row = _valid_row(axis="difficulty")
    del row["side"]
    with pytest.raises(ValueError, match="difficulty"):
        cat.validate_row(row)


def test_difficulty_axis_valid():
    row = _valid_row(axis="difficulty", difficulty="easy")
    del row["side"]
    cat.validate_row(row)


def test_xfail_told_null_requires_should_own_and_text():
    base = {"told": None, "xfail": {"class": "C17", "finding": "F", "note": "n"}}
    with pytest.raises(ValueError, match="should_own"):
        cat.validate_row(_valid_row(expect=dict(base, text={"must": ["x"]})))
    with pytest.raises(ValueError, match="text"):
        cat.validate_row(_valid_row(expect=dict(base, should_own="s")))


def test_xfail_carries_text():
    row = _valid_row(
        expect={
            "told": None,
            "should_own": "s",
            "text": {"must": ["x"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    )
    cat.validate_row(row)


# --- board layer/baseline schema (v2.2) --------------------------------------


def test_board_layer_required_and_bounded():
    # a board row without a layer measures nothing: the layer decides the checks
    with pytest.raises(ValueError, match="layer"):
        cat.validate_row(_valid_row(phase="board"))
    for layer in (1, 3):
        cat.validate_row(_valid_row(phase="board", layer=layer))
    # off-range, boolean (a bool is an int in Python) and string layers are refused
    for bad in (0, 4, True, "1"):
        with pytest.raises(ValueError, match="layer"):
            cat.validate_row(_valid_row(phase="board", layer=bad))


def test_layer_rejected_for_non_board():
    with pytest.raises(ValueError, match="layer"):
        cat.validate_row(_valid_row(layer=1))  # phase defaults to engine
    with pytest.raises(ValueError, match="layer"):
        cat.validate_row(_valid_row(phase="server", layer=2))
    cat.validate_row(_valid_row())  # a non-board row with no layer is valid


def test_baseline_no_pieces_board_layer1_only():
    cat.validate_row(_valid_row(phase="board", layer=1, baseline="no-pieces"))
    # "no-pieces" is the layer-1 board baseline only
    with pytest.raises(ValueError, match="baseline"):
        cat.validate_row(_valid_row(phase="board", layer=2, baseline="no-pieces"))
    with pytest.raises(ValueError, match="baseline"):
        cat.validate_row(_valid_row(baseline="no-pieces"))  # engine row
    # an unknown baseline name is refused even on a layer-1 board row
    with pytest.raises(ValueError, match="baseline"):
        cat.validate_row(_valid_row(phase="board", layer=1, baseline="bogus"))


# --- the fast tier never collects board rows ---------------------------------


def test_board_rows_are_not_in_the_fast_tier():
    """The engine+AI fast tier reads only `engine.json`/`ai.json`; board rows
    live only in `board-*.json`, so the fast tier must never collect one."""
    fast = cat.load_all(["engine", "ai"])
    assert fast, "the fast tier collected no rows"
    assert {row["phase"] for row in fast} <= {"engine", "ai"}
    board = cat.load_all(["board"])
    assert board, "the board catalogue collected no rows"
    assert all(row["phase"] == "board" for row in board)
    assert {row["id"] for row in fast}.isdisjoint({row["id"] for row in board})


# --- the grade scope is one rule (the adapter mirrors the prompt pack) --------


def test_select_checks_matches_cumulative_checks_for_all_phases() -> None:
    """`BackendAdapter.select_checks` must BE `PromptPack.cumulative_checks`.

    The board rows' `checks` param is handed straight to the grader's
    `--checks-file`, so the union has to be the live runner's own, exactly:
    a second hand-kept copy could drift and grade a row over a different set
    than production.
    """
    pack = PromptPack(adapters.PHASE_PLAN.parent)
    adapter = BackendAdapter()
    for k in range(1, 15):
        assert adapter.select_checks({"checks": {"phase": k}}) == list(
            pack.cumulative_checks(k)
        ), k


# --- port allocator (F6) -----------------------------------------------------


def test_port_allocator_reserves_reserved_block(monkeypatch):
    monkeypatch.setattr("tools.faults.ports.listening_ports", lambda: set())
    assert RESERVED == frozenset(range(8700, 8730)) | {4545}
    assert free_blocks(8690, 2) == [8730, 8750]  # 8690 and 8710 touch the band
    assert free_blocks(4540, 2) == [4560, 4580]  # 4540 touches 4545
    blocks = free_blocks(8900, 50)
    assert len(blocks) == 50
    for base in blocks:
        assert not (set(range(base, base + 20)) & RESERVED)


def test_port_claims_keep_live_processes_apart(monkeypatch, tmp_path):
    """12-23: a sweep and a row run took the same quiet block and killed each
    other's servers. A block a live process claimed is never handed out again;
    a dead process's claim is dropped."""
    import json as _json
    import os as _os

    from tools.faults.ports import alloc_ports

    monkeypatch.setattr("tools.faults.ports.listening_ports", lambda: set())
    claims = tmp_path / "claims.json"
    first = alloc_ports(3, claims=claims)
    second = alloc_ports(3, claims=claims)
    assert not set(first) & set(second)
    # Another live process (pytest's parent) holds the next blocks; a dead pid's don't count.
    held = _json.loads(claims.read_text())
    held[str(_os.getppid())] = [8900 + 20 * 10]
    held["999999"] = [8900 + 20 * 11]
    claims.write_text(_json.dumps(held))
    third = alloc_ports(6, claims=claims)
    assert 8900 + 20 * 10 not in third
    assert 8900 + 20 * 11 in third
    assert "999999" not in _json.loads(claims.read_text())


# --- xfail evaluation + no-earlier-stage (F6) ---------------------------------


def _rendered(stage, gate=None, aspect=None, first=None, repeat=None):
    if gate is None:
        return {"stage": stage, "visible": [], "withheld": 0, "aspect_alarms": []}
    return {
        "stage": stage,
        "visible": [
            {
                "gate": gate,
                "aspect": aspect,
                "first": first or "",
                "repeat": repeat or first or "",
            }
        ],
        "withheld": 0,
        "aspect_alarms": [],
    }


def test_xfail_told_null_missing_phrase_is_finding():
    row = {
        "expect": {
            "told": None,
            "should_own": "a check that names a frozen turn",
            "text": {"must": ["frozen"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    }
    rendered = _rendered(
        11, "G49", "entries", "every point it can come in on", "still every point"
    )
    status, detail = evaluate(row, {"verdict": "FAIL"}, rendered)
    assert status == "FINDING"
    assert "frozen" in detail and "missing" in detail


def test_xfail_told_null_nothing_told_is_finding():
    row = {
        "expect": {
            "told": None,
            "should_own": "G22 asserts the range",
            "text": {"must": ["0 and 1"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    }
    status, detail = evaluate(row, {"verdict": "FAIL"}, _rendered(None))
    assert status == "FINDING"
    assert "nothing told" in detail


def test_xfail_told_null_correct_line_is_xpass():
    row = {
        "expect": {
            "told": None,
            "should_own": "x",
            "text": {"must": ["frozen"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    }
    status, _ = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(11, "G50", None, "the mover's turn is frozen", "still frozen"),
    )
    assert status == "XPASS"


def test_xfail_told_real_speaks_true_line_is_xpass():
    row = {
        "expect": {
            "told": {"check": "G49", "stage": 11},
            "text": {"must": ["frozen"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    }
    status, _ = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(11, "G49", None, "the turn is frozen", "still frozen"),
    )
    assert status == "XPASS"


def test_xfail_told_real_does_not_speak_is_finding():
    row = {
        "expect": {
            "told": {"check": "G50", "stage": 11},
            "text": {"must": ["frozen"]},
            "xfail": {"class": "C17", "finding": "F", "note": "n"},
        }
    }
    status, detail = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(11, "G49", "entries", "bar entries line", "still"),
    )
    assert status == "FINDING"
    assert "G50" in detail


def test_told_mismatch_fails():
    row = {"expect": {"told": {"check": "G49", "stage": 11}, "text": {"must": ["x"]}}}
    status, detail = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(10, "G18", None, "dir line", "dir line"),
    )
    assert status == "FAIL"
    assert "G18" in detail


def test_told_match_text_ok_passes():
    row = {
        "expect": {"told": {"check": "G49", "stage": 11}, "text": {"must": ["frozen"]}}
    }
    status, _ = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(11, "G49", None, "the turn is frozen", "still frozen"),
    )
    assert status == "PASS"


def test_told_match_text_missing_fails_with_reason():
    row = {
        "expect": {"told": {"check": "G49", "stage": 11}, "text": {"must": ["frozen"]}}
    }
    status, detail = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(11, "G49", None, "wrong line", "wrong line"),
    )
    assert status == "FAIL"
    assert "frozen" in detail and "missing" in detail


def test_no_earlier_stage_tells():
    # expecting G49 at stage 11, but G18 told at stage 10 → the row must FAIL
    row = {"expect": {"told": {"check": "G49", "stage": 11}, "text": {"must": ["x"]}}}
    status, detail = evaluate(
        row,
        {"verdict": "FAIL"},
        _rendered(10, "G18", None, "earlier line", "earlier line"),
    )
    assert status == "FAIL"
    assert "G18" in detail and "stage 10" in detail


# --- per-row timeout + one-shot boot-flake retry (grading-free) ---------------


def test_boot_flake_signature_matches():
    rendered = {
        "visible": [
            {
                "aspect": "boot",
                "gate": "G16",
                "first": "They started your server for this check and it never "
                "came up: no /health came up within 6000ms.",
                "repeat": None,
            }
        ]
    }
    assert _is_boot_flake(rendered, {})
    report = {
        "problems": [
            {
                "observed": "Error: SERVER NOT UP: no /health came up within "
                "6000ms\nstderr:\n<empty>"
            }
        ]
    }
    assert _is_boot_flake({"visible": []}, report)


def test_boot_flake_rejects_assertion_and_unknown():
    assertion = {
        "visible": [
            {"aspect": "entries", "first": "your engine offers …", "repeat": None}
        ]
    }
    assert not _is_boot_flake(assertion, {})
    refused = {
        "visible": [
            {
                "aspect": "boot",
                "first": "no answer — the connection failed.",
                "repeat": None,
            }
        ]
    }
    assert not _is_boot_flake(refused, {})
    assert not _is_boot_flake({"visible": []}, {"problems": ["not a dict"]})
    assert not _is_boot_flake({}, {})


def test_retry_policy():
    assert _retry_allowed({"id": "T-1"})
    assert _retry_allowed({"id": "T-1", "flaky_signature": "boot-health-timeout"})
    assert not _retry_allowed({"id": "T-1", "flaky_signature": None})
    assert not _retry_allowed({"id": "T-1", "flaky_signature": "other"})


def test_timeout_is_a_verdict_not_a_pass():
    assert "TIMEOUT" in STATUSES
    assert _exit_code([{"status": "TIMEOUT"}], strict=False) == 1
    assert _exit_code([{"status": "FINDING"}], strict=False) == 0
    assert _exit_code([{"status": "PASS"}], strict=False) == 0
    assert _exit_code([{"status": "FAIL"}], strict=False) == 1


BOOT_DETAIL = "expected REQ-STATE/state.lastRoll at stage 1; got G16.boot at stage 1"
ASSERT_DETAIL = "expected G18 at stage 11; got G49.entries at stage 11"


def _boot_visible():
    return {
        "visible": [
            {
                "aspect": "boot",
                "first": "... no /health came up within 6000ms",
                "repeat": None,
            }
        ]
    }


def _assertion_visible():
    return {"visible": [{"aspect": "entries", "first": "…", "repeat": None}]}


def _fake_judge(detail, rendered):
    """A stand-in for `_judge` that keeps the retry/verdict bookkeeping honest."""

    def judge(row, result, *, retried=False, first_failure=None, wall=None):
        return {
            "id": row["id"],
            "status": "FAIL",
            "detail": detail,
            "wall": 1.0 if wall is None else wall,
            "stage": 1,
            "rendered": rendered,
            "retried": retried,
            "first_failure": first_failure,
            "last_lines": [],
        }

    return judge


def _counting_grade_row(calls):
    """A fake grade_row that records each call and grades FAIL-CLEAN."""

    def grade_row(row, work_root, roster, port, timeout_s):
        calls.append((row["id"], port))
        return {
            "report": {"problems": []},
            "wall": 1.0,
            "timed_out": False,
            "last_lines": [],
        }

    return grade_row


def test_run_row_with_retry_fires_once_on_boot_flake(monkeypatch):
    monkeypatch.setattr(
        "tools.faults.run._judge", _fake_judge(BOOT_DETAIL, _boot_visible())
    )
    calls = []
    row = {"id": "T-RETRY", "flaky_signature": "boot-health-timeout"}
    record = _run_row_with_retry(
        row, "work", "roster", 9000, 180, _counting_grade_row(calls)
    )
    assert len(calls) == 2  # the first grade + exactly one retry
    assert record["retried"] is True
    assert record["first_failure"] == BOOT_DETAIL
    assert record["status"] == "FAIL"  # both attempts failed
    assert record["wall"] == 2.0  # both attempts' wall summed


def test_run_row_with_retry_does_not_mask_assertion_failure(monkeypatch):
    monkeypatch.setattr(
        "tools.faults.run._judge", _fake_judge(ASSERT_DETAIL, _assertion_visible())
    )
    calls = []
    row = {"id": "T-NOMASK", "flaky_signature": "boot-health-timeout"}
    record = _run_row_with_retry(
        row, "work", "roster", 9000, 180, _counting_grade_row(calls)
    )
    assert len(calls) == 1  # an assertion failure is never retried
    assert record["retried"] is False
    assert record["status"] == "FAIL"
    assert record["detail"] == ASSERT_DETAIL


def test_run_row_with_retry_timeout_verdict():
    result = {"report": None, "wall": 5.5, "timed_out": True, "last_lines": ["boom"]}

    def grade_row(row, work_root, roster, port, timeout_s):
        return result

    row = {"id": "T-SLOW", "flaky_signature": "boot-health-timeout"}
    record = _run_row_with_retry(row, "work", "roster", 9000, 180, grade_row)
    assert record == _timeout_record(row, result, 180, 5.5, retried=False)
    assert record["status"] == "TIMEOUT"  # a verdict, never a pass
    assert record["retried"] is False
    assert record["last_lines"] == ["boom"]


def test_is_boot_port_timeout():
    assert _is_boot_port_timeout({"phase": "server"}, {"timed_out": True})
    assert not _is_boot_port_timeout({"phase": "engine"}, {"timed_out": True})
    assert not _is_boot_port_timeout({"phase": "server"}, {"timed_out": False})


def test_run_row_with_retry_retries_server_timeout(monkeypatch):
    def judge(row, result, *, retried=False, first_failure=None, wall=None):
        return {
            "id": row["id"],
            "status": "PASS",
            "detail": "told REQ-STATE/state.lastRoll at stage 1",
            "wall": wall,
            "stage": 1,
            "rendered": {"visible": []},
            "retried": retried,
            "first_failure": first_failure,
            "last_lines": [],
        }

    monkeypatch.setattr("tools.faults.run._judge", judge)
    calls = []

    def grade_row(row, work_root, roster, port, timeout_s):
        calls.append((row["id"], port))
        if len(calls) == 1:
            return {
                "report": None,
                "wall": 180.0,
                "timed_out": True,
                "last_lines": ["boom"],
            }
        return {
            "report": {"verdict": "PASS", "problems": []},
            "wall": 14.0,
            "timed_out": False,
            "last_lines": [],
        }

    row = {"id": "S", "phase": "server"}
    record = _run_row_with_retry(row, "work", "roster", 9000, 180, grade_row)
    assert len(calls) == 2  # the timed-out attempt + exactly one retry
    assert record["status"] == "PASS"
    assert record["retried"] is True
    assert record["first_failure"] == "row grader exceeded 180s wall-clock budget"
    assert record["wall"] == 194.0  # 180 + 14


def test_run_row_with_retry_does_not_retry_non_server_timeout():
    calls = []

    def grade_row(row, work_root, roster, port, timeout_s):
        calls.append((row["id"], port))
        return {
            "report": None,
            "wall": 180.0,
            "timed_out": True,
            "last_lines": ["boom"],
        }

    row = {"id": "E", "phase": "engine"}
    record = _run_row_with_retry(row, "work", "roster", 9000, 180, grade_row)
    assert len(calls) == 1  # a non-server timeout is never retried
    assert record["status"] == "TIMEOUT"
    assert record["retried"] is False
    assert record["last_lines"] == ["boom"]


def _pid_gone(pid):
    """True once `pid` is neither running nor a lingering zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return stat == "" or stat.startswith("Z")


def test_process_group_kill_reaps_detached_grandchild():
    script = (
        "import subprocess, time; "
        "c = subprocess.Popen(['sleep', '300'], start_new_session=True); "
        "print(c.pid, flush=True); time.sleep(300)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    grandchild = None
    try:
        grandchild = int(parent.stdout.readline())
        time.sleep(1.0)
        _kill_process_group_and_tree(parent.pid)
        parent.wait(timeout=5)
        deadline = time.monotonic() + 5.0
        while not _pid_gone(grandchild) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _pid_gone(grandchild), f"detached grandchild {grandchild} survived"
        assert _descendants(parent.pid) == set()
    finally:
        if grandchild is not None and not _pid_gone(grandchild):
            try:
                os.kill(grandchild, 9)
            except OSError:
                pass
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        if parent.stdout is not None:
            parent.stdout.close()


# --- concurrency cap + guaranteed teardown -----------------------------------


def test_grade_all_caps_server_phase_concurrency():
    lock = threading.Lock()
    server_running = 0
    server_max = 0
    engine_running = 0
    engine_max = 0
    # Make all engine rows overlap at least once, so a serialized engine phase
    # cannot masquerade as "not limited by the server cap".
    engine_gate = threading.Barrier(4)

    def grade_row(row, work_root, roster, port, timeout_s):
        nonlocal server_running, server_max, engine_running, engine_max
        with lock:
            if row["phase"] == "server":
                server_running += 1
                server_max = max(server_max, server_running)
            else:
                engine_running += 1
                engine_max = max(engine_max, engine_running)
        try:
            if row["phase"] == "server":
                time.sleep(0.05)
            else:
                engine_gate.wait(timeout=5)
        finally:
            with lock:
                if row["phase"] == "server":
                    server_running -= 1
                else:
                    engine_running -= 1
        return {"id": row["id"]}

    rows = [{"id": f"S{index}", "phase": "server"} for index in range(4)]
    rows += [{"id": f"E{index}", "phase": "engine"} for index in range(4)]
    ports = list(range(9000, 9008))

    results = _grade_all(rows, "work", "roster", ports, 8, 2, 180, grade_row)

    assert [result["id"] for result in results] == [row["id"] for row in rows]
    assert server_max <= 2  # the server cap held even with jobs=8
    assert engine_max > 2  # engine rows are NOT limited by the server cap


def test_grade_all_runs_server_phase_only_after_fast_tier_drains():
    """A server row must never overlap a fast-tier (engine/AI) row in flight.

    Phase isolation is the whole point: the fast tier drains (and is reaped)
    before the server tier's own pool starts, so no server row shares the
    machine with a batch of fast graders. Every fast row returns a `pgid` of
    None, which the drain must tolerate silently.
    """
    fast_rows = 4
    lock = threading.Lock()
    fast_inflight = 0
    fast_max = 0
    server_saw = []
    fast_all_in = threading.Barrier(fast_rows)
    # Set the moment a server row starts. Under the old mixed schedule the
    # server pool starts within microseconds while the fast rows are held, so
    # the probe sees them in flight; under phase isolation the fast tier has
    # already drained and the probe simply times out. A bounded wait, never a
    # pass/fail sleep: the hold always releases.
    server_probe = threading.Event()

    def grade_row(row, work_root, roster, port, timeout_s):
        nonlocal fast_inflight, fast_max
        if row["phase"] == "server":
            with lock:
                observed = fast_inflight
                server_saw.append(observed)
                assert observed == 0, (
                    f"server row {row['id']} started while {observed} fast-tier "
                    "row(s) were still in flight"
                )
            server_probe.set()
            return {"id": row["id"], "pgid": None}
        with lock:
            fast_inflight += 1
            fast_max = max(fast_max, fast_inflight)
        try:
            fast_all_in.wait(timeout=10)  # all fast rows overlap at least once
            server_probe.wait(timeout=0.5)  # keep them in flight long enough
        finally:
            with lock:
                fast_inflight -= 1
        return {"id": row["id"], "pgid": None}

    rows = [{"id": f"E{index}", "phase": "engine"} for index in range(2)]
    rows += [{"id": f"A{index}", "phase": "ai"} for index in range(2)]
    rows += [{"id": f"S{index}", "phase": "server"} for index in range(2)]
    ports = list(range(9000, 9006))

    results = _grade_all(rows, "work", "roster", ports, 4, 2, 180, grade_row)

    assert [result["id"] for result in results] == [row["id"] for row in rows]
    assert fast_max == fast_rows  # the barrier proved the fast tier overlaps
    assert server_saw == [0, 0]  # every server row saw an empty fast tier


# --- piece adapter + piece-2 catalogue rows ---------------------------------

PIECE_CHECKS = [
    "P101",
    "P102",
    "P103",
    "P104",
    "P105",
    "P106",
    "P107",
    "P108",
    "P109",
    "P110",
    "P201",
    "P202",
    "P203",
    "P204",
    "P205",
    "P206",
    "P207",
    "P208",
    "P209",
    "P210",
]


def test_piece_adapter_select_checks_and_layer():
    adapter = PieceAdapter()
    row = {"id": "P2-X", "phase": "piece", "checks": list(PIECE_CHECKS)}
    assert adapter.select_checks(row) == list(row["checks"])
    assert len(adapter.select_checks(row)) == 20
    assert adapter.layer_for(row) is None


def test_unmeasured_evaluation():
    row = {
        "id": "P2-P204-UNMEASURED",
        "phase": "piece",
        "expect": {"unmeasured": {"check": "P204"}},
    }

    # unmeasured carries P204 and nothing is visible: PASS.
    status, detail = evaluate(
        row,
        {"verdict": "FAIL", "unmeasured": [{"check": "P204", "aspect": "halves"}]},
        _rendered(None),
    )
    assert status == "PASS"
    assert "P204" in detail and "unmeasured" in detail

    # A good page must leave no doubt either: the run would stop on it.
    good = {"id": "P2-GOOD", "phase": "piece", "expect": {"pass": True}}
    doubtful = {
        "verdict": "PASS",
        "unmeasured": [{"check": "P603", "aspect": "format"}],
    }
    assert evaluate(good, doubtful, _rendered(None))[0] == "FAIL"
    assert evaluate(good, {"verdict": "PASS"}, _rendered(None))[0] == "PASS"

    # unmeasured carries P204 but a visible line is also told: FAIL.
    status, detail = evaluate(
        row,
        {"verdict": "FAIL", "unmeasured": [{"check": "P204", "aspect": "halves"}]},
        _rendered(2, "P201", "missing", "line one", "line one"),
    )
    assert status == "FAIL"
    assert "plain fault was also told" in detail

    # unmeasured does not carry P204: FAIL.
    status, detail = evaluate(
        row,
        {"verdict": "FAIL", "unmeasured": [{"check": "P206", "aspect": "tray"}]},
        _rendered(None),
    )
    assert status == "FAIL"
    assert "expected unmeasured on P204" in detail

    # An aspect named on the row must match the report's entry: FAIL otherwise.
    aspect_row = {
        "id": "P2-P204-UNMEASURED-ASPECT",
        "phase": "piece",
        "expect": {"unmeasured": {"check": "P204", "aspect": "halves"}},
    }
    status, detail = evaluate(
        aspect_row,
        {"verdict": "FAIL", "unmeasured": [{"check": "P204", "aspect": "none"}]},
        _rendered(None),
    )
    assert status == "FAIL"
    assert "expected unmeasured on P204" in detail


def test_load_catalogue_piece_includes_piece2_files():
    rows = cat.load_catalogue("piece")
    assert len(rows) > 92
    assert any(row["id"].startswith("P2-") for row in rows)

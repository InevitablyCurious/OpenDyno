"""The fault-plant suite CLI: plant, grade, render, evaluate, report.

One run proves the whole suite: every selected catalogue row is planted into a
copy of the golden, graded by the real grader, its told sentence rendered by the
runner's own feedback code, and that sentence judged against the row's
expectation. A row that grades PASS and tells nothing, when the row expects a
line, is a FAIL — that is the whole point of the suite.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRADER = ROOT / "grader"
WORK = ROOT / "tools/faults/.work"
ROSTER = WORK / "roster.json"
STATUSES = ("PASS", "FINDING", "XPASS", "FAIL", "TIMEOUT")
_WS = re.compile(r"\s+")


def main(argv=None) -> int:
    """Run the selected rows and return the suite's exit code."""
    args = _parse_args(argv)
    from tools.faults import catalogue as cat
    from tools.faults.grade import grade_row
    from tools.faults.ports import alloc_ports

    phases = ["engine", "ai", "server"] if args.phase == "all" else [args.phase]
    rows = cat.load_all(phases)
    if args.id is not None:
        rows = [row for row in rows if row["id"] == args.id]
        if not rows:
            print(f"error: no row with id {args.id!r}", file=sys.stderr)
            return 2
    # FASTER ITERATION (12-23): run only the rows a change touches.
    if args.id_prefix:
        rows = [row for row in rows if row["id"].startswith(args.id_prefix)]
    if args.check:
        rows = [row for row in rows if args.check in _expected_checks(row)]
    if not rows:
        print("no rows to run")
        return 0
    if args.from_reports:
        return _rejudge_from_reports(rows, Path(args.from_reports), args)

    work_root = _work_root(args.keep)
    try:
        roster = _roster()
        ports = alloc_ports(len(rows) * 2)
        graded = _grade_all(
            rows,
            work_root,
            roster,
            ports[: len(rows)],
            args.jobs,
            min(args.server_jobs, args.jobs),
            args.timeout,
            grade_row,
            board_jobs=args.board_jobs,
        )
        results = []
        retry_count = 0
        for index, row in enumerate(rows):
            record = _run_row_with_retry(
                row,
                work_root,
                roster,
                ports[index],
                args.timeout,
                grade_row,
                first_result=graded[index],
                retry_port=ports[index + len(rows)],
            )
            if record["retried"]:
                retry_count += 1
            _print_row(record)
            results.append(record)
        _print_summary(results, retry_count)
        if args.json_out:
            _write_json(args.json_out, results)
        return _exit_code(results, args.strict)
    finally:
        if not args.keep:
            shutil.rmtree(work_root, ignore_errors=True)


def _expected_checks(row) -> set[str]:
    """The check tokens a row expects to hear from (told or unmeasured)."""
    expect = row.get("expect") or {}
    found = set()
    for key in ("told", "unmeasured"):
        part = expect.get(key)
        if isinstance(part, dict) and part.get("check"):
            found.add(str(part["check"]))
    return found


def _rejudge_from_reports(rows, reports_dir: Path, args) -> int:
    """Judge rows against reports kept by an earlier `--keep` run, without grading.

    When only wording or the telling changed (failures/*.md, feedback.json, the
    harness's feedback code), the grades are the same and only the rendering
    moved: re-rendering the kept reports takes seconds instead of a re-grade.
    A row with no kept report is reported as such, never as a pass.
    """
    results = []
    for row in rows:
        path = reports_dir / f"{row['id']}-report.json"
        if not path.is_file():
            record = {
                "id": row["id"],
                "status": "FAIL",
                "detail": f"no kept report at {path}",
                "wall": 0.0,
                "stage": None,
                "rendered": {},
                "retried": False,
                "first_failure": None,
                "last_lines": [],
            }
        else:
            report = json.loads(path.read_text(encoding="utf-8"))
            record = _judge(row, {"report": report, "wall": 0.0, "timed_out": False})
        _print_row(record)
        results.append(record)
    _print_summary(results, 0)
    if args.json_out:
        _write_json(args.json_out, results)
    return _exit_code(results, args.strict)


@dataclass
class _TextResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def _expected_token(told) -> str:
    if not told:
        return "(none)"
    token = told["check"]
    if told.get("aspect"):
        token = f"{token}.{told['aspect']}"
    return token


def _told_matches(told, actual, stage) -> bool:
    if not told:
        return False
    return bool(actual) and (
        actual["gate"] == told["check"]
        and actual["aspect"] == told.get("aspect")
        and stage == told["stage"]
    )


def evaluate(row, report, rendered) -> tuple[str, str]:
    """Judge one graded row against its expectation; return (status, detail)."""
    verdict = report.get("verdict")
    visible = rendered["visible"]
    stage = rendered["stage"]
    expect = row["expect"]

    # The runner stops a run on a failed [setup] step whose needs all passed:
    # whatever else is told, such a row is a grader gap.
    if alarms := rendered.get("alarms"):
        return (
            "FAIL",
            f"a run would stop with a GRADER ALARM on the setup of: {'; '.join(alarms)}",
        )

    unmeasured = expect.get("unmeasured")
    if unmeasured is not None:
        wanted = unmeasured["check"]
        wanted_aspect = unmeasured.get("aspect")
        entries = [c for c in (report.get("unmeasured") or []) if isinstance(c, dict)]
        got = [c.get("check") for c in entries]
        present = any(
            c.get("check") == wanted
            and (wanted_aspect is None or c.get("aspect") == wanted_aspect)
            for c in entries
        )
        if present and not visible:
            return "PASS", f"unmeasured on {wanted}, nothing told"
        if present and visible:
            return "FAIL", (
                f"unmeasured on {wanted} but a plain fault was also told: "
                f"{describe(visible)}"
            )
        return "FAIL", f"expected unmeasured on {wanted}; unmeasured={got}"

    if expect.get("pass") is True:
        doubts = report.get("unmeasured") or []
        if doubts:
            # The run stops and asks the operator about a page with nothing wrong.
            return "FAIL", (
                f"a good page, but the grader left a look unmeasured: {doubts}"
            )
        if verdict == "PASS" and not visible:
            return "PASS", "graded PASS, nothing told"
        return "FAIL", f"correct-but-different plant was told: {describe(visible)}"

    told = expect.get("told")
    xfail = expect.get("xfail")
    actual = visible[0] if visible else None
    first = actual["first"] if actual else None
    repeat = actual["repeat"] if actual else None
    text_result = _text_ok(expect.get("text"), first, repeat)
    matches = _told_matches(told, actual, stage)
    expected_token = _expected_token(told)

    if xfail is not None:
        resolved = text_result.ok and (told is None or matches)
        if resolved:
            return "XPASS", (
                f"row expected to FAIL as a finding, but "
                f"{expected_token if told else 'the correct line'} now "
                f"speaks — a grader fix likely landed "
                f"({xfail['class']}/{xfail['finding']})"
            )
        if told is None:
            reason = "; ".join(text_result.problems) or _actual_desc(actual, stage)
            return "FINDING", (
                f"no check owns this yet ({expect.get('should_own', '?')}); "
                f"{reason} — {xfail['class']}/{xfail['finding']}"
            )
        if not matches:
            return "FINDING", (
                f"expected {expected_token} (should-own) at stage {told['stage']}; "
                f"actual: {_actual_desc(actual, stage)} — "
                f"{xfail['class']}/{xfail['finding']}"
            )
        return "FINDING", (
            f"{expected_token} speaks at stage {stage} but the line is still "
            f"wrong: {'; '.join(text_result.problems)} — "
            f"{xfail['class']}/{xfail['finding']}"
        )

    if not matches:
        return "FAIL", (
            f"expected {expected_token} at stage {told['stage']}; got "
            f"{_actual_desc(actual, stage)}"
        )
    if row.get("phase") == "piece":
        # One mistake, one complaint: a second line is as wrong as a missing first. A
        # board with several things wrong in one look names the others in `told.also`.
        also = told.get("also", [])
        if [_label(line) for line in visible[1:]] != also:
            return "FAIL", (
                f"told {expected_token}, and also {describe(visible[1:])}; "
                f"expected also {', '.join(also) or 'nothing'}"
            )
    elif missing := set(told.get("also", [])) - {_label(line) for line in visible[1:]}:
        # A page fault is met by several checks: the ones a row names must meet it too.
        return "FAIL", (
            f"told {expected_token}, but not {', '.join(sorted(missing))}; "
            f"also told: {describe(visible[1:]) or 'nothing'}"
        )
    if not text_result.ok:
        return "FAIL", "text assertion failed: " + "; ".join(text_result.problems)
    untrue = [
        phrase
        for phrase in (expect.get("text") or {}).get("measured", [])
        if not _phrase_in(first or "", phrase)
    ]
    if untrue:
        return "FAIL", f"the line doesn't say what was planted: missing {untrue}"
    return "PASS", f"told {expected_token} at stage {stage}"


BOOT_FLAKE_TEXT = "no /health came up within 6000ms"


def _is_boot_flake(rendered: dict, report: dict) -> bool:
    """True only for the grader's 6s `/health` boot-wait timeout.

    A rendered visible line names aspect "boot" (the grader's G16.boot) whose
    text carries the boot-wait timeout, or a report problem's `observed` carries
    both the SERVER NOT UP marker and that timeout. Any other failure — wrong
    line, assertion mismatch, unknown error — is not a flake.
    """
    for line in rendered.get("visible") or []:
        if line.get("aspect") == "boot":
            text = " ".join(x for x in (line.get("first"), line.get("repeat")) if x)
            if BOOT_FLAKE_TEXT in text:
                return True
    for problem in report.get("problems") or []:
        if not isinstance(problem, dict):
            continue
        observed = problem.get("observed") or ""
        if "SERVER NOT UP" in observed and BOOT_FLAKE_TEXT in observed:
            return True
    return False


def _retry_allowed(row: dict) -> bool:
    """Whether this row may be retried once after a boot flake.

    Absent `flaky_signature` auto-detects (retry only on a matched boot flake);
    an explicit "boot-health-timeout" opts in; null or any other string opts
    out. A row can opt out of RETRY, never of TIMEOUT.
    """
    if "flaky_signature" not in row:
        return True
    return row.get("flaky_signature") == "boot-health-timeout"


def _is_boot_port_timeout(row: dict, result: dict) -> bool:
    """A server-phase row whose grader blew its wall-clock budget: a
    boot/port-style hang under concurrency. Server rows boot a server on a
    port; engine/AI rows never do, so their TIMEOUT is never a flake."""
    return bool(result.get("timed_out")) and row.get("phase") == "server"


def _judge(row, result, *, retried=False, first_failure=None, wall=None) -> dict:
    """Render one non-timed-out grade result and evaluate it into a record."""
    from tools.faults.adapters import get_adapter
    from tools.faults.render import render_told

    if result.get("plant_refusal"):
        # The pre-grade no-op guard already refused the plant; it is a FAIL,
        # never a boot/port flake (empty rendered + problems keep _is_boot_flake
        # false, so _run_row_with_retry does not retry it).
        return {
            "id": row["id"],
            "status": "FAIL",
            "detail": result["plant_refusal"],
            "wall": result["wall"] if wall is None else wall,
            "stage": None,
            "rendered": {},
            "retried": retried,
            "first_failure": first_failure,
            "last_lines": [],
        }

    checks = get_adapter(row).select_checks(row)
    problems = result["report"].get("problems") or []
    rendered = render_told(problems, checks, result["report"].get("unmeasured"))
    status, detail = evaluate(row, result["report"], rendered)
    return {
        "id": row["id"],
        "status": status,
        "detail": detail,
        "wall": result["wall"] if wall is None else wall,
        "stage": rendered["stage"],
        "rendered": rendered,
        "retried": retried,
        "first_failure": first_failure,
        "last_lines": [],
    }


def _budget_text(timeout_s) -> str:
    """Name a row's wall-clock budget in a verdict line.

    `--timeout` now defaults to None so `grade_row` can resolve it per phase
    (900 s board, 180 s engine/ai/server); a None must not print as "Nones".
    """
    if timeout_s is None:
        return "its phase's default wall-clock budget"
    return f"{timeout_s}s wall-clock budget"


def _timeout_record(
    row, result, timeout_s, wall: float, *, retried: bool, first_failure=None
) -> dict:
    """The record for a row whose grader blew its wall-clock budget."""
    return {
        "id": row["id"],
        "status": "TIMEOUT",
        "detail": f"row grader exceeded {_budget_text(timeout_s)}",
        "wall": wall,
        "stage": None,
        "rendered": {},
        "retried": retried,
        "first_failure": first_failure,
        "last_lines": result.get("last_lines") or [],
    }


def _run_row_with_retry(
    row,
    work_root,
    roster,
    port,
    timeout_s,
    grade_row,
    *,
    first_result=None,
    retry_port=None,
) -> dict:
    """Grade + judge one row, retrying AT MOST once on a boot/port flake.

    Returns the final record dict (always carries `retried` and
    `first_failure`). `first_result` is an already-graded first attempt: the
    CLI grades every row concurrently up front, so only a retry runs a second
    grade here. A caller with no pre-graded result passes `grade_row` alone and
    it runs the first attempt too.

    The first attempt runs on `port`; the retry runs on `retry_port` — a fresh,
    never-used port block the CLI encodes as `ports[index + len(rows)]` — so a
    stall bound to the first port's state cannot follow the retry. (`grade_row`
    already copies the golden afresh per grade, via `build_copy`.) Defaulting
    `retry_port` to `port` keeps every caller that passes no retry ports exact.
    """
    retry_port = port if retry_port is None else retry_port
    result = (
        first_result
        if first_result is not None
        else grade_row(row, work_root, roster, port, timeout_s)
    )
    if result.get("timed_out"):
        if _retry_allowed(row) and _is_boot_port_timeout(row, result):
            first_failure = f"row grader exceeded {_budget_text(timeout_s)}"
            result2 = grade_row(row, work_root, roster, retry_port, timeout_s)
            wall = result["wall"] + result2["wall"]
            if result2.get("timed_out"):
                return _timeout_record(
                    row,
                    result2,
                    timeout_s,
                    wall,
                    retried=True,
                    first_failure=first_failure,
                )
            return _judge(
                row, result2, retried=True, first_failure=first_failure, wall=wall
            )
        return _timeout_record(
            row, result, timeout_s, result["wall"], retried=False, first_failure=None
        )
    record = _judge(row, result, retried=False, first_failure=None, wall=result["wall"])
    if (
        record["status"] == "FAIL"
        and _retry_allowed(row)
        and _is_boot_flake(record["rendered"], result["report"])
    ):
        first_failure = record["detail"]
        result2 = grade_row(row, work_root, roster, retry_port, timeout_s)
        wall = result["wall"] + result2["wall"]
        if result2.get("timed_out"):
            return _timeout_record(
                row,
                result2,
                timeout_s,
                wall,
                retried=True,
                first_failure=first_failure,
            )
        return _judge(
            row, result2, retried=True, first_failure=first_failure, wall=wall
        )
    return record


def describe(visible) -> str:
    """The visible lines as `gate.aspect` tokens, comma-joined."""
    if not visible:
        return "nothing"
    return ", ".join(_label(line) for line in visible)


def _label(line) -> str:
    aspect = line.get("aspect")
    gate = line.get("gate")
    return f"{gate}.{aspect}" if aspect else str(gate)


def _actual_desc(actual, stage) -> str:
    if actual is None:
        return "nothing told"
    return f"{_label(actual)} at stage {stage}"


def _text_ok(text, first, repeat) -> _TextResult:
    """Additive merge: base must/must_not apply to BOTH passes; first/repeat
    add to their own pass. Returns ok plus the human-readable problems."""
    if not text:
        return _TextResult(True)
    must = list(text.get("must", []))
    must_not = list(text.get("must_not", []))
    first_extra = text.get("first", {}) or {}
    repeat_extra = text.get("repeat", {}) or {}
    first_must = must + list(first_extra.get("must", []))
    first_not = must_not + list(first_extra.get("must_not", []))
    repeat_must = must + list(repeat_extra.get("must", []))
    repeat_not = must_not + list(repeat_extra.get("must_not", []))

    if first is None and repeat is None:
        return _TextResult(False, ["nothing told"])

    problems: list[str] = []
    for label, line, m, n in (
        ("first", first, first_must, first_not),
        ("repeat", repeat, repeat_must, repeat_not),
    ):
        if line is None:
            continue
        for fragment in m:
            if not _phrase_in(line, fragment):
                problems.append(f"missing {fragment!r} ({label})")
        for fragment in n:
            if _phrase_in(line, fragment):
                problems.append(f"unexpected {fragment!r} ({label})")
    return _TextResult(not problems, problems)


def _phrase_in(line: str, phrase: str) -> bool:
    """Case-insensitive, whitespace-normalised, boundary-anchored phrase match.

    A single-word needle must not match inside a longer word; a multi-word
    needle matches as a whole phrase. Boundaries are `(?<!\\w)` / `(?!\\w)`
    (word-character edges), never `\\b`, so anchors like `/api/state`, `6->2`
    and `move-chooser` still match. A phrase whose tail the grader truncated
    (the 400-char `observed` cut, which appends `…`) simply does not match —
    anchors must sit within the untruncated prefix.
    """
    if not phrase:
        return True
    line = _WS.sub(" ", line).strip().casefold()
    phrase = _WS.sub(" ", phrase).strip().casefold()
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", line) is not None


def _parse_args(argv) -> argparse.Namespace:
    from tools.faults.grade import (
        BOARD_ROW_TIMEOUT_S,
        DEFAULT_ROW_TIMEOUT_S,
        PIECE_ROW_TIMEOUT_S,
    )

    parser = argparse.ArgumentParser(
        prog="python3 -m tools.faults",
        description="Plant a catalogue fault into the golden, grade it with the "
        "real grader, and assert the told line.",
    )
    parser.add_argument(
        "--id-prefix",
        default=None,
        help="run only the rows whose id starts with this (e.g. P2- or SERVER-G31)",
    )
    parser.add_argument(
        "--check",
        default=None,
        help="run only the rows that expect to hear from this check (e.g. G49)",
    )
    parser.add_argument(
        "--from-reports",
        default=None,
        help="judge against reports kept by an earlier --keep run instead of grading "
        "(for wording or telling changes; takes seconds)",
    )
    parser.add_argument(
        "--phase",
        choices=["engine", "ai", "server", "board", "piece", "all"],
        default="all",
        help="which phase's catalogue to run (default: all — engine, ai, server; "
        "board and piece are opt-in: pass --phase board or --phase piece)",
    )
    parser.add_argument("--id", help="run only the row whose id equals this")
    parser.add_argument(
        "--jobs",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="rows graded concurrently (default: min(4, cpus))",
    )
    parser.add_argument(
        "--server-jobs",
        type=int,
        default=2,
        help="max concurrent server-phase rows (each boots a server, runs "
        "Playwright conformance, and launches chromium capture; default 2)",
    )
    parser.add_argument(
        "--board-jobs",
        type=int,
        default=3,
        help="board rows graded concurrently (default: 3; each boots a server + "
        "chromium and takes ~5.5 min, so the 67 rows take ~2 h at 3 and ~6 h at 1)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help=f"per-row wall-clock timeout in seconds (default: "
        f"{DEFAULT_ROW_TIMEOUT_S} for engine/ai/server, {BOARD_ROW_TIMEOUT_S} for "
        f"board, {PIECE_ROW_TIMEOUT_S} for piece; 0 disables)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="treat an XPASS (a finding that now speaks) as a failure",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the planted copies under tools/faults/.work",
    )
    parser.add_argument(
        "--json-out", help="also write the per-row results to this JSON path"
    )
    return parser.parse_args(argv)


def _work_root(keep: bool) -> Path:
    if keep:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        work_root = WORK / "rows" / stamp
    else:
        work_root = Path(tempfile.mkdtemp(prefix="fault-plant-"))
    work_root.mkdir(parents=True, exist_ok=True)
    return work_root


def _roster() -> Path:
    """The grader's roster, rebuilt on every run.

    It was cached once and reused (12-11): after a grader change that renamed one
    test, every control and correct-but-different row failed because the stale
    roster no longer matched the suite. Building it takes about two seconds.
    """
    WORK.mkdir(parents=True, exist_ok=True)
    argv = [
        "node",
        "roster.mjs",
        "--out",
        str(ROSTER),
        "--task",
        "backgammon",
        "--force",
    ]
    subprocess.run(argv, cwd=GRADER, check=True)
    return ROSTER


def _group_alive(pgid: int) -> bool:
    """True while any NON-ZOMBIE member of process group `pgid` still exists.

    A bare `os.killpg(pgid, 0)` would report a lingering zombie as alive: a
    SIGKILLed child still answers `kill(pid, 0)` until its parent reaps it. Read
    `ps -axo pgid=,stat=` (works on macOS) and treat a `stat` starting with `Z`
    as dead. Any `ps` failure reads as "not alive" — this is a drain, never a
    liveness assertion.
    """
    try:
        listing = subprocess.run(
            ["ps", "-axo", "pgid=,stat="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except OSError:
        return False
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            group = int(parts[0])
        except ValueError:
            continue
        if group == pgid and not parts[1].startswith("Z"):
            return True
    return False


def _reap_group_stragglers(pgids, label: str) -> int:
    """Kill every still-live process group in `pgids`; return how many.

    A phase pool drains its futures before this runs, so a group that still
    holds a live member is a straggler the grader failed to reap: a child that
    stayed in the grader's process group after the grader exited (a wedged
    vitest/playwright worker). Kill it BY PROCESS GROUP (and its tree) — never a
    bare PID, never a port — and log the row's group id. A runner the grader
    detached into its OWN session is invisible to a `pgid` probe and remains the
    grader's own reaper's job. `None` pgids (a fake grade, or a row whose grader
    was never launched) are absent, not stragglers.
    """
    from tools.faults.grade import _kill_process_group_and_tree

    killed = 0
    for pgid in pgids:
        if not pgid or not _group_alive(pgid):
            continue
        _kill_process_group_and_tree(pgid)
        killed += 1
        print(f"drain {label}: killed straggler process group {pgid}")
    print(
        f"drain {label}: {len(pgids)} rows graded, {killed} straggler group(s) killed"
    )
    return killed


def _grade_all(
    rows,
    work_root,
    roster,
    ports,
    jobs,
    server_jobs,
    timeout_s,
    grade_row,
    *,
    board_jobs=1,
) -> list[dict]:
    """Grade rows in three isolated tiers, in row order, index-aligned to `rows`.

    The fast tier (engine/AI) runs first on a pool of `jobs` workers. Only after
    that pool has FULLY drained (every future consumed) is each fast-tier process
    group checked and, if it still holds a live member, killed — so no fast-tier
    straggler can outlive its phase. The server tier then runs on its OWN pool of
    `max(1, min(server_jobs, jobs))` workers, and the board tier LAST on
    `max(1, min(board_jobs, jobs))`.

    Phase isolation is the point: a server row boots a candidate server, runs the
    Playwright conformance phase and launches chromium, and it must never share
    the machine with a batch of fast-tier graders (that contention is what
    stalled `SERVER-STATE-LASTROLL`). A board row does the same boot plus a
    chromium render and takes minutes, so it gets its own tier — never the fast
    pool, never `--jobs` concurrency. A row's verdict does not depend on which
    tier it lands in — each row is graded exactly once, up front, by
    `grade_row`, and the result keeps its position in `rows`.
    """
    results: list = [None] * len(rows)
    fast = [
        index for index, row in enumerate(rows) if row.get("phase") in ("engine", "ai")
    ]
    server = [index for index, row in enumerate(rows) if row.get("phase") == "server"]
    board = [
        index
        for index, row in enumerate(rows)
        if row.get("phase") in ("board", "piece")
    ]

    def _submit(index):
        return grade_row(rows[index], work_root, roster, ports[index], timeout_s)

    def _drain(indices, workers, label):
        """Run one tier to completion, then reap its process groups."""
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_submit, index) for index in indices]
        for index, future in zip(indices, futures):
            results[index] = future.result()
        _reap_group_stragglers([results[index].get("pgid") for index in indices], label)

    _drain(fast, max(1, jobs), "fast tier")
    _drain(server, max(1, min(server_jobs, jobs)), "server tier")
    _drain(board, max(1, min(board_jobs, jobs)), "board tier")
    return results


def _print_row(record) -> None:
    if record["retried"]:
        print(f"FLAKE-RETRY {record['id']} first={record['first_failure']}")
    stage = "none" if record["stage"] is None else record["stage"]
    print(f"{record['status']:8} {record['id']:30} stage {stage}  {record['wall']}s")
    visible = record["rendered"].get("visible") or []
    if visible:
        print(f"         {visible[0]['first']}")
    if record["detail"]:
        print(f"         {record['detail']}")
    for line in record.get("last_lines") or []:
        print(f"         [log] {line}")


def _print_summary(results, retry_count: int) -> None:
    counts = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    parts = [f"{len(results)} rows"]
    for status in STATUSES:
        if counts.get(status):
            parts.append(f"{counts[status]} {status}")
    if retry_count > 0:
        parts.append(f"{retry_count} FLAKE-RETRY")
    print("summary: " + ", ".join(parts))


def _write_json(path, results) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


def _exit_code(results, strict: bool) -> int:
    failed = any(result["status"] in ("FAIL", "TIMEOUT") for result in results)
    xpass = strict and any(result["status"] == "XPASS" for result in results)
    return 1 if failed or xpass else 0

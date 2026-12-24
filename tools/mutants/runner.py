"""Mutation sweep runner: grade every mutant through the real grader.

A mutant is one source-text replacement in the golden backgammon build. Each
mutant becomes one or two grade tasks (phase-1 engine, phase-2 ai, phase-3
server). Every task is preflighted (module load for game/ai, server boot for
server.ts), then planted and graded by `tools.faults.grade.grade_row` — the
exact command the fault suite runs — and classified killed / survived /
didnt_start from the real grader report plus the runner's own rendered told
lines (`tools.faults.render.render_told`).

Nothing here reimplements grading, rendering, ports or the roster: the
`tools.faults` API is reused verbatim.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from tools.faults import render as _render
from tools.faults.adapters import get_adapter
from tools.faults.grade import (
    _kill_process_group_and_tree,
    build_copy,
    grade_row,
)
from tools.faults.ports import alloc_ports
from tools.faults.render import render_told
from tools.faults.run import _reap_group_stragglers, _roster

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RESULTS_DIR = ROOT / "dev" / "reports" / "evidence-mutants"
MAX_WORKERS = 8

# file -> (scope, row-id suffix, row phase, checks phase index)
FILE_TASKS = {
    "src/game.ts": (
        ("phase-1", "p1", "engine", 1),
        ("phase-3", "p3", "server", 3),
    ),
    "src/ai.ts": (("phase-2", "p2", "ai", 2),),
    "src/server.ts": (("phase-3", "p3", "server", 3),),
}
FILE_ALIASES = {"game": "src/game.ts", "ai": "src/ai.ts", "server": "src/server.ts"}
ALL_SCOPES = ("phase-1", "phase-2", "phase-3")

LOAD_TIMEOUT_S = 15
BOOT_TIMEOUT_S = 6.0
BOOT_POLL_S = 0.15

# Filled by main() before any worker starts (read-only for workers).
_CTX = {}
_LANE = threading.local()
_LANE_LOCK = threading.Lock()
_LANE_INDEX = {"next": 0}


# --------------------------------------------------------------------------
# mutants.json -> grade tasks
# --------------------------------------------------------------------------
def load_mutants(path):
    """Read mutants.json: a list of mutant dicts, or {"mutants": [...]}."""
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"--mutants-json: no such file: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("mutants")
    if not isinstance(data, list):
        raise SystemExit(f'{p}: expected a list of mutants (or {{"mutants": [...]}})')
    return data


def build_tasks(mutants, files=None, scopes=None):
    """Synthesize the grade tasks for every mutant, honoring file/scope filters."""
    tasks = []
    for mutant in mutants:
        mid = mutant["id"]
        file = mutant["file"]
        if file not in FILE_TASKS:
            raise SystemExit(f"mutant {mid!r}: unsupported file {file!r}")
        if files and file not in files:
            continue
        for scope, suffix, phase, phase_no in FILE_TASKS[file]:
            if scopes and scope not in scopes:
                continue
            row_id = f"{mid}-{suffix}"
            tasks.append(
                {
                    "row_id": row_id,
                    "mutant": mutant,
                    "scope": scope,
                    "phase": phase,
                    "row": {
                        "id": row_id,
                        "phase": phase,
                        "checks": {"phase": phase_no},
                        "plant": {
                            "replace": [
                                {
                                    "file": file,
                                    "old": mutant["old"],
                                    "new": mutant["new"],
                                }
                            ]
                        },
                    },
                }
            )
    return tasks


def _base_record(task):
    """The JSON-serializable result record with its default (didnt_start) shape."""
    m = task["mutant"]
    return {
        "id": task["row_id"],
        "mutant_id": m["id"],
        "file": m["file"],
        "line": m.get("line"),
        "category": m.get("category"),
        "kind": m.get("kind"),
        "function": m.get("function"),
        "change": m.get("change"),
        "scope": task["scope"],
        "phase": task["phase"],
        "verdict": "didnt_start",
        "reason": None,
        "wall": 0.0,
        "timed_out": False,
        "report_verdict": None,
        "gradable": None,
        "render_blocked": None,
        "failed_gates": [],
        "failing_gate_results": [],
        "failing_checks": [],
        "aborted_runners": [],
        "told": None,
        "last_lines": [],
    }


# --------------------------------------------------------------------------
# preflight ("didn't start"): module load / server boot on the planted copy
# --------------------------------------------------------------------------
def _free_temp_port():
    """A free ephemeral port for preflight (never a grader block port)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# A BUILD SHAPED UNLIKE OURS (12-23). Every copy is our game plus one change, so
# grader code that only runs when a build leaves out what ours always sends (the
# server's extra answer fields: aiDice, aiMoves, cubeReasoning, aiDoubled,
# accepted) was never run by a sweep. run 1798000481 met one such path first
# (lastRoll compared with the queue when aiDice was missing). With --strip-extras
# every copy drops those fields before its own change is planted.
STRIP_EXTRAS: list[dict[str, str]] = [
    {"file": "src/server.ts", "old": old, "new": new}
    for old, new in (
        (
            'return { cubeReasoning: decision.reasoning, accepted: decision.action === "double" };',
            "return {};",
        ),
        ("return { cubeReasoning: dec.reasoning, aiDoubled: true };", "return {};"),
        (
            "finishGame(game, AI, win.type, false);\n    return { aiDice: dice, aiMoves: applied };",
            "finishGame(game, AI, win.type, false);\n    return {};",
        ),
        (
            "game.doubleOfferedBy = null;\n  return { aiDice: dice, aiMoves: applied };\n}",
            "game.doubleOfferedBy = null;\n  return {};\n}",
        ),
    )
]
_STRIP = {"on": False}


def _plant_row(mutant, dest_id):
    """The minimal row build_copy needs to plant one mutant replacement."""
    replace = list(STRIP_EXTRAS) if _STRIP["on"] else []
    replace.append({"file": mutant["file"], "old": mutant["old"], "new": mutant["new"]})
    return {"id": dest_id, "plant": {"replace": replace}}


def _preflight_load(dest, mutant):
    """Verify the copy's module loads (`game.ts` / `ai.ts`)."""
    target = (dest / mutant["file"]).resolve()
    expr = (
        f"import({json.dumps(target.as_uri())})"
        ".then(()=>process.exit(0))"
        ".catch(e=>{console.error(e);process.exit(1)})"
    )
    try:
        proc = subprocess.run(
            ["node", "--experimental-strip-types", "-e", expr],
            cwd=str(dest),
            capture_output=True,
            text=True,
            timeout=LOAD_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"module load exceeded {LOAD_TIMEOUT_S}s"
    if proc.returncode != 0:
        lines = [
            ln for ln in (proc.stderr or proc.stdout or "").splitlines() if ln.strip()
        ]
        detail = lines[-1] if lines else f"node exit {proc.returncode}"
        return False, detail
    return True, ""


def _http_answers(port):
    """True if ANY HTTP response comes back (even 4xx/5xx); connection errors are False."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.5).close()
        return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError):
        return False


def _preflight_boot(dest, mutant, work_root):
    """Spawn the copied server on a free temp port, poll /health ~6s, then reap."""
    log_path = Path(work_root) / f"preflight-{mutant['id']}.log"
    port = _free_temp_port()
    for attempt in range(2):
        log = log_path.open("w", encoding="utf-8")
        env = dict(os.environ, PORT=str(port), DEBUG_API="1")
        proc = subprocess.Popen(
            ["node", "--experimental-strip-types", "src/server.ts"],
            cwd=str(dest),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        ok, detail = False, f"no /health response within {BOOT_TIMEOUT_S:.0f}s"
        try:
            deadline = time.monotonic() + BOOT_TIMEOUT_S
            while time.monotonic() < deadline:
                if _http_answers(port):
                    ok, detail = True, ""
                    break
                if proc.poll() is not None:
                    log.flush()
                    text = log_path.read_text(encoding="utf-8", errors="replace")
                    if "already in use" in text and attempt == 0:
                        detail = None  # ephemeral-port race: retry on a fresh port
                    else:
                        tail = [ln for ln in text.splitlines() if ln.strip()]
                        detail = f"server exited rc={proc.returncode}" + (
                            f": {tail[-1]}" if tail else ""
                        )
                    break
                time.sleep(BOOT_POLL_S)
        finally:
            _kill_process_group_and_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            log.close()
        if detail is None:
            port = _free_temp_port()
            continue
        return ok, detail
    return False, "preflight port retry exhausted"


def _run_preflight(mutant, work_root):
    """Plant into a temp copy, run the file's preflight, remove the copy."""
    dest = build_copy(_plant_row(mutant, f"pf-{mutant['id']}"), work_root)
    try:
        if mutant["file"] == "src/server.ts":
            return _preflight_boot(dest, mutant, work_root)
        return _preflight_load(dest, mutant)
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def _preflight_once(mutant, work_root, state):
    """Run a mutant's preflight at most once; concurrent callers wait on it."""
    mid = mutant["id"]
    with state["lock"]:
        st = state["entries"].get(mid)
        if st is None:
            st = {"event": threading.Event(), "result": None}
            state["entries"][mid] = st
            owner = True
        else:
            owner = False
    if owner:
        res = {"ok": False, "reason": "plant_error", "detail": "preflight aborted"}
        try:
            if mutant.get("parse_ok") is False:
                res = {
                    "ok": False,
                    "reason": "parse_error",
                    "detail": "parse_ok is false",
                }
            else:
                try:
                    ok, detail = _run_preflight(mutant, work_root)
                except BaseException as exc:
                    ok, detail = False, f"plant_error: {type(exc).__name__}: {exc}"
                if ok:
                    res = {"ok": True, "reason": None, "detail": ""}
                else:
                    if detail.startswith("plant_error"):
                        reason = "plant_error"
                    elif mutant["file"] == "src/server.ts":
                        reason = "boot_fail"
                    else:
                        reason = "load_fail"
                    res = {"ok": False, "reason": reason, "detail": detail}
            if not res["ok"]:
                line = f"[skip] {mid} {res['reason']}"
                if res.get("detail") and res["reason"] not in (
                    "parse_error",
                    "plant_error",
                ):
                    line += f": {res['detail']}"
                print(line, flush=True)
        finally:
            st["result"] = res
            st["event"].set()
    else:
        st["event"].wait()
    return st["result"]


# --------------------------------------------------------------------------
# grading + classification
# --------------------------------------------------------------------------
def _classify(record, report, row):
    """Fill `record` from a real grader report and its rendered told lines."""
    record["report_verdict"] = report.get("verdict")
    record["gradable"] = report.get("gradable")
    failed_gates = report.get("failed_gates") or []
    record["failed_gates"] = list(failed_gates)
    gate_results = report.get("gate_results") or []
    failing = [
        {"id": g.get("id"), "status": g.get("status")}
        for g in gate_results
        if isinstance(g, dict) and g.get("status") in ("fail", "error")
    ]
    record["failing_gate_results"] = failing
    seen = []
    for cid in list(failed_gates) + [g["id"] for g in failing]:
        if cid is not None and cid not in seen:
            seen.append(cid)
    record["failing_checks"] = seen
    aborted = report.get("aborted_runners") or []
    record["aborted_runners"] = (
        list(aborted) if isinstance(aborted, list) else [aborted]
    )
    rb = report.get("render_blocked")
    rb_reason = None
    if rb:
        if isinstance(rb, dict):
            rb_reason = rb.get("reason") or json.dumps(rb, sort_keys=True)
        else:
            rb_reason = str(rb)
    record["render_blocked"] = rb_reason
    problems = report.get("problems") or []
    unmeasured = report.get("unmeasured")
    checks = get_adapter(row).select_checks(row)
    rendered = render_told(problems, checks, unmeasured)
    record["told"] = rendered
    visible = rendered.get("visible") or []
    # Gradable / grader-crash outcomes are NEVER mislabeled killed or survived.
    if report.get("gradable") is False or record["aborted_runners"]:
        record["verdict"] = "didnt_start"
        record["reason"] = "grader_exception"
        parts = []
        if report.get("gradable") is False:
            parts.append("gradable=false")
        if rb_reason:
            parts.append(f"render_blocked: {rb_reason}")
        if record["aborted_runners"]:
            parts.append(f"aborted_runners: {record['aborted_runners']}")
        record["error"] = "; ".join(parts)
        return
    if rb_reason:
        if visible:
            record["verdict"] = "killed"
        else:
            record["verdict"] = "didnt_start"
            record["reason"] = "grader_exception"
            record["error"] = f"render_blocked: {rb_reason}"
        return
    verdict = report.get("verdict")
    if verdict == "FAIL" or failed_gates or visible:
        record["verdict"] = "killed"
        # Killed, but a run would stop on it: a setup step failed with every
        # check it waits on passing, or nothing could be told at all. Both are
        # the runner's GRADER ALARM, and both are gaps in the grader.
        alarms = rendered.get("alarms") or []
        if alarms:
            record["grader_alarm"] = (
                "setup step failed while its needs passed: " + "; ".join(alarms)
            )
        elif not visible:
            record["grader_alarm"] = "the build failed, but no finding can be told"
    elif verdict == "PASS" and not failed_gates and not visible:
        record["verdict"] = "survived"
    else:
        record["verdict"] = "didnt_start"
        record["reason"] = "unclassified"


def _execute_task(task, port):
    """Preflight (cached) then grade one task on `port`; return its record."""
    record = _base_record(task)
    mutant = task["mutant"]
    pf = _preflight_once(mutant, _CTX["work_root"], _CTX["pf"])
    if not pf["ok"]:
        record["reason"] = pf["reason"]
        if pf.get("detail"):
            record["error"] = pf["detail"]
        return record
    row = task["row"]
    try:
        result = grade_row(
            row,
            _CTX["work_root"],
            _CTX["roster"],
            port,
            timeout_s=_CTX["timeout_s"],
        )
    except BaseException as exc:
        record["verdict"] = "didnt_start"
        record["reason"] = "grader_exception"
        record["error"] = f"{type(exc).__name__}: {exc}"
        return record
    record["wall"] = round(float(result.get("wall") or 0.0), 2)
    record["timed_out"] = bool(result.get("timed_out"))
    if result.get("timed_out"):
        pgid = result.get("pgid")
        if pgid:
            try:
                _reap_group_stragglers([pgid], f"mutants-{task['row_id']}")
            except Exception:
                pass
        record["verdict"] = "didnt_start"
        record["reason"] = "timed_out"
        record["last_lines"] = list(result.get("last_lines") or [])
        return record
    report = result.get("report")
    if report is None:
        record["verdict"] = "didnt_start"
        record["reason"] = "grader_no_report"
        return record
    try:
        _classify(record, report, row)
    except BaseException as exc:
        record["verdict"] = "didnt_start"
        record["reason"] = "grader_exception"
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def _lane_init():
    """Give each pool thread its own lane index (0..workers-1)."""
    with _LANE_LOCK:
        idx = _LANE_INDEX["next"]
        _LANE_INDEX["next"] += 1
    _LANE.block_index = idx
    _LANE.use_alt = False


def _lane_run(task):
    """Run one task on this lane's current port block; flip on server timeout."""
    blocks = _CTX["blocks"]
    workers = _CTX["workers"]
    idx = _LANE.block_index
    primary, alt = blocks[idx], blocks[idx + workers]
    port = alt if _LANE.use_alt else primary
    try:
        record = _execute_task(task, port)
    except BaseException as exc:
        record = _base_record(task)
        record["verdict"] = "didnt_start"
        record["reason"] = "grader_exception"
        record["error"] = f"{type(exc).__name__}: {exc}"
    if _LANE.use_alt:
        _LANE.use_alt = False
    elif task["phase"] == "server" and record.get("timed_out"):
        _LANE.use_alt = True
    return record


# --------------------------------------------------------------------------
# summary + output
# --------------------------------------------------------------------------
def _write_json_atomic(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _summarize(records):
    verdicts = {"killed": 0, "survived": 0, "didnt_start": 0}
    by_file, by_scope, reasons = {}, {}, {}
    for rec in records:
        v = rec["verdict"]
        verdicts[v] = verdicts.get(v, 0) + 1
        fb = by_file.setdefault(
            rec["file"], {"killed": 0, "survived": 0, "didnt_start": 0}
        )
        fb[v] += 1
        sb = by_scope.setdefault(
            rec["scope"], {"killed": 0, "survived": 0, "didnt_start": 0}
        )
        sb[v] += 1
        if v == "didnt_start":
            r = rec.get("reason") or "unknown"
            reasons[r] = reasons.get(r, 0) + 1
    alarms = sorted(rec["id"] for rec in records if rec.get("grader_alarm"))
    return {
        "total_grades": len(records),
        "verdicts": verdicts,
        "grader_alarms": alarms,
        "by_file": by_file,
        "by_scope_phase": by_scope,
        "didnt_start_reasons": reasons,
    }


def _print_summary(summary, results_dir):
    print("=" * 64, flush=True)
    print(f"[summary] total_grades={summary['total_grades']}", flush=True)
    v = summary["verdicts"]
    print(
        f"[summary] killed={v['killed']} survived={v['survived']} "
        f"didnt_start={v['didnt_start']}",
        flush=True,
    )
    for f, c in sorted(summary["by_file"].items()):
        print(
            f"[summary] file {f}: killed={c['killed']} survived={c['survived']} "
            f"didnt_start={c['didnt_start']}",
            flush=True,
        )
    for s, c in sorted(summary["by_scope_phase"].items()):
        print(
            f"[summary] scope {s}: killed={c['killed']} survived={c['survived']} "
            f"didnt_start={c['didnt_start']}",
            flush=True,
        )
    if summary.get("grader_alarms"):
        print(
            f"[summary] grader_alarms={len(summary['grader_alarms'])} "
            f"(killed, but a run would stop on them): {summary['grader_alarms'][:20]}",
            flush=True,
        )
    if summary["didnt_start_reasons"]:
        print(
            f"[summary] didnt_start_reasons={summary['didnt_start_reasons']}",
            flush=True,
        )
    print(f"[summary] results dir: {results_dir}", flush=True)


def _parse_files(raw):
    if not raw:
        return None
    files = set()
    for name in raw.split(","):
        key = name.strip()
        if not key:
            continue
        if key in FILE_TASKS:
            files.add(key)
        elif key in FILE_ALIASES:
            files.add(FILE_ALIASES[key])
        else:
            raise SystemExit(f"--files: unknown {key!r}; use game, ai, server")
    return files or None


def _parse_scopes(raw):
    if not raw:
        return None
    scopes = {s.strip() for s in raw.split(",") if s.strip()}
    bad = scopes - set(ALL_SCOPES)
    if bad:
        raise SystemExit(
            f"--scopes: unknown {sorted(bad)}; use {', '.join(ALL_SCOPES)}"
        )
    return scopes or None


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.mutants",
        description=(
            "Grade every mutant in mutants.json through the real grader, "
            "classify each task killed/survived/didnt_start, and save the "
            "complete per-mutant results plus the exact rendered told lines."
        ),
    )
    default_json = DEFAULT_RESULTS_DIR / "mutants.json"
    parser.add_argument(
        "--mutants-json",
        default=str(default_json),
        help=f"path to mutants.json (default: {default_json})",
    )
    parser.add_argument(
        "--results-dir",
        default=str(DEFAULT_RESULTS_DIR),
        help=f"where results.json / results.jsonl / summary.json go "
        f"(default: {DEFAULT_RESULTS_DIR})",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help=f"concurrent grade workers, 1-{MAX_WORKERS} (default 8)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="grade only the first N tasks (sanity run)",
    )
    parser.add_argument(
        "--files", default=None, help="comma list of files to include: game,ai,server"
    )
    parser.add_argument(
        "--scopes",
        default=None,
        help="comma list of scopes to include: phase-1,phase-2,phase-3",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="per-grade timeout seconds passed to grade_row (default: 180)",
    )
    parser.add_argument(
        "--strip-extras",
        action="store_true",
        help="drop our server's extra answer fields (aiDice, aiMoves, cubeReasoning, "
        "aiDoubled, accepted) from every copy first: a build shaped unlike ours",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the temp work_root (copies + grader logs) instead of deleting it",
    )
    return parser.parse_args(argv)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main(argv=None) -> int:
    args = _parse_args(argv)
    _STRIP["on"] = bool(args.strip_extras)
    workers = max(1, min(MAX_WORKERS, args.workers))
    if workers != args.workers:
        print(
            f"[mutants] clamping workers {args.workers} -> {workers} (max {MAX_WORKERS})",
            flush=True,
        )
    mutants = load_mutants(args.mutants_json)
    tasks = build_tasks(
        mutants, files=_parse_files(args.files), scopes=_parse_scopes(args.scopes)
    )
    if args.limit is not None:
        tasks = tasks[: max(0, args.limit)]
    if not tasks:
        print("no grade tasks selected", flush=True)
        return 0
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix="mutants-"))
    print(
        f"[mutants] {len(tasks)} tasks, workers={workers}, work_root={work_root}",
        flush=True,
    )
    try:
        # Main thread only, before any worker: roster rebuild, harness import
        # pre-warm, and the one port-allocation snapshot.
        roster = _roster()
        _render._harness()
        blocks = alloc_ports(2 * workers)
        _LANE_INDEX["next"] = 0
        _CTX.clear()
        _CTX.update(
            {
                "work_root": work_root,
                "roster": roster,
                "timeout_s": args.timeout,
                "blocks": blocks,
                "workers": workers,
                "pf": {"lock": threading.Lock(), "entries": {}},
            }
        )
        jsonl_path = results_dir / "results.jsonl"
        records = []
        done = 0
        with jsonl_path.open("w", encoding="utf-8") as jsonl:
            with ThreadPoolExecutor(
                max_workers=workers, initializer=_lane_init
            ) as pool:
                futures = {pool.submit(_lane_run, t): t for t in tasks}
                for fut in as_completed(futures):
                    task = futures[fut]
                    try:
                        record = fut.result()
                    except BaseException as exc:
                        record = _base_record(task)
                        record["verdict"] = "didnt_start"
                        record["reason"] = "grader_exception"
                        record["error"] = f"{type(exc).__name__}: {exc}"
                    done += 1
                    records.append(record)
                    jsonl.write(json.dumps(record, ensure_ascii=False) + "\n")
                    jsonl.flush()
                    suffix = f" ({record['reason']})" if record.get("reason") else ""
                    wall = float(record.get("wall") or 0.0)
                    print(
                        f"[done {done}/{len(tasks)}] {record['id']} "
                        f"{record['verdict']}{suffix} {wall:.1f}s",
                        flush=True,
                    )
        summary = _summarize(records)
        _write_json_atomic(results_dir / "results.json", records)
        _write_json_atomic(results_dir / "summary.json", summary)
        _print_summary(summary, results_dir)
        return 0
    finally:
        if args.keep:
            print(f"[mutants] kept work_root={work_root}", flush=True)
        else:
            shutil.rmtree(work_root, ignore_errors=True)

"""Plant one catalogue row into a copy of the golden, then grade it for real.

Nothing here imports the harness: a copy is made, the fault is planted, and the
real grader runs as a subprocess into a report JSON. A row's grade is therefore
the exact command a developer runs by hand, never a reimplementation of it.
"""

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from tools.faults.adapters import get_adapter

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "task/backgammon/golden"
GRADER = ROOT / "grader"

CSS_PATH = "public/style.css"
DEFAULT_ROW_TIMEOUT_S = 180


class _RowTimeout(Exception):
    def __init__(
        self, elapsed: float, last_lines: list[str], pid: int | None = None
    ) -> None:
        super().__init__(
            f"row grader exceeded its wall-clock budget after {elapsed:.2f}s"
        )
        self.elapsed = elapsed
        self.last_lines = last_lines
        self.pid = pid


def _descendants(pid: int) -> set[int]:
    """Every live descendant of `pid`, read from `ps` (works on macOS)."""
    try:
        listing = subprocess.run(
            ["ps", "-axo", "pid=,ppid="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except OSError:
        return set()
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            child, parent = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children.setdefault(parent, []).append(child)
    found: set[int] = set()
    stack = [pid]
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _killpg(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _kill_process_group_and_tree(pid: int) -> None:
    """SIGKILL `pid` and its whole tree, including detached grandchildren.

    The grader's runner children are spawned `detached: true`, so each is its
    own session/group leader: a bare `killpg` on the grader misses them and a
    SIGKILL to the grader alone reparents them to init as orphans. Snapshot the
    tree while the parent is still alive, kill each descendant's own group (and
    the process itself), then kill the grader's own group.
    """
    tree = _descendants(pid)
    for child in sorted(tree):
        _killpg(child)
        _kill(child)
    _killpg(pid)
    _kill(pid)


def _tail(path, n: int = 20) -> list[str]:
    """The last `n` non-empty lines of `path`; [] when absent or unreadable."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-n:]


def build_copy(row, work_root) -> Path:
    """Copy the golden, plant `row["plant"]`, and return the planted directory."""
    row_id = row["id"]
    dest = Path(work_root) / row_id
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(
        GOLDEN,
        dest,
        ignore=shutil.ignore_patterns("node_modules", ".git"),
        symlinks=True,
    )
    plant = row.get("plant") or {}
    for edit in plant.get("replace") or []:
        _replace(dest, row_id, edit)
    if "css" in plant:
        _append_css(dest, row_id, plant["css"])
    if plant.get("kind") == "copy":
        _copy_files(dest, row_id, plant.get("files") or {})
    return dest


def run_grader(
    target, roster, checks, out, port, timeout_s=DEFAULT_ROW_TIMEOUT_S
) -> tuple[dict, int]:
    """Run the real grader over `target`; return (report JSON, process-group id).

    The grader is launched with `start_new_session=True`, so its PID IS its
    process-group id: the caller can name the whole group by that number and
    verify (or force) its drain after the grader exits.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    checks_file = Path(str(out) + ".checks")
    checks_file.write_text("\n".join(checks) + "\n", encoding="utf-8")
    log_path = Path(str(out) + ".log")
    env = dict(
        os.environ, BENCH_PORT=str(port), BENCH_WORKERS="2", BENCH_SKIP_CAPTURE="1"
    )
    env.pop("BENCH_LAYER", None)
    argv = [
        "node",
        "report.mjs",
        "--target",
        str(target),
        "--roster",
        str(roster),
        "--checks-file",
        str(checks_file),
        "--out",
        str(out),
    ]
    started = time.monotonic()
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            argv,
            cwd=GRADER,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            if timeout_s and timeout_s > 0:
                proc.wait(timeout=timeout_s)
            else:
                proc.wait()
        except subprocess.TimeoutExpired:
            _kill_process_group_and_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            raise _RowTimeout(time.monotonic() - started, _tail(log_path), proc.pid)
    if not out.exists():
        raise SystemExit(f"grader wrote no report; see log: {log_path}")
    return json.loads(out.read_text(encoding="utf-8")), proc.pid


def grade_row(row, work_root, roster, port, timeout_s=DEFAULT_ROW_TIMEOUT_S) -> dict:
    """Plant, grade, and time one row; return its report and wall seconds.

    `pgid` is the launched grader's process-group id (None when a fake/absent
    grade provides none), so the runner can verify the group has drained.
    """
    started = time.monotonic()
    adapter = get_adapter(row)
    checks = adapter.select_checks(row)
    dest = build_copy(row, work_root)
    out = Path(work_root) / f"{row['id']}-report.json"
    try:
        report, pgid = run_grader(dest, roster, checks, out, port, timeout_s)
    except _RowTimeout as exc:
        return {
            "id": row["id"],
            "report": None,
            "wall": round(time.monotonic() - started, 2),
            "timed_out": True,
            "last_lines": exc.last_lines,
            "pgid": exc.pid,
        }
    return {
        "id": row["id"],
        "report": report,
        "wall": round(time.monotonic() - started, 2),
        "timed_out": False,
        "last_lines": [],
        "pgid": pgid,
    }


def _replace(dest: Path, row_id: str, edit: dict) -> None:
    path = dest / edit["file"]
    text = path.read_text(encoding="utf-8")
    old = edit["old"]
    count = text.count(old)
    if count != 1:
        raise SystemExit(
            f"{row_id}: replace target found {count} times in "
            f"{edit['file']}: {old[:60]}"
        )
    path.write_text(text.replace(old, edit["new"]), encoding="utf-8")


def _append_css(dest: Path, row_id: str, css_text: str) -> None:
    path = dest / CSS_PATH
    text = (
        path.read_text(encoding="utf-8")
        + f"\n/* FAULT PLANT {row_id} */\n"
        + css_text
        + "\n"
    )
    path.write_text(text, encoding="utf-8")


def _copy_files(dest: Path, row_id: str, files: dict) -> None:
    for dest_rel, src_path in files.items():
        source = ROOT / src_path
        if not source.exists():
            raise SystemExit(f"{row_id}: copy source {src_path} is missing")
        target = dest / dest_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

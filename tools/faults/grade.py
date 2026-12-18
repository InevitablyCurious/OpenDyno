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

from tools.faults import plant_guard
from tools.faults.adapters import get_adapter

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "task/backgammon/golden"
GRADER = ROOT / "grader"

CSS_PATH = "public/style.css"
DEFAULT_ROW_TIMEOUT_S = 180
# A board row grades conformance + backend + frontend in one process, so the
# engine/AI 180 s is too small. The grader's own conformance deadline is
# CONFORMANCE_CEILING_MS = 880 s (grader/report.mjs:706-714, commit a7ce409):
# in the corpus re-grades (the grader's container, 16 at once) 12 of 174
# healthy conformances took over 60 s — a cluster at ~71.5 s, one at 104 s, two
# at 376 s and 642 s — and a 60 s deadline blanked three of them. 900 s covers
# the slowest healthy run seen; it is not the host-sized 60 s, and not the
# engine/AI 180 s.
BOARD_ROW_TIMEOUT_S = 900
PIECE_ROW_TIMEOUT_S = 300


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


def build_copy(row, work_root, apply_plant=True, *, dest_name=None) -> Path:
    """Copy the golden, plant `row["plant"]`, and return the planted directory.

    `dest_name` overrides the copy's directory name under `work_root` (defaults
    to the row id). `apply_plant=False` builds the baseline copy: golden +
    board overlay + baseline, with `replace`, `css` and `copy`-kind files
    skipped, so the plant guard can render it beside the planted copy.
    """
    row_id = row["id"]
    dest = Path(work_root) / (dest_name or row_id)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(
        GOLDEN,
        dest,
        ignore=shutil.ignore_patterns("node_modules", ".git"),
        symlinks=True,
    )
    board = row.get("board")
    if board:
        board_dir = ROOT / "tools" / "boards" / board
        if not board_dir.is_dir():
            raise SystemExit(f"{row_id}: board {board!r} not found at {board_dir}")
        public = dest / "public"
        for source in board_dir.rglob("*"):
            if source.is_file():
                target = public / source.relative_to(board_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    _apply_baseline(dest, row_id, row.get("baseline"))
    if not apply_plant:
        return dest
    plant = row.get("plant") or {}
    for edit in plant.get("replace") or []:
        _replace(dest, row_id, edit)
    if "css" in plant:
        _append_css(dest, row_id, plant["css"])
    if plant.get("kind") == "copy":
        _copy_files(dest, row_id, plant.get("files") or {})
    return dest


def _plant_guard_enabled() -> bool:
    """The no-op plant guard is ON by default; `FAULT_PLANT_GUARD=0` skips it."""
    value = os.environ.get("FAULT_PLANT_GUARD", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def run_grader(
    target, roster, checks, out, port, timeout_s, layer=None
) -> tuple[dict, int]:
    """Run the real grader over `target`; return (report JSON, process-group id).

    Every row writes its cumulative `checks` list to a `--checks-file`, so the
    grader's scope includes exactly that set. A board row ALSO passes
    `--layer N`, and the grader's scope is the UNION of the layer and the
    checks file (grader/gate-results.mjs `gateInScope`): the layer puts the page
    gates in scope while the checks file carries the cumulative backend set,
    exactly how the live runner grades (`--layer N` + `--checks-file`,
    harness/grader_run.py). The grader sets `BENCH_LAYER` itself from `--layer`
    (grader/report.mjs:422-424).

    The grader is launched with `start_new_session=True`, so its PID IS its
    process-group id: the caller can name the whole group by that number and
    verify (or force) its drain after the grader exits.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    log_path = Path(str(out) + ".log")
    env = dict(
        os.environ, BENCH_PORT=str(port), BENCH_WORKERS="2", BENCH_SKIP_CAPTURE="1"
    )
    env.pop("BENCH_LAYER", None)
    checks_file = Path(str(out) + ".checks")
    checks_file.write_text("\n".join(checks) + "\n", encoding="utf-8")
    argv = [
        "node",
        "report.mjs",
        "--target",
        str(target),
        "--roster",
        str(roster),
        "--checks-file",
        str(checks_file),
    ]
    if layer is not None:
        argv += ["--layer", str(layer)]
    argv += ["--out", str(out)]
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


def grade_row(row, work_root, roster, port, timeout_s=None) -> dict:
    """Plant, grade, and time one row; return its report and wall seconds.

    `timeout_s=None` resolves per phase: a board row gets `BOARD_ROW_TIMEOUT_S`
    (conformance + backend + frontend in one process), everything else the
    engine/AI `DEFAULT_ROW_TIMEOUT_S`; a concrete int (0 included) is used as
    given.

    Before the grader runs, a piece-phase (board-page) row with a pure-CSS
    plant (non-empty `plant.css` and no `plant.replace`) is checked against a
    baseline copy built without the plant: if the full-page rendered picture
    and tagged-element inventory are identical at every `plant_guard.VIEWPORTS`
    viewport, the row is refused as a FAIL (`plant_refusal` on the result,
    handled by `run._judge`) instead of being graded. Only a pure-CSS plant can
    be silently inert (a selector matching nothing); a `replace` plant is
    structurally effective (`_replace` SystemExits unless its `old` string
    occurs exactly once), so replace and css+replace plants are skipped. This
    guard applies to piece-phase (board-page) rows ONLY: engine/AI/server/board
    rows plant JS logic (or a server behaviour) rather than the first-rendered
    picture, so their plant can be functionally effective while leaving the
    snapshot byte-identical. Set `FAULT_PLANT_GUARD=0` to skip this guard for a
    fast run.

    `pgid` is the launched grader's process-group id (None when a fake/absent
    grade provides none), so the runner can verify the group has drained.
    """
    started = time.monotonic()
    adapter = get_adapter(row)
    checks = adapter.select_checks(row)
    layer = adapter.layer_for(row)
    if timeout_s is None:
        if row.get("phase") == "board":
            timeout_s = BOARD_ROW_TIMEOUT_S
        elif row.get("phase") == "piece":
            timeout_s = PIECE_ROW_TIMEOUT_S
        else:
            timeout_s = DEFAULT_ROW_TIMEOUT_S
    dest = build_copy(row, work_root)
    # The picture guard is for piece-phase (board-page) rows only — the rows
    # whose plant is meant to alter the first-rendered page. Engine/AI/server/
    # board rows plant JS/server logic whose effect is not in the first render.
    if (
        row.get("phase") == "piece"
        and _plant_guard_enabled()
        and plant_guard.guard_applies(row)
    ):
        baseline = build_copy(
            row,
            work_root,
            apply_plant=False,
            dest_name=f"{row['id']}-baseline",
        )
        noop, reason = plant_guard.plant_is_noop(row, baseline, dest)
        if noop:
            return {
                "id": row["id"],
                "report": {"verdict": "FAIL", "problems": [], "plant_guard": reason},
                "wall": round(time.monotonic() - started, 2),
                "timed_out": False,
                "last_lines": [],
                "pgid": None,
                "plant_refusal": reason,
            }
    out = Path(work_root) / f"{row['id']}-report.json"
    try:
        report, pgid = run_grader(dest, roster, checks, out, port, timeout_s, layer)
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


_BASELINE_CSS = {
    "no-pieces": '[data-testid="checker"] { display: none !important; }',
}


def _apply_baseline(dest: Path, row_id: str, baseline) -> None:
    """Apply a named baseline to the copy BEFORE the fault is planted.

    `no-pieces` hides the golden's pre-created checker divs (public/app.js:87)
    with `display: none`: they stay in the DOM, so `checkVisibility()` is false
    and the layer-1 `drawn === 0` gate passes with no JS-logic change. A plant's
    `old` anchor is authored against this post-baseline source, and the baseline
    only touches `CSS_PATH`, so the two can never collide.
    """
    if baseline is None:
        return
    css_text = _BASELINE_CSS.get(baseline)
    if css_text is None:
        raise SystemExit(f"{row_id}: unknown baseline {baseline}")
    _append_css(dest, row_id, css_text)


def _copy_files(dest: Path, row_id: str, files: dict) -> None:
    for dest_rel, src_path in files.items():
        source = ROOT / src_path
        if not source.exists():
            raise SystemExit(f"{row_id}: copy source {src_path} is missing")
        target = dest / dest_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

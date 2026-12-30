"""Fast-tier entry: run the engine + AI fault catalogue through the real grader.

One test per row (ids visible). PASS / FINDING (xfail) are the expected
outcomes; FAIL and XPASS fail the test loudly. A row is SKIPPED only when the
grader's Node deps are genuinely absent.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.faults import catalogue as cat
from tools.faults.adapters import get_adapter
from tools.faults.grade import DEFAULT_ROW_TIMEOUT_S, grade_row
from tools.faults.ports import alloc_ports
from tools.faults.render import render_told
from tools.faults.run import evaluate

# The fast tier is the backend phases with no browser: engine + AI.
FAST_PHASES = ["engine", "ai"]
FAST_ROWS = cat.load_all(FAST_PHASES)
FAST_IDS = [row["id"] for row in FAST_ROWS]


def _deps_present() -> tuple[bool, str]:
    """(True, "") when node and the grader's deps are here, else (False, why)."""
    if shutil.which("node") is None:
        return False, (
            "node binary not found — the fast fault tier needs the real grader"
        )
    if not (ROOT / "grader" / "node_modules").exists():
        return False, (
            "grader/node_modules missing — run `npm ci --prefix grader` first"
        )
    return True, ""


@pytest.fixture(scope="session")
def roster(tmp_path_factory) -> Path:
    """Build the gate roster ONCE per session into pytest's tmp dir."""
    cache = tmp_path_factory.mktemp("fault-roster") / "roster.json"
    subprocess.run(
        [
            "node",
            "roster.mjs",
            "--out",
            str(cache),
            "--task",
            "backgammon",
            "--force",
        ],
        cwd=ROOT / "grader",
        check=True,
    )
    return cache


# A row has a limit of its own (grade_row stops the grader and says so). The suite's
# 60 s per test are shorter than that: since the levels play each other for up to 20 s
# a pair, GitHub's machine needs longer than a minute for a correct computer player.
@pytest.mark.timeout(DEFAULT_ROW_TIMEOUT_S + 60)
@pytest.mark.parametrize("row", FAST_ROWS, ids=FAST_IDS)
def test_fault_plant(row, roster, tmp_path):
    ok, why = _deps_present()
    if not ok:
        pytest.skip(why)
    work = tmp_path / row["id"]
    work.mkdir(parents=True)
    port = alloc_ports(1)[0]
    result = grade_row(row, work, roster, port)
    problems = result["report"].get("problems") or []
    checks = get_adapter(row).select_checks(row)
    rendered = render_told(problems, checks)
    status, detail = evaluate(row, result["report"], rendered)
    first = (rendered["visible"] or [{}])[0].get("first", "(nothing told)")
    if status == "FAIL":
        pytest.fail(f"{row['id']}: {detail}\nfirst told: {first}")
    if status == "XPASS":
        pytest.fail(
            f"{row['id']}: XPASS — a known finding now passes (a grader fix "
            f"landed). Promote it to a told row.\n{detail}\nfirst told: {first}"
        )
    assert status in ("PASS", "FINDING"), (status, detail, first)

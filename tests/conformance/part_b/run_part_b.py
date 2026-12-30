"""Run and print the FULL Part B (helper-case) row table O1-O16.

One line per row::

    O<n> <PASS|FAIL|CANT> <one-line evidence>

How each row is produced (all rows drive the REAL opencode 2.7.0 binary, the
real ``ChallengeRunner`` and the scripted pretend model in isolated temp roots,
with helpers spawned through 2.7.0's own ``subagent`` tool):

* O1 — ``part_b/golden_rows.py`` ``row_o1_helper``: golden scenario
  ``part-b-o1-helper-in-phase`` (helper writes ``src/engine.ts``; OpenDyno's
  own model-facing text byte-identical to the reference golden).
* O2/O3/O4/O5/O6/O7/O8/O9/O10 — ``part_b/serve_drive_rows.py``
  ``row_o<n>_helper``: real serve + real ChallengeRunner with a helper at work
  (stop/resume, output-limit cut-off, dead connection, loop error, service off,
  hung command, helper background command, helper background server, helper
  clean-up).
* O11/O12/O14/O15 — ``part_b/data_rows.py`` ``row_o<n>_helper``: real
  ``opencode serve`` rows (conversation ledger with a helper, production bans,
  three concurrent runs on separate models, old 1.x HTML-200 doors).
* O13 — ``part_b/golden_rows.py`` ``row_o13_helper``: helper record emission
  through the real board reducer + mirror unit-seam.
* O16 — ``part_b/data_rows.py`` ``row_o16_helper``: forbidden-string /
  old-door / person-path grep over the repo tree.

``part_b/probe_item5_item8.py`` is the standalone kept-item 5/8 probe and is
not part of the O-table.

Run with::

    .venv/bin/python -m tests.conformance.part_b.run_part_b
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.conformance.part_b import data_rows
from tests.conformance.part_b.golden_rows import (
    row_o1_helper,
    row_o13_helper,
)
from tests.conformance.part_b.serve_drive_rows import (
    row_o10_helper,
    row_o2_helper,
    row_o3_helper,
    row_o4_helper,
    row_o5_helper,
    row_o6_helper,
    row_o7_helper,
    row_o8_helper,
    row_o9_helper,
)

ROW_ORDER = tuple(f"O{n}" for n in range(1, 17))


def run_all() -> list[dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    results["O1"] = row_o1_helper()
    results["O2"] = row_o2_helper()
    results["O3"] = row_o3_helper()
    results["O4"] = row_o4_helper()
    results["O5"] = row_o5_helper()
    results["O6"] = row_o6_helper()
    results["O7"] = row_o7_helper()
    results["O8"] = row_o8_helper()
    results["O9"] = row_o9_helper()
    results["O10"] = row_o10_helper()
    results["O11"] = data_rows.row_o11_helper()
    results["O12"] = data_rows.row_o12_helper()
    results["O13"] = row_o13_helper()
    results["O14"] = data_rows.row_o14_helper()
    results["O15"] = data_rows.row_o15_helper()
    results["O16"] = data_rows.row_o16_helper()
    return [results[row] for row in ROW_ORDER]


def main() -> int:
    results = run_all()
    for result in results:
        print(f"{result['row']} {result['status']} {result['evidence']}")
    return 0 if all(r["status"] != "FAIL" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

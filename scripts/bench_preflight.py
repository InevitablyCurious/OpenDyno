#!/usr/bin/env python3
"""Is everything ready for a run? GO or NO-GO, with one line per check.

The board and ``make run`` ask this before every start. By hand:

    .venv/bin/python scripts/bench_preflight.py                  what needs no model
    .venv/bin/python scripts/bench_preflight.py --model-card F   with a run's model

These are the BENCHMARK's own checks only. Custom tools are checked by whoever
manages them, never here, so a run does not depend on them.

Exit codes: 0 = GO, 1 = NO-GO (a blocking check failed). It only READS and reports.

STRUCTURE (WO LI-13). This file is the thin runnable entrypoint. Each check
family lives in scripts/preflight/<family>.py and shares scaffolding from
preflight.core. The ``TOOL_*`` remedy ids stay physically HERE, because the control
plane's tests pin the literal ``TOOL_X = "…"`` lines in THIS file. The families import
those ids back from here by FUNCTION-LOCAL import, never top-level, to avoid a
circular import.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil  # noqa: F401 — re-exported: tests monkeypatch pf.shutil.which to drive check_image's docker-less branch
import sys
from pathlib import Path

# Make the preflight package importable however this file is loaded: run as a
# script, sys.path[0] is already scripts/; loaded BY PATH (the two preflight
# test modules use spec_from_file_location), it is not. The repo root is added
# inside the checks/main that import harness.*.
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

# When run as a script this module is __main__, but the check families import
# the TOOL_* remedy ids back from "bench_preflight" (function-local, to dodge a
# circular import). Alias the LIVE module under that name so those imports
# resolve to THIS module rather than a second copy loaded from disk.
if __name__ == "__main__":
    sys.modules.setdefault("bench_preflight", sys.modules["__main__"])

from preflight.control_plane import (  # noqa: E402
    check_board_freshness,
    check_control_plane_freshness,
    board_freshness_verdict,  # noqa: F401 — re-exported for tests
    control_plane_freshness_verdict,  # noqa: F401 — re-exported for tests
)
from preflight.core import REPO, Check  # noqa: E402
from preflight.disk import check_disk  # noqa: E402
from preflight.feedback import check_feedback_completeness  # noqa: E402
from preflight.grader_tools import check_grader_tools  # noqa: E402
from preflight.images import (  # noqa: E402
    check_attach_client,
    check_grader_image,
    check_grader_resources,
    check_image,
    check_serve_drive_image,
)
from preflight.live import check_live_stream  # noqa: E402
from preflight.model import check_model  # noqa: E402

# ── WHICH BUTTON FIXES THIS ─────────────────────────────────────────────────
#
# A refusal that names a shell command sends the operator to a terminal, and an
# operator sent to a shell for one thing ends up doing everything there — the
# same reasoning that moved the rebuild onto the board in the first place. So a
# failure that a built-in tool repairs says WHICH TOOL, by id, and the board
# turns that into the button.
#
# IDS, NOT NAMES. The control plane's built-in registry (control/tools.mjs) is the
# only thing that knows a tool's display name. Preflight is the benchmark's own, so
# it names ONLY the benchmark's own tools — never a custom tool served through
# BENCH_TOOLS_URL, which a given installation may not have. Every detail below
# still names its own fix in words.
TOOL_WORKER_REBUILD = "worker-image-rebuild"
TOOL_GRADER_REBUILD = "grader-image-rebuild"
TOOL_CONTROL_RESTART = "control-restart"
TOOL_BOARD_REBUILD = "board-rebuild"


def main() -> int:
    ap = argparse.ArgumentParser(description="Is everything ready for a run?")
    ap.add_argument(
        "--model-card",
        default="",
        metavar="FILE",
        help="the run's model (harness/model_card.py); '-' reads it from standard input",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="emit the checks as JSON instead of the human table (used by the board)",
    )
    args = ap.parse_args()

    # The checks speak for themselves; no logger does.
    logging.basicConfig(level=logging.CRITICAL)

    if not args.json:
        print("\nIS EVERYTHING READY FOR A RUN?\n")
    c = Check()
    check_image(c)
    check_serve_drive_image(c)
    check_attach_client(c)
    check_grader_image(c)
    check_grader_resources(c)
    check_grader_tools(c)

    if args.model_card:
        sys.path.insert(0, str(REPO))
        try:
            from harness.model_card import read_card
            from harness.model_key import resolve_model_key

            check_model(c, read_card(args.model_card), resolve_key=resolve_model_key)
        except Exception as exc:  # noqa: BLE001 — a card that can't be read is a no
            c.add("model", False, str(exc))
    check_control_plane_freshness(c)
    check_board_freshness(c)
    check_feedback_completeness(c)
    check_live_stream(c)
    check_disk(c)
    if args.json:
        # The verdict is computed the same way for both renderings — the JSON is
        # a projection of this run, never a second implementation of the rules.
        failures_json = c.blocking_failures
        print(
            json.dumps(
                {
                    "ok": True,
                    "verdict": "no-go" if failures_json else "go",
                    "blocking_failures": len(failures_json),
                    "checks": c.as_rows(),
                },
                indent=None,
            )
        )
        return 1 if failures_json else 0

    c.render()

    failures = c.blocking_failures
    if failures:
        print(
            f"\nNO-GO — {len(failures)} blocking check(s) failed. Resolve the above, re-run.\n"
        )
        return 1

    print("\nGO: START on the board, or make run (docs/run.md).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

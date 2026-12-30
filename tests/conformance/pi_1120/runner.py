"""Conformance runner: real Pi 1.12.0 against a scripted pretend model.

Runs the 28 harness-neutral conformance rows (``tests.conformance.shared.rows``)
against the real installed ``pi`` binary (1.12.0) driven over its RPC protocol,
through the Pi driver (``PiDriver``) and the shared local pretend model, with
fully isolated state (temp HOME and PI_CODING_AGENT_DIR, the stripped subagent
extension copy, child processes cleaned up).

One command::

    .venv/bin/python tests/conformance/pi_1120/runner.py

Pass ``--keep`` to keep the temp root and ``--rows`` to run a subset. Rows that
Pi cannot perform (stop-one, helper reuse, event reconnect, external hold,
self-compaction reporting) are reported CANT from its capability flags; a row
whose requirement Pi genuinely does not meet is reported FAIL with its observed
value.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests.conformance.pi_1120.driver import PiDriver
from tests.conformance.shared.suite import main as suite_main


def main(argv: list[str] | None = None) -> int:
    return suite_main(
        argv,
        PiDriver,
        prefix="pi-1120-conformance-",
        description="Run the Pi 1.12.0 conformance suite against a pretend model.",
    )


if __name__ == "__main__":
    raise SystemExit(main())

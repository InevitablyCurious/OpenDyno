"""Conformance runner: real Hermes 1.1.2 against a scripted pretend model.

Runs the 34 harness-neutral conformance rows (``tests.conformance.shared.rows``)
against the real Hermes 1.1.2 container (``DockerCell`` +
``DockerHermesTransport`` + the in-image ``hermes-driver.mjs``) with the shared
host pretend model served to the container through the cell's egress sidecar.

One command::

    BENCH_IMAGE_PREFIX=opendyno-try .venv/bin/python tests/conformance/hermes_1120/runner.py

Pass ``--keep`` to keep the temp root and ``--rows`` to run a subset. Rows that
Hermes cannot perform (helper reuse, event reconnect, external hold, visible
self/helper compaction, multi-model) are reported CANT from its capability
flags; a row whose requirement Hermes genuinely does not meet is reported FAIL
with its observed value.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests.conformance.hermes_1120.driver import HermesDriver
from tests.conformance.shared.suite import main as suite_main


def main(argv: list[str] | None = None) -> int:
    return suite_main(
        argv,
        HermesDriver,
        prefix="hermes-1120-conformance-",
        description="Run the Hermes 1.1.2 conformance suite against a pretend model.",
    )


if __name__ == "__main__":
    raise SystemExit(main())

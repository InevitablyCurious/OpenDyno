"""Conformance runner: real opencode 2.7.0 against a scripted pretend model.

Runs the 34 harness-neutral conformance rows (``tests.conformance.shared.rows``)
against the real ``opencode`` binary (2.7.0) driven over its authenticated HTTP
API, through the opencode driver (``OpencodeDriver``) and a local OpenAI-format
pretend model with fully isolated state (temp dirs, free ports, child processes
cleaned up).

One command::

    .venv/bin/python tests/conformance/opencode_270/runner.py

Pass ``--keep`` to keep the temp root (opencode log, config, session DB) and
``--rows`` to run a subset. The process exits 0 only when every row PASSes (or
is CANT); a row that opencode 2.7.0 cannot satisfy is reported FAIL with its
observed value and error.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests.conformance.opencode_270.driver import OpencodeDriver
from tests.conformance.shared.suite import main as suite_main


def main(argv: list[str] | None = None) -> int:
    return suite_main(
        argv,
        OpencodeDriver,
        prefix="opencode-270-conformance-",
        description="opencode 2.7.0 vs scripted pretend model",
    )


if __name__ == "__main__":
    raise SystemExit(main())

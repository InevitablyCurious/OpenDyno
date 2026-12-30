"""The host's own opencode client, for the board's terminal mirror.

The mirror runs ``opencode --server`` on the host against a run's server, so the client
must be of the version the runs use (``harness_versions.OPENCODE_VERSION``). The
operator's own opencode is upgraded on its own schedule; this one lives in the repo.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

ATTACH_CLIENT_DIR = Path(__file__).resolve().parents[1] / ".attach-client"
ATTACH_CLIENT_BIN = ATTACH_CLIENT_DIR / "opencode"


def attach_client_version(binary: Path = ATTACH_CLIENT_BIN) -> str | None:
    """The version the installed client states, bare ("2.7.0"); None when it says none.

    2.7.0 prints ``opencode v2.7.0``. Asked in a throw-away home: an opencode newer
    than the operator's own must never be started in theirs, it converts their
    database for good.
    """
    with tempfile.TemporaryDirectory(prefix="opendyno-client-") as home:
        env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("XDG_", "OPENCODE"))
        }
        try:
            done = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                check=False,
                env={**env, "HOME": home},
            )
        except OSError:
            return None
    words = done.stdout.split()
    if done.returncode != 0 or not words:
        return None
    return words[-1].removeprefix("v")

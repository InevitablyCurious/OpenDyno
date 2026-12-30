"""Ending a process on THIS machine, for rigs whose opencode runs here and not in a container."""

from __future__ import annotations

import os
import signal
import time


def kill_on_this_machine(pid: int) -> None:
    """Ask, then insist; never this process itself."""
    if pid <= 0 or pid == os.getpid():
        return
    for sig, wait_s in ((signal.SIGTERM, 0.1), (signal.SIGKILL, 0.0)):
        try:
            os.kill(pid, sig)
        except OSError:
            return
        time.sleep(wait_s)

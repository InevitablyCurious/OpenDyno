"""Every program in a container image with its version, and nothing about its build.

An image's id and build time call every build another container, and its recipe calls every
build the same one. Neither is true: the same recipe gives the same programs until one of
them gets an update. This is the list of what is in there:

    system   what the system's package manager installed
    npm      every package in a ``node_modules``
    python   every installed package, in whatever environment
    browser  the ones Playwright brought
    node     the one it runs on
    file     a program that came without any of these, by its contents

The computer it was built on doesn't count: what exists for one kind of chip only is left
out, and the package it belongs to stands for it.
"""

from __future__ import annotations

import hashlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

_SCRIPT = Path(__file__).with_name("programs.cjs")


def programs_of(image: str) -> list[str]:
    """The list, one ``kind name version`` a line, sorted.

    Read in a container of its own: no network, nothing written, the image's own user.
    """
    try:
        done = subprocess.run(
            [
                *("docker", "run", "--rm", "-i", "--network", "none", "--read-only"),
                *("--cap-drop", "ALL", "--security-opt", "no-new-privileges"),
                *("--entrypoint", "node", image, "-"),
            ],
            input=_SCRIPT.read_text(encoding="utf-8"),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(f"can't list the programs in {image}: {exc}") from exc
    programs = done.stdout.splitlines()
    if done.returncode != 0 or not programs:
        said = done.stderr.strip().splitlines() or ["no answer"]
        raise RuntimeError(f"can't list the programs in {image}: {said[-1]}")
    return programs


def programs_hash(programs: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(programs).encode("utf-8")).hexdigest()

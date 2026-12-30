#!/usr/bin/env python3
"""``make start``: everything OpenDyno needs, then the board in your browser.

Run it as often as you like: it does only what isn't done yet. The Python and
grader packages, the two containers, the live view's own opencode, then the
control service and the board, both on this machine only. ``make stop`` ends the
two services it started, and nothing else.

Runs on the Python that comes with the machine, before anything is installed:
standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / ".venv" / "bin" / "python"
#: Logs and process numbers of what this script started. ``runs/`` is never committed.
STATE = REPO / "runs" / ".start"

CONTROL_PORT = int(os.environ.get("BENCH_CONTROL_PORT") or 8718)
BOARD_PORT = int(os.environ.get("BENCH_DASH_PORT") or 8717)
NEEDS_PYTHON = (3, 11)
NEEDS_NODE = 22
NEEDS_DISK_GB = 6

#: What the readiness check calls a part, what it is for a person, how it is made.
PARTS = (
    ("worker image", "the agent's container", "scripts/rebuild_worker_image.py", True),
    ("grader image", "the grader", "scripts/rebuild_grader_image.py", True),
    ("attach client", "the live view", "scripts/install_attach_client.py", False),
)
#: Asked with the project's own Python: the readiness check itself, for these parts.
ASK_PARTS = """
import json, sys
sys.path[:0] = [".", "scripts"]
import bench_preflight
from preflight.core import Check
from preflight.images import check_attach_client, check_grader_image, check_image
c = Check()
for check in (check_image, check_grader_image, check_attach_client):
    check(c)
rows = {row[0]: row[1] for row in c.rows}
# One step builds both of the agent's images: the box, and the harness on it.
if "box image" in rows:
    rows["worker image"] = rows["box image"] and rows["harness image"]
print(json.dumps(rows))
"""


class Stop(Exception):
    """Something only the person can put right, said in one or two sentences."""


def say(text: str) -> None:
    print(text, flush=True)


# ── what has to be there ──────────────────────────────────────────────────────


def _answer(argv: list[str]) -> str | None:
    """What a program says, or None when it isn't there or fails."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def missing(answer: Callable[[list[str]], str | None] = _answer) -> list[str]:
    """What this machine still needs, each in words that say what to do."""
    found: list[str] = []
    if sys.version_info[:2] < NEEDS_PYTHON:
        found.append(
            f"Python {'.'.join(map(str, NEEDS_PYTHON))} or newer. This is "
            f"{sys.version_info[0]}.{sys.version_info[1]}."
        )
    if answer(["docker", "--version"]) is None:
        found.append("Docker. Get it at https://docs.docker.com/get-docker/")
    elif answer(["docker", "info", "--format", "{{.ServerVersion}}"]) is None:
        found.append("Docker is installed but isn't running. Start it.")
    node = re.match(r"v?(\d+)", answer(["node", "--version"]) or "")
    if node is None:
        found.append(f"Node {NEEDS_NODE} or newer. Get it at https://nodejs.org")
    elif int(node.group(1)) < NEEDS_NODE:
        found.append(f"Node {NEEDS_NODE} or newer. This is {node.group(1)}.")
    if answer(["npm", "--version"]) is None and node is not None:
        found.append("npm, which comes with Node. Install Node again.")
    if answer(["git", "--version"]) is None:
        found.append("Git. Get it at https://git-scm.com")
    return found


def _built(name: str) -> bool:
    return _answer(["docker", "image", "inspect", "-f", "{{.Id}}", name]) is not None


def short_of_disk() -> str | None:
    """Only before the containers are there: they are what takes the space."""
    free = shutil.disk_usage(REPO).free / 1e9
    if free >= NEEDS_DISK_GB or _built("bench-grader:backgammon"):
        return None
    return f"{NEEDS_DISK_GB} GB of free disk space. There are {free:.0f}."


# ── making what isn't there ───────────────────────────────────────────────────


def _log(name: str) -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE / f"{name.replace(' ', '-')}.log"


def _tail(log: Path, lines: int = 12) -> str:
    text = log.read_text(encoding="utf-8", errors="replace").strip()
    return "\n".join("    " + line[:200] for line in text.splitlines()[-lines:])


def make(what: str, name: str, *steps: list[str]) -> None:
    """Run the steps of one part. Quiet when it works; its last words when not."""
    log, began = _log(name), time.monotonic()
    say(f"  {what} …")
    with log.open("w", encoding="utf-8") as out:
        for step in steps:
            done = subprocess.run(step, cwd=REPO, stdout=out, stderr=out)
            if done.returncode != 0:
                out.flush()
                raise Stop(
                    f"{what} didn't work. The end of what it said:\n\n{_tail(log)}\n\n"
                    f"All of it is in {log.relative_to(REPO)}."
                )
    say(f"  {what}: done, {time.monotonic() - began:.0f} s")


#: Lets the project's own Python find the project. Written, not installed: a run needs
#: no package beyond Python itself, and pip doesn't work on every machine (Homebrew's
#: Python 3.12 can't load it on a newer macOS).
FIND_US = """
import pathlib, site, sys
pathlib.Path(site.getsitepackages()[0], "opendyno.pth").write_text(sys.argv[1] + "\\n")
"""


def packages() -> None:
    if _answer([str(PYTHON), "-c", "import harness"]) is None:
        make(
            "A Python of its own",
            "python",
            [sys.executable, "-m", "venv", "--without-pip", str(REPO / ".venv")],
            [str(PYTHON), "-c", FIND_US, str(REPO)],
        )
    if not (REPO / "grader" / "node_modules").is_dir():
        make("Packages of the grader", "grader", ["npm", "ci", "--prefix", "grader"])


def parts() -> None:
    """The containers and the live view's opencode: made when missing or outdated."""
    asked = subprocess.run(
        [str(PYTHON), "-c", ASK_PARTS], cwd=REPO, capture_output=True, text=True
    )
    if asked.returncode != 0:
        raise Stop(f"The readiness check itself didn't work:\n\n{asked.stderr[-900:]}")
    ready = json.loads(asked.stdout.strip().splitlines()[-1])
    for name, what, script, needed in PARTS:
        if ready.get(name):
            continue
        try:
            make(f"Building {what}", name, [str(PYTHON), script])
        except Stop as problem:
            if needed:
                raise
            say(f"  Going on without {what}. {problem}")


# ── the two services ──────────────────────────────────────────────────────────


def ours(port: int, path: str, sign: str) -> bool | None:
    """Is it OpenDyno's service on this port? None: nothing answers there."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
            return sign in r.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return False
    except (OSError, ValueError):
        return None


def another_one(port: int = CONTROL_PORT) -> Path | None:
    """The folder of an OpenDyno that runs here already, when it isn't this one."""
    try:
        url = f"http://127.0.0.1:{port}/api/capabilities"
        with urllib.request.urlopen(url, timeout=5) as answer:
            root = Path(json.load(answer)["bench_root"]).resolve()
    except (OSError, ValueError, KeyError, TypeError):
        return None  # nothing there, or no OpenDyno
    return None if root == REPO else root


SERVICES = (
    # name, port, the program, where it is asked, what only ours says, its setting
    (
        "control service",
        CONTROL_PORT,
        "control/server.mjs",
        "/api/tools",
        "worker-image-rebuild",
        "BENCH_CONTROL_PORT",
    ),
    (
        "board",
        BOARD_PORT,
        "dashboard/server.mjs",
        "/",
        "OpenDyno",
        "BENCH_DASH_PORT",
    ),
)


def _pid_file(name: str) -> Path:
    return STATE / f"{name.replace(' ', '-')}.pid"


def serve(
    name: str, port: int, program: str, path: str, sign: str, setting: str
) -> bool:
    """Start one service unless it runs already. True: this script started it."""
    there = ours(port, path, sign)
    if there:
        say(f"  The {name} is already running.")
        return False
    if there is False:
        raise Stop(
            f"Another program uses port {port}, which the {name} needs. Pick a free "
            f"one: {setting}={port + 10} make start"
        )
    log = _log(name)
    env = {
        **os.environ,
        "BENCH_CONTROL_PORT": str(CONTROL_PORT),
        "BENCH_DASH_PORT": str(BOARD_PORT),
        "BENCH_DASH_CONTROL_URL": f"http://127.0.0.1:{CONTROL_PORT}",
    }
    with log.open("w", encoding="utf-8") as out:
        process = subprocess.Popen(
            ["node", str(REPO / program)],
            cwd=REPO,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    _pid_file(name).write_text(str(process.pid), encoding="utf-8")
    for _ in range(80):
        if ours(port, path, sign):
            say(f"  The {name} is running.")
            return True
        if process.poll() is not None:
            break
        time.sleep(0.25)
    raise Stop(f"The {name} didn't start. The end of what it said:\n\n{_tail(log)}")


def stop() -> int:
    """End the services this script started. One started another way is left alone."""
    ended = 0
    for name, _port, program, *_ in SERVICES:
        file = _pid_file(name)
        if not file.is_file():
            continue
        pid = int(file.read_text(encoding="utf-8").strip() or 0)
        # The number may belong to somebody else by now: look before ending it.
        if pid and str(REPO / program) in (
            _answer(["ps", "-o", "command=", "-p", str(pid)]) or ""
        ):
            os.kill(pid, signal.SIGTERM)
            ended += 1
            say(f"The {name} is stopped.")
        file.unlink()
    if not ended:
        say("Nothing to stop: make start didn't start anything that still runs.")
    return 0


# ── the start ─────────────────────────────────────────────────────────────────


def start(browser: bool) -> int:
    say("Starting OpenDyno")
    if root := another_one():
        # Its service would answer for this folder too, and look for everything in its own.
        raise Stop(
            f"OpenDyno is on this computer already and runs, in {root}. Use that one.\n\n"
            "To have both, give this one ports and containers of its own, in front of "
            f"every make command here:\n\n  BENCH_CONTROL_PORT={CONTROL_PORT + 10} "
            f"BENCH_DASH_PORT={BOARD_PORT + 10} BENCH_IMAGE_PREFIX=opendyno2 make start"
        )
    needed = missing()
    if not needed and (disk := short_of_disk()):
        needed.append(disk)
    if needed:
        raise Stop(
            "This machine still needs:\n\n"
            + "\n".join(f"  - {line}" for line in needed)
            + "\n\nThen run make start again."
        )
    packages()
    parts()
    started = [serve(*service) for service in SERVICES]
    board = f"http://localhost:{BOARD_PORT}"
    say(f"\nThe board is at {board}." + (" make stop ends it." if any(started) else ""))
    if browser:
        webbrowser.open(board)
    return 0


def main(argv: list[str]) -> int:
    if unknown := set(argv) - {"--stop", "--no-browser"}:
        print(__doc__)
        print(f"I don't know {' '.join(sorted(unknown))}.")
        return 2
    try:
        return stop() if "--stop" in argv else start("--no-browser" not in argv)
    except Stop as problem:
        print(f"\n{problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. make start goes on where it was.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

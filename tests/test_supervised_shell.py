"""Supervised-shell: nothing a command started outlives it, and a server lives on.

``images/sidecar/supervised-shell.js`` runs each command of the agent in its own
process group (detached spawn → setsid) and SIGKILLs the ENTIRE group when the
command ends: on NORMAL exit, at its time limit, and when the wrapper itself is
stopped — by the agent, who is told the wrapper's pid as the pid of its server,
or by opencode. A command the agent started in the background on purpose
(opencode 2.7.0: ``background: true``) has no time limit here.

These tests spawn the wrapper as a real subprocess (via ``node``, matching
``harness/adapters/docker_worker.py``'s sidecar invocation) and assert the
observable contract. They clean up after themselves: no orphan is left on the
test host.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

#: The real wrapper, not a fixture — these tests exercise the shipped file.
WRAPPER = (
    Path(__file__).resolve().parent.parent
    / "images"
    / "sidecar"
    / "supervised-shell.js"
)


def _run(
    args: list[str], *, timeout: float = 15, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the wrapper as a real subprocess: ``node supervised-shell.js <args>``."""
    environ = os.environ.copy()
    if env:
        environ.update(env)
    return subprocess.run(
        ["node", str(WRAPPER), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environ,
    )


def test_passthrough_output_and_exit_zero() -> None:
    """A plain command's stdout passes through byte-transparently; exit 0."""
    result = _run(["-c", "echo hello"])
    assert result.returncode == 0
    assert result.stdout.strip() == "hello"


def test_passthrough_nonzero_exit() -> None:
    """The command's exit code is mirrored, not swallowed."""
    result = _run(["-c", "exit 7"])
    assert result.returncode == 7


def test_background_child_is_reaped_on_normal_exit() -> None:
    """THE ESSENTIAL FIX: a backgrounded child dies with the foreground command.

    ``sleep 60 &`` inherits the stdout pipe; without the group reap, this
    ``subprocess.run`` could not even return within its timeout (no EOF while
    the orphan holds the pipe) — the exact production stall. After the wrapper
    exits 0, the reported child PID must be GONE.
    """
    result = _run(["-c", 'sleep 60 & echo "child=$!"; echo done'])
    assert result.returncode == 0
    assert "done" in result.stdout

    pid: int | None = None
    for line in result.stdout.splitlines():
        if line.startswith("child="):
            pid = int(line.split("=", 1)[1])
    assert pid is not None, f"no child=<pid> line in stdout: {result.stdout!r}"

    try:
        deadline = time.monotonic() + 5.0
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return  # gone — the group was reaped on normal exit
            except PermissionError:
                pass  # exists but not ours to signal — treat as still alive
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"background child {pid} still alive 5s after the wrapper "
                    "exited — the process group was NOT reaped on normal exit"
                )
            time.sleep(0.1)
    finally:
        # Safety net for the failure path: never leave an orphan on the host.
        try:
            os.kill(pid, 9)
        except (ProcessLookupError, PermissionError):
            pass


def _start(command: str, **env: str) -> tuple[subprocess.Popen[str], int]:
    """Start a command that prints ``child=<pid>`` first; return both."""
    proc = subprocess.Popen(
        ["node", str(WRAPPER), "-c", command],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, **env},
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line.startswith("child="), line
    return proc, int(line.split("=", 1)[1])


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _clean_up(proc: subprocess.Popen[str], pid: int) -> None:
    """Never leave a process or a pipe behind, whatever the test found."""
    if proc.poll() is None:
        proc.kill()
        proc.wait(timeout=5)
    if _alive(pid):
        try:
            os.killpg(os.getpgid(pid), 9)
        except (ProcessLookupError, PermissionError):
            pass
    if proc.stdout is not None:
        proc.stdout.close()


def test_the_group_dies_with_a_wrapper_that_was_killed() -> None:
    """Run 1789474325: the wrapper was killed and its command went on without it.
    SIGKILL runs no handler, so the watchdog has to see it — at once, not only at
    the time limit: a server that lives on keeps its port."""
    proc, pid = _start('sleep 60 & echo "child=$!"; sleep 60')
    try:
        proc.kill()
        proc.wait(timeout=5)
        assert _gone_within(pid, 3.0), "the command outlived its killed wrapper"
    finally:
        _clean_up(proc, pid)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_stopping_the_wrapper_stops_the_command(name: str) -> None:
    """opencode tells the agent the wrapper's pid as the pid of its server:
    ``kill <pid>`` has to stop the server, not only the wrapper."""
    proc, pid = _start('sleep 60 & echo "child=$!"; wait')
    try:
        number = getattr(signal, name)
        proc.send_signal(number)
        assert proc.wait(timeout=5) == 128 + number
        assert _gone_within(pid, 1.0), f"the command outlived a {name}"
    finally:
        _clean_up(proc, pid)


def test_a_command_that_ignores_being_stopped_is_killed() -> None:
    proc, pid = _start("trap '' TERM; echo \"child=$$\"; while :; do sleep 1; done")
    try:
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=8) == 128 + signal.SIGTERM
        assert _gone_within(pid, 1.0)
    finally:
        _clean_up(proc, pid)


class _Opencode:
    """The one door of opencode the wrapper asks: its list of commands."""

    def __init__(self) -> None:
        self.commands: list[dict[str, Any]] = []
        self.asked: list[tuple[str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the name http.server wants
                outer.asked.append((self.path, self.headers.get("authorization")))
                body = json.dumps({"data": outer.commands}).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: Any) -> None:
                pass

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def opencode() -> Any:
    server = _Opencode()
    yield server
    server.close()


def test_a_server_started_on_purpose_is_not_cut(opencode: _Opencode) -> None:
    """``background: true``: the limit passes and the command goes on."""
    proc, pid = _start(
        'echo "child=$$"; exec sleep 60',
        BENCH_TOOL_TIMEOUT_S="1.5",
        BENCH_SERVE_PORT=str(opencode.port),
        OPENCODE_SERVER_PASSWORD="x",
    )
    try:
        opencode.commands = [
            {"pid": 1, "status": "running", "metadata": {}},
            {"pid": proc.pid, "status": "running", "metadata": {"background": True}},
        ]
        time.sleep(3.0)
        assert opencode.asked == [("/api/shell", "Basic b3BlbmNvZGU6eA==")]
        assert proc.poll() is None and _alive(pid), "a server was cut at the limit"
    finally:
        _clean_up(proc, pid)


@pytest.mark.parametrize(
    "case", ["waited for", "moved to the background", "not listed", "no answer"]
)
def test_every_other_command_is_cut(opencode: _Opencode, case: str) -> None:
    """Only a clear yes keeps a command. One that opencode moved to the background
    after its own short wait hangs like any other: its entry says no ``background``."""
    port = opencode.port
    if case == "no answer":
        port = 9  # nothing listens there
    proc, pid = _start(
        'echo "child=$$"; exec sleep 60',
        BENCH_TOOL_TIMEOUT_S="1.5",
        BENCH_SERVE_PORT=str(port),
        OPENCODE_SERVER_PASSWORD="x",
    )
    try:
        other = {"pid": 1, "status": "running", "metadata": {"background": True}}
        own = {"pid": proc.pid, "status": "running", "metadata": {"callID": "c"}}
        opencode.commands = [other] if case == "not listed" else [other, own]
        assert proc.wait(timeout=10) == 124
        assert _gone_within(pid, 1.0)
    finally:
        _clean_up(proc, pid)


def test_timeout_kills_hanging_command_and_writes_marker(tmp_path: Path) -> None:
    """Timeout path: exit 124, group killed, ONE forensic marker written.

    The wrapper cuts at 2s (BENCH_TOOL_TIMEOUT_S); subprocess.run's 30s
    ceiling is only a safety net well above it — and returning at all proves
    the hanging ``sleep 120`` released the stdout pipe (was killed).
    """
    marker_dir = tmp_path / "markers"
    result = _run(
        ["-c", "sleep 120"],
        timeout=30,
        env={
            "BENCH_TOOL_TIMEOUT_S": "2",
            "BENCH_TOOL_TIMEOUT_MARKER_DIR": str(marker_dir),
        },
    )
    assert result.returncode == 124

    markers = sorted(marker_dir.glob("timeout-*"))
    assert len(markers) == 1, f"expected exactly one marker file, got {markers}"
    content = markers[0].read_text(encoding="utf-8")
    assert content[:1].isdigit(), f"marker must start with unix seconds: {content!r}"
    assert "sleep 120" in content, f"marker must name the command: {content!r}"


# ── a job that is meant to go on ─────────────────────────────────────────────


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 5.0
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _alive(pid)


def test_a_job_started_with_nohup_goes_on_and_is_noted(tmp_path: Path) -> None:
    """Work that takes longer than one command may: started, left, and looked at later."""
    noted = tmp_path / "noted"
    result = _run(
        [
            "-c",
            f"cd {tmp_path} && mkdir job && nohup sh -c 'sleep 1; echo finished; sleep 60'"
            " > job/out.log 2>&1 & echo $!",
        ],
        env={"BENCH_DETACHED_DIR": str(noted)},
    )
    pid = int(result.stdout)
    session = os.getsid(pid)
    try:
        assert result.returncode == 0
        assert _alive(pid)
        assert [p.name for p in noted.iterdir()] == [str(session)]
        deadline = time.monotonic() + 5.0
        log = tmp_path / "job" / "out.log"
        while "finished" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "finished" in log.read_text()
    finally:
        os.killpg(session, signal.SIGKILL)


def test_the_command_that_left_a_job_keeps_its_output_and_its_exit(
    tmp_path: Path,
) -> None:
    noted = tmp_path / "noted"
    result = _run(
        ["-c", "nohup sleep 30 & seq 1 50000; echo wrong >&2; exit 7"],
        env={"BENCH_DETACHED_DIR": str(noted)},
    )
    os.killpg(int(next(noted.iterdir()).name), signal.SIGKILL)
    assert result.returncode == 7
    assert result.stdout.splitlines() == [str(n) for n in range(1, 50001)]
    assert "wrong" in result.stderr


@pytest.mark.parametrize("how", ["its time limit", "nowhere to note it"])
def test_a_job_goes_with_its_command_when_it_cannot_go_on(
    tmp_path: Path, how: str
) -> None:
    (tmp_path / "file").write_text("")
    cut = how == "its time limit"
    result = _run(
        [
            "-c",
            f"nohup sleep 60 > /dev/null 2>&1 & echo $!; {'sleep 60' if cut else ''}",
        ],
        env={
            "BENCH_TOOL_TIMEOUT_S": "1" if cut else "60",
            "BENCH_DETACHED_DIR": str(tmp_path / ("noted" if cut else "file")),
        },
    )
    assert result.returncode == (124 if cut else 0)
    assert _gone(int(result.stdout))

"""Leftover-background-program sweep before a grade (mandatory on Pi).

A harness that does not itself account for helper background jobs
(``statement.background_job_accounting is False``) must, before grading,
wait for any background program a helper left running, end it INSIDE the
container, and say so in the run's log. opencode states True and its path is
untouched.

Real-container smoke is marked slow and skips cleanly when docker or the Pi
image is absent; everything else is pure/mocked.
"""

from __future__ import annotations

import inspect
import json
import os
import socket
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import harness.adapters.challenge.grading as grading_mod
from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.exceptions import InstrumentFaultError
from harness.adapters.docker_worker import (
    DockerCell,
    DockerCellConfig,
    _is_infrastructure_process,
    detached_jobs,
    docker_available,
    filter_background_processes,
    image_exists,
    worker_config_host_dir,
)
from harness.adapters.pi_harness import PiHarness
from harness.container_images import harness_image_name
from harness.harness_versions import harness_version
from harness.live_stream import LiveStream


# ── pure filter ─────────────────────────────────────────────────────────────

_PS_TABLE = """\
BENCH_PS_SELF=50
  PID  PPID COMMAND         COMMAND
    1     0 docker-init     /sbin/docker-init -- docker-entrypoint.sh sleep infinity
    7     1 sleep           sleep infinity
   12     1 pi              pi
   13     1 node            node /usr/local/bin/pi --mode json -p --no-session
   14     1 node            node /opt/bench/egress-sidecar.js
   15     1 node            node /opt/bench/supervised-shell.js -c "npm test"
   16     1 node            node -e  const [pgid, wrapper] = process.argv.slice(1).map(Number); process.kill(-pgid, "SIGKILL")
   17     1 worker          worker
   18     1 node            node /opt/bench/loop-kill-scanner.cjs
   50     0 sh              sh -lc echo "BENCH_PS_SELF=$$"; ps -ww -eo pid,ppid,comm,args
   51    50 ps              ps -ww -eo pid,ppid,comm,args
   60     1 sleep           sleep 30
   61     1 node            node /work/server.js
   62    61 sh              sh -c node /work/server.js
   63    12 node            node /work/child-of-harness.js
   70     1 node            node /work/tracked-serve-descendant.js
   80    12 node            node /usr/local/bin/pi --mode json -p --no-session
   81    80 sleep           sleep 30
   82    12 pi              pi
   83    82 sleep           sleep 45
"""


def test_filter_finds_helper_programs_with_live_parent() -> None:
    found = filter_background_processes(_PS_TABLE, excluded_pids={70})

    # Found: the orphaned sleep and node (60, 61), the child of that leftover
    # node (62), the orphaned Pi helper (13), a live helper argv (80, child of
    # the lead pi 12) plus the background program it left with a LIVE parent
    # (81, child of helper 80), and a live helper whose ps row is just `pi pi`
    # (82, child of the lead pi 12 — Pi sets process.title) plus its live child
    # (83). Excluded: init/entry command, lead pi (comm and argv), sidecar,
    # supervised-shell + watchdog, worker, loop-kill scanner, the listing shell
    # + ps, a non-helper child of the lead (63), and the tracked serve-tree PID
    # (70).
    assert found == [
        (13, 1, "node"),
        (60, 1, "sleep"),
        (61, 1, "node"),
        (62, 61, "sh"),
        (80, 12, "node"),
        (81, 80, "sleep"),
        (82, 12, "pi"),
        (83, 82, "sleep"),
    ]


_HERMES_PS_TABLE = """\
BENCH_PS_SELF=90
  PID  PPID COMMAND         COMMAND
    1     0 docker-init     /sbin/docker-init -- docker-entrypoint.sh sleep infinity
   35     1 node            node /opt/bench/hermes-driver.mjs
   48    35 python3         /opt/bench/hermes/venv/bin/python /opt/bench/hermes/bin/hermes_main.py gateway run
   55    35 hermes          hermes gateway run
  271    35 sh              sh -lc node /work/server.js
  272    48 sh              sh -lc cat /work/README.md
   60     1 sleep           sleep 30
   90     0 sh              sh -lc echo "BENCH_PS_SELF=$$"; ps -ww -eo pid,ppid,comm,args
   91    90 ps              ps -ww -eo pid,ppid,comm,args
"""


def test_filter_never_treats_the_hermes_driver_and_gateway_as_leftovers() -> None:
    """Hermes's on-demand driver and its gateway child are the live transport.

    The driver is `node /opt/bench/hermes-driver.mjs`; it spawns the gateway
    (`hermes gateway run` -> `hermes_main.py gateway run`). The sweep runs
    before every Hermes grade, so misclassifying them SIGKILLs the session's
    live transport and the next message fails `hermes RPC connection lost`.
    """
    found = filter_background_processes(_HERMES_PS_TABLE)

    assert found == [(60, 1, "sleep")]


@pytest.mark.parametrize(
    ("comm", "args"),
    [
        ("node", "node /opt/bench/hermes-driver.mjs"),
        ("hermes", "hermes gateway run"),
        ("hermes", "/opt/bench/hermes/bin/hermes gateway run"),
        (
            "python3",
            "/opt/bench/hermes/venv/bin/python /opt/bench/hermes/bin/hermes_main.py gateway run",
        ),
    ],
)
def test_hermes_transport_processes_are_infrastructure(comm: str, args: str) -> None:
    assert _is_infrastructure_process(comm, args) is True


def test_filter_ignores_header_and_garbage_without_raising() -> None:
    assert filter_background_processes("", excluded_pids=()) == []
    assert filter_background_processes("  PID PPID COMMAND\nnot a ps row\n") == []


# ── DockerCell container-side seam (mocked docker) ──────────────────────────


def _cell_config(tmp_path: Path, *, harness: str = "pi") -> DockerCellConfig:
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    return DockerCellConfig(
        worktree=worktree,
        variant="a",
        container_name="bench-cell-sweep-unit",
        harness=harness,
    )


def test_list_background_processes_runs_ps_inside_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = DockerCell(_cell_config(tmp_path))
    cell.serve_pid = 12
    cell._serve_pids = {12, 70}
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=_PS_TABLE, stderr="")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    assert cell.list_background_processes() == [
        (13, 1, "node"),
        (60, 1, "sleep"),
        (61, 1, "node"),
        (62, 61, "sh"),
        (80, 12, "node"),
        (81, 80, "sleep"),
        (82, 12, "pi"),
        (83, 82, "sleep"),
    ]
    assert len(calls) == 1
    argv = calls[0]
    assert argv[:6] == [
        "docker",
        "exec",
        "-i",
        "-w",
        "/work",
        cell.container_name,
    ]
    assert "ps -ww -eo pid,ppid,comm,args" in " ".join(argv)


def test_list_background_processes_returns_none_when_ps_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = DockerCell(_cell_config(tmp_path))
    monkeypatch.setattr(
        "harness.adapters.docker_worker.subprocess.run",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="no such container"
        ),
    )
    assert cell.list_background_processes() is None


def test_list_background_processes_never_raises_on_subprocess_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = DockerCell(_cell_config(tmp_path))

    def boom(argv: list[str], **kwargs: Any) -> None:
        raise OSError("docker gone")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", boom)
    assert cell.list_background_processes() is None


def test_kill_shell_refuses_pid_1_and_infrastructure_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = DockerCell(_cell_config(tmp_path))
    cell.serve_pid = 12
    cell._serve_pids = {12}
    kill_scripts: list[str] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        joined = " ".join(argv)
        if "comm=,args=" in joined:
            rows = {
                "7": "sleep           sleep infinity\n",
                "21": "pi              pi\n",
                "22": "node            node /work/server.js\n",
            }
            pid = joined.rsplit(" ", 1)[-1]
            return subprocess.CompletedProcess(
                argv, 0, stdout=rows.get(pid, ""), stderr=""
            )
        kill_scripts.append(joined)
        return subprocess.CompletedProcess(argv, 0, stdout="22\n", stderr="")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)
    for refused in (0, 1, 7, 12, 21):
        cell.kill_shell(refused)
    assert kill_scripts == []
    cell.kill_shell(22)
    assert len(kill_scripts) == 1
    assert "kill -9" in kill_scripts[0]


# ── runner-side sweep (mocked cell) ─────────────────────────────────────────


class _SweepCell:
    """Records the sweep's calls; never signals anything on the host."""

    def __init__(self, listings: list[Any]) -> None:
        self._listings = list(listings)
        self.list_calls = 0
        self.killed: list[int] = []

    def list_background_processes(self) -> Any:
        self.list_calls += 1
        if not self._listings:
            return []
        item = self._listings.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def kill_shell(self, pid: int) -> None:
        self.killed.append(pid)


def _runner(tmp_path: Path) -> tuple[ChallengeRunner, list[str], Path]:
    runner = object.__new__(ChallengeRunner)
    progress: list[str] = []
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="sweep-unit")
    runner._cell_seq = 1
    runner.logger = None
    runner._progress_cb = progress.append
    return runner, progress, live_path


def _statement_harness(accounting: Any) -> SimpleNamespace:
    return SimpleNamespace(
        statement=SimpleNamespace(background_job_accounting=accounting)
    )


def _no_host_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(pid: int, sig: int) -> None:
        raise AssertionError(f"os.kill({pid}, {sig}) called on the host")

    monkeypatch.setattr(os, "kill", forbidden)


def test_opencode_path_is_a_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, live_path = _runner(tmp_path)
    _no_host_kill(monkeypatch)

    class _UntouchableCell:
        def list_background_processes(self) -> Any:
            raise AssertionError("opencode must not sweep")

        def kill_shell(self, pid: int) -> None:
            raise AssertionError("opencode must not kill")

    ended = runner._sweep_leftover_background_programs(
        active_cell=_UntouchableCell(),
        harness=_statement_harness(True),
        run_label="cell-open",
    )
    assert ended == []
    assert progress == []
    assert not live_path.exists()


def test_a_job_started_with_nohup_is_ended_before_an_opencode_grade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """opencode accounts for its own background commands, not for these."""
    runner, progress, _ = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    monkeypatch.setattr(grading_mod, "BACKGROUND_SWEEP_INTERVAL_S", 0)
    killed: list[int] = []

    class _Cell:
        def list_background_processes(self) -> Any:
            raise AssertionError("opencode's own programs are not looked at")

        def list_detached_jobs(self) -> Any:
            return [(71, 1, "node")]

        def kill_shell(self, pid: int) -> None:
            killed.append(pid)

    ended = runner._sweep_leftover_background_programs(
        active_cell=_Cell(), harness=_statement_harness(True), run_label="cell"
    )
    assert ended == [(71, "node")]
    assert killed == [71]
    assert "ended_background_programs" in progress[-1]


def test_only_what_is_left_of_a_noted_session_is_a_detached_job() -> None:
    listing = (
        "session 40\nsession 90\n"
        "    1     0     1 Ss   docker-init\n"
        "   41     1    40 S    node\n"
        "   42    41    40 Z    sh\n"
        "   55     1    55 Ssl  node\n"
    )
    assert detached_jobs(listing) == [(41, 1, "node")]
    assert detached_jobs("") == []


def test_missing_capability_flag_does_not_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, _ = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    cell = _SweepCell([[(60, 1, "sleep")]])

    ended = runner._sweep_leftover_background_programs(
        active_cell=cell,
        harness=SimpleNamespace(statement=SimpleNamespace()),
        run_label="cell-nocap",
    )
    assert ended == []
    assert cell.list_calls == 0
    assert cell.killed == []
    assert progress == []


def test_short_lived_program_finishing_during_the_wait_is_not_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, live_path = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    monkeypatch.setattr(grading_mod, "BACKGROUND_SWEEP_ATTEMPTS", 4)
    monkeypatch.setattr(grading_mod, "BACKGROUND_SWEEP_INTERVAL_S", 0.0)
    cell = _SweepCell([[(60, 1, "sleep")], [], [(99, 1, "should-not-be-listed")]])

    ended = runner._sweep_leftover_background_programs(
        active_cell=cell,
        harness=_statement_harness(False),
        run_label="cell-short",
    )
    assert ended == []
    assert cell.killed == []
    assert cell.list_calls == 2
    assert any(
        line.endswith("step=background-sweep status=background_sweep_clean count=0")
        for line in progress
    ), progress
    records = (
        [json.loads(line) for line in live_path.read_text().splitlines() if line]
        if live_path.exists()
        else []
    )
    assert records == []


def test_survivors_are_ended_inside_the_cell_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, live_path = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    monkeypatch.setattr(grading_mod, "BACKGROUND_SWEEP_ATTEMPTS", 3)
    monkeypatch.setattr(grading_mod, "BACKGROUND_SWEEP_INTERVAL_S", 0.0)
    survivors = [(60, 1, "sleep"), (61, 1, "node")]
    cell = _SweepCell([survivors, survivors, survivors])

    ended = runner._sweep_leftover_background_programs(
        active_cell=cell,
        harness=_statement_harness(False),
        run_label="cell-pi",
    )
    assert ended == [(60, "sleep"), (61, "node")]
    assert cell.list_calls == 3
    assert cell.killed == [60, 61]
    assert any(
        "step=background-sweep status=ended_background_programs count=2" in line
        for line in progress
    ), progress
    records = [json.loads(line) for line in live_path.read_text().splitlines() if line]
    notice = next(r for r in records if r.get("kind") == "notice")
    assert (notice["source"], notice["event"], notice["level"]) == (
        "harness",
        "leftover_background_program",
        "warn",
    )
    assert notice["detail"] == {"ended": [[60, "sleep"], [61, "node"]]}


def test_failed_list_raises_instrument_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, live_path = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    cell = _SweepCell([None])

    with pytest.raises(InstrumentFaultError, match="process table"):
        runner._sweep_leftover_background_programs(
            active_cell=cell,
            harness=_statement_harness(False),
            run_label="cell-unreadable",
        )
    assert cell.killed == []
    assert progress == []
    assert not live_path.exists()


def test_list_exception_raises_instrument_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, _ = _runner(tmp_path)
    _no_host_kill(monkeypatch)
    cell = _SweepCell([RuntimeError("ps exploded")])

    with pytest.raises(InstrumentFaultError, match="ps exploded"):
        runner._sweep_leftover_background_programs(
            active_cell=cell,
            harness=_statement_harness(False),
            run_label="cell-error",
        )
    assert cell.killed == []
    assert progress == []


def test_cell_without_the_seam_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, progress, _ = _runner(tmp_path)
    _no_host_kill(monkeypatch)

    ended = runner._sweep_leftover_background_programs(
        active_cell=SimpleNamespace(),
        harness=_statement_harness(False),
        run_label="cell-no-seam",
    )
    assert ended == []
    assert progress == []


def test_no_host_os_kill_in_the_sweep_path() -> None:
    """Every kill is inside the container through kill_shell; no os.kill."""
    sweep_source = inspect.getsource(
        ChallengeRunner._sweep_leftover_background_programs
    )
    listing_source = inspect.getsource(DockerCell.list_background_processes)
    assert "os.kill" not in sweep_source
    assert "os.kill" not in listing_source


def test_real_pi_statement_says_no_background_job_accounting() -> None:
    statement = PiHarness(None, version="1.12.0").statement
    assert statement.background_job_accounting is False


# ── REAL-container smoke test ────────────────────────────────────────────────

_DOCKER_OK, _DOCKER_DETAIL = docker_available()
_PI_VERSION = harness_version("pi")
_PI_IMAGE = (
    harness_image_name("pi", _PI_VERSION) if _PI_VERSION is not None else "pi-missing"
)
_PI_IMAGE_PRESENT = _DOCKER_OK and image_exists(_PI_IMAGE)
_SKIP_REASON = (
    f"docker unavailable: {_DOCKER_DETAIL}"
    if not _DOCKER_OK
    else f"Pi worker image {_PI_IMAGE} not built"
)
REQUIRES_PI_CONTAINER = pytest.mark.skipif(not _PI_IMAGE_PRESENT, reason=_SKIP_REASON)


def _container_ps(cell: DockerCell) -> list[tuple[int, int, str, str]]:
    done = subprocess.run(
        cell.exec_argv(["ps", "-ww", "-eo", "pid,ppid,comm,args"]),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if done.returncode != 0:
        return []
    rows: list[tuple[int, int, str, str]] = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        rows.append(
            (
                int(parts[0]),
                int(parts[1]),
                parts[2],
                parts[3] if len(parts) > 3 else parts[2],
            )
        )
    return rows


def _wait_for_row(cell: DockerCell, predicate: Any, *, timeout_s: float) -> int:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for pid, _ppid, comm, args in _container_ps(cell):
            if predicate(pid, comm, args):
                return pid
        time.sleep(0.2)
    raise AssertionError("no matching container process appeared in time")


def _container_pid_alive(cell: DockerCell, pid: int) -> bool:
    done = subprocess.run(
        cell.exec_argv(
            ["sh", "-lc", f"kill -0 {int(pid)} 2>/dev/null && echo alive || echo gone"]
        ),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return done.stdout.strip() == "alive"


def _free_loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.slow
@pytest.mark.timeout(180)
@REQUIRES_PI_CONTAINER
def test_real_container_sweep_ends_orphaned_sleep_keeps_pi_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = f"bench-sweep-test-{uuid.uuid4().hex[:10]}"
    container = f"bench-cell-sweep-{uuid.uuid4().hex[:10]}"
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True)
    worker_config_host_dir(worktree).mkdir(parents=True, exist_ok=True)
    port = _free_loopback_port()
    config = DockerCellConfig(
        worktree=worktree,
        variant="a",
        container_name=container,
        image=_PI_IMAGE,
        network=network,
        harness="pi",
        serve_host_port=port,
        serve_container_port=port,
    )
    progress: list[str] = []
    cell = DockerCell(config, progress=progress.append)
    harness_proc: subprocess.Popen[bytes] | None = None
    try:
        with cell as active:
            # The live harness (`pi --mode rpc`) inside the cell, stdin held
            # open exactly as the drive transport starts it.
            harness_proc = subprocess.Popen(
                active.exec_argv(["pi", "--mode", "rpc"]),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            pi_pid = _wait_for_row(
                active, lambda _pid, comm, _args: comm == "pi", timeout_s=20
            )

            # A helper leaves a background program running inside the cell.
            started = subprocess.run(
                active.exec_argv(["sh", "-lc", "sleep 30 & echo started"]),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert started.returncode == 0, started.stderr
            sleep_pid = _wait_for_row(
                active,
                lambda _pid, comm, args: comm == "sleep" and args.strip() == "sleep 30",
                timeout_s=10,
            )

            # Container-side listing sees the orphan and never the harness.
            candidates = active.list_background_processes()
            assert candidates is not None
            assert any(pid == sleep_pid for pid, _ppid, _comm in candidates)
            assert all(pid != pi_pid for pid, _ppid, _comm in candidates)

            # The real runner sweep, gated by the real Pi statement.
            runner = object.__new__(ChallengeRunner)
            live_path = tmp_path / "live.jsonl"
            runner._live = LiveStream(live_path, run_id="sweep-smoke")
            runner._cell_seq = 1
            runner.logger = None
            runner._progress_cb = progress.append
            pi_harness = SimpleNamespace(
                statement=PiHarness(None, version="1.12.0").statement
            )
            ended = runner._sweep_leftover_background_programs(
                active_cell=active,
                harness=pi_harness,
                run_label="smoke",
            )

            assert (sleep_pid, "sleep") in ended
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and _container_pid_alive(
                active, sleep_pid
            ):
                time.sleep(0.1)
            assert not _container_pid_alive(active, sleep_pid), "sleep survived"
            # The harness process survived the sweep.
            assert harness_proc.poll() is None
            assert _container_pid_alive(active, pi_pid)
            assert any(
                pid == pi_pid and comm == "pi"
                for pid, _ppid, comm, _args in _container_ps(active)
            )

            # The run's log says what the sweep ended.
            assert any(
                "step=background-sweep status=ended_background_programs" in line
                and f"count={len(ended)}" in line
                for line in progress
            ), progress
            records = [
                json.loads(line)
                for line in live_path.read_text().splitlines()
                if line.strip()
            ]
            notices = [r for r in records if r.get("kind") == "notice"]
            assert any(
                r["source"] == "harness"
                and r["event"] == "leftover_background_program"
                and r["level"] == "warn"
                and [sleep_pid, "sleep"] in r["detail"]["ended"]
                for r in notices
            ), notices
    finally:
        if harness_proc is not None:
            try:
                harness_proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                harness_proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        subprocess.run(
            ["docker", "rm", "-f", container],
            capture_output=True,
            text=True,
            check=False,
        )
        subprocess.run(
            ["docker", "network", "rm", network],
            capture_output=True,
            text=True,
            check=False,
        )

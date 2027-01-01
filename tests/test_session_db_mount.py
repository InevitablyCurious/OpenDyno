from __future__ import annotations

from pathlib import Path

import pytest

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.bootstrap import BootstrapMixin
from harness.adapters.docker_worker import (
    DockerCell,
    DockerCellConfig,
    _build_run_argv,
)
from harness.adapters.harness_factory import docker_cell_spec
from harness.egress import ModelRoute
from harness.model_card import use_cards
from tests._model_card import make_card


TASK_DIR = (Path(__file__).resolve().parents[1] / "task" / "backgammon").resolve()
TEST_ROUTES = (
    ModelRoute(4545, "http://host.docker.internal:8789", "test-ephemeral-token"),
)


def _contains_pair(argv: list[str], left: str, right: str) -> bool:
    for idx, item in enumerate(argv[:-1]):
        if item == left and argv[idx + 1] == right:
            return True
    return False


def test_run_argv_session_db_mount_present_when_configured_variant_a(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree-a"
    session_db = tmp_path / "session-db-a"
    cfg = DockerCellConfig(
        worktree=worktree,
        variant="a",
        container_name="bench-cell-session-db-a",
        routes=TEST_ROUTES,
        session_db_host_path=session_db,
    )

    argv = _build_run_argv(config=cfg, worktree=worktree, uid=501, gid=20, variant="a")

    # WO-DBVOL-1: the session DB is served from a NAMED DOCKER VOLUME, never a
    # host bind mount. On macOS a bind mount puts SQLite on osxfs/gRPC-FUSE,
    # whose locking/fsync semantics SQLite cannot rely on — verified corruption
    # ("database disk image is malformed", damaged pages in the `part` table)
    # on BOTH 2026-08-11 cells that failed with HTTP 500.
    assert _contains_pair(
        argv,
        "-v",
        "bench-cell-session-db-a-session-db:/home/worker/.local/share/opencode:rw,nocopy",
    )
    # The host path must NOT appear as a bind source: that is the defect.
    assert not any(
        str(session_db.resolve()) in item
        and "/home/worker/.local/share/opencode" in item
        for item in argv
    ), "session DB must never be bind-mounted from the macOS filesystem"
    # The 1777 tmpfs on .local keeps opencode's XDG_STATE_HOME sibling writable:
    # docker pre-creates the mount destination's parents as root:0755 otherwise.
    # size=1g carries the disk-clip cap, matching the HOME tmpfs (docker_worker.py).
    assert _contains_pair(argv, "--tmpfs", "/home/worker/.local:mode=1777,size=1g")


def test_run_argv_session_db_mount_absent_when_none(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree-none"
    cfg = DockerCellConfig(
        worktree=worktree,
        variant="a",
        container_name="bench-cell-session-db-none",
        routes=TEST_ROUTES,
        session_db_host_path=None,
    )

    argv = _build_run_argv(config=cfg, worktree=worktree, uid=501, gid=20, variant="a")

    assert not any("/home/worker/.local/share/opencode" in entry for entry in argv)
    # Absence is pinned to the SAME capped form docker_worker.py emits when
    # session_db_host_path is set (…:mode=1777,size=1g): checking the old bare
    # string would pass vacuously and miss a buggy capped emission.
    assert not any(entry == "/home/worker/.local:mode=1777,size=1g" for entry in argv)


def test_build_cell_config_wires_session_db_host_path_to_run_dir(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    worktree = run_dir / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    runner = ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model="openrouter/anthropic/claude-opus-4.8",
    )

    cell_config = runner._build_cell_config(
        worktree=worktree, container_name="cell-session-db"
    )

    expected = run_dir / "session-db"
    assert cell_config.session_db_host_path == expected
    assert expected.is_dir()


class _BootstrapCell(BootstrapMixin):
    variant = "a"
    max_output_tokens = None
    _helpers = None
    _setup = None
    _routes: tuple = ()
    _base_urls = None
    serve_host_port = 8719
    serve_container_port = 4096
    resume_checkpoint = None

    def __init__(self, harness_name: str, model: str) -> None:
        self._harness_name = harness_name
        self.model = model

    def _progress(self, _message: str) -> None:
        pass


@pytest.mark.parametrize(
    "harness_name,session_export",
    [
        ("opencode", "database"),
        ("pi", "jsonl"),
        ("hermes", "directory"),
    ],
)
def test_build_cell_config_only_wires_session_db_for_database_export(
    tmp_path: Path, harness_name: str, session_export: str
) -> None:
    """Only a harness whose session record is the opencode SQLite DB
    (``session_export == "database"``) gets the per-cell named volume host
    path; Pi (jsonl) and Hermes (directory) export their own session record
    from the cell tmpfs and must not create an unused session-db volume."""
    assert docker_cell_spec(harness_name).session_export == session_export
    lead = make_card()
    use_cards(lead)
    run_dir = tmp_path / harness_name
    worktree = run_dir / "worktree"
    worktree.mkdir(parents=True)

    cell = _BootstrapCell(harness_name, lead.full_name)
    config = cell._build_cell_config(worktree=worktree, container_name="c")

    expected = run_dir / "session-db"
    if session_export == "database":
        assert config.session_db_host_path == expected
        assert expected.is_dir()
    else:
        assert config.session_db_host_path is None
        assert not expected.exists()


@pytest.mark.parametrize("harness_name", ["pi", "hermes"])
def test_non_database_harness_has_no_session_db_mount_or_teardown(
    tmp_path: Path, harness_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = make_card()
    use_cards(lead)
    run_dir = tmp_path / harness_name
    worktree = run_dir / "worktree"
    worktree.mkdir(parents=True)
    cell = _BootstrapCell(harness_name, lead.full_name)
    config = cell._build_cell_config(worktree=worktree, container_name="c")

    argv = _build_run_argv(
        config=config, worktree=worktree, uid=501, gid=20, variant="a"
    )
    volume = f"{config.container_name}-session-db"
    assert not any(volume in entry for entry in argv)
    assert not any("/home/worker/.local/share/opencode" in entry for entry in argv)
    assert not any(entry == "/home/worker/.local:mode=1777,size=1g" for entry in argv)

    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return type("R", (), {"returncode": 0, "stdout": b"", "stderr": b""})()

    import harness.adapters.docker_worker as docker_worker

    monkeypatch.setattr(docker_worker.subprocess, "run", fake_run)
    DockerCell(config).teardown()
    volume_calls = [cmd for cmd in calls if "volume" in cmd]
    assert volume_calls == []
    assert not any(volume in entry for cmd in calls for entry in cmd)


def test_serve_port_publishes_to_loopback_only() -> None:
    """`-p 4096:4096` binds 0.0.0.0 — verified on a live cell as
    "0.0.0.0:4096->4096/tcp, [::]:4096->4096/tcp" — which publishes the
    worker's opencode serve (full session transcript, plus an API that can
    drive the agent) to every device on the operator's network. The 127.0.0.1
    host prefix is the boundary that prevents it."""
    config = DockerCellConfig(
        worktree=TASK_DIR,
        variant="a",
        container_name="bench-cell-loopback-publish",
        routes=TEST_ROUTES,
    )
    argv = _build_run_argv(
        config=config, worktree=TASK_DIR, uid=501, gid=20, variant="a"
    )

    publishes = [argv[i + 1] for i, tok in enumerate(argv) if tok == "-p"]
    assert publishes, "the serve port must still be published"
    for spec in publishes:
        assert spec.startswith("127.0.0.1:"), (
            f"publish {spec!r} binds every interface; it must be loopback-scoped"
        )
    assert (
        f"127.0.0.1:{config.serve_host_port}:{config.serve_container_port}" in publishes
    )

"""The egress sidecar must start with NO restart policy, exactly like its cell.

Register O-047: `bench-egress-ca1dd7eceb2d` ran 8 days holding a host port with
no cell behind it, because the sidecar carried `--restart unless-stopped` while
its cell carried none — after a host/Docker restart Docker resurrected the
sidecar alone. Nothing in-repo restarts the sidecar mid-run (the only sidecar
`docker run` is `DockerCell.__enter__`), so the flag bought exactly one thing:
post-reboot resurrection of a useless container.

These tests are pure/mocked: no Docker daemon is involved.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.adapters.docker_worker import (
    DockerCell,
    DockerCellConfig,
    _build_run_argv,
    _build_sidecar_argv,
)
from harness.egress import EGRESS_VARIANT_UPSTREAM_ENV

TEST_PROXY_BASE_URL = "http://host.docker.internal:8789/api/v1"
TEST_PROXY_TOKEN = "test-ephemeral-token"


def _egress_cfg(*, worktree: Path, variant: str = "a") -> DockerCellConfig:
    return DockerCellConfig(
        worktree=worktree,
        variant=variant,
        container_name="bench-cell-sidecar-restart",
        proxy_base_url=TEST_PROXY_BASE_URL,
        proxy_token=TEST_PROXY_TOKEN,
        egress_host="bench-egress-sidecar-restart",
    )


def test_sidecar_argv_has_no_restart_policy(tmp_path: Path) -> None:
    cfg = _egress_cfg(worktree=tmp_path / "worktree")

    argv = _build_sidecar_argv(
        config=cfg, loop_kill_marker_dir=Path("/tmp/fake-run/loop-kill-markers")
    )

    assert isinstance(argv, list)
    assert "--restart" not in argv, f"sidecar must not set a restart policy: {argv!r}"
    assert "unless-stopped" not in argv, (
        f"sidecar must not survive a host restart on its own: {argv!r}"
    )
    # The rest of the argv is untouched: same docker run, same name, same publish.
    assert argv[0] == "docker"
    assert argv[1] == "run"
    assert "--name" in argv
    assert cfg.egress_host in argv
    assert "-p" in argv


def test_sidecar_argv_keeps_the_variant_b_upstream_route(tmp_path: Path) -> None:
    """The variant upstream branch moved with the block and must still fire."""
    cfg = _egress_cfg(worktree=tmp_path / "worktree-b", variant="b")
    cfg.variant_upstream = "http://variant.internal:9000"

    argv = _build_sidecar_argv(
        config=cfg, loop_kill_marker_dir=Path("/tmp/fake-run/loop-kill-markers")
    )

    assert any(
        part == f"{EGRESS_VARIANT_UPSTREAM_ENV}={cfg.variant_upstream}" for part in argv
    ), f"variant B sidecar argv lost its upstream route: {argv!r}"
    assert "--restart" not in argv


def test_cell_argv_has_no_restart_policy(tmp_path: Path) -> None:
    """The cell never had a restart policy; the sidecar fix must not add one."""
    worktree = tmp_path / "worktree-cell"
    cfg = _egress_cfg(worktree=worktree)

    argv = _build_run_argv(config=cfg, worktree=worktree, uid=501, gid=20, variant="a")

    assert "--restart" not in argv, f"cell argv must stay policy-free: {argv!r}"
    assert "unless-stopped" not in argv, f"cell argv must stay policy-free: {argv!r}"


def test_enter_emits_no_restart_policy_for_the_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """End-to-end through `DockerCell.__enter__`: run_argvs[0] is the sidecar."""
    run_argvs: list[list[str]] = []

    def _fake_run(
        argv: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if len(argv) >= 2 and argv[0] == "docker" and argv[1] == "run":
            run_argvs.append(list(argv))
            return subprocess.CompletedProcess(
                argv, 0, stdout="fake-container-id\n", stderr=""
            )
        if len(argv) >= 2 and argv[0] == "docker" and argv[1] == "rm":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected docker invocation: {argv!r}")

    monkeypatch.setattr(
        "harness.adapters.docker_worker.ensure_network", lambda *_, **__: None
    )
    monkeypatch.setattr("harness.adapters.docker_worker._host_uid", lambda: 501)
    monkeypatch.setattr("harness.adapters.docker_worker._host_gid", lambda: 20)
    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", _fake_run)

    cell = DockerCell(_egress_cfg(worktree=tmp_path / "worktree-enter"))

    try:
        cell.__enter__()
    finally:
        cell.teardown()

    # First docker run is the sidecar, second is the worker cell.
    assert len(run_argvs) == 2
    sidecar_argv = run_argvs[0]
    assert "bench-egress-sidecar-restart" in sidecar_argv

    assert "--restart" not in sidecar_argv, (
        f"production __enter__ path still emits a restart policy: {sidecar_argv!r}"
    )
    assert "unless-stopped" not in sidecar_argv, (
        f"production __enter__ path still emits a restart policy: {sidecar_argv!r}"
    )

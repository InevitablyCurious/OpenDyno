"""Hermes cells: the Docker worker stages an isolated HERMES_HOME and exports it."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.docker_worker import (
    HERMES_INSTALLS_DIR,
    HERMES_RESTORE_CONTAINER_DIR,
    HERMES_RESTORE_FAILED,
    HERMES_ROUTE_REPOINT_FAILED,
    HERMES_ROUTE_REPOINT_UNSUPPORTED,
    HERMES_RUNTIME_DIR,
    DockerCell,
    DockerCellConfig,
    _build_run_argv,
    _hermes_route_repoint_step,
    _hermes_serve_launch,
    hermes_home_dir,
    hermes_install_state_dir,
    hermes_locks_dir,
)
from harness.adapters.harness_factory import (
    HERMES_PUSH_PORT,
    _hermes_container_env,
    docker_cell_spec,
)
from harness.adapters.hermes_harness import hermes_config_yaml
from harness.harness_versions import HERMES_VERSION

HERMES_HOME = "/home/worker/hermes"
HERMES_LOCKS = "/home/worker/locks"
HERMES_STATE = "/home/worker/install-state"

_SETUP_FILES = [
    "config.yaml",
    "SOUL.md",
    "mem0.json",
    "skills/mine/SKILL.md",
    "skills/agent-made/SKILL.md",
    "skills/in-turn-learned/SKILL.md",
    "memories/MEMORY.md",
    "sessions/s1.jsonl",
    "state.db",
    ".env",
    "plugins/x/__init__.py",
    "hooks/y.py",
    # Not on the allowlist: they stay home too.
    "skins/default.json",
    "logs/agent.log",
    "response_store.db",
    "runs_idempotency.db",
    "cache/blob.bin",
]
_SETUP_USAGE = json.dumps(
    {
        "agent-made": {"created_by": "agent"},
        "in-turn-learned": {"created_by": "learn"},
        "mine": {"created_by": "user"},
    }
)
_SETUP_CONFIG = """\
mcp_servers:
  codegraph:
    command: sh
    args: ["-c", "codegraph serve --mcp"]
plugins:
  enabled: [opening-rule]
  auto_apply: true
providers:
  openrouter:
    api_key: sk-or-1234567890abcdefghij
    base_url: https://openrouter.ai/api/v1
delegation:
  gateway_mode: background
  oneshot_max_children: 3
memory:
  provider: mem0
"""


def _merged_config_from(script: str) -> str:
    return script.split("HERMES_CONFIG_EOF'\n", 1)[1].split("\nHERMES_CONFIG_EOF", 1)[0]


def _config(tmp_path: Path, **over: Any) -> DockerCellConfig:
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    defaults: dict[str, Any] = {
        "worktree": worktree,
        "variant": "a",
        "container_name": "bench-cell-x",
        "harness": "hermes",
        "model": "cloud/big",
        "hermes_helpers_model": "cloud/big",
        "hermes_push_port": HERMES_PUSH_PORT,
        "hermes_max_concurrent_children": 4,
        "hermes_version": HERMES_VERSION,
        "hermes_config_yaml": hermes_config_yaml(
            base_url="http://bench-egress-x:4545/v1",
            lead_model="cloud/big",
            helpers_model="cloud/big",
            max_concurrent_children=4,
            push_port=HERMES_PUSH_PORT,
            context_length=262144,
        ),
    }
    defaults.update(over)
    return DockerCellConfig(**defaults)


def test_hermes_cell_spec_is_stdio_launch_hermes_and_directory_export() -> None:
    spec = docker_cell_spec("hermes")
    assert spec.launch == "hermes"
    assert spec.serve_transport == "stdio"
    assert spec.session_export == "directory"


def test_hermes_home_paths_are_isolated_under_the_tmpfs_home(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert hermes_home_dir(config) == HERMES_HOME
    assert hermes_locks_dir(config) == HERMES_LOCKS
    assert hermes_install_state_dir(config) == HERMES_STATE
    assert HERMES_RUNTIME_DIR == "/opt/bench/hermes/.hermes/tools"
    assert HERMES_INSTALLS_DIR == "/opt/bench/hermes/.hermes/installs"
    # The install lives OUTSIDE the cell's tmpfs home: anything baked under
    # /home/worker is masked by `--tmpfs /home/worker` at run time.
    for path in (HERMES_RUNTIME_DIR, HERMES_INSTALLS_DIR):
        assert not path.startswith("/home/worker/")


def test_hermes_launch_stages_home_config_installs_and_empty_memory(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    script = _hermes_serve_launch(config)

    # Isolated home and locks (no separate /user home: the container HOME is
    # already the isolated tmpfs /home/worker) plus empty memory directory and
    # the writable install-state dir (the install tree is read-only).
    assert f"mkdir -p {HERMES_HOME} {HERMES_LOCKS} {HERMES_STATE}" in script
    assert f"mkdir -p {HERMES_HOME}/memories" in script
    assert "/user" not in script
    # No transient HOME export in the script; the container env owns HOME.
    assert "HOME=/home/worker/user" not in script
    # Installs symlink to the image's shared installs (a home without it refuses
    # to boot).
    assert f"ln -sfn {HERMES_INSTALLS_DIR} {HERMES_HOME}/installs" in script
    # The generated config.yaml is written verbatim in a heredoc.
    assert f"cat > {HERMES_HOME}/config.yaml <<'HERMES_CONFIG_EOF'" in script
    assert "base_url: http://bench-egress-x:4545/v1" in script
    assert "max_concurrent_children: 4" in script
    assert "\nHERMES_CONFIG_EOF\n" in script
    # No setup: a placeholder SOUL.md is written unless one exists.
    assert (
        f"if [ ! -f {HERMES_HOME}/SOUL.md ]; then "
        f"printf '# OpenDyno run\\n' > {HERMES_HOME}/SOUL.md; fi" in script
    )
    # Isolated env matches the container env (the on-demand driver inherits
    # that one) and the success marker start_serve reads.
    container_env = _hermes_container_env(config)
    for key, value in (
        ("HERMES_HOME", HERMES_HOME),
        ("HERMES_GATEWAY_LOCK_DIR", HERMES_LOCKS),
        ("HERMES_INSTALL_STATE_DIR", HERMES_STATE),
        ("HERMES_RUNTIME_DIR", HERMES_RUNTIME_DIR),
    ):
        assert f"{key}={value}" in script
        assert f"{key}={value}" in container_env
    assert script.endswith("echo 0")


def test_hermes_launch_with_setup_copies_person_files_and_drops_state(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, has_setup=True)
    script = _hermes_serve_launch(
        config,
        setup_files=_SETUP_FILES,
        usage_json=_SETUP_USAGE,
        person_config_yaml=_SETUP_CONFIG,
    )

    # The setup tree is copied into the isolated home; the merged config is
    # written after the copy so the run's config wins. No SOUL placeholder.
    copy_line = f"cp -R /opt/bench/setup/. {HERMES_HOME}/ 1>&2 || exit 97"
    assert copy_line in script
    assert script.index(copy_line) < script.index("HERMES_CONFIG_EOF")
    assert "printf '# OpenDyno run" not in script
    assert f"ln -sfn {HERMES_INSTALLS_DIR} {HERMES_HOME}/installs" in script
    assert f"mkdir -p {HERMES_HOME}/memories" in script

    # Learned skills (`agent` and `learn`), memory, sessions, state, `.env` and
    # every other entry outside the allowlist stay home; SOUL.md, own skills,
    # plugins and hooks stay.
    rm_line = next(line for line in script.splitlines() if line.startswith("rm -rf "))
    for dropped in (
        f"{HERMES_HOME}/skills/agent-made",
        f"{HERMES_HOME}/skills/in-turn-learned",
        f"{HERMES_HOME}/memories/MEMORY.md",
        f"{HERMES_HOME}/sessions/s1.jsonl",
        f"{HERMES_HOME}/state.db",
        f"{HERMES_HOME}/.env",
        f"{HERMES_HOME}/skins/default.json",
        f"{HERMES_HOME}/logs/agent.log",
        f"{HERMES_HOME}/response_store.db",
        f"{HERMES_HOME}/runs_idempotency.db",
        f"{HERMES_HOME}/cache/blob.bin",
    ):
        assert dropped in rm_line
    for kept in (
        "SOUL.md",
        "mem0.json",
        "skills/mine/SKILL.md",
        "plugins/x/__init__.py",
        "hooks/y.py",
    ):
        assert f"{HERMES_HOME}/{kept}" not in rm_line
    assert f"rm -f {HERMES_HOME}/config.yaml" in script

    # The keyless provider file comes along AND the active provider's file is
    # rewritten for the run with the install venv's python (no bare `python3`
    # on the cell image's PATH): the sidecar address, the placeholder key and
    # the run identifier.
    assert "mem0.json" in script
    assert '"$venv/bin/python"' in script
    assert "not-in-this-container" in script
    assert "UPSTREAM" in script
    assert "OPENDYNO_RUN" in script
    assert "python3" not in script

    # The person's cleaned config merges under the generated overrides: their
    # MCP servers / plugins / extra delegation setting survive, the
    # WO-HERMES overrides win, and the raw api_key is never copied.
    merged = _merged_config_from(script)
    assert "mcp_servers:" in merged
    assert "codegraph:" in merged
    assert "enabled: [opening-rule]" in merged
    assert "auto_apply: false" in merged
    assert "auto_apply: true" not in merged
    assert "gateway_mode: inline" in merged
    assert "gateway_mode: background" not in merged
    assert "oneshot_max_children: 3" in merged
    assert "base_url: http://bench-egress-x:4545/v1" in merged
    assert "sk-or-" not in script
    assert "api_key: none" in merged
    assert script.endswith("echo 0")


def test_hermes_launch_with_setup_requires_the_setup_manifest(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="/opt/bench/setup"):
        _hermes_serve_launch(_config(tmp_path, has_setup=True))


def test_hermes_launch_empty_config_falls_back_to_minimal_yaml(tmp_path: Path) -> None:
    script = _hermes_serve_launch(_config(tmp_path, hermes_config_yaml=""))
    assert f"cat > {HERMES_HOME}/config.yaml <<'HERMES_CONFIG_EOF'\n{{}}\n" in script


def test_hermes_container_env_sets_hermes_flags(tmp_path: Path) -> None:
    config = _config(tmp_path, hermes_push_port=4547)
    expected = [
        "-e",
        f"HERMES_HOME={HERMES_HOME}",
        "-e",
        f"HERMES_GATEWAY_LOCK_DIR={HERMES_LOCKS}",
        "-e",
        f"HERMES_INSTALL_STATE_DIR={HERMES_STATE}",
        "-e",
        f"HERMES_RUNTIME_DIR={HERMES_RUNTIME_DIR}",
        "-e",
        "HERMES_DISABLE_LAZY_INSTALLS=1",
        "-e",
        "HERMES_YOLO_MODE=1",
        "-e",
        f"HERMES_PUSH_PORT={HERMES_PUSH_PORT}",
        "-e",
        "HERMES_BIN=/opt/bench/hermes/bin/hermes",
    ]
    assert _hermes_container_env(config) == expected
    assert docker_cell_spec("hermes").container_env(config) == expected
    # neither the runtime dir nor the binary may sit under the cell's
    # `--tmpfs /home/worker` (which masks anything baked there), and the
    # writable install-state dir sits in the tmpfs home
    assert not any(token.startswith("/home/worker/.hermes") for token in expected)
    assert not any("/home/worker/.local/bin" in token for token in expected)
    argv = _build_run_argv(
        config=config, worktree=config.worktree, uid=1, gid=1, variant="a"
    )
    for token in expected:
        assert token in argv


def test_docker_cell_config_defaults_hermes_restore_home_to_none(
    tmp_path: Path,
) -> None:
    config = DockerCellConfig(
        worktree=tmp_path, variant="a", container_name="bench-cell-x"
    )
    assert config.hermes_restore_home is None
    assert config.hermes_version is None
    assert _config(tmp_path).hermes_restore_home is None
    assert _config(tmp_path).hermes_version == HERMES_VERSION


def test_hermes_launch_restores_a_saved_home_before_writing_config(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, hermes_restore_home=Path("/x"))
    script = _hermes_serve_launch(config)

    restore_q = HERMES_RESTORE_CONTAINER_DIR
    # The guard over the mounted saved home is kept...
    assert (
        f"if [ -d {restore_q} ] && "
        f'[ -n "$(ls -A {restore_q} 2>/dev/null)" ]; then' in script
    )
    # ...copying ONLY the continuity state, each item if it exists in the saved
    # home, failing loudly when a copy fails.
    copy_lines = [
        (
            f"for _f in state.db state.db-wal state.db-shm; do "
            f"if [ -f {restore_q}/$_f ]; then "
            f"cp {restore_q}/$_f {HERMES_HOME}/$_f 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi; done"
        ),
        (
            f"if [ -d {restore_q}/memories ]; then "
            f"cp -R {restore_q}/memories/. {HERMES_HOME}/memories/ 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        ),
        (
            f"if [ -d {restore_q}/skills ]; then mkdir -p {HERMES_HOME}/skills && "
            f"cp -R {restore_q}/skills/. {HERMES_HOME}/skills/ 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        ),
        (
            f"if [ -f {restore_q}/SOUL.md ]; then "
            f"cp {restore_q}/SOUL.md {HERMES_HOME}/SOUL.md 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        ),
    ]
    config_heredoc = f"cat > {HERMES_HOME}/config.yaml <<'HERMES_CONFIG_EOF'"
    for copy_line in copy_lines:
        assert copy_line in script
        # The restore runs BEFORE the config heredoc rewrites config.yaml.
        assert script.index(copy_line) < script.index(config_heredoc)

    # The exported home is NEVER copied wholesale: logs/, sessions/, auth and
    # the other runtime state stay out, and logs are not touched at all.
    assert f"cp -R {restore_q}/." not in script
    for excluded in (
        "logs",
        "sessions",
        "auth.json",
        "runtime",
        "cron",
        "pending_messages",
    ):
        assert f"{restore_q}/{excluded}" not in script
    assert f"rm -rf {HERMES_HOME}/logs" not in script
    # Stale lock files are deliberately NOT restored, and neither is anything
    # else under the saved home that carries runtime state.
    assert ".lock" not in script
    assert script.endswith("echo 0")


def test_hermes_launch_restores_saved_home_only_on_the_proven_version(
    tmp_path: Path,
) -> None:
    script = _hermes_serve_launch(
        _config(
            tmp_path,
            hermes_restore_home=Path("/x"),
            hermes_version=HERMES_VERSION,
        )
    )
    assert HERMES_RESTORE_CONTAINER_DIR in script
    assert "route re-point unsupported" not in script
    assert f"exit {HERMES_ROUTE_REPOINT_UNSUPPORTED}" not in script
    assert script.endswith("echo 0")


def test_hermes_launch_refuses_restore_on_another_hermes_version(
    tmp_path: Path,
) -> None:
    script = _hermes_serve_launch(
        _config(
            tmp_path,
            hermes_restore_home=Path("/x"),
            hermes_version="1.1.1",
        )
    )
    lines = script.splitlines()
    assert lines[-1] == f"exit {HERMES_ROUTE_REPOINT_UNSUPPORTED}"
    assert "Hermes route re-point unsupported" in script
    assert f"Hermes {HERMES_VERSION}" in script
    assert "1.1.1" in script
    # Fails the launch before any staging / re-point runs.
    assert "OPENDYNO_HERMES_BASE_URL" not in script
    assert HERMES_RESTORE_CONTAINER_DIR not in script
    assert "echo 0" not in script


def test_hermes_launch_refuses_restore_when_hermes_version_is_unknown(
    tmp_path: Path,
) -> None:
    script = _hermes_serve_launch(
        _config(tmp_path, hermes_restore_home=Path("/x"), hermes_version=None)
    )
    assert "Hermes route re-point unsupported" in script
    assert "an unknown version" in script
    assert script.splitlines()[-1] == f"exit {HERMES_ROUTE_REPOINT_UNSUPPORTED}"
    assert "echo 0" not in script


def test_hermes_launch_restore_repoints_the_frozen_route(tmp_path: Path) -> None:
    config = _config(tmp_path, hermes_restore_home=Path("/x"))
    script = _hermes_serve_launch(config)

    # The restored session's frozen route is re-pointed to the new sidecar
    # base_url (the generated config's lead URL) before the gateway spawns.
    assert "export OPENDYNO_HERMES_BASE_URL=http://bench-egress-x:4545/v1" in script
    assert "sqlite3.connect" in script
    assert 'key == "base_url"' in script
    assert "config_secret_ref" in script
    assert "UPDATE sessions SET model_config = ?" in script
    assert "UPDATE sessions SET billing_base_url = ?" in script
    assert "gateway.local_policy.v1:%" in script
    assert "UPDATE state_meta SET value = ?" in script
    assert "facts.json" in script
    assert '"$venv/bin/python"' in script
    # A missing venv fails loudly (no silent no-op keeping the frozen route).
    assert "else\n  echo 'Hermes route re-point failed" in script
    assert f"exit {HERMES_ROUTE_REPOINT_FAILED}" in script
    # A saved home without state.db fails the launch, never exits 0.
    assert "raise SystemExit(0)" not in script
    assert f"raise SystemExit({HERMES_ROUTE_REPOINT_FAILED})" in script
    assert "state.db is missing" in script
    # The re-point lands AFTER the config write (so the new base_url matches
    # what config.yaml already carries) and BEFORE the success marker.
    assert script.index("export OPENDYNO_HERMES_BASE_URL=") > script.index(
        "HERMES_CONFIG_EOF"
    )
    assert script.index("export OPENDYNO_HERMES_BASE_URL=") < script.index("echo 0")
    assert script.endswith("echo 0")


def test_hermes_route_repoint_step_fails_loudly_without_venv_or_state_db(
    tmp_path: Path,
) -> None:
    step = _hermes_route_repoint_step("http://bench-egress-x:4545/v1")
    assert "else\n  echo 'Hermes route re-point failed" in step
    assert f"  exit {HERMES_ROUTE_REPOINT_FAILED}" in step
    assert "raise SystemExit(0)" not in step
    assert f"raise SystemExit({HERMES_ROUTE_REPOINT_FAILED})" in step
    # Run the embedded python body against a home with no state.db: it must
    # fail with the route-repoint exit code, not exit 0.
    python_body = step.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    done = subprocess.run(
        [sys.executable, "-c", python_body],
        env={
            "HERMES_HOME": str(tmp_path / "hermes"),
            "OPENDYNO_HERMES_BASE_URL": "http://bench-egress-x:4545/v1",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == HERMES_ROUTE_REPOINT_FAILED
    assert "state.db is missing" in done.stderr


def test_hermes_launch_without_restore_home_has_no_route_repoint(
    tmp_path: Path,
) -> None:
    script = _hermes_serve_launch(_config(tmp_path))
    assert "OPENDYNO_HERMES_BASE_URL" not in script
    assert "sqlite3.connect" not in script
    assert "facts.json" not in script


def test_hermes_launch_without_restore_home_has_no_restore_step(
    tmp_path: Path,
) -> None:
    script = _hermes_serve_launch(_config(tmp_path))
    assert HERMES_RESTORE_CONTAINER_DIR not in script
    assert f"rm -rf {HERMES_HOME}/logs" not in script


def test_hermes_run_argv_mounts_restore_home_read_only(tmp_path: Path) -> None:
    restore_home = tmp_path / "cell" / "hermes-home"
    restore_home.mkdir(parents=True)
    config = _config(tmp_path, hermes_restore_home=restore_home)
    argv = _build_run_argv(
        config=config, worktree=config.worktree, uid=1, gid=1, variant="a"
    )
    mount = f"{restore_home.expanduser().resolve()}:{HERMES_RESTORE_CONTAINER_DIR}:ro"
    assert mount in argv
    assert argv[argv.index(mount) - 1] == "-v"

    fresh = _config(tmp_path)
    fresh_argv = _build_run_argv(
        config=fresh, worktree=fresh.worktree, uid=1, gid=1, variant="a"
    )
    assert not any(HERMES_RESTORE_CONTAINER_DIR in token for token in fresh_argv)
    assert not any("hermes-restore" in token for token in fresh_argv)


# ── start_serve dispatch ─────────────────────────────────────────────────────


class _Completed:
    def __init__(self, argv: list[str], stdout: Any = "", rc: int = 0) -> None:
        self.args = argv
        self.stdout = stdout
        self.stderr = b""
        self.returncode = rc


def test_start_serve_runs_the_hermes_staging_script_and_tracks_no_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    cell = DockerCell(config)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return _Completed(list(argv), stdout="0\n")

    def reachable_should_not_be_called(port: int) -> str:
        raise AssertionError("a Hermes cell has no HTTP serve to probe")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)
    monkeypatch.setattr(
        DockerCell,
        "_serve_reachable",
        lambda self, port: reachable_should_not_be_called(port),
    )

    cell.start_serve()

    assert cell.serve_pid is None
    assert cell._serve_pids == set()
    assert len(calls) == 1, "only the staging script runs (no serve tree walk)"
    script = next(str(part) for part in calls[0] if "HERMES_HOME=" in str(part))
    assert f"ln -sfn {HERMES_INSTALLS_DIR} {HERMES_HOME}/installs" in script
    assert script.endswith("echo 0")
    # stop_serve is a no-op: no seeds, so no kill -9 0.
    cell.stop_serve()
    assert len(calls) == 1


def test_start_serve_reads_the_setup_manifest_then_stages_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, has_setup=True)
    cell = DockerCell(config)
    calls: list[list[str]] = []
    manifest = json.dumps(
        {
            "files": _SETUP_FILES,
            "usage": _SETUP_USAGE,
            "config": _SETUP_CONFIG,
        }
    )

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if len(calls) == 1:
            return _Completed(list(argv), stdout=manifest)
        return _Completed(list(argv), stdout="0\n")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    cell.start_serve()

    assert len(calls) == 2
    assert calls[0][:6] == [
        "docker",
        "exec",
        "-i",
        "-w",
        "/work",
        config.container_name,
    ]
    assert calls[0][6:8] == ["node", "-e"]
    assert "skills/.usage.json" in calls[0][8]
    script = next(str(part) for part in calls[1] if "HERMES_HOME=" in str(part))
    assert f"cp -R /opt/bench/setup/. {HERMES_HOME}/" in script
    assert f"{HERMES_HOME}/skills/agent-made" in script
    # The setup's keyless provider file is staged (not dropped), and the
    # identifier write runs with the install venv's python.
    rm_line = next(line for line in script.splitlines() if line.startswith("rm -rf "))
    assert f"{HERMES_HOME}/mem0.json" not in rm_line
    assert '"$venv/bin/python"' in script
    assert "python3" not in script
    assert "mcp_servers:" in _merged_config_from(script)
    assert cell.serve_pid is None


def test_start_serve_fails_loudly_when_the_setup_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, has_setup=True)
    cell = DockerCell(config)

    def fake_run(argv, **kwargs):
        return _Completed(list(argv), stdout="", rc=1)

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="could not read the Hermes setup"):
        cell.start_serve()


# ── teardown export of HERMES_HOME ───────────────────────────────────────────


def test_hermes_teardown_exports_the_home_directory_via_tar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    cell = DockerCell(config)
    calls: list[list[str]] = []
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        for name, data in (
            ("config.yaml", b"model:\n  default: cloud/big\n"),
            ("memories/MEMORY.md", b"# memory\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return _Completed(list(argv), stdout=payload.getvalue())

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    cell._export_hermes_home_pre_teardown()

    assert len(calls) == 1
    argv = calls[0]
    assert argv[:6] == ["docker", "exec", "-i", "-w", "/work", config.container_name]
    # HERMES_HOME lives on the tmpfs home, which docker cp cannot read; stream it
    # out through `docker exec tar`.
    assert argv[6:] == [
        "tar",
        "-C",
        HERMES_HOME,
        "--warning=no-file-changed",
        "--ignore-failed-read",
        "--exclude=*.sock",
        "-cf",
        "-",
        ".",
    ]
    destination = tmp_path / "cell" / "hermes-home"
    assert (destination / "config.yaml").read_text(encoding="utf-8") == (
        "model:\n  default: cloud/big\n"
    )
    assert (destination / "memories" / "MEMORY.md").read_text(encoding="utf-8") == (
        "# memory\n"
    )


def test_hermes_export_keeps_the_archive_when_tar_exits_1_on_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    lines: list[str] = []
    cell = DockerCell(config, progress=lines.append)
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        data = b"2026-12-31 cost line\n"
        info = tarfile.TarInfo("logs/agent.log")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    def fake_run(argv, **kwargs):
        done = _Completed(list(argv), stdout=payload.getvalue(), rc=1)
        done.stderr = b"tar: ./gateway.sock: socket ignored\n"
        return done

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    cell._export_hermes_home_pre_teardown()

    destination = tmp_path / "cell" / "hermes-home"
    assert (
        destination / "logs" / "agent.log"
    ).read_bytes() == b"2026-12-31 cost line\n"
    assert any("status=ok-with-warnings" in line for line in lines)
    assert any("status=ok " in line and "files=" in line for line in lines)


@pytest.mark.parametrize("rc,stdout", [(1, b""), (2, b"partial"), (2, b"")])
def test_hermes_export_still_fails_when_tar_produced_no_usable_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rc: int,
    stdout: bytes,
) -> None:
    config = _config(tmp_path)
    lines: list[str] = []
    cell = DockerCell(config, progress=lines.append)

    def fake_run(argv, **kwargs):
        return _Completed(list(argv), stdout=stdout, rc=rc)

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    cell._export_hermes_home_pre_teardown()

    assert any("status=failed" in line for line in lines)
    assert not any("status=ok" in line for line in lines)


def test_hermes_export_uses_the_session_db_sibling_dir_when_present(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, session_db_host_path=tmp_path / "cell" / "session-db")
    cell = DockerCell(config)
    assert cell.hermes_session_host_dir() == tmp_path / "cell" / "hermes-home"


def test_the_opencode_db_export_is_skipped_for_a_hermes_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, session_db_host_path=tmp_path / "cell" / "session-db")
    cell = DockerCell(config)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "harness.adapters.docker_worker.subprocess.run",
        lambda argv, **kwargs: calls.append(list(argv)) or _Completed(list(argv)),
    )
    cell._export_session_db_pre_teardown()
    assert calls == []

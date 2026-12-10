"""Unit tests for the startup orphan sweep on a fully mocked Docker surface.

Every docker invocation and the host ``ps`` scan are replaced by fakes, so these
tests never touch a real container, volume or process. They prove the sweep's
safety invariants: a live run keeps every artifact, a dead run loses exactly its
own artifacts with evidence, anything ambiguous is left alone, and a broken
sweep never raises.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

from harness import orphan_sweep


def _bind_json(*paths: Path) -> str:
    """A ``docker inspect`` mounts payload of bind mounts at the given paths."""
    return json.dumps(
        [
            {"Type": "bind", "Source": str(path), "Destination": "/work"}
            for path in paths
        ]
    )


def _write_record(root: Path, home: str, *, pid: int | None) -> None:
    """Write one launch record naming ``home`` as an unfinished campaign."""
    launch_dir = root / "launches"
    launch_dir.mkdir(parents=True, exist_ok=True)
    payload = {"run_dir": home, "finished": False, "pid": pid}
    (launch_dir / f"{home}-launch.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _fake_docker(
    monkeypatch,
    *,
    containers: list[str],
    volumes: list[str],
    mounts: dict[str, str] | None = None,
    ps_lines: list[str] | None = None,
) -> list[list[str]]:
    """Patch ``shutil.which``/``subprocess.run``; return the recorded argv list."""
    calls: list[list[str]] = []
    mounts = mounts or {}
    ps_lines = ps_lines or []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if argv[0] == "ps":
            output = "\n".join(ps_lines)
            return subprocess.CompletedProcess(argv, 0, stdout=output, stderr="")
        if argv[0] != "/fake/docker":
            raise AssertionError(f"unexpected call: {argv!r}")
        if argv[1] == "ps":
            return subprocess.CompletedProcess(
                argv, 0, stdout="\n".join(containers), stderr=""
            )
        if argv[1] == "volume" and argv[2] == "ls":
            return subprocess.CompletedProcess(
                argv, 0, stdout="\n".join(volumes), stderr=""
            )
        if argv[1] == "inspect":
            return subprocess.CompletedProcess(
                argv, 0, stdout=mounts.get(argv[2], "[]"), stderr=""
            )
        if argv[1] == "rm":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[1] == "volume" and argv[2] == "rm":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected docker call: {argv!r}")

    monkeypatch.setattr(orphan_sweep.shutil, "which", lambda name: "/fake/docker")
    monkeypatch.setattr(orphan_sweep.subprocess, "run", fake_run)
    return calls


def _rm_argv(calls: list[list[str]]) -> list[list[str]]:
    """The batched container-removal calls."""
    return [call for call in calls if call[:2] == ["/fake/docker", "rm"]]


def _volume_rm_argv(calls: list[list[str]]) -> list[list[str]]:
    """The batched volume-removal calls."""
    return [call for call in calls if call[:3] == ["/fake/docker", "volume", "rm"]]


def test_live_sibling_survives(monkeypatch, tmp_path):
    """A live harness keeps its cell, egress sidecar and session-db volume."""
    liverun = tmp_path / "liverun"
    _write_record(tmp_path, "liverun", pid=1234)
    ps_line = (
        f"  1234 /usr/bin/python /abs/scripts/run_cumulative.py "
        f"--manifest {liverun / 'manifest.json'} run --variant a"
    )
    mounts = {
        "bench-cell-live-abc123": _bind_json(
            liverun / "variantA" / "cell-0000" / "worktree"
        ),
        "bench-egress-live00000000": _bind_json(liverun / "variantA" / "egress"),
    }
    calls = _fake_docker(
        monkeypatch,
        containers=["bench-cell-live-abc123", "bench-egress-live00000000"],
        volumes=["bench-cell-live-abc123-session-db"],
        mounts=mounts,
        ps_lines=[ps_line],
    )

    report = orphan_sweep.sweep_orphans(tmp_path)

    assert report.removed_containers == []
    assert report.removed_volumes == []
    assert report.alive_left >= 2
    assert report.error is None
    assert _rm_argv(calls) == []
    assert _volume_rm_argv(calls) == []


def test_dead_run_removed_with_evidence(monkeypatch, tmp_path):
    """A dead run's whole artifact set is swept in one batch, with evidence."""
    deadrun = tmp_path / "deadrun"
    _write_record(tmp_path, "deadrun", pid=9999)
    mounts = {
        "bench-cell-dead-abc123": _bind_json(
            deadrun / "variantA" / "cell-0000" / "worktree"
        ),
        "bench-egress-dead00000000": _bind_json(deadrun / "variantA" / "egress"),
        "bench-play-dead0000abcd-cand": _bind_json(
            deadrun / "variantA" / "cell-0000" / "checkpoints" / "cp-01" / "tree"
        ),
        "bench-play-dead0000abcd-fwd": "[]",
        "bench-play-dead0000abcd-net": "[]",
    }
    calls = _fake_docker(
        monkeypatch,
        containers=[
            "bench-cell-dead-abc123",
            "bench-egress-dead00000000",
            "bench-play-dead0000abcd-cand",
            "bench-play-dead0000abcd-fwd",
            "bench-play-dead0000abcd-net",
        ],
        volumes=["bench-cell-dead-abc123-session-db"],
        mounts=mounts,
    )

    report = orphan_sweep.sweep_orphans(tmp_path)

    assert len(report.removed_containers) == 5
    kinds = {kind for _, kind, _ in report.removed_containers}
    assert kinds == {"cell", "egress", "play"}
    for _, _, evidence in report.removed_containers:
        assert "run_dir=deadrun" in evidence
        assert "pid=9999" in evidence
    assert len(report.removed_volumes) == 1
    assert report.removed_volumes[0][0] == "bench-cell-dead-abc123-session-db"

    rm = _rm_argv(calls)
    assert len(rm) == 1
    assert rm[0][:3] == ["/fake/docker", "rm", "-f"]
    assert rm[0][3:] == [
        "bench-cell-dead-abc123",
        "bench-egress-dead00000000",
        "bench-play-dead0000abcd-cand",
        "bench-play-dead0000abcd-fwd",
        "bench-play-dead0000abcd-net",
    ]
    volume_rm = _volume_rm_argv(calls)
    assert len(volume_rm) == 1
    assert volume_rm[0][:4] == ["/fake/docker", "volume", "rm", "-f"]
    assert volume_rm[0][4:] == ["bench-cell-dead-abc123-session-db"]


def test_non_bench_untouched(monkeypatch, tmp_path):
    """Non-bench containers and volumes are never inspected or removed."""
    calls = _fake_docker(
        monkeypatch,
        containers=["opendyno-dashboard", "local-llm-proxy", "telemetry-sink"],
        volumes=["opendyno-dashboard-data"],
    )

    report = orphan_sweep.sweep_orphans(tmp_path)

    non_bench = {
        "opendyno-dashboard",
        "local-llm-proxy",
        "telemetry-sink",
        "opendyno-dashboard-data",
    }
    for call in calls:
        assert not non_bench.intersection(call), call
    assert report.removed_containers == []
    assert report.removed_volumes == []


def test_unknown_owner_untouched(monkeypatch, tmp_path):
    """A bench name with no bind mount or no owning record is left alone."""
    norecord = tmp_path / "norecord"
    mounts = {
        "bench-cell-ghost-abc123": "[]",
        "bench-cell-norecord-abc123": _bind_json(norecord / "cell-0000" / "worktree"),
    }
    calls = _fake_docker(
        monkeypatch,
        containers=["bench-cell-ghost-abc123", "bench-cell-norecord-abc123"],
        volumes=[],
        mounts=mounts,
    )

    report = orphan_sweep.sweep_orphans(tmp_path)

    assert report.removed_containers == []
    assert report.unknown_left >= 2
    assert _rm_argv(calls) == []


def test_missing_record_untouched(monkeypatch, tmp_path):
    """A bind mount under a home with no launch record proves no owner."""
    norecord = tmp_path / "norecord"
    mounts = {
        "bench-cell-orphan-abc123": _bind_json(norecord / "cell-0000" / "worktree")
    }
    calls = _fake_docker(
        monkeypatch,
        containers=["bench-cell-orphan-abc123"],
        volumes=[],
        mounts=mounts,
    )

    report = orphan_sweep.sweep_orphans(tmp_path)

    assert report.removed_containers == []
    assert report.unknown_left >= 1
    assert _rm_argv(calls) == []


def test_sweep_raise_does_not_abort_run_start(monkeypatch, tmp_path):
    """A raising sweep returns a report instead of stopping the run start."""

    def boom(name):
        raise RuntimeError("boom")

    monkeypatch.setattr(orphan_sweep.shutil, "which", boom)

    report = orphan_sweep.sweep_orphans(tmp_path, run_identity="self12345678")

    assert isinstance(report, orphan_sweep.SweepReport)
    assert report.error is not None
    assert "boom" in report.error
    assert report.removed_containers == []


def test_exact_docker_calls_no_other_call(monkeypatch, tmp_path):
    """The sweep issues exactly the expected ordered docker calls, no more."""
    deadrun = tmp_path / "deadrun"
    liverun = tmp_path / "liverun"
    _write_record(tmp_path, "deadrun", pid=9999)
    _write_record(tmp_path, "liverun", pid=1234)
    ps_line = (
        f"  1234 /usr/bin/python /abs/scripts/run_cumulative.py "
        f"--manifest {liverun / 'manifest.json'} run --variant a"
    )
    mounts = {
        "bench-cell-dead-abc123": _bind_json(
            deadrun / "variantA" / "cell-0000" / "worktree"
        ),
        "bench-cell-live-abc123": _bind_json(
            liverun / "variantA" / "cell-0000" / "worktree"
        ),
        "bench-cell-ghost-abc123": "[]",
    }
    calls = _fake_docker(
        monkeypatch,
        containers=[
            "opendyno-dashboard",
            "bench-cell-dead-abc123",
            "bench-cell-live-abc123",
            "bench-cell-ghost-abc123",
        ],
        volumes=[
            "bench-cell-dead-abc123-session-db",
            "bench-cell-live-abc123-session-db",
        ],
        mounts=mounts,
        ps_lines=[ps_line],
    )

    orphan_sweep.sweep_orphans(tmp_path)

    expected = [
        ["/fake/docker", "ps", "-a", "--format", "{{.Names}}"],
        ["/fake/docker", "volume", "ls", "--format", "{{.Name}}"],
        ["ps", "-axww", "-o", "pid=,command="],
        [
            "/fake/docker",
            "inspect",
            "bench-cell-dead-abc123",
            "--format",
            "{{json .Mounts}}",
        ],
        [
            "/fake/docker",
            "inspect",
            "bench-cell-live-abc123",
            "--format",
            "{{json .Mounts}}",
        ],
        [
            "/fake/docker",
            "inspect",
            "bench-cell-ghost-abc123",
            "--format",
            "{{json .Mounts}}",
        ],
        ["/fake/docker", "rm", "-f", "bench-cell-dead-abc123"],
        [
            "/fake/docker",
            "volume",
            "rm",
            "-f",
            "bench-cell-dead-abc123-session-db",
        ],
    ]
    assert calls == expected


def test_summary_line_emitted_even_when_zero(monkeypatch, tmp_path, caplog):
    """An empty sweep still logs a summary; a silent reaper is not a reaper."""
    _fake_docker(monkeypatch, containers=[], volumes=[])
    caplog.set_level(logging.INFO)

    report = orphan_sweep.sweep_orphans(tmp_path)

    assert report.removed_containers == []
    assert any(
        "orphan sweep summary" in record.getMessage() for record in caplog.records
    )

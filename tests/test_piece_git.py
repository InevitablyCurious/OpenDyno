"""Piece-phase git and snapshot choreography, proven on a real host git repo.

No docker, no model: a temp worktree with a real `git init` repo exercises the
commit/tag/ancestry helpers, the good-state snapshot + byte-faithful restore,
tamper refusal, and the good-state ledger round-trip.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.adapters.challenge.piece_git import (
    GOOD_LEDGER_NAME,
    capture_good_snapshot,
    git_commit_all,
    git_dirty,
    git_head,
    git_is_ancestor,
    git_resolve,
    git_tag_force,
    git_tag_points_at,
    read_good_ledger,
    restore_worktree_from_snapshot,
    write_good_ledger,
)
from harness.checkpoint import CheckpointSeedError


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init")
    _git(root, "config", "user.email", "dev@localhost")
    _git(root, "config", "user.name", "dev")
    _git(root, "commit", "--allow-empty", "-m", "Initial commit")
    return root


def test_git_commit_tag_and_ancestry(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    assert git_dirty(repo) is True

    head = git_commit_all(repo, "scaffold")
    assert head is not None
    assert git_head(repo) == head
    assert git_dirty(repo) is False

    assert git_tag_force(repo, "good-base") == "good-base"
    assert git_tag_points_at(repo, "good-base") == head
    assert git_resolve(repo, "good-base") is not None

    (repo / "src" / "a.ts").write_text("export const a = 2;\n", encoding="utf-8")
    second = git_commit_all(repo, "second")
    assert second is not None and second != head
    assert git_is_ancestor(repo, "good-base", second) is True
    assert git_is_ancestor(repo, second, "good-base") is False
    assert git_tag_points_at(repo, "no-such-tag") is None


def test_capture_good_snapshot_excludes_git(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "worktree")
    (repo / "a.ts").write_text("one\n", encoding="utf-8")
    head = git_commit_all(repo, "scaffold")
    assert head is not None

    run_dir = tmp_path / "run"
    entry = capture_good_snapshot(run_dir, repo, "deadbeef", "good-base")
    assert entry == {
        "label": "good-base",
        "snapshot": "good-snapshots/good-base",
        "state_hash": "deadbeef",
    }
    snap_dir = run_dir / "good-snapshots" / "good-base"
    tree = snap_dir / "tree"
    assert tree.is_dir()
    assert (snap_dir / "snapshot.json").is_file()
    assert (tree / "a.ts").read_text(encoding="utf-8") == "one\n"
    assert not (tree / ".git").exists()
    assert list(tree.rglob(".git")) == []


def test_restore_worktree_from_snapshot_is_byte_faithful(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "worktree")
    (repo / "nested").mkdir()
    (repo / "a.ts").write_text("original\n", encoding="utf-8")
    (repo / "nested" / "b.ts").write_text("keep me\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("harness notes\n", encoding="utf-8")
    head = git_commit_all(repo, "scaffold")
    assert head is not None

    run_dir = tmp_path / "run"
    assert capture_good_snapshot(run_dir, repo, "hash1", "good-base") is not None
    snap_dir = run_dir / "good-snapshots" / "good-base"

    # Mutate the worktree: change, delete, add a file.
    (repo / "a.ts").write_text("broken\n", encoding="utf-8")
    (repo / "nested" / "b.ts").unlink()
    (repo / "extra.ts").write_text("added\n", encoding="utf-8")

    restore_worktree_from_snapshot(repo, snap_dir)

    assert (repo / "a.ts").read_text(encoding="utf-8") == "original\n"
    assert (repo / "nested" / "b.ts").read_text(encoding="utf-8") == "keep me\n"
    assert not (repo / "extra.ts").exists()
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "harness notes\n"
    assert (repo / ".git").is_dir()
    assert git_head(repo) == head


def test_restore_refuses_a_tampered_snapshot_tree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "worktree")
    (repo / "a.ts").write_text("original\n", encoding="utf-8")
    assert git_commit_all(repo, "scaffold") is not None

    run_dir = tmp_path / "run"
    assert capture_good_snapshot(run_dir, repo, "hash1", "good-base") is not None
    snap_dir = run_dir / "good-snapshots" / "good-base"
    tree = snap_dir / "tree"

    # A captured tree never carries excluded entries; injecting one is tampering.
    (tree / ".git").mkdir()
    with pytest.raises(CheckpointSeedError):
        restore_worktree_from_snapshot(repo, snap_dir)


def test_good_ledger_round_trip(tmp_path: Path) -> None:
    assert read_good_ledger(tmp_path) is None

    ledger = {
        "good": [
            {
                "ordinal": 0,
                "tag": "good-base",
                "commit": "abc123",
                "state_hash": "h0",
                "snapshot": "good-snapshots/good-base",
            }
        ]
    }
    write_good_ledger(tmp_path, ledger)
    assert (tmp_path / GOOD_LEDGER_NAME).read_text(encoding="utf-8").endswith("\n")
    assert read_good_ledger(tmp_path) == ledger

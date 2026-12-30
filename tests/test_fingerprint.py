"""harness/fingerprint.py — a cell records what it ran on, before it runs.

The short code people see is worked out from that file alone (control/fingerprint.mjs),
so the names here must be the ones that file reads.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from harness.fingerprint import (
    FILENAME,
    GRADER_EXCLUDED,
    PYCACHE_EXCLUDED,
    cell_fingerprint,
    dir_hash,
    git_status_dirty,
    write_cell_fingerprint,
)
from harness.grader_image import source_digest

REPO = Path(__file__).resolve().parents[1]


def _expected(root: Path, files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(rel.encode("utf-8"))
        digest.update(files[rel])
    return digest.hexdigest()


def test_dir_hash_is_sorted_relative_paths_then_bytes(tmp_path: Path) -> None:
    files = {"b.txt": b"two", "a/z.txt": b"one", "a/b.txt": b"three"}
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    assert dir_hash(tmp_path) == _expected(tmp_path, files)


def test_excluded_segments_and_symlinks_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "gate.ts").write_bytes(b"g")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "y.js").write_bytes(b"debris")
    (tmp_path / "link.ts").symlink_to(tmp_path / "gate.ts")
    assert dir_hash(tmp_path, GRADER_EXCLUDED) == _expected(tmp_path, {"gate.ts": b"g"})


def test_somebodys_own_notes_are_not_the_grader_or_the_harness(tmp_path: Path) -> None:
    """git ignores INFO.md: with it, no two checkouts would have the same grader."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "gate.ts").write_bytes(b"g")
    dockerfile = tmp_path.parent / "Dockerfile"
    dockerfile.write_text("FROM node")

    def seen() -> list[str]:
        return [
            dir_hash(tmp_path, GRADER_EXCLUDED),
            dir_hash(tmp_path, PYCACHE_EXCLUDED),
            source_digest(tmp_path, dockerfile),
        ]

    before = seen()
    (tmp_path / "INFO.md").write_text("my notes")
    (tmp_path / "lib" / "INFO.md").write_text("more notes")
    assert seen() == before


def test_a_missing_directory_fails_loud(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        dir_hash(tmp_path / "absent")


def test_the_inputs_carry_the_names_control_fingerprint_mjs_reads(
    tmp_path: Path,
) -> None:
    for d in ("prompts", "scaffold", "golden"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f").write_bytes(d.encode())
    grader = tmp_path / "grader"
    grader.mkdir()
    (grader / "g").write_bytes(b"g")
    harness = tmp_path / "harness"
    (harness / "__pycache__").mkdir(parents=True)
    (harness / "fingerprint.py").write_bytes(b"h")
    (harness / "__pycache__" / "fingerprint.cpython-311.pyc").write_bytes(b"debris")
    values = cell_fingerprint(
        task_dir=tmp_path,
        grader_dir=grader,
        model="m",
        challenge="backgammon",
        compaction="70% of 262144",
        worker_image={"image_id": "sha256:x", "created": "t", "extra": "dropped"},
        harness_dir=harness,
        source_commit="71af42a",
        source_dirty=False,
        worker_source_digest="sha256:w",
        harness="opencode@1.2.3",
        grader_image={"image": "bench-grader:v1", "source_digest": "sha256:g"},
        helpers=3,
        helper_kind="lead-waits",
        helper_levels=1,
        allowed_models=("model-b", "model-a"),
        harness_version="2.7.0",
        model_card={"base_url": "http://x/v1", "price": {"in": 1.0}},
        setup={"name": "my-loop", "digest": "d", "agents": {}, "cards": []},
    )
    src = (REPO / "control" / "fingerprint.mjs").read_text(encoding="utf-8")
    block = src[
        src.index("export const FINGERPRINT_INPUTS") : src.index(
            "];", src.index("export const FINGERPRINT_INPUTS")
        )
    ]
    names = re.findall(r'name: "([a-z_]+)"', block)
    assert len(names) == 21
    assert sorted(values) == sorted(names)
    # The later inputs are pinned HERE, literally, as well as by the parity
    # assert above: parity alone would still pass if both files dropped one of
    # them together. The helper fields are optional: absent when helpers is
    # off, which is why the parity test above passes them explicitly.
    assert {
        "harness_hash",
        "source_commit",
        "source_dirty",
        "worker_source_digest",
        "harness",
        "grader_image",
        "helpers",
        "helper_kind",
        "helper_levels",
        "helper_models",
        "harness_version",
        "model_card",
        "setup",
    } <= set(values)
    assert values["model_card"] == {"base_url": "http://x/v1", "price": {"in": 1.0}}
    assert values["helpers"] == "3"
    assert values["helper_kind"] == "lead-waits"
    assert values["helper_levels"] == "1"
    assert values["helper_models"] == "model-a,model-b"
    assert values["harness_version"] == "2.7.0"
    assert values["worker_image"] == {"image_id": "sha256:x", "created": "t"}
    # harness_hash covers harness code only: __pycache__ never determines a run.
    assert values["harness_hash"] == _expected(harness, {"fingerprint.py": b"h"})
    assert re.fullmatch(r"[0-9a-f]{64}", values["harness_hash"])
    assert values["source_commit"] == "71af42a"
    assert values["source_dirty"] is False
    assert values["worker_source_digest"] == "sha256:w"
    assert values["harness"] == "opencode@1.2.3"
    assert values["grader_image"] == {
        "image": "bench-grader:v1",
        "source_digest": "sha256:g",
    }


def test_an_unobserved_input_is_absent_never_faked(tmp_path: Path) -> None:
    for d in ("prompts", "scaffold", "golden"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f").write_bytes(d.encode())
    grader = tmp_path / "grader"
    grader.mkdir()
    (grader / "g").write_bytes(b"g")
    values = cell_fingerprint(
        task_dir=tmp_path,
        grader_dir=grader,
        model="m",
        challenge="backgammon",
        compaction="70% of 262144",
        worker_image={"image_id": "sha256:x", "created": "t"},
    )
    assert sorted(values) == [
        "challenge",
        "chunk_plan_hash",
        "compaction",
        "golden_hash",
        "grader_hash",
        "model",
        "scaffold_hash",
        "worker_image",
    ]


def test_helper_fields_are_helpers_on_only(tmp_path: Path) -> None:
    """A helpers-off call ignores the helper fields (byte-identical off); a
    helpers-on call carries all four when observed."""
    for d in ("prompts", "scaffold", "golden"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f").write_bytes(d.encode())
    grader = tmp_path / "grader"
    grader.mkdir()
    (grader / "g").write_bytes(b"g")
    base = {
        "task_dir": tmp_path,
        "grader_dir": grader,
        "model": "m",
        "challenge": "backgammon",
        "compaction": "70% of 262144",
        "worker_image": {"image_id": "sha256:x", "created": "t"},
    }
    helper_fields = {
        "helper_kind": "lead-waits",
        "helper_levels": 1,
        "allowed_models": ("model-a", "model-b"),
        "harness_version": "2.7.0",
    }
    off = cell_fingerprint(**base)
    off_with_helper_args = cell_fingerprint(**base, helpers=None, **helper_fields)
    assert off_with_helper_args == off
    for name in ("helper_kind", "helper_levels", "helper_models", "harness_version"):
        assert name not in off_with_helper_args
    on = cell_fingerprint(**base, helpers=2, **helper_fields)
    assert on["helpers"] == "2"
    assert on["helper_kind"] == "lead-waits"
    assert on["helper_levels"] == "1"
    assert on["helper_models"] == "model-a,model-b"
    assert on["harness_version"] == "2.7.0"


def _minimal_fingerprint(tmp_path: Path, compaction: str) -> dict[str, object]:
    """A fingerprint over a tiny tree, for the compaction-value equality cases."""
    for d in ("prompts", "scaffold", "golden"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
        (tmp_path / d / "f").write_bytes(d.encode())
    grader = tmp_path / "grader"
    grader.mkdir(parents=True, exist_ok=True)
    (grader / "g").write_bytes(b"g")
    return cell_fingerprint(
        task_dir=tmp_path,
        grader_dir=grader,
        model="m",
        challenge="backgammon",
        compaction=compaction,
        worker_image={"image_id": "sha256:x", "created": "t"},
    )


def test_the_same_compaction_value_fingerprints_equal(tmp_path: Path) -> None:
    """The compaction value is a plain string: the same `"70% of 262144"` in two
    calls yields equal fingerprint dicts (two cells on the same condition join
    the same baseline)."""
    first = _minimal_fingerprint(tmp_path / "a", "70% of 262144")
    second = _minimal_fingerprint(tmp_path / "b", "70% of 262144")
    assert first == second
    assert first["compaction"] == "70% of 262144"


def test_a_different_compaction_line_changes_the_fingerprint(tmp_path: Path) -> None:
    """`70% of 262144` vs `80% of 262144` are different run conditions, so the
    fingerprint's `compaction` value differs."""
    seventy = _minimal_fingerprint(tmp_path / "a", "70% of 262144")
    eighty = _minimal_fingerprint(tmp_path / "b", "80% of 262144")
    assert seventy["compaction"] == "70% of 262144"
    assert eighty["compaction"] == "80% of 262144"
    assert seventy["compaction"] != eighty["compaction"]
    assert seventy != eighty


def test_git_status_dirty_reads_the_tree_and_raises_when_unknown(
    tmp_path: Path,
) -> None:
    # Not a repository: git fails, so the cell cannot be fingerprinted.
    with pytest.raises(RuntimeError):
        git_status_dirty(tmp_path)
    (tmp_path / "tracked.txt").write_bytes(b"one")
    subprocess.run(["git", "init", "-q"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "seed",
        ],
        cwd=str(tmp_path),
        check=True,
    )
    assert git_status_dirty(tmp_path) is False
    (tmp_path / "tracked.txt").write_bytes(b"two")
    assert git_status_dirty(tmp_path) is True


def test_the_record_is_written_beside_the_cell(tmp_path: Path) -> None:
    path = write_cell_fingerprint(tmp_path / "cell-0000", {"model": "m"})
    assert path.name == FILENAME
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["schema_version"] == 1
    assert record["values"] == {"model": "m"}
    assert "recorded_at" in record

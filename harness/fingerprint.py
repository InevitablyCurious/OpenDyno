"""What a run ran on, recorded when it starts.

``fingerprint.json`` has two parts:

    values  everything that decides a result. The code people see is made of these alone
            (control/fingerprint.mjs), so one change gives another code.
    noted   what is good to know and decides nothing: when a container was built, the
            commit, the names somebody gave things, the computer.

BUILD TIMES DON'T COUNT, CONTENTS DO. A container counts by its recipe and by the programs
in it with their versions (harness/programs.py), so the same things built on another day,
or by somebody else, are the same. OpenDyno's code counts by its bytes and not by its
commit: a new line in the README is another commit and the same run.

WHY AT THE START. Worked out from the repository later, it would describe the code of that
moment, not the code the run used.

THE HASH OF A DIRECTORY: sha256 over each regular file's POSIX path relative to the root
(utf-8), then its raw bytes, in sorted path order; symlinks, ``.DS_Store`` and any path
containing an excluded segment are skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.helpers_setting import HelpersAtOnce
from harness.programs import programs_hash

FILENAME = "fingerprint.json"
SCHEMA_VERSION = 2

#: Somebody's own working notes. git ignores them, so no other checkout has them.
NOTES = "INFO.md"

#: Run debris inside the grader, never grader code.
GRADER_EXCLUDED: frozenset[str] = frozenset(
    {"node_modules", ".git", "test-results", NOTES}
)

#: Byte-compiled debris inside the harness, never harness code: the harness dir
#: is hashed from the working tree, where ``__pycache__`` churns on any import.
PYCACHE_EXCLUDED: frozenset[str] = frozenset({"__pycache__", NOTES})

#: OpenDyno's own code that drives a run. The board, the docs and the control service
#: don't: what a start asks for is in the fingerprint itself.
RUN_CODE = ("harness", "scripts/run_cumulative", "scripts/run_cumulative.py")


def dir_hash(root: Path, exclude: frozenset[str] = frozenset()) -> str:
    """The directory hash described above. Raises when ``root`` is not a directory."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"fingerprint input directory missing: {root}")
    rels: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in exclude]
        for name in filenames:
            if name in exclude or name == ".DS_Store":  # left by the Mac's Finder
                continue
            full = Path(dirpath) / name
            if full.is_symlink() or not full.is_file():
                continue
            rels.append(full.relative_to(root).as_posix())
    digest = hashlib.sha256()
    for rel in sorted(rels):
        digest.update(rel.encode("utf-8"))
        digest.update((root / rel).read_bytes())
    return digest.hexdigest()


def git_status_dirty(repo_root: Path) -> bool | None:
    """Whether ``repo_root`` has uncommitted changes; None when git can't say."""
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(completed.stdout.strip()) if completed.returncode == 0 else None


def code_hash(repo_root: Path) -> str:
    """OpenDyno's own code that drives a run, whatever else changes in the project."""
    digest = hashlib.sha256()
    for part in RUN_CODE:
        path = Path(repo_root) / part
        one = (
            dir_hash(path, PYCACHE_EXCLUDED)
            if path.is_dir()
            else hashlib.sha256(path.read_bytes()).hexdigest()
        )
        digest.update(f"{part}\0{one}\n".encode())
    return digest.hexdigest()


def cell_fingerprint(
    *,
    repo_root: Path,
    task_dir: Path,
    grader_dir: Path,
    grader_image: Mapping[str, str],
    grader_programs: Sequence[str],
    harness: str,
    worker_source_digest: str,
    worker_programs: Sequence[str],
    model_card: Mapping[str, Any],
    reasoning_effort: str | None,
    compaction: str,
    helpers: HelpersAtOnce | None,
    helper_levels: int,
    limits: Mapping[str, Any],
    container: Mapping[str, Any],
    setup: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """What decides a result: change one of these and the run has another fingerprint.

    The names are the contract with ``control/fingerprint.mjs``, which makes the code of
    them. Every one is always there. What a run doesn't have is said ("off", null), so a
    missing one is a mistake and never a silent difference.

    ``model_card`` is :meth:`harness.model_card.ModelCard.identity` and ``setup``
    :meth:`harness.setup.SetupInUse.identity`.
    """
    task_dir = Path(task_dir)
    return {
        "challenge": task_dir.name,
        "chunk_plan_hash": dir_hash(task_dir / "prompts"),
        "scaffold_hash": dir_hash(task_dir / "scaffold"),
        "golden_hash": dir_hash(task_dir / "golden"),
        "grader_hash": dir_hash(Path(grader_dir), GRADER_EXCLUDED),
        "grader_image": dict(grader_image),
        "grader_programs": programs_hash(grader_programs),
        "harness": harness,
        "worker_source_digest": worker_source_digest,
        "worker_programs": programs_hash(worker_programs),
        "harness_hash": code_hash(repo_root),
        "model_card": dict(model_card),
        "reasoning_effort": reasoning_effort,
        "compaction": compaction,
        "helpers": "off"
        if helpers is None
        else {"at_once": helpers, "levels": helper_levels},
        "limits": dict(limits),
        "container": dict(container),
        "setup": None if setup is None else dict(setup),
    }


def this_computer() -> dict[str, str]:
    return {
        "system": f"{platform.system()} {platform.release()}",
        "chip": platform.machine(),
    }


def write_cell_fingerprint(
    cell_dir: Path, values: Mapping[str, Any], noted: Mapping[str, Any]
) -> Path:
    """Write ``fingerprint.json`` into the cell directory, atomically."""
    cell_dir = Path(cell_dir)
    cell_dir.mkdir(parents=True, exist_ok=True)
    path = cell_dir / FILENAME
    tmp = cell_dir / f"{FILENAME}.{os.getpid()}.tmp"
    record = {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": datetime.now(UTC).isoformat(),
        "values": dict(values),
        "noted": dict(noted),
    }
    tmp.write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    tmp.replace(path)
    return path


__all__ = [
    "FILENAME",
    "GRADER_EXCLUDED",
    "PYCACHE_EXCLUDED",
    "RUN_CODE",
    "cell_fingerprint",
    "code_hash",
    "dir_hash",
    "git_status_dirty",
    "this_computer",
    "write_cell_fingerprint",
]

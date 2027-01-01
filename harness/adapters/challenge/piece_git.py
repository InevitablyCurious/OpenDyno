"""Git and snapshot choreography for the build-piece rollback loop.

WHY THIS EXISTS. The piece loop needs, per turn, to record the worktree in
host git (commit/tag), to prove a good commit is an ancestor of a new commit
(and a broken one is not), and to restore a tree byte-faithfully from a good
snapshot when git history is damaged. Everything here is small, self-contained
and unit-testable: host git via ``subprocess`` (the cell container runs as the
host uid/gid), no docker and no model.

OUR GIT RUNS ON THE HOST, IN A FOLDER THE MODEL WORKS IN. So it only ever uses
the worktree's own ``.git`` (a run's worktree sits inside this project's own
repository, and git would look above it), and it reads nothing the model wrote
there: no config, no hooks (:func:`run_git`).

NEVER KILL A RUN. A git command that fails is an answer (``None`` or ``False``),
not an exception. :func:`restore_worktree_from_snapshot` does raise, when the
restored files are not the snapshot's byte for byte.

TAGS. ``good-base`` is the code the first piece starts from; ``good-1`` ..
``good-9`` are the pieces that passed (the number in ``pieces/NN-``).
"""

from __future__ import annotations

import atexit
import filecmp
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from harness.checkpoint import CheckpointSeedError
from harness.snapshot import SNAPSHOT_EXCLUDED, capture_snapshot
from harness.tool_dirs import hide_from_git, tool_dirs

GOOD_LEDGER_NAME = "good-ledger.json"
GOOD_SNAPSHOTS_DIR = "good-snapshots"

#: Everything git needs to know about a cell's repository. Written over the
#: repository's own config before each of our commands: the model works in that
#: folder, and a git config can name programs to run (filters, fsmonitor, signing,
#: an included file). Ours run on the host, so nothing the model wrote is read.
_OWN_CONFIG = """[core]
\trepositoryformatversion = 0
\tfilemode = true
\tbare = false
\tlogallrefupdates = true
[user]
\tname = dev
\temail = dev@localhost
"""

_EMPTY_DIR: str | None = None


def _empty_dir() -> str:
    """One empty directory per process: our git's HOME and its hooks folder."""
    global _EMPTY_DIR
    if _EMPTY_DIR is None or not os.path.isdir(_EMPTY_DIR):
        _EMPTY_DIR = tempfile.mkdtemp(prefix="piece-git-empty-")
        atexit.register(shutil.rmtree, _EMPTY_DIR, True)
    return _EMPTY_DIR


def _own_the_config(git_dir: Path) -> None:
    """Put our config in place of whatever the repository has."""
    # Both send git to a config that isn't this one.
    for name in ("commondir", "config.worktree"):
        (git_dir / name).unlink(missing_ok=True)
    config = git_dir / "config"
    if config.is_symlink() or not config.is_file():
        if config.is_dir() and not config.is_symlink():
            shutil.rmtree(config)
        else:
            config.unlink(missing_ok=True)
    elif config.read_text(encoding="utf-8", errors="replace") == _OWN_CONFIG:
        return
    config.write_text(_OWN_CONFIG, encoding="utf-8")


def run_git(
    worktree: Path, *args: str, tree: Path | None = None
) -> subprocess.CompletedProcess[str] | None:
    """Run one git command on ``worktree``'s own repository; ``None`` if it can't.

    The repository is always ``<worktree>/.git``, never one found by looking
    above it: a run's worktree sits inside this project's own repository. It runs
    with our config and no hooks (see :data:`_OWN_CONFIG`). ``tree`` reads the
    files from another folder, so a commit can be made without touching the
    worktree.
    """
    try:
        wt = Path(worktree)
        git_dir = wt / ".git"
        if git_dir.is_symlink() or (git_dir.exists() and not git_dir.is_dir()):
            return None
        if git_dir.is_dir():
            _own_the_config(git_dir)
        elif args[:1] != ("init",):
            return None
        empty = _empty_dir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_DIR=str(git_dir),
            GIT_WORK_TREE=str(tree or wt),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ATTR_NOSYSTEM="1",
            HOME=empty,
            XDG_CONFIG_HOME=empty,
        )
        return subprocess.run(
            [
                "git",
                *("-c", f"core.hooksPath={empty}"),
                # Never step into a repository the model made inside this one.
                *("-c", "diff.ignoreSubmodules=all"),
                *("-c", "submodule.recurse=false"),
                *args,
            ],
            cwd=str(tree or wt),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        return None


def _ok(worktree: Path, *args: str, tree: Path | None = None) -> bool:
    res = run_git(worktree, *args, tree=tree)
    return res is not None and res.returncode == 0


def git_init_worktree(worktree: Path) -> bool:
    """A fresh repository in ``worktree``, with an empty first commit."""
    return _ok(worktree, "init") and _ok(
        worktree, "commit", "--allow-empty", "-m", "Initial commit"
    )


def mend_git(worktree: Path) -> bool:
    """Make ``<worktree>/.git`` usable again. True when it had to start afresh.

    Called after a turn, so a lock still there was left by a command that died. A
    folder git can't read a commit from, or one that isn't a folder of its own
    (missing, a link, a pointer elsewhere), is replaced by a new repository: the
    good builds come back from our snapshots, not from its history.
    """
    git_dir = Path(worktree) / ".git"
    if git_dir.is_dir() and not any(
        path.is_symlink() for path in (git_dir, *git_dir.iterdir())
    ):
        for lock in (*git_dir.glob("*.lock"), *(git_dir / "refs").rglob("*.lock")):
            lock.unlink(missing_ok=True)
        if _ok(worktree, "cat-file", "-e", "HEAD^{tree}") and _ok(
            worktree, "status", "--porcelain"
        ):
            return False
    if git_dir.is_symlink() or git_dir.is_file():
        git_dir.unlink()
    elif git_dir.exists():
        shutil.rmtree(git_dir)
    git_init_worktree(worktree)
    hide_from_git(worktree, tool_dirs(worktree))
    return True


def git_lay_good_commits(worktree: Path, goods: list[tuple[str, Path]]) -> bool:
    """Start the history again from the good builds: one tagged commit for each.

    The files are read from the snapshots; the worktree isn't touched. The notes
    the harness puts beside the code are in no snapshot, so they're added here, or
    a roll-back to one of these commits would delete them.
    """
    # Onto a branch first: on a bare checked-out commit there is no branch to empty.
    if not (
        _ok(worktree, "symbolic-ref", "HEAD", "refs/heads/master")
        and _ok(worktree, "update-ref", "-d", "refs/heads/master")
    ):
        return False
    beside = [
        name
        for name in sorted(SNAPSHOT_EXCLUDED - {".git", "test-results"})
        if (Path(worktree) / name).is_file()
    ]
    return all(
        _ok(worktree, "read-tree", "--empty")
        and _ok(worktree, "add", "-A", tree=tree)
        and (not beside or _ok(worktree, "add", "--", *beside))
        and _ok(worktree, "commit", "--allow-empty", "-m", tag)
        and _ok(worktree, "tag", "-f", tag)
        for tag, tree in goods
    )


def git_head(worktree: Path) -> str | None:
    """The commit HEAD points at, or ``None``."""
    res = run_git(worktree, "rev-parse", "HEAD")
    if res is None or res.returncode != 0:
        return None
    head = res.stdout.strip()
    return head or None


def git_dirty(worktree: Path) -> bool:
    """Whether `git status --porcelain` reports any change."""
    res = run_git(worktree, "status", "--porcelain")
    if res is None or res.returncode != 0:
        return False
    return bool(res.stdout.strip())


def git_commit_all(worktree: Path, message: str) -> str | None:
    """Stage everything and commit it; the new HEAD, or None."""
    added = run_git(worktree, "add", "-A")
    if added is None or added.returncode != 0:
        return None
    committed = run_git(worktree, "commit", "-m", message)
    if committed is None or committed.returncode != 0:
        return None
    return git_head(worktree)


def git_tag_force(worktree: Path, tag: str) -> str | None:
    """Force-create `tag` at HEAD; return the tag or ``None``."""
    res = run_git(worktree, "tag", "-f", tag)
    if res is None or res.returncode != 0:
        return None
    return tag


def git_is_ancestor(worktree: Path, ancestor: str, descendant: str) -> bool:
    """True iff `ancestor` is an ancestor of `descendant`; False otherwise."""
    res = run_git(worktree, "merge-base", "--is-ancestor", ancestor, descendant)
    return res is not None and res.returncode == 0


def git_resolve(worktree: Path, ref: str) -> str | None:
    """Resolve `ref` to an object id, or ``None``."""
    res = run_git(worktree, "rev-parse", ref)
    if res is None or res.returncode != 0:
        return None
    resolved = res.stdout.strip()
    return resolved or None


def git_tag_points_at(worktree: Path, tag: str) -> str | None:
    """The commit `tag` points at, or ``None`` if the tag does not exist."""
    res = run_git(worktree, "rev-parse", f"{tag}^{{commit}}")
    if res is None or res.returncode != 0:
        return None
    commit = res.stdout.strip()
    return commit or None


def git_reset_hard(worktree: Path, ref: str) -> bool:
    """Reset the worktree hard to `ref` with host isolation; True on success."""
    res = run_git(worktree, "reset", "--hard", ref)
    return res is not None and res.returncode == 0


def capture_good_snapshot(
    run_dir: Path,
    worktree: Path,
    state_hash: str | None,
    label: str,
) -> dict | None:
    """Capture a good-state snapshot and return its ledger entry, or ``None``."""
    try:
        captured = capture_snapshot(
            worktree=Path(worktree),
            snapshot_root=Path(run_dir) / GOOD_SNAPSHOTS_DIR,
            snapshot_id=label,
            state_hash=state_hash,
            state_alg="walk-v1",
            provenance={"label": label},
            excluded=tool_dirs(worktree),
        )
    except Exception:
        return None
    if captured is None:
        return None
    return {
        "label": label,
        "snapshot": f"{GOOD_SNAPSHOTS_DIR}/{label}",
        "state_hash": state_hash,
    }


def read_good_ledger(run_dir: Path) -> dict[str, Any] | None:
    """The good-state ledger, or ``None`` when absent/unreadable."""
    try:
        raw = json.loads((Path(run_dir) / GOOD_LEDGER_NAME).read_text(encoding="utf-8"))
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None


def write_good_ledger(run_dir: Path, ledger: dict[str, Any]) -> None:
    """Write the ledger atomically; swallow any failure."""
    target = Path(run_dir) / GOOD_LEDGER_NAME
    tmp_path: str | None = None
    try:
        Path(run_dir).mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(run_dir), prefix=".ledger-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(ledger, indent=2) + "\n")
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _tree_files(root: Path) -> set[str]:
    """Every file/symlink under `root`, relative POSIX, minus SNAPSHOT_EXCLUDED."""
    out: set[str] = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if rel.parts[0] in SNAPSHOT_EXCLUDED:
            continue
        if path.is_file() or path.is_symlink():
            out.add(rel.as_posix())
    return out


def restore_worktree_from_snapshot(worktree: Path, snapshot_dir: Path) -> None:
    """Make `worktree` hold exactly the code captured in `snapshot_dir/tree`.

    Mirrors `harness.checkpoint.seed_worktree_from_checkpoint`: every top-level
    worktree entry except the excluded ones is removed, the captured tree is
    copied in (symlinks preserved), then the two are compared file for file,
    byte for byte, both ways. The folders of the setup's tools stay as they are:
    going back is about the code. Raises :class:`CheckpointSeedError` if the
    snapshot is unusable or the restored worktree does not match.
    """
    worktree = Path(worktree)
    tree = Path(snapshot_dir) / "tree"
    if not tree.is_dir():
        raise CheckpointSeedError(f"snapshot has no tree directory: {tree}")
    rogue = sorted(
        entry.name for entry in tree.iterdir() if entry.name in SNAPSHOT_EXCLUDED
    )
    if rogue:
        raise CheckpointSeedError(
            f"snapshot tree at {tree} carries excluded entries: {rogue}"
        )
    theirs = tool_dirs(worktree)
    try:
        for entry in list(worktree.iterdir()):
            if entry.name in SNAPSHOT_EXCLUDED or entry.name in theirs:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        for item in tree.iterdir():
            target = worktree / item.name
            if item.is_dir() and not item.is_symlink():
                shutil.copytree(item, target, symlinks=True)
            else:
                shutil.copy2(item, target, follow_symlinks=False)
    except CheckpointSeedError:
        raise
    except Exception as exc:
        raise CheckpointSeedError(
            f"restoring {worktree} from {snapshot_dir} failed: {exc}"
        ) from exc

    want = _tree_files(tree)
    have = {rel for rel in _tree_files(worktree) if rel.split("/")[0] not in theirs}
    differ = sorted(
        rel
        for rel in want & have
        if not (tree / rel).is_symlink()
        and not filecmp.cmp(tree / rel, worktree / rel, shallow=False)
    )
    if want != have or differ:
        raise CheckpointSeedError(
            f"restored worktree is not snapshot {snapshot_dir}: "
            f"missing={sorted(want - have)[:5]} extra={sorted(have - want)[:5]} "
            f"differ={differ[:5]}"
        )

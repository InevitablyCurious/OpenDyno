"""The folders a setup's tools keep in the project, like ``.codegraph`` or ``notes``.

A folder at the top of the project that came between the start of the container and our
first message belongs to the setup's tools and not to the agent's work, whatever its
name: it is not part of the code's identity and no change of it, git doesn't see it, and
a roll-back leaves it alone. Whatever the agent makes later is its work like everything
else.

One whose name starts with a dot is a cache: it isn't saved, the tools make it again
after a resume. Any other may hold notes nobody can make again: it is saved beside the
code, and a resume puts it back (harness/checkpoint.py).

The names are kept beside the project, so everybody who looks at it leaves out the same.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

TOOL_DIRS_FILENAME = "tool-dirs.json"


def top_dirs(worktree: Path) -> frozenset[str]:
    """The folders at the top of the project, but ``.git``."""
    return frozenset(
        p.name
        for p in Path(worktree).iterdir()
        if p.name != ".git" and p.is_dir() and not p.is_symlink()
    )


def note_tool_dirs(worktree: Path, *, before: frozenset[str]) -> frozenset[str]:
    """Remember the folders that weren't there ``before`` the tools started.

    Those a resume has put back were there before, and are still the tools'.
    """
    found = (top_dirs(worktree) - before) | tool_dirs(worktree)
    if found:
        write_tool_dirs(worktree, found)
        hide_from_git(worktree, found)
    return found


def write_tool_dirs(worktree: Path, names: Iterable[str]) -> None:
    (Path(worktree).parent / TOOL_DIRS_FILENAME).write_text(
        json.dumps(sorted(names)) + "\n", encoding="utf-8"
    )


def tool_dirs(worktree: Path) -> frozenset[str]:
    """The folders that belong to the tools of the run this project is from."""
    try:
        text = (Path(worktree).parent / TOOL_DIRS_FILENAME).read_text(encoding="utf-8")
        return frozenset(str(name) for name in json.loads(text))
    except (OSError, ValueError, TypeError):
        return frozenset()


def holds_notes(name: str) -> bool:
    """Is this folder of the tools saved with the run? A cache (``.name``) isn't."""
    return not name.startswith(".")


def hide_from_git(worktree: Path, names: Iterable[str]) -> None:
    """Keep the tools' folders out of every commit, so going back leaves them alone."""
    git_dir = Path(worktree) / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        return
    exclude = git_dir / "info" / "exclude"
    try:
        said = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        new = [
            line for n in sorted(names) if (line := f"/{n}/") not in said.split("\n")
        ]
        if new:
            exclude.parent.mkdir(exist_ok=True)
            joint = "" if not said or said.endswith("\n") else "\n"
            exclude.write_text(said + joint + "\n".join(new) + "\n", encoding="utf-8")
    except OSError:
        pass  # A commit with the tools' notes in it is no reason to end a run.

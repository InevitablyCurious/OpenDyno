"""What tools write for themselves into the project, like ``.codegraph``.

A folder at the top of the project whose name starts with a dot, and that came between
the start of the container and our first message, belongs to a setup's tools and not to
the agent's work: it is not saved, not part of the code's identity and no change of it.
After a resume the tools make it again. Whatever the agent makes later, a dot in front
or not, is its work like everything else.

The names are kept beside the project, so everybody who looks at it leaves out the same.
"""

from __future__ import annotations

import json
from pathlib import Path

TOOL_DIRS_FILENAME = "tool-dirs.json"


def dot_dirs(worktree: Path) -> frozenset[str]:
    """The folders at the top of the project whose name starts with a dot, but ``.git``."""
    return frozenset(
        p.name
        for p in Path(worktree).iterdir()
        if p.name.startswith(".") and p.name != ".git" and p.is_dir()
    )


def note_tool_dirs(worktree: Path, *, before: frozenset[str]) -> frozenset[str]:
    """Remember the folders that weren't there ``before`` the tools started."""
    found = dot_dirs(worktree) - before
    if found:
        (Path(worktree).parent / TOOL_DIRS_FILENAME).write_text(
            json.dumps(sorted(found)) + "\n", encoding="utf-8"
        )
    return found


def tool_dirs(worktree: Path) -> frozenset[str]:
    """The folders that belong to the tools of the run this project is from."""
    try:
        text = (Path(worktree).parent / TOOL_DIRS_FILENAME).read_text(encoding="utf-8")
        return frozenset(str(name) for name in json.loads(text))
    except (OSError, ValueError, TypeError):
        return frozenset()

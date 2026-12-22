"""GUARD: the grader has no "can't tell" answer mechanism (the operator's rule).

What this file scans TODAY:

* Every `grader/**/*.ts`, `grader/**/*.mjs` and `grader/**/*.js` file — including
  comments on purpose: a stale comment describing the old mechanism should fail
  too.  The walk prunes `node_modules` and `test-results` so only source is read.
* Every `harness/**/*.py` file — the harness source was cleaned of the old
  mechanism; this guard keeps it that way.
* `grader/checks.json` specifically.

What it deliberately does NOT scan:

* `grader/feedback.json` — its "can't tell" strings are PLAYER voice told lines,
  mirrored from `task/backgammon/prompts/failures/`, and are exempt ("a player's
  own words inside a problem message ... are exempt and stay").
* `grader/INFO.md` — hard-won notes, not source.
* `harness/INFO.md` — hard-won notes, not source (prose that mentions the old
  tokens historically).
* `task/**` — prompts/golden, not grader source.

Nothing here writes or mutates any file: it is a read-only source scan.
"""

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GRADER = ROOT / "grader"
HARNESS = ROOT / "harness"

# Extensible scan targets.
SCAN_ROOTS = (GRADER, HARNESS)
SCAN_GLOBS = ("*.ts", "*.mjs", "*.js", "*.py")

# Explicit non-glob targets that are still source-of-truth for the grader.
SCAN_FILES = (GRADER / "checks.json",)

# Data, never grader source: pruned directories and exempt individual files.
EXCLUDED_DIR_NAMES = {"node_modules", "test-results"}
EXCLUDED_FILES = {
    GRADER / "feedback.json",  # player voice told lines (exempt by the task)
    GRADER / "INFO.md",  # hard-won notes, not source
    HARNESS / "INFO.md",  # hard-won notes, not source
}

# The forbidden "can't tell" mechanism, in every spelling it used to take.
FORBIDDEN_PATTERNS = (
    ("unsure(", re.compile(r"unsure\(")),
    ("[cannot-tell]", re.compile(r"\[cannot-tell\]", re.IGNORECASE)),
    ("cannot_tell", re.compile(r"cannot_tell")),
    ("cannotTell", re.compile(r"cannotTell")),
    # Either apostrophe (ASCII ' or curly ’), case-insensitive.
    ("can't tell", re.compile(r"can['\u2019]t\s+tell", re.IGNORECASE)),
)


def _source_files() -> list[Path]:
    """Every file the guard scans: grader source globs plus explicit files."""
    found: set[Path] = set()
    for root in SCAN_ROOTS:
        for dirpath, dirnames, filenames in os.walk(root):
            # Prune excluded directories in place so we never descend into them.
            dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
            current = Path(dirpath)
            for name in filenames:
                path = current / name
                if path in EXCLUDED_FILES:
                    continue
                if any(path.match(pattern) for pattern in SCAN_GLOBS):
                    found.add(path)
    for path in SCAN_FILES:
        if path.exists() and path not in EXCLUDED_FILES:
            found.add(path)
    return sorted(found)


def test_grader_source_has_no_cant_tell_mechanism() -> None:
    """No grader source line carries the old "can't tell" mechanism."""
    files = _source_files()
    # Sanity check: the scan must actually be reading grader source + checks.json.
    assert len(files) > 10, f"scan found too few files: {files}"
    assert GRADER / "checks.json" in files
    assert GRADER / "feedback.json" not in files

    hits: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in FORBIDDEN_PATTERNS:
                if pattern.search(line):
                    rel = path.relative_to(ROOT)
                    hits.append(f"{rel}:{lineno}: [{label}] {line.strip()}")

    assert not hits, (
        'the grader must not have a "can\'t tell" answer mechanism; found:\n'
        + "\n".join(hits)
    )


def test_pieces_report_has_no_cannot_tell() -> None:
    """report.mjs and lib/pieces.mjs must never expose `cannot_tell` again.

    The report's status for an unmeasurable piece is `unmeasured`, never the old
    `cannot_tell` / `cannotTell` field.
    """
    patterns = (
        ("cannot_tell", re.compile(r"cannot_tell")),
        ("cannotTell", re.compile(r"cannotTell")),
    )
    hits: list[str] = []
    for path in (GRADER / "report.mjs", GRADER / "lib" / "pieces.mjs"):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in patterns:
                if pattern.search(line):
                    rel = path.relative_to(ROOT)
                    hits.append(f"{rel}:{lineno}: [{label}] {line.strip()}")

    assert not hits, (
        "the pieces report must say `unmeasured`, never `cannot_tell`/`cannotTell`; "
        "found:\n" + "\n".join(hits)
    )

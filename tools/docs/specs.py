"""Read-only provenance model for the grader check map.

Loads four facts about the grader, each from its canonical source, never by
importing or executing any guarded module:

* spec-sentence ownership — ``OWNED`` / ``KNOWN_GAPS`` / ``NON_RULES`` read
  from ``tests/test_spec_rules_are_owned.py`` with ``ast`` (the module runs a
  validator at import time);
* grading phases — ``task/backgammon/prompts/phase-plan.json``;
* planted cases — every row in ``tools/faults/catalogue/*.json`` whose
  ``expect.told`` / ``expect.unmeasured`` names a told key;
* wait-on markers — every ``[needs: ...]`` in the ``.ts`` specs, credited to
  the enclosing ``test("[TOKEN]")`` / ``it("[TOKEN]")`` title.

Every loader returns an empty structure when its source is missing.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

OWNED_REL = "tests/test_spec_rules_are_owned.py"
PHASE_PLAN_REL = "task/backgammon/prompts/phase-plan.json"
CATALOGUE_DIR_REL = "tools/faults/catalogue"
SPEC_GLOB_DIRS = ("grader/backend", "grader/frontend", "grader/pieces")

_TITLE_RE = re.compile(r"\b(?:test|it)\(\s*[\"']\[([A-Z]+[0-9]*)\]")
_NEEDS_RE = re.compile(r"\[needs: ([^\]]+)\]")


@dataclass(frozen=True)
class OwnedEntry:
    sentence: str
    owner: str
    line: int


def _parse_owned_file(root: Path) -> ast.Module | None:
    path = root / OWNED_REL
    if not path.is_file():
        return None
    return ast.parse(path.read_text(encoding="utf-8"))


def _assignment_value(tree: ast.Module, name: str) -> ast.expr | None:
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == name:
                return node.value
    return None


def _dict_entries(value: ast.expr | None) -> list[OwnedEntry]:
    if not isinstance(value, ast.Dict):
        return []
    entries: list[OwnedEntry] = []
    for key, val in zip(value.keys, value.values):
        if (
            isinstance(key, ast.Constant)
            and isinstance(key.value, str)
            and isinstance(val, ast.Constant)
            and isinstance(val.value, str)
        ):
            entries.append(
                OwnedEntry(sentence=key.value, owner=val.value, line=key.lineno)
            )
    return entries


def _entries_for(root: Path, name: str) -> list[OwnedEntry]:
    tree = _parse_owned_file(root)
    if tree is None:
        return []
    return _dict_entries(_assignment_value(tree, name))


def load_owned(root: Path) -> list[OwnedEntry]:
    """``OWNED``: sentence -> the id of the check that grades it."""
    return _entries_for(root, "OWNED")


def load_known_gaps(root: Path) -> list[OwnedEntry]:
    """``KNOWN_GAPS``: sentence -> the gap reason (stored in ``owner``)."""
    return _entries_for(root, "KNOWN_GAPS")


def load_non_rules(root: Path) -> frozenset[str]:
    """``NON_RULES``: sentences that state no product rule."""
    tree = _parse_owned_file(root)
    if tree is None:
        return frozenset()
    value = _assignment_value(tree, "NON_RULES")
    if isinstance(value, ast.Call):
        func = value.func
        if not (
            isinstance(func, ast.Name)
            and func.id == "frozenset"
            and len(value.args) == 1
            and not value.keywords
        ):
            return frozenset()
        value = value.args[0]
    if not isinstance(value, ast.Set):
        return frozenset()
    return frozenset(
        el.value
        for el in value.elts
        if isinstance(el, ast.Constant) and isinstance(el.value, str)
    )


def load_phase_plan(root: Path) -> list[dict]:
    """The phases of ``phase-plan.json``, in file order."""
    path = root / PHASE_PLAN_REL
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    phases = data.get("phases") if isinstance(data, dict) else None
    if not isinstance(phases, list):
        return []
    return [phase for phase in phases if isinstance(phase, dict)]


def load_planted(root: Path) -> dict[str, tuple[str, ...]]:
    """Told key -> catalogue row ids that prove it, sorted per key.

    The proven key is ``expect.told.check`` (+ optional ``aspect``) or, when
    ``told`` is absent, ``expect.unmeasured``; a row's ``checks`` field is the
    grade scope and is never the proven key.
    """
    catalogue = root / CATALOGUE_DIR_REL
    if not catalogue.is_dir():
        return {}
    accumulated: dict[str, set[str]] = {}
    for path in sorted(catalogue.glob("*.json"), key=lambda p: p.name):
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_id = row.get("id")
            if not isinstance(row_id, str) or not row_id:
                continue
            expect = row.get("expect")
            if not isinstance(expect, dict):
                continue
            told = expect.get("told")
            if not isinstance(told, dict):
                told = expect.get("unmeasured")
            if not isinstance(told, dict):
                continue
            check = told.get("check")
            if not isinstance(check, str) or not check:
                continue
            aspect = told.get("aspect")
            key = f"{check}.{aspect}" if aspect else check
            accumulated.setdefault(key, set()).add(row_id)
    return {key: tuple(sorted(accumulated[key])) for key in sorted(accumulated)}


def load_needs(root: Path) -> dict[str, tuple[str, ...]]:
    """Check token -> the tokens its ``[needs: ...]`` markers wait on."""
    needs: dict[str, set[str]] = {}
    for rel_dir in SPEC_GLOB_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.ts")):
            if not path.is_file():
                continue
            current: str | None = None
            for line in path.read_text(encoding="utf-8").splitlines():
                title = _TITLE_RE.search(line)
                if title:
                    current = title.group(1)
                if current is None:
                    continue
                for payload in _NEEDS_RE.findall(line):
                    tokens = payload.split()
                    if tokens:
                        needs.setdefault(current, set()).update(tokens)
    return {token: tuple(sorted(needs[token])) for token in sorted(needs)}

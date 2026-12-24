"""Read-only, deterministic loaders for the grader's config files."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

CHECKS_REL = "grader/checks.json"
FEEDBACK_REL = "grader/feedback.json"
VOICES_REL = "grader/voices.json"
LIMITS_REL = "grader/pieces/limits.ts"


@dataclass(frozen=True)
class Check:
    id: str
    name: str
    what: str
    how: str
    looks: str  # "code" or "page"


@dataclass(frozen=True)
class Stage:
    number: int
    name: str
    checks: tuple[str, ...]


@dataclass(frozen=True)
class Limit:
    key: str  # "P111.thickness"
    n: object  # int | float | list | str
    spec: str  # "01-board-and-side-panel.md"
    sentence: str
    line: int  # 1-based line in limits.ts


@dataclass(frozen=True)
class ToldLine:
    first: str
    repeat: str


def _read_json(root: Path, rel: str) -> dict:
    path = root / rel
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_checks(root: Path) -> dict[str, Check]:
    data = _read_json(root, CHECKS_REL)
    out: dict[str, Check] = {}
    for cid, entry in data.get("checks", {}).items():
        out[cid] = Check(
            id=cid,
            name=entry["name"],
            what=entry["what"],
            how=entry["how"],
            looks=entry["looks"],
        )
    return out


def load_stages(root: Path) -> list[Stage]:
    data = _read_json(root, CHECKS_REL)
    stages = [
        Stage(
            number=int(entry["stage"]),
            name=entry["name"],
            checks=tuple(entry["checks"]),
        )
        for entry in data.get("stages", [])
    ]
    stages.sort(key=lambda s: s.number)
    return stages


def load_setup_keys(root: Path) -> tuple[str, ...]:
    data = _read_json(root, CHECKS_REL)
    return tuple(entry["key"] for entry in data.get("setup", []))


def load_voices_team(root: Path) -> frozenset[str]:
    data = _read_json(root, VOICES_REL)
    return frozenset(data.get("team", []))


def load_feedback(root: Path) -> dict[str, ToldLine]:
    data = _read_json(root, FEEDBACK_REL)
    out: dict[str, ToldLine] = {}
    for key, entry in data.get("gates", {}).items():
        out[key] = ToldLine(first=entry["first"], repeat=entry["repeat"])
    return out


_CONST_RE = re.compile(r"^\s*export\s+const\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(\d+)\s*;")
_ENTRY_RE = re.compile(
    r'^\s*"([^"]+)":\s*\{\s*n:\s*(.*?),\s*spec:\s*"([^"]*)",\s*sentence:\s*(.*)$'
)
_NUMBER_RE = re.compile(r"^-?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _parse_n(raw: str, constants: dict[str, int]) -> object:
    text = raw.strip()
    if text in constants:
        return constants[text]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [float(part.strip()) for part in inner.split(",")]
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    if _NUMBER_RE.match(text):
        value = float(text)
        return int(value) if value.is_integer() else value
    return text


def load_limits(root: Path) -> dict[str, Limit]:
    path = root / LIMITS_REL
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    constants: dict[str, int] = {}
    for line in lines:
        m = _CONST_RE.match(line)
        if m:
            constants[m.group(1)] = int(m.group(2))
    out: dict[str, Limit] = {}
    for lineno, line in enumerate(lines, start=1):
        m = _ENTRY_RE.match(line)
        if not m:
            continue
        key, n_raw, spec, remainder = m.groups()
        remainder = remainder.strip()
        if remainder.endswith(","):
            remainder = remainder[:-1].rstrip()
        if remainder.endswith("}"):
            remainder = remainder[:-1].rstrip()
        if remainder.startswith('"') and remainder.endswith('"'):
            sentence = remainder[1:-1].replace('\\"', '"')
        else:
            sentence = remainder
        out[key] = Limit(
            key=key,
            n=_parse_n(n_raw, constants),
            spec=spec,
            sentence=sentence,
            line=lineno,
        )
    return out


def json_key_line(root: Path, rel: str, key: str) -> int | None:
    path = root / rel
    if not path.is_file():
        return None
    pattern = re.compile(r'^\s*"' + re.escape(key) + r'":')
    text = path.read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if pattern.match(line):
            return lineno
    return None

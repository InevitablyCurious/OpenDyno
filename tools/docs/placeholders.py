"""List open placeholders in the docs pages and reject broken ones."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REQUIRED_FIELDS = ("Waits for", "Must contain", "Get it from", "Done when", "Then")

_BLOCKQUOTE_RE = re.compile(r"^\s*>")
_HEADER_RE = re.compile(r"^\s*>\s*\*\*PLACEHOLDER:\s*([^,]*),\s*(.*?)\*\*\s*$")
_FIELD_RE = re.compile(r"^\s*>\s*\*\*([A-Za-z ]+?):\*\*\s*(.*)$")


@dataclass(frozen=True)
class Placeholder:
    number: str  # token before the comma, e.g. "decisions-01"
    title: str  # text after the comma
    page: str  # path relative to the scanned docs dir, e.g. "backgammon/decisions.md"
    waits_for: str
    must_contain: str
    get_it_from: str
    done_when: str
    then: str


class PlaceholderError(Exception):
    """Raised on a missing required field or a repeated placeholder number."""


def _parse_block(lines: list[str], page: str) -> Placeholder | None:
    """Parse one blockquote run; return a Placeholder only if its first line is a header."""
    header = _HEADER_RE.match(lines[0])
    if header is None:
        return None
    number = header.group(1).strip()
    title = header.group(2).strip()
    fields: dict[str, str] = {}
    for line in lines[1:]:
        match = _FIELD_RE.match(line)
        if match is None:
            continue
        name = match.group(1)
        if name in REQUIRED_FIELDS:
            fields[name] = match.group(2).strip()
    for field in REQUIRED_FIELDS:
        if field not in fields:
            raise PlaceholderError(
                f"{page}: placeholder '{number}' is missing field '{field}'"
            )
    return Placeholder(
        number=number,
        title=title,
        page=page,
        waits_for=fields["Waits for"],
        must_contain=fields["Must contain"],
        get_it_from=fields["Get it from"],
        done_when=fields["Done when"],
        then=fields["Then"],
    )


def scan(docs_dir: Path) -> list[Placeholder]:
    """Scan every markdown page under docs_dir and return the open placeholders."""
    found: list[Placeholder] = []
    seen: dict[str, str] = {}
    for path in sorted(docs_dir.rglob("*.md")):
        page = path.relative_to(docs_dir).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        index = 0
        while index < len(lines):
            if not _BLOCKQUOTE_RE.match(lines[index]):
                index += 1
                continue
            start = index
            while index < len(lines) and _BLOCKQUOTE_RE.match(lines[index]):
                index += 1
            placeholder = _parse_block(lines[start:index], page)
            if placeholder is None:
                continue
            if placeholder.number in seen:
                raise PlaceholderError(
                    f"duplicate placeholder number '{placeholder.number}' in {page}"
                    f" (first used in {seen[placeholder.number]})"
                )
            seen[placeholder.number] = page
            found.append(placeholder)
    return sorted(found, key=lambda placeholder: (placeholder.page, placeholder.number))


def render(placeholders: list[Placeholder]) -> str:
    """Render one line per placeholder: page, number, and what it waits for."""
    return "\n".join(
        f"{p.page} — {p.number} — waits for: {p.waits_for}" for p in placeholders
    )

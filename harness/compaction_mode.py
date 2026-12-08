"""Named compaction mode for the harness."""

from __future__ import annotations

from typing import Any

COMPACTION_MODES = ("off", "after-build", "every-idle")

# Legacy booleans keep every pre-mode caller working: the old single ``compact``
# bool meant True = compact after each build chunk, False = never.
_LEGACY_BOOL = {True: "after-build", False: "off"}


def normalize_compaction_mode(value: Any) -> str:
    if isinstance(value, bool):
        return _LEGACY_BOOL[value]
    if isinstance(value, str) and value in COMPACTION_MODES:
        return value
    raise ValueError(
        f"unknown compaction mode {value!r}: expected True, False, or one of "
        + ", ".join(repr(m) for m in COMPACTION_MODES)
    )

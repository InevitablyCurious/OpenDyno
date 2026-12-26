"""Resolution of the one compaction flag: ``BENCH_COMPACT_ABOVE``.

Process environment wins, then the repo ``.env`` (or the file ``BENCH_DOTENV``
names), then the default 70. A value present but empty RAISES — an explicitly
set blank is a mistake, never a silent fall back to the default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from harness.compaction_rule import DEFAULT_PCT, parse_compaction_line
from harness.dotenv import read_dotenv, resolve_dotenv_path

COMPACT_ABOVE_ENV = "BENCH_COMPACT_ABOVE"


@dataclass(frozen=True)
class CompactSetting:
    """The resolved compaction line and where it came from."""

    line: int | None
    source: str


def resolve_compact_above(
    *,
    env: Mapping[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = None,
) -> CompactSetting:
    """Resolve ``BENCH_COMPACT_ABOVE``: process env, then repo ``.env``, then 70."""
    env_map = os.environ if env is None else env

    if COMPACT_ABOVE_ENV in env_map:
        return CompactSetting(
            parse_compaction_line(env_map[COMPACT_ABOVE_ENV]), "environment"
        )

    env_file = resolve_dotenv_path(env=env_map, dotenv_path=dotenv_path)
    dot = read_dotenv(env_file, env=env_map)
    if COMPACT_ABOVE_ENV in dot:
        return CompactSetting(parse_compaction_line(dot[COMPACT_ABOVE_ENV]), ".env")

    return CompactSetting(DEFAULT_PCT, "default")

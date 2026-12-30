"""Resolution of the one helpers flag: ``BENCH_HELPERS``.

Process environment wins, then the repo ``.env`` (or the file ``BENCH_DOTENV``
names), then off (``None``). A value present but invalid RAISES — an explicitly
set bad value is a mistake, never a silent fall back to the default.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from harness.dotenv import read_dotenv, resolve_dotenv_path

HELPERS_ENV = "BENCH_HELPERS"

OFF = "off"
MIN_HELPERS = 1
MAX_HELPERS = 8

_BAD_HELPERS = "BENCH_HELPERS={value} is not allowed — 'off' or a whole number 1–8"


@dataclass(frozen=True)
class HelpersSetting:
    """The resolved helpers setting (None = off) and where it came from."""

    value: int | None
    source: str


def parse_helpers_setting(value: str) -> int | None:
    """Parse a PROVIDED helpers value (never ``None``: callers check unset first).

    ``"off"`` means helpers are never offered. A whole number 1–8 is how many
    helpers may work at once. Anything else — blank, zero, nine, a float, a
    boolean, ``"on"``, a percentage sign — raises ``ValueError`` naming the bad
    value.
    """
    if value == OFF:
        return None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        count = int(value)
        if MIN_HELPERS <= count <= MAX_HELPERS:
            return count
    raise ValueError(_BAD_HELPERS.format(value=value))


def resolve_helpers_setting(
    *,
    env: Mapping[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = None,
) -> HelpersSetting:
    """Resolve ``BENCH_HELPERS``: process env, then repo ``.env``, then off."""
    env_map = os.environ if env is None else env

    if HELPERS_ENV in env_map:
        return HelpersSetting(
            parse_helpers_setting(env_map[HELPERS_ENV]), "environment"
        )

    env_file = resolve_dotenv_path(env=env_map, dotenv_path=dotenv_path)
    dot = read_dotenv(env_file, env=env_map)
    if HELPERS_ENV in dot:
        return HelpersSetting(parse_helpers_setting(dot[HELPERS_ENV]), ".env")

    return HelpersSetting(None, "default")

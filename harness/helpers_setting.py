"""Resolution of the one helpers flag: ``BENCH_HELPERS``.

Process environment wins, then the repo ``.env`` (or the file ``BENCH_DOTENV``
names), then off (``None``), or :data:`SETUP_HELPERS` for a setup that brings helpers.
A value present but invalid RAISES — an explicitly set bad value is a mistake, never a
silent fall back to the default. So does ``off`` for a setup with helpers: it would
measure half of what its author built.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from harness.dotenv import read_dotenv, resolve_dotenv_path

HELPERS_ENV = "BENCH_HELPERS"

OFF = "off"
UNLIMITED: Literal["unlimited"] = "unlimited"
MIN_HELPERS = 1
MAX_HELPERS = 8

#: How many may work at once, in a run with helpers.
HelpersAtOnce = int | Literal["unlimited"]

#: The same if nobody says, for a setup that has helpers: it runs as it does without
#: OpenDyno, where only the harness can have a limit.
SETUP_HELPERS: HelpersAtOnce = UNLIMITED

_BAD_HELPERS = (
    "BENCH_HELPERS={value} is not allowed — 'off', a whole number 1–8, or 'unlimited'"
)
_SETUP_NEEDS_HELPERS = (
    "this setup has helpers, so helpers can't be off: choose how many may work at once, "
    "1 to 8 or unlimited"
)


@dataclass(frozen=True)
class HelpersSetting:
    """The resolved helpers setting (None = off) and where it came from."""

    value: HelpersAtOnce | None
    source: str


def parse_helpers_setting(value: str) -> HelpersAtOnce | None:
    """Parse a PROVIDED helpers value (never ``None``: callers check unset first).

    ``"off"`` means helpers are never offered. A whole number 1–8 is how many
    helpers may work at once, ``"unlimited"`` that nobody waits for a place.
    Anything else — blank, zero, nine, a float, a boolean, ``"on"``, a percentage
    sign — raises ``ValueError`` naming the bad value.
    """
    if value == OFF:
        return None
    if value == UNLIMITED:
        return UNLIMITED
    if isinstance(value, str) and value.isascii() and value.isdigit():
        count = int(value)
        if MIN_HELPERS <= count <= MAX_HELPERS:
            return count
    raise ValueError(_BAD_HELPERS.format(value=value))


def resolve_helpers_setting(
    *,
    env: Mapping[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = None,
    setup_has_helpers: bool = False,
) -> HelpersSetting:
    """Resolve ``BENCH_HELPERS``: process env, then repo ``.env``, then the default."""
    env_map = os.environ if env is None else env

    def said(value: str, source: str) -> HelpersSetting:
        count = parse_helpers_setting(value)
        if count is None and setup_has_helpers:
            raise ValueError(_SETUP_NEEDS_HELPERS)
        return HelpersSetting(count, source)

    if HELPERS_ENV in env_map:
        return said(env_map[HELPERS_ENV], "environment")

    env_file = resolve_dotenv_path(env=env_map, dotenv_path=dotenv_path)
    dot = read_dotenv(env_file, env=env_map)
    if HELPERS_ENV in dot:
        return said(dot[HELPERS_ENV], ".env")

    return HelpersSetting(SETUP_HELPERS if setup_has_helpers else None, "default")

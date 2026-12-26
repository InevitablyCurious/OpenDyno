"""The ONE dotenv reader for bench configuration.

Every resolver that reads a dotenv file (``harness/spend_key.py`` and
``harness/compact_setting.py``) goes through this module, so parsing, expansion
and ``BENCH_DOTENV`` path resolution have exactly one implementation.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DOTENV_PATH = _REPO_ROOT / ".env"
DOTENV_ENV_VAR = "BENCH_DOTENV"

_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def _expand(value: str, seen: Mapping[str, str], env: Mapping[str, str]) -> str:
    def repl(m: "re.Match[str]") -> str:
        name = m.group(1) or m.group(2)
        return seen.get(name, env.get(name, ""))

    return _VAR_RE.sub(repl, value)


def read_dotenv(path: Path, *, env: Mapping[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        value = _expand(value, values, env)
        values.setdefault(key, value)
    return values


def resolve_dotenv_path(
    *, dotenv_path: str | os.PathLike[str] | None = None, env: Mapping[str, str]
) -> Path:
    candidate = dotenv_path if dotenv_path is not None else env.get(DOTENV_ENV_VAR)
    if candidate is None:
        return DEFAULT_DOTENV_PATH
    return Path(candidate).expanduser()

"""The key a model's endpoint wants, looked up by its NAME.

The environment first, then ``.env``: the same two places, in the same order, as
``control/providers.mjs``, so the board never says "key set" for a run that can't
find it. The key itself is never logged and never part of an error.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from harness.dotenv import read_dotenv, resolve_dotenv_path

#: What the worker container calls the key, whoever's key it is.
WORKER_KEY_ENV = "BENCH_MODEL_API_KEY"
#: Sent when an endpoint needs no key: some servers want the header all the same.
NO_KEY = "no-key"


class ModelKeyError(RuntimeError):
    """The named key is nowhere to be found."""


def resolve_model_key(
    name: str | None,
    *,
    env: Mapping[str, str] | None = None,
    dotenv_path: str | os.PathLike[str] | None = None,
) -> str:
    if name is None:
        return NO_KEY
    env_map = os.environ if env is None else env
    from_env = str(env_map.get(name, "")).strip()
    if from_env:
        return from_env
    path = resolve_dotenv_path(env=env_map, dotenv_path=dotenv_path)
    from_file = read_dotenv(path, env=env_map).get(name, "").strip()
    if from_file:
        return from_file
    raise ModelKeyError(
        f"{name} is not set: put it into {path}, or type it in on the start screen"
    )

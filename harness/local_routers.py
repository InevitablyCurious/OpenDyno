"""Model services of one's own, beside the pinned cloud router.

A service that speaks the OpenAI chat API can be measured without touching the
code: describe it in ``config/routers.local.json`` (git-ignored: whose service it
is and where it lives is nobody else's business), one entry per router id, in
opencode's own provider format::

    {
      "myrouter": {
        "label": "My service",
        "base_url": "https://models.example.com/v1",
        "env_var": "MYROUTER_API_KEY",
        "models": {
          "vendor/model": {"id": "name-on-the-wire", "name": "Shown name",
                           "tool_call": true, "limit": {"context": 262144, "output": 32768}}
        }
      }
    }

The key goes in ``config/cloud.env`` under ``env_var``, or in the environment.
``control/routers.mjs`` reads the same file, so the board offers what the harness
accepts. No file: the pinned router alone, exactly as before.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from harness.rosters import CLOUD_ORCAROUTER_PROVIDER, DEFAULT_CLOUD_ROUTER
from harness.spend_key import CLOUD_API_KEY_ENV

LOCAL_ROUTERS_FILE_ENV = "BENCH_ROUTERS_FILE"
_DEFAULT_FILE = Path(__file__).resolve().parents[1] / "config" / "routers.local.json"
_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


class LocalRouterError(ValueError):
    """The file is there and can't be used: said at once, never skipped."""


def _read(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    path = Path(env.get(LOCAL_ROUTERS_FILE_ENV, "").strip() or _DEFAULT_FILE)
    if not path.is_file():
        return {}
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise LocalRouterError(f"{path} is not JSON: {exc}") from exc
    for rid, r in found.items():
        url = urlsplit(str(r.get("base_url", "")))
        if not _ID.match(rid) or rid in (DEFAULT_CLOUD_ROUTER, "local-llm-proxy"):
            raise LocalRouterError(f"{path}: {rid!r} can't be a router id")
        if (
            url.scheme != "https"
            or not url.hostname
            or url.path.rstrip("/") != "/v1"
            or url.username
        ):
            raise LocalRouterError(
                f"{path}: {rid}'s base_url must be https://<host>/v1 (the worker's "
                "egress sidecar carries that path and nothing else)"
            )
        if not _ENV_NAME.match(str(r.get("env_var", ""))):
            raise LocalRouterError(f"{path}: {rid} names no env_var for its key")
        for key, m in (r.get("models") or {}).items():
            limit = m.get("limit") or {}
            if key.count("/") != 1 or not all(
                isinstance(limit.get(k), int) and limit[k] > 0
                for k in ("context", "output")
            ):
                raise LocalRouterError(
                    f"{path}: {rid}'s model {key!r} needs a vendor/model key and a "
                    "limit with context and output"
                )
    return found


def router_ids(env: Mapping[str, str] | None = None) -> list[str]:
    return [DEFAULT_CLOUD_ROUTER, *_read(env)]


def cloud_provider(router: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The opencode provider block of a router: the pinned one, or one's own."""
    if router == DEFAULT_CLOUD_ROUTER:
        return CLOUD_ORCAROUTER_PROVIDER
    found = _read(env).get(router)
    if found is None:
        raise LocalRouterError(
            f"no router {router!r}; known: {', '.join(router_ids(env))}"
        )
    return {
        "npm": "@ai-sdk/openai-compatible",
        "name": found.get("label") or router,
        "options": {
            **CLOUD_ORCAROUTER_PROVIDER["options"],
            "baseURL": found["base_url"],
            "apiKey": f"{{env:{found['env_var']}}}",
        },
        "models": found.get("models") or {},
    }


# A cell that runs had its slug checked at launch (``cloud_provider``). Past that
# point a first part that is not one's own router is the pinned one's.


def provider_of(router: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The provider block a running cell's worker gets."""
    return cloud_provider(router if router in _read(env) else DEFAULT_CLOUD_ROUTER, env)


def router_key_env(router: str, env: Mapping[str, str] | None = None) -> str:
    """The name of the variable that holds the router's key."""
    found = _read(env).get(router)
    return str(found["env_var"]) if found else CLOUD_API_KEY_ENV


def router_origin(router: str, env: Mapping[str, str] | None = None) -> str:
    """Where the sidecar forwards the cloud port, or "" for the pinned upstream."""
    found = _read(env).get(router)
    if not found:
        return ""
    url = urlsplit(found["base_url"])
    return f"{url.scheme}://{url.netloc}"

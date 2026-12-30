"""Isolated Pi 1.12.0 configuration, home builder and version check.

Everything here is confined to a fresh temp root: an isolated ``HOME``, an
isolated ``PI_CODING_AGENT_DIR`` (models.json, settings.json, sessions and the
stripped agent files), a workdir and a temp dir. No private path, model name or
key lives in this module; the pretend model's base URL is the only input.

The ``pi`` wrapper on PATH resolves its program through ``$HOME/.pi/pi-coding-agent``
so the isolated home gets a symlink to the installed package directory (never to
the operator's ``~/.pi/agent`` config or sessions). The wrapper also passes
``-e "$HOME/.pi/subagent-ext/index.ts"``, so the isolated home carries a no-op
extension at that path (the real operator extension would conflict with the
repo extension or be missing in an isolated home). A missing or wrong-version
``pi`` is a loud failure.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for _entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from harness.adapters.pi_harness import (
    EXTENSION_DIR,
    PiBinaryMissing,
    resolve_pi_binary,
)

EXPECTED_VERSION = "1.12.0"
PROVIDER_ID = "pretend"
MODEL_ID = "testmodel"
MODEL = f"{PROVIDER_ID}/{MODEL_ID}"
CONTEXT_WINDOW = 262144
OUTPUT_LIMIT = 32000
RETRY_MAX = 2
HELLO_TEXT = "hello from the conformance workdir\n"

# A tiny extension that registers no tool: the row-12 "helpers off" serve.
NOOP_EXTENSION_TS = "export default function () {}\n"


class PiConfigError(RuntimeError):
    """The isolated Pi configuration or the installed binary is unusable."""


def build_models_config(
    base_url: str,
    *,
    helper_model_id: str | None = None,
    helper_window: int | None = None,
) -> dict[str, Any]:
    """The models.json pointing the ``pretend`` provider at the pretend server.

    ``compat.sendSessionAffinityHeaders`` makes Pi send its own session id as
    ``x-session-id`` (the pretend model routes the lead by it; helpers still
    route by their ``[H<N>]`` marker in the first user message).

    When ``helper_model_id`` is set (row 34) the same provider also declares
    that second model with ``helper_window`` as its context window; a helper
    agent file names it as ``PROVIDER_ID/helper_model_id``.
    """
    if helper_model_id is not None and helper_window is None:
        raise ValueError("helper_window is required when helper_model_id is set")
    models: list[dict[str, Any]] = [
        {
            "id": MODEL_ID,
            "contextWindow": CONTEXT_WINDOW,
            "maxTokens": OUTPUT_LIMIT,
        }
    ]
    if helper_model_id is not None:
        models.append(
            {
                "id": helper_model_id,
                "contextWindow": helper_window,
                "maxTokens": OUTPUT_LIMIT,
            }
        )
    return {
        "providers": {
            PROVIDER_ID: {
                "baseUrl": f"{base_url.rstrip('/')}/v1",
                "api": "openai-completions",
                "apiKey": "pretend",
                "compat": {
                    "sendSessionAffinityHeaders": True,
                    "sessionAffinityFormat": "openrouter",
                },
                "models": models,
            }
        }
    }


def build_settings_config() -> dict[str, Any]:
    """Pi settings for the conformance runs: two automatic retries, nothing else."""
    return {"retry": {"maxRetries": RETRY_MAX}}


def installed_package_dir() -> Path | None:
    """The operator's installed Pi package (program only, never its agent dir)."""
    candidate = Path.home() / ".pi" / "pi-coding-agent"
    return candidate if candidate.is_dir() else None


class PiHome:
    """One isolated HOME + PI_CODING_AGENT_DIR + workdir under the temp root."""

    def __init__(
        self,
        root: Path,
        base_url: str,
        *,
        helper_model_id: str | None = None,
        helper_window: int | None = None,
    ) -> None:
        self.root = Path(root)
        self.base_url = base_url
        self.helper_model_id = helper_model_id
        self.helper_window = helper_window
        self.home = self.root / "home"
        self.agent_dir = self.root / "pi"
        self.workdir = self.root / "workdir"
        self.tmp = self.root / "tmp"

    def prepare(self) -> None:
        for directory in (self.home, self.agent_dir, self.workdir, self.tmp):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        home_pi = self.home / ".pi"
        home_pi.mkdir(exist_ok=True, mode=0o700)
        link = home_pi / "pi-coding-agent"
        package = installed_package_dir()
        if package is not None and not link.exists():
            link.symlink_to(package)
        # The user-local pi wrapper passes -e "$HOME/.pi/subagent-ext/index.ts";
        # in an isolated home that path must exist (a no-op) or Pi aborts.
        wrapper_ext = home_pi / "subagent-ext"
        wrapper_ext.mkdir(exist_ok=True, mode=0o700)
        wrapper_ext.joinpath("index.ts").write_text(NOOP_EXTENSION_TS, encoding="utf-8")
        self.agent_dir.joinpath("models.json").write_text(
            json.dumps(
                build_models_config(
                    self.base_url,
                    helper_model_id=self.helper_model_id,
                    helper_window=self.helper_window,
                ),
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        self.agent_dir.joinpath("settings.json").write_text(
            json.dumps(build_settings_config(), indent=2) + "\n",
            encoding="utf-8",
        )
        self.workdir.joinpath("hello.txt").write_text(HELLO_TEXT, encoding="utf-8")

    def env(self) -> dict[str, str]:
        """The isolated environment handed to every Pi process."""
        return {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "PI_CODING_AGENT_DIR": str(self.agent_dir),
            "PI_OFFLINE": "1",
            "TMPDIR": str(self.tmp),
        }


def build_noop_extension(root: Path) -> Path:
    """Write a no-tool extension (plus the agent files PiProcessTransport installs)."""
    extension_dir = Path(root) / "noop-extension"
    agents_dir = extension_dir / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    index = extension_dir / "index.ts"
    index.write_text(NOOP_EXTENSION_TS, encoding="utf-8")
    sources = sorted((EXTENSION_DIR / "agents").glob("*.md"))
    if not sources:
        raise PiConfigError(
            f"no Pi agent files to copy from {EXTENSION_DIR / 'agents'}"
        )
    for source in sources:
        shutil.copyfile(source, agents_dir / source.name)
    return index


def check_pi_version(home: PiHome, expected: str = EXPECTED_VERSION) -> tuple[str, str]:
    """Resolve ``pi`` on PATH inside the isolated env and require ``--version``.

    Returns ``(binary, version)``. A missing binary or a different version raises
    :class:`SystemExit` loudly; there is no silent fallback.
    """
    env = home.env()
    try:
        binary = resolve_pi_binary(env, "pi")
    except PiBinaryMissing as exc:
        raise SystemExit(f"Pi binary missing: {exc}") from exc
    try:
        done = subprocess.run(
            [binary, "--version"],
            cwd=str(home.workdir),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"could not run pi --version ({binary}): {exc}") from exc
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    if done.returncode != 0 or not lines:
        detail = (done.stderr or done.stdout or "").strip()
        raise SystemExit(
            f"pi --version failed ({binary}, rc={done.returncode}): {detail}"
        )
    version = lines[0]
    if version != expected:
        raise SystemExit(
            f"expected Pi {expected}, binary reports {version!r} ({binary})"
        )
    return binary, version


__all__ = [
    "CONTEXT_WINDOW",
    "EXPECTED_VERSION",
    "HELLO_TEXT",
    "MODEL",
    "MODEL_ID",
    "OUTPUT_LIMIT",
    "PROVIDER_ID",
    "RETRY_MAX",
    "PiConfigError",
    "PiHome",
    "build_models_config",
    "build_noop_extension",
    "build_settings_config",
    "check_pi_version",
]

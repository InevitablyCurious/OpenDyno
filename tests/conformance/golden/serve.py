"""Isolated opencode 2.7.0 configuration, state dirs and ``serve`` process.

Host helper for the golden capture rig: it starts the host opencode 2.7.0
binary (default ``<repo>/.attach-client/opencode``; ``OPENCODE_BIN_PATH``
overrides it) as an isolated ``opencode serve`` child.

Everything here is confined to a fresh temp root: XDG dirs, HOME, the project
workdir, the opencode config, and the child process's log all live under it.
Nothing touches the control plane, the board, the proxies, oMLX, containers or
``runs/``.

opencode 2.7.0 requires HTTP Basic auth (user ``opencode``, password from
``OPENCODE_SERVER_PASSWORD``) on every door, and answers API routes under
``/api/*`` with ``{"data": ...}`` wrappers.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENCODE_BIN = REPO_ROOT / ".attach-client" / "opencode"

MODEL = "local-llm-proxy/testmodel"
PROVIDER_ID = "local-llm-proxy"
MODEL_ID = "testmodel"
CONTEXT_WINDOW = 262144
OUTPUT_LIMIT = 32000
PRETEND_API_KEY_ENV = "PRETEND_API_KEY"
PRETEND_API_KEY = "pretend-conformance-key"
SERVE_PASSWORD_ENV = "OPENCODE_SERVER_PASSWORD"


def resolved_binary() -> Path:
    """The opencode binary to execute: ``OPENCODE_BIN_PATH`` if set, else the default."""
    override = os.environ.get("OPENCODE_BIN_PATH")
    if override:
        return Path(override).expanduser()
    return OPENCODE_BIN


def build_opencode_config(
    base_url: str,
    *,
    task_permission: str = "allow",
    helper_model_id: str | None = None,
    helper_window: int | None = None,
) -> dict[str, Any]:
    """The opencode 2.7.0 config pointing ``local-llm-proxy`` at the pretend server.

    The shape verified on the 2.7.0 binary: top-level ``$schema``, ``model``,
    ``permission`` and an ``@ai-sdk/openai-compatible`` provider block with
    ``options.baseURL`` + ``options.apiKey`` and a model ``limit`` with
    ``tool_call: true`` (2.7.0 requires the ``capabilities``/``tool_call`` flag
    for the shell/edit tools to appear). 2.7.0 still accepts the legacy
    ``provider`` key with this shape; the newer ``providers`` list is
    unnecessary for a single OpenAI-compatible pretend model.

    ``task_permission`` gates the helper tool: ``"deny"`` removes it, ``"ask"``
    holds each helper in opencode's permission queue, and ``"allow"`` keeps the
    default. No fixed provider ``headers`` block is set: opencode 2.7.0 sends
    each session's own ``x-session-id`` automatically, and the pretend model's
    ``[H<N>]`` marker is the fallback when a client does not.

    When ``helper_model_id`` is set the provider also declares that second model
    with ``helper_window`` as its context limit, and the ``general`` agent (the
    ``subagent_type`` helpers are started with) uses ``PROVIDER_ID/helper_model_id``
    while the lead keeps the top-level ``model``. The config schema puts a
    per-agent model at ``agent.<name>.model`` as a ``provider/model`` string;
    its subagent tool then runs the helper on that model.
    """
    if helper_model_id is not None and helper_window is None:
        raise ValueError("helper_window is required when helper_model_id is set")
    permission: dict[str, str] = {"*": "allow"}
    if task_permission == "deny":
        permission["subagent"] = "deny"
    elif task_permission == "ask":
        permission["subagent"] = "ask"
    models: dict[str, Any] = {
        MODEL_ID: {
            "name": MODEL_ID,
            "tool_call": True,
            "limit": {
                "context": CONTEXT_WINDOW,
                "output": OUTPUT_LIMIT,
            },
        }
    }
    if helper_model_id is not None:
        models[helper_model_id] = {
            "name": helper_model_id,
            "tool_call": True,
            "limit": {
                "context": helper_window,
                "output": OUTPUT_LIMIT,
            },
        }
    config: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "model": MODEL,
        "provider": {
            PROVIDER_ID: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Pretend",
                "options": {
                    "baseURL": f"{base_url.rstrip('/')}/v1",
                    "apiKey": f"{{env:{PRETEND_API_KEY_ENV}}}",
                },
                "models": models,
            }
        },
        "permission": permission,
        # opencode 2.7.0 prepares its own compaction in the background by
        # default; the production worker config disables that pass so the
        # harness drives compaction itself (worker_config.py
        # ``compaction.background = False``). Auto-compaction stays on.
        "compaction": {"background": False},
    }
    if helper_model_id is not None:
        config["agent"] = {"general": {"model": f"{PROVIDER_ID}/{helper_model_id}"}}
    return config


def _basic_auth(password: str) -> str:
    token = base64.b64encode(f"opencode:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


class OpencodeServeProcess:
    """One isolated ``opencode serve`` child process (2.7.0, password-protected)."""

    def __init__(
        self,
        root: Path,
        pretend_base_url: str,
        *,
        task_permission: str = "allow",
        helper_model_id: str | None = None,
        helper_window: int | None = None,
    ) -> None:
        self.root = Path(root)
        self.pretend_base_url = pretend_base_url
        self.task_permission = task_permission
        self.helper_model_id = helper_model_id
        self.helper_window = helper_window
        self.workdir = self.root / "workdir"
        self.config_path = self.workdir / "opencode.json"
        self.log_path = self.root / "opencode-serve.log"
        self.port = 0
        self.password = secrets.token_urlsafe(24)
        self.proc: subprocess.Popen[bytes] | None = None
        self._log_file: Any = None
        self.serve_url = ""

    def prepare(self) -> None:
        from harness.free_port import allocate_free_host_port

        for sub in (
            "xdg-config",
            "xdg-data",
            "xdg-cache",
            "xdg-state",
            "home",
            "tmp",
            "workdir",
        ):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        # opencode auto-installs its plugin package from npm into every
        # directory its ConfigPaths.directories() returns (always including
        # $XDG_CONFIG_HOME/opencode) the first time it loads config: a detached
        # package install writes package.json + node_modules and balloons memory
        # until serve readiness times out. No config key or env flag turns it off
        # (``plugin: []`` and ``OPENCODE_PURE=1`` were tested and still fetch);
        # its Npm.install skips any directory it cannot write, so keep the
        # isolated config dir read-only.
        isolated_config_dir = self.root / "xdg-config" / "opencode"
        isolated_config_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(isolated_config_dir, 0o555)
        self.config_path.write_text(
            json.dumps(
                build_opencode_config(
                    self.pretend_base_url,
                    task_permission=self.task_permission,
                    helper_model_id=self.helper_model_id,
                    helper_window=self.helper_window,
                ),
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        # A tiny file the pretend model's scripted ``read`` tool call can read.
        (self.workdir / "hello.txt").write_text(
            "hello from the conformance workdir\n", encoding="utf-8"
        )
        self.port = allocate_free_host_port()

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "HOME": str(self.root / "home"),
                "XDG_CONFIG_HOME": str(self.root / "xdg-config"),
                "XDG_DATA_HOME": str(self.root / "xdg-data"),
                "XDG_CACHE_HOME": str(self.root / "xdg-cache"),
                "XDG_STATE_HOME": str(self.root / "xdg-state"),
                "TMPDIR": str(self.root / "tmp"),
                "OPENCODE_CONFIG": str(self.config_path),
                SERVE_PASSWORD_ENV: self.password,
                PRETEND_API_KEY_ENV: PRETEND_API_KEY,
            }
        )
        # Never inherit a config override from the operator's shell.
        env.pop("OPENCODE_CONFIG_CONTENT", None)
        return env

    @property
    def binary(self) -> Path:
        path = resolved_binary()
        if not path.is_file():
            raise RuntimeError(
                f"opencode binary not found at {path}; install it with "
                "scripts/install_attach_client.py (<repo>/.attach-client/opencode) "
                "or set OPENCODE_BIN_PATH to point at one"
            )
        return path

    def _ready(self) -> tuple[bool, str]:
        request = urllib.request.Request(
            f"{self.serve_url}/api/session",
            headers={
                "Authorization": _basic_auth(self.password),
                "Content-Type": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=1.0) as resp:
                if int(resp.status) != 200:
                    return False, f"status {resp.status}"
                json.loads(resp.read().decode("utf-8"))
            return True, ""
        except (OSError, ValueError, urllib.error.URLError) as exc:
            return False, str(exc)

    def start(self, *, ready_timeout_s: float = 40.0) -> str:
        self.prepare()
        self.serve_url = f"http://127.0.0.1:{self.port}"
        cmd = [
            str(self.binary),
            "serve",
            "--hostname",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--print-logs",
            "--log-level",
            "warn",
        ]
        # Kept open for the child's lifetime; closed in stop().
        self._log_file = open(self.log_path, "wb")  # noqa: SIM115
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(self.workdir),
            env=self.env(),
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + ready_timeout_s
        last_error = "no attempt yet"
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"opencode serve exited early rc={self.proc.returncode}: "
                    f"{self.log_tail()}"
                )
            ready, error = self._ready()
            if ready:
                return self.serve_url
            last_error = error
            time.sleep(0.2)
        raise RuntimeError(
            f"opencode serve did not become ready in {ready_timeout_s}s "
            f"({last_error}); log: {self.log_tail()}"
        )

    def log_tail(self, limit: int = 4000) -> str:
        try:
            data = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return data[-limit:]

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

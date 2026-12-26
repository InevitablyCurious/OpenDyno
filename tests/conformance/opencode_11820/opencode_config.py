"""Isolated opencode 1.18.20 configuration, state dirs and ``serve`` process.

Everything here is confined to a fresh temp root: XDG dirs, HOME, the project
workdir, the opencode config, and the child process's log all live under it.
Nothing touches the control plane, the board, the proxies, oMLX, containers or
``runs/``.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENCODE_BIN = (
    REPO_ROOT
    / ".attach-client"
    / "node_modules"
    / "opencode-darwin-arm64"
    / "bin"
    / "opencode"
)
SERVER_ENTRY = (
    REPO_ROOT
    / ".attach-client"
    / "node_modules"
    / "opencode-ai"
    / "bin"
    / "opencode.exe"
)

MODEL = "pretend/testmodel"
PROVIDER_ID = "pretend"
MODEL_ID = "testmodel"
CONTEXT_WINDOW = 262144
OUTPUT_LIMIT = 32000
PRETEND_API_KEY_ENV = "PRETEND_API_KEY"
PRETEND_API_KEY = "pretend-conformance-key"


def build_opencode_config(base_url: str) -> dict[str, Any]:
    """The opencode config pointing the ``pretend`` provider at the local server.

    Matches the shape ``build_worker_opencode_config`` writes for a non
    ``local-llm-proxy`` provider (cloud branch): top-level ``$schema``,
    ``model`` and an ``@ai-sdk/openai-compatible`` provider block with
    ``options.baseURL`` + ``options.apiKey`` and a model ``limit``.
    """
    return {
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
                "models": {
                    MODEL_ID: {
                        "name": MODEL_ID,
                        "limit": {
                            "context": CONTEXT_WINDOW,
                            "output": OUTPUT_LIMIT,
                        },
                    }
                },
            }
        },
        "permission": {"*": "allow"},
    }


def build_routers_file_data() -> dict[str, Any]:
    """The runner-process ``BENCH_ROUTERS_FILE`` that lets harness.model_limits
    resolve ``pretend/testmodel``'s context/output limits without editing harness.

    ``harness/local_routers.py`` validates ``base_url`` as ``https://<host>/v1``
    and each model key as ``vendor/model``; this file is read only by the
    runner's own ``model_limits``/``context_limit_tokens`` calls — opencode
    itself gets its baseURL from :func:`build_opencode_config`.
    """
    return {
        PROVIDER_ID: {
            "label": "Pretend",
            "base_url": "https://127.0.0.1/v1",
            "env_var": PRETEND_API_KEY_ENV,
            "models": {
                MODEL: {
                    "name": MODEL_ID,
                    "limit": {
                        "context": CONTEXT_WINDOW,
                        "output": OUTPUT_LIMIT,
                    },
                }
            },
        }
    }


class OpencodeServeProcess:
    """One isolated ``opencode serve`` child process."""

    def __init__(self, root: Path, pretend_base_url: str) -> None:
        self.root = Path(root)
        self.pretend_base_url = pretend_base_url
        self.workdir = self.root / "workdir"
        self.config_path = self.workdir / "opencode.json"
        self.routers_path = self.root / "routers.local.json"
        self.log_path = self.root / "opencode-serve.log"
        self.port = 0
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
        self.config_path.write_text(
            json.dumps(build_opencode_config(self.pretend_base_url), indent=2) + "\n",
            encoding="utf-8",
        )
        self.routers_path.write_text(
            json.dumps(build_routers_file_data(), indent=2) + "\n", encoding="utf-8"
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
                PRETEND_API_KEY_ENV: PRETEND_API_KEY,
                "BENCH_ROUTERS_FILE": str(self.routers_path),
            }
        )
        # Never inherit a config override from the operator's shell.
        env.pop("OPENCODE_CONFIG_CONTENT", None)
        return env

    @property
    def binary(self) -> Path:
        if OPENCODE_BIN.is_file():
            return OPENCODE_BIN
        return SERVER_ENTRY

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
            "WARN",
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
            try:
                with urllib.request.urlopen(
                    f"{self.serve_url}/global/health", timeout=1.0
                ) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                if isinstance(payload, dict) and payload.get("healthy"):
                    return self.serve_url
                last_error = f"unhealthy payload {payload!r}"
            except (OSError, ValueError, urllib.error.URLError) as exc:
                last_error = str(exc)
            time.sleep(0.2)
        raise RuntimeError(
            f"opencode serve did not become healthy in {ready_timeout_s}s "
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

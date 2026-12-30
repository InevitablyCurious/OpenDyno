"""The compaction reader's ``--json`` also reports the harness statement + verdict.

The control plane never re-implements ``BENCH_COMPACT_ABOVE`` or the capability
rule: it parses this one object and renders/refuses from it. These tests pin the
harness block and the refusal/warning wiring on the reader itself.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from harness.harness_contract import SELF_UNREPORTED, HarnessStatement
from harness.worker_image import pinned_opencode_version

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bench_compact_setting.py"
DOCKERFILE_DIR = REPO / "images" / "worker"
MODEL = "local-llm-proxy/model"
CONTEXT = 262_144
OUTPUT = 32_768
# opencode 2.7.0 compacts by itself at 85% of the context window.
SELF_LINE = math.ceil(CONTEXT * 0.85)


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("bench_compact_setting", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def _model_proxy() -> Iterator[str]:
    """The model proxy's list, with one model in it: where the reader finds the window."""
    row = {
        "id": "model",
        "name": "Test Model",
        "purpose": "test-bench",
        "context_length": CONTEXT,
        "max_output_tokens": OUTPUT,
    }
    body = json.dumps({"object": "list", "data": [row]}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run_reader(*, compact: str, model: str = MODEL) -> dict[str, Any]:
    with _model_proxy() as url:
        env = os.environ.copy()
        env["BENCH_CONTROL_PROXY_URL"] = url
        env["BENCH_PROXY_PURPOSE"] = "test-bench"
        env["BENCH_COMPACT_ABOVE"] = compact
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--json", "--model", model],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_healthy_opencode_statement_is_not_blocked() -> None:
    data = _run_reader(compact="70")
    assert data["ok"] is True
    assert data["off"] is False
    assert data["pct"] == 70
    assert data["size"] == CONTEXT
    assert data["harness"] == {
        "name": "opencode",
        "version": pinned_opencode_version(DOCKERFILE_DIR),
        "reports_size": True,
        "can_compact": True,
        "self_compaction": "reported",
        "self_compacts_at": SELF_LINE,
        "helpers": "detached",
        "helpers_at_once": None,
        "helper_context": "live",
        "helper_view": "screen",
        "helper_kind": "background",
        "helper_levels": 2,
        "allowed_models": ["local-llm-proxy/model"],
    }
    assert data["blocked"] is False
    assert data["refusals"] == []
    assert data["warnings"] == []


def test_line_at_or_above_the_harness_self_line_is_refused() -> None:
    data = _run_reader(compact="88")
    assert data["blocked"] is True
    assert data["warnings"] == []
    assert [r["item"] for r in data["refusals"]] == ["self_compacts_at"]
    message = data["refusals"][0]["message"]
    assert "88% of 262144" in message
    assert f"{SELF_LINE:,}" in message


def test_rule_off_still_returns_harness_and_no_refusals() -> None:
    data = _run_reader(compact="off")
    assert data["ok"] is True
    assert data["off"] is True
    assert data["pct"] is None
    assert data["harness"]["name"] == "opencode"
    assert data["blocked"] is False
    assert data["refusals"] == []
    assert data["warnings"] == []


def test_unresolvable_model_still_returns_the_harness_block() -> None:
    data = _run_reader(compact="off", model="")
    assert data["ok"] is True
    assert data["size"] is None
    assert data["harness"]["name"] == "opencode"
    assert data["harness"]["self_compacts_at"] is None
    assert data["blocked"] is False


def test_rule_off_with_unreported_self_compaction_warns_through_the_reader() -> None:
    module = _load_script()
    stmt = HarnessStatement(
        name="opencode",
        version=pinned_opencode_version(DOCKERFILE_DIR),
        reports_size=True,
        can_compact=True,
        self_compaction=SELF_UNREPORTED,
        self_compacts_at=None,
    )
    fields = module._capability_fields(stmt, pct=None, size=CONTEXT)
    assert fields["blocked"] is False
    assert fields["refusals"] == []
    assert [w["item"] for w in fields["warnings"]] == ["self_compactions"]
    assert (
        'the "two self-compactions before one grade" stop can\'t work'
        in fields["warnings"][0]["message"]
    )
    assert fields["harness"]["self_compaction"] == "unreported"

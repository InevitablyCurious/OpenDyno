"""Setups in the real container: what has to arrive arrives, and each fault is found.

    python -m tests.conformance.setups.run_setups [row ...]     (needs Docker and the images)

Every row is the example of the page for people (``setups/examples/opencode``) with one
thing changed, checked by the check people use. A fault has to give its own line and no
other. Two rows at a time, about two minutes in all.
"""

from __future__ import annotations

import http.server
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from harness.container_images import IMAGE_PREFIX
from harness.setup import SetupError, resolve_setup
from harness.setup_check import run_check
from harness.setup_image import setup_image_name

REPO = Path(__file__).resolve().parents[3]
O = "opencode-2.7.0/"


def _server(tools: str, *, after_s: float = 0) -> str:
    """A tool server in one file: what it offers, and how long it takes to come up."""
    return f"""
const wait = new Promise((r) => setTimeout(r, {after_s * 1000}));
require("readline").createInterface({{ input: process.stdin }}).on("line", async (line) => {{
  const m = JSON.parse(line); if (m.id === undefined) return; await wait;
  const say = (result) => console.log(JSON.stringify({{ jsonrpc: "2.0", id: m.id, result }}));
  if (m.method === "initialize") say({{ protocolVersion: m.params.protocolVersion, capabilities: {{ tools: {{}} }}, serverInfo: {{ name: "s", version: "1" }} }});
  else if (m.method === "tools/list") say({{ tools: {tools} }});
  else say({{}});
}});
"""


ONE_TOOL = '[{ name: "hello", inputSchema: { type: "object", properties: {} } }]'


def _mcp(*command: str, name: str = "mine") -> str:
    listed = ", ".join(f'"{c}"' for c in command)
    return f'{{"mcp": {{"{name}": {{"type": "local", "command": [{listed}]}}}}}}'


IN_FOLDER = "/home/worker/.config/opencode/"

#: name -> (what is changed, the one line it must say or None, what must arrive)
ROWS: dict[str, tuple[dict[str, str | None], str | None, list[str]]] = {
    "the example": (
        {},
        None,
        ["`codegraph` with 4 tools", "helper `gather`", "helper `implement`"]
        + ["the rules in AGENTS.md", "skill `node-tests`"],
    ),
    "a program that isn't there": (
        {O + "opencode.json": _mcp("nobody-installed-me")},
        r"its tool `mine` doesn't start: ",
        [],
    ),
    "a program fetched from the internet": (
        {O + "opencode.json": _mcp("npx", "-y", "@x/web-mcp@1.0.0")},
        r"its tool `mine` doesn't start: .*`npx` fetches it from the internet",
        [],
    ),
    "a tool server that offers nothing": (
        {
            O + "opencode.json": _mcp("node", IN_FOLDER + "s.js"),
            O + "s.js": _server("[]"),
        },
        r"its tool `mine` starts but offers nothing",
        [],
    ),
    "a tool server that needs eight seconds": (
        {
            O + "opencode.json": _mcp("node", IN_FOLDER + "s.js"),
            O + "s.js": _server(ONE_TOOL, after_s=8),
        },
        None,
        ["`mine` with 1 tools"],
    ),
    "a plugin that needs a package it doesn't name": (
        {
            O
            + "plugin/search.js": 'import { z } from "zod"; export default { id: "s", setup() { z; } };'
        },
        r"its plugin `search\.js` doesn't load, and opencode goes on without it: .*zod",
        [],
    ),
    "a plugin with its package": (
        {
            O
            + "plugin/search.js": 'import { z } from "zod"; export default { id: "s", setup() { z.string(); } };',
            O + "package.json": '{"dependencies": {"zod": "4.1.0"}}',
        },
        None,
        ["helper `gather`"],
    ),
    "a skill opencode doesn't take": (
        {
            O
            + "skill/broken/SKILL.md": "---\nname: broken\ndescription: [a: b\n---\nText."
        },
        r"the skill `broken` never reaches the model",
        [],
    ),
    "a skill that is a file": (
        {O + "skill/alone.md": "---\nname: alone\ndescription: x\n---\nText."},
        None,
        ["skill `alone`"],
    ),
    "a program that puts itself into the home folder": (
        {
            "install.sh": 'mkdir -p "$HOME/.local/bin"\n'
            "printf '#!/bin/sh\\nexec node /home/worker/.config/opencode/s.js\\n' > $HOME/.local/bin/my-tool\n"
            "chmod +x $HOME/.local/bin/my-tool\n",
            O + "opencode.json": _mcp("my-tool"),
            O + "s.js": _server(ONE_TOOL),
        },
        None,
        ["`mine` with 1 tools"],
    ),
    "a tool server written in Python": (
        {
            "install.sh": "apt-get update && apt-get install -y python3-pip "
            "&& pip install --break-system-packages mcp-server-git==2026.12.25\n",
            O + "opencode.json": _mcp("mcp-server-git", "--repository", "/work"),
        },
        None,
        ["`mine` with 15 tools"],
    ),
    "install.sh stops": (
        {"install.sh": "echo first\necho the disk is full >&2\nexit 3\n"},
        r"install\.sh stopped with exit code 3:\n(.*\n)*.*the disk is full",
        [],
    ),
    "a program on the person's own computer": (
        {
            O
            + "plugin/memory.js": 'const URL = "http://127.0.0.1:8123"; export default { id: "m", setup() { URL; } };'
        },
        r"plugin/memory\.js line 1 needs a program on your own computer: http://127\.0\.0\.1:8123",
        [],
    ),
    "a server the setup starts itself": (
        {
            O
            + "plugin/memory.js": 'import http from "node:http"; const URL = "http://127.0.0.1:8123";'
            ' export default { id: "m", setup() { http.createServer((q, a) => a.end(URL)).listen(8123, "127.0.0.1"); } };'
        },
        None,
        ["helper `gather`"],
    ),
}


def _a_server_outside() -> http.server.HTTPServer:
    """An MCP server on this machine, as somebody's memory server would be."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            import json

            asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
            result: dict = {}
            if asked.get("method") == "initialize":
                result = {
                    "protocolVersion": asked["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "memory", "version": "1"},
                }
            elif asked.get("method") == "tools/list":
                tool = {"name": "recall", "inputSchema": {"type": "object"}}
                result = {"tools": [tool]}
            body = json.dumps(
                {"jsonrpc": "2.0", "id": asked.get("id"), "result": result}
            )
            said = body.encode() if "id" in asked else b""
            self.send_response(200 if said else 202)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def do_GET(self) -> None:  # noqa: N802
            self.send_error(405)

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _outside() -> tuple[dict[str, str | None], str | None, list[str]]:
    port = _a_server_outside().server_port
    return (
        {
            ".env": f"UPSTREAM=http://localhost:{port}/mcp\n",
            O
            + "opencode.json": '{"mcp": {"memory": {"type": "remote", "url": "{env:UPSTREAM}"}}}',
        },
        None,
        ["`memory` with 1 tools"],
    )


def _images() -> set[str]:
    listed = subprocess.run(
        [
            "docker",
            "images",
            f"{IMAGE_PREFIX}-setup",
            "--format",
            "{{.Repository}}:{{.Tag}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return set(listed.stdout.split())


SERVER_OUTSIDE = "a server outside, named in .env"


def run_row(name: str) -> tuple[str, bool, str]:
    changed, wrong, arrived = _outside() if name == SERVER_OUTSIDE else ROWS[name]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="opendyno-try-") as root:
        folder = Path(root) / "setups" / "it"
        shutil.copytree(REPO / "setups" / "examples" / "opencode", folder)
        for rel, text in changed.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(text or "", encoding="utf-8")
        before = _images()
        result = run_check(Path(root), "it")
        # What this row built is of no use to anybody else.
        try:
            built = setup_image_name(resolve_setup(Path(root), "it"))
        except SetupError:
            built = ""
        if built in _images() - before:
            subprocess.run(["docker", "image", "rm", built], capture_output=True)
    if wrong is None:
        missing = [a for a in arrived if a not in result.arrived]
        good = result.ready and not missing
    else:
        good = len(result.lines) == 1 and bool(re.search(wrong, result.lines[0]))
    took = time.monotonic() - started
    return name, good, f"{took:.0f} s, said {result.lines}, arrived {result.arrived}"


def main() -> int:
    names = sys.argv[1:] or [*ROWS, SERVER_OUTSIDE]
    failed = 0
    with ProcessPoolExecutor(max_workers=2) as pool:
        for name, good, said in pool.map(run_row, names):
            failed += not good
            print(
                f"{'PASS' if good else 'FAIL'} {name}: {said if not good else said.split(',')[0]}",
                flush=True,
            )
    print(f"SUMMARY: {len(names) - failed}/{len(names)} PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

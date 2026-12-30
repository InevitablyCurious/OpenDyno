"""A model that costs nothing: it says "Ready." to everybody and remembers who asked.

The setup check (harness/setup_check.py) puts it where a run's models would be, so every
part of a setup can be tried without a call to a real one. It speaks the one standard the
runs use, OpenAI's chat completions.
"""

from __future__ import annotations

import json
import platform
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _where_containers_look() -> str:
    """The address on this machine that ``host.docker.internal`` leads to.

    Docker Desktop hands a call on to localhost. Docker on Linux hands it to the
    bridge's own address, which nobody outside this machine reaches either.
    """
    if platform.system() != "Linux":
        return "127.0.0.1"
    asked = subprocess.run(
        [
            *("docker", "network", "inspect", "bridge", "--format"),
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return asked.stdout.strip() or "127.0.0.1"


class PretendModel:
    """``with PretendModel() as model:`` serves at ``model.base_url`` and keeps every
    request in ``model.asked``, as ``(model name, the whole request as text)``."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        asked = self.asked

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, body: bytes, kind: str) -> None:
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 - the name the server calls
                self._send(b'{"object":"list","data":[]}', "application/json")

            def do_POST(self) -> None:  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                try:
                    request = json.loads(raw)
                except ValueError:
                    request = {}
                name = str(request.get("model"))
                asked.append((name, json.dumps(request, ensure_ascii=False)))
                self._send(*_answer(name, streamed=bool(request.get("stream"))))

            def log_message(self, *_args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer((_where_containers_look(), 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://localhost:{self._server.server_port}/v1"

    def __enter__(self) -> PretendModel:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _answer(name: str, *, streamed: bool) -> tuple[bytes, str]:
    usage = {"prompt_tokens": 1000, "completion_tokens": 5, "total_tokens": 1005}
    whole = {"id": "chatcmpl-pretend", "created": 1, "model": name}
    if not streamed:
        message = {"role": "assistant", "content": "Ready."}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        body = {
            **whole,
            "object": "chat.completion",
            "choices": [choice],
            "usage": usage,
        }
        return json.dumps(body).encode(), "application/json"
    pieces = [
        {
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": "Ready."}}
            ]
        },
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": usage},
    ]
    lines = [
        "data: "
        + json.dumps({**whole, "object": "chat.completion.chunk", **piece})
        + "\n\n"
        for piece in pieces
    ]
    return "".join([*lines, "data: [DONE]\n\n"]).encode(), "text/event-stream"

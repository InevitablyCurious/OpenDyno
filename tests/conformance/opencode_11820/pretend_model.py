"""Scripted pretend model for the opencode 1.18.20 conformance test.

A local HTTP server speaking the OpenAI Chat Completions wire format
(``POST /v1/chat/completions`` + ``GET /v1/models``) so opencode can be driven
without a real model and without cost. Every request is recorded; responses
come from a per-row script (a queue the runner sets before each row).

The runner drives the script through :class:`PretendModel`:
``set_script(steps)`` replaces the queue; a step with ``repeat=True`` stays at
the head until the runner replaces the script. When a script is exhausted the
server answers 400 with an explicit "unexpected request" error and records it
(the request is still visible to the runner, so "no extra turn" is asserted on
the recorded requests, not assumed).

Only the standard library is used.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL_ID = "testmodel"
CONTEXT_WINDOW = 262144
OUTPUT_LIMIT = 32000


class _ClientGone(Exception):
    """The HTTP client closed the connection while we were streaming."""


def _normalise_usage(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Build an OpenAI ``usage`` object from the script's convenience keys.

    ``prompt_tokens`` / ``completion_tokens`` / ``cached_tokens`` are the
    script surface; ``cached_tokens`` becomes
    ``prompt_tokens_details.cached_tokens`` (the OpenAI-compatible provider
    reads the cached count from there). ``total_tokens`` defaults to
    prompt + completion, as OpenAI does. Raw keys already present pass through.
    """
    raw = dict(raw or {})
    cached = raw.pop("cached_tokens", None)
    prompt = int(raw.get("prompt_tokens", 0) or 0)
    completion = int(raw.get("completion_tokens", 0) or 0)
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(raw.pop("total_tokens", prompt + completion) or 0),
    }
    details = raw.pop("prompt_tokens_details", None)
    if cached is not None or isinstance(details, dict):
        merged = dict(details or {})
        if cached is not None:
            merged["cached_tokens"] = int(cached)
        usage["prompt_tokens_details"] = merged
    for key, value in raw.items():
        usage[key] = value
    return usage


class PretendModel:
    """The scripted OpenAI-compatible server."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._host = host
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.model = self  # type: ignore[attr-defined]
        self.port = int(self._httpd.server_address[1])
        self.base_url = f"http://{host}:{self.port}"
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._steps: list[dict[str, Any]] = []
        self._index = 0
        self._requests: list[dict[str, Any]] = []
        self._active_hangs: list[threading.Event] = []
        self._thread: threading.Thread | None = None
        self.default_delay_s = 0.3

    # ── lifecycle ───────────────────────────────────────────────────────────

    def start(self) -> PretendModel:
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="pretend-model", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self.release_hangs()
        self._httpd.shutdown()
        self._httpd.server_close()

    # ── script control ──────────────────────────────────────────────────────

    def set_script(self, steps: list[dict[str, Any]]) -> None:
        with self._lock:
            self._steps = [dict(step) for step in steps]
            self._index = 0

    def replace_script(self, steps: list[dict[str, Any]]) -> None:
        """Replace the queue mid-row (keeps recorded requests)."""
        self.set_script(steps)

    def next_step(self) -> dict[str, Any]:
        with self._lock:
            if self._index < len(self._steps):
                step = self._steps[self._index]
                if not step.get("repeat"):
                    self._index += 1
                return dict(step)
            return {"kind": "exhausted"}

    # ── request log ─────────────────────────────────────────────────────────

    def _record(self, entry: dict[str, Any]) -> None:
        with self._changed:
            self._requests.append(entry)
            self._changed.notify_all()

    def _finish_request(self, entry: dict[str, Any], **fields: Any) -> None:
        with self._changed:
            entry.update(fields)
            entry["finished_at"] = time.time()
            self._changed.notify_all()

    def requests(self, *, chat: bool = False, since: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._requests)
        if chat:
            items = [
                item
                for item in items
                if str(item.get("path", "")).rstrip("/").endswith("/chat/completions")
            ]
        return items[since:]

    def chat_requests(self, *, since: int = 0) -> list[dict[str, Any]]:
        return self.requests(chat=True, since=since)

    def request_count(self, *, chat: bool = False) -> int:
        return len(self.requests(chat=chat))

    def wait_for_requests(
        self, count: int, *, timeout_s: float = 10.0, chat: bool = True
    ) -> bool:
        deadline = time.monotonic() + timeout_s
        with self._changed:
            while True:
                items = self._requests
                if chat:
                    items = [
                        item
                        for item in items
                        if str(item.get("path", ""))
                        .rstrip("/")
                        .endswith("/chat/completions")
                    ]
                if len(items) >= count:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._changed.wait(remaining)

    # ── hang control ────────────────────────────────────────────────────────

    def _register_hang(self) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._active_hangs.append(event)
        return event

    def _unregister_hang(self, event: threading.Event) -> None:
        with self._lock:
            if event in self._active_hangs:
                self._active_hangs.remove(event)

    def release_hangs(self) -> None:
        with self._lock:
            events = list(self._active_hangs)
            self._active_hangs.clear()
        for event in events:
            event.set()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    @property
    def model(self) -> PretendModel:
        return self.server.model  # type: ignore[attr-defined]

    # ── GET ─────────────────────────────────────────────────────────────────

    def do_GET(self) -> None:
        entry = {
            "seq": self.model.request_count() + 1,
            "time": time.time(),
            "method": "GET",
            "path": self.path,
            "body": None,
        }
        self.model._record(entry)
        if self.path.rstrip("/").endswith("/models"):
            body = json.dumps(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL_ID,
                            "object": "model",
                            "created": int(time.time()),
                            "owned_by": "pretend",
                            # What the model proxy says of each of its models.
                            "purpose": "pretend",
                            "context_length": CONTEXT_WINDOW,
                            "max_output_tokens": OUTPUT_LIMIT,
                        }
                    ],
                }
            ).encode()
            self._write_json(200, body)
            self.model._finish_request(entry, response_status=200, kind="models")
            return
        self._write_json(404, b'{"error":{"message":"not found"}}')
        self.model._finish_request(entry, response_status=404, kind="not-found")

    # ── POST ────────────────────────────────────────────────────────────────

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            parsed: Any = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = raw.decode("utf-8", "replace")
        entry: dict[str, Any] = {
            "seq": self.model.request_count() + 1,
            "time": time.time(),
            "method": "POST",
            "path": self.path,
            "body": parsed,
        }
        self.model._record(entry)
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._write_json(404, b'{"error":{"message":"not found"}}')
            self.model._finish_request(entry, response_status=404, kind="not-found")
            return
        step = self.model.next_step()
        entry["step_kind"] = step.get("kind", "chat")
        try:
            self._serve_step(entry, step, parsed if isinstance(parsed, dict) else {})
        except _ClientGone:
            self.model._finish_request(entry, client_gone=True)

    # ── step dispatch ───────────────────────────────────────────────────────

    def _serve_step(
        self, entry: dict[str, Any], step: dict[str, Any], body: dict[str, Any]
    ) -> None:
        kind = step.get("kind", "chat")
        if kind == "hang":
            self._hang(entry, step, headers=False)
            return
        if kind == "mid_stream":
            self._mid_stream(entry, step, body)
            return
        delay = float(step.get("delay_s", self.model.default_delay_s))
        if delay > 0:
            time.sleep(delay)
        if kind == "error":
            self._serve_error(entry, step)
            return
        if kind == "exhausted":
            self._serve_error(
                entry,
                {
                    "status": 400,
                    "error_message": (
                        "pretend model script exhausted: unexpected request "
                        f"seq={entry['seq']}"
                    ),
                    "error_type": "invalid_request_error",
                    "error_code": "script_exhausted",
                },
            )
            entry["kind"] = "exhausted"
            return
        self._serve_chat(entry, step, body)

    def _serve_error(self, entry: dict[str, Any], step: dict[str, Any]) -> None:
        status = int(step.get("status", 500))
        message = str(step.get("error_message") or step.get("message") or "error")
        payload: dict[str, Any] = {
            "error": {
                "message": message,
                "type": str(step.get("error_type", "server_error")),
            }
        }
        if step.get("error_code"):
            payload["error"]["code"] = step["error_code"]
        raw = json.dumps(payload).encode()
        self._write_json(status, raw)
        self.model._finish_request(
            entry, response_status=status, kind="error", error_message=message
        )

    def _serve_chat(
        self, entry: dict[str, Any], step: dict[str, Any], body: dict[str, Any]
    ) -> None:
        content = str(step.get("content", ""))
        tool_calls = list(step.get("tool_calls") or [])
        finish_reason = step.get(
            "finish_reason", "tool_calls" if tool_calls else "stop"
        )
        usage = _normalise_usage(step.get("usage"))
        stream = bool(body.get("stream", False))
        if stream:
            self._serve_chat_stream(
                entry, step, content, tool_calls, finish_reason, usage
            )
            return
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = [
                {
                    "id": str(call.get("id") or f"call_{entry['seq']}_{i}"),
                    "type": "function",
                    "function": {
                        "name": call.get("name", ""),
                        "arguments": json.dumps(call.get("arguments") or {}),
                    },
                }
                for i, call in enumerate(tool_calls)
            ]
        payload = {
            "id": f"chatcmpl-{entry['seq']}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": MODEL_ID,
            "choices": [
                {"index": 0, "message": message, "finish_reason": finish_reason}
            ],
            "usage": usage,
        }
        self._write_json(200, json.dumps(payload).encode())
        self.model._finish_request(
            entry,
            response_status=200,
            kind="chat",
            stream=False,
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason,
        )

    def _sse(self, payload: Any) -> None:
        line = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, separators=(",", ":"))
        )
        try:
            self.wfile.write(f"data: {line}\n\n".encode())
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise _ClientGone() from exc

    def _start_sse(self) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            raise _ClientGone() from exc

    @staticmethod
    def _chunk_identity(seq: int) -> dict[str, Any]:
        return {
            "id": f"chatcmpl-{seq}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": MODEL_ID,
        }

    def _content_pieces(self, step: dict[str, Any], content: str) -> list[str]:
        chunks = step.get("chunks")
        if isinstance(chunks, list):
            return [str(piece) for piece in chunks]
        size = int(step.get("chunk_size", 200))
        if not content:
            return []
        return [content[i : i + size] for i in range(0, len(content), size)]

    def _serve_chat_stream(
        self,
        entry: dict[str, Any],
        step: dict[str, Any],
        content: str,
        tool_calls: list[dict[str, Any]],
        finish_reason: str,
        usage: dict[str, Any],
    ) -> None:
        self._start_sse()
        ident = self._chunk_identity(entry["seq"])
        self._sse(
            {
                **ident,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
            }
        )
        for piece in self._content_pieces(step, content):
            self._sse(
                {
                    **ident,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": piece},
                            "finish_reason": None,
                        }
                    ],
                }
            )
        if tool_calls:
            delta_calls = []
            for i, call in enumerate(tool_calls):
                delta_calls.append(
                    {
                        "index": i,
                        "id": str(call.get("id") or f"call_{entry['seq']}_{i}"),
                        "type": "function",
                        "function": {
                            "name": call.get("name", ""),
                            "arguments": json.dumps(call.get("arguments") or {}),
                        },
                    }
                )
            self._sse(
                {
                    **ident,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"tool_calls": delta_calls},
                            "finish_reason": None,
                        }
                    ],
                }
            )
        self._sse(
            {
                **ident,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
            }
        )
        self._sse({**ident, "choices": [], "usage": usage})
        self._sse("[DONE]")
        self.model._finish_request(
            entry,
            response_status=200,
            kind="chat",
            stream=True,
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason,
        )

    # ── hanging / aborted streams ───────────────────────────────────────────

    def _mid_stream(
        self, entry: dict[str, Any], step: dict[str, Any], body: dict[str, Any]
    ) -> None:
        """Stream a partial answer, then hold the stream open (for abort)."""
        delay = float(step.get("delay_s", self.model.default_delay_s))
        if delay > 0:
            time.sleep(delay)
        content = str(step.get("partial_content") or step.get("content") or "")
        entry["partial_content"] = content
        try:
            self._start_sse()
            ident = self._chunk_identity(entry["seq"])
            self._sse(
                {
                    **ident,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": ""},
                            "finish_reason": None,
                        }
                    ],
                }
            )
            for piece in self._content_pieces(step, content):
                self._sse(
                    {
                        **ident,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": piece},
                                "finish_reason": None,
                            }
                        ],
                    }
                )
            entry["partial_sent_at"] = time.time()
            self.model._finish_request(entry, response_status=200, kind="mid_stream")
            self._hang(entry, step, headers=False, already_started=True)
        except _ClientGone:
            self.model._finish_request(entry, client_gone=True)

    def _hang(
        self,
        entry: dict[str, Any],
        step: dict[str, Any],
        *,
        headers: bool = False,
        already_started: bool = False,
    ) -> None:
        if headers and not already_started:
            self._start_sse()
        entry["hanging"] = True
        event = self.model._register_hang()
        hold_s = float(step.get("hold_s", 120.0))
        try:
            event.wait(hold_s)
        finally:
            self.model._unregister_hang(event)
            entry["hanging"] = False
            self.model._finish_request(
                entry, kind=entry.get("kind", "hang"), released=True
            )

    # ── plain JSON writer ───────────────────────────────────────────────────

    def _write_json(self, status: int, raw: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

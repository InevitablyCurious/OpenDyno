"""Part B probe: prove kept items 5 and 8 against the real opencode 2.7.0 binary.

Item 5 (context-size rule): opencode 2.7.0's ``session.step.ended`` ``data.tokens``
carries ``{input, output, reasoning, cache{read,write}}`` and NO ``total``;
``reasoning`` is not part of ``output``; the five-kind sum
``input+output+reasoning+cache.read+cache.write`` is the "used" context figure
(``control/events.mjs`` ``contextOf``) and matches the ``context/usage`` route's
equivalent numbers; ``context/usage`` states the window
``{limit, compactionTrigger, reserve}``.

Item 8 (compaction-timing rule): a clean-up with no tokens is not a turn — a
compaction on a session with nothing to compact emits
``session.compaction.failed`` with ``error.type == "compaction.unavailable"``
and ``message == "Nothing to compact yet"`` and makes NO model request; a real
compaction emits ``session.compaction.started`` -> ``session.compaction.ended``
with its ``reason`` and timestamps.

Everything is isolated under a fresh temp root (HOME/XDG/port/password owned
by this probe); it never touches the operator's home or the network beyond
127.0.0.1. Re-run with::

    .venv/bin/python tests/conformance/part_b/probe_item5_item8.py

The full transcript is written to ``dev/runs/item5-item8-probe-<unix_ts>.log``.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.serve_client import ServeClient, unwrap_data  # noqa: E402
from harness.serve_transport import _basic_auth  # noqa: E402
from tests.conformance.opencode_270.driver import (  # noqa: E402
    COMPACTION_SUMMARY_TEMPLATE,
)
from tests.conformance.opencode_270.opencode_config import (  # noqa: E402
    OpencodeServeProcess,
)
from tests.conformance.shared.pretend_model import PretendModel, _Handler  # noqa: E402

TRIAL_EVENTS = REPO_ROOT.parents[1] / "opencode-2.7.0" / "out" / "trial-events.txt"


class _Logger:
    """Tees every probe line to stdout and the run log."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fh = path.open("w", encoding="utf-8")

    def log(self, message: str = "") -> None:
        print(message, flush=True)
        self._fh.write(message + "\n")
        self._fh.flush()

    def json(self, label: str, obj: Any) -> None:
        self.log(f"{label}: {json.dumps(obj, ensure_ascii=False, default=str)}")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._fh.close()


class _ReasoningHandler(_Handler):
    """Shared pretend handler plus a ``reasoning_content`` delta.

    The shared handler (:mod:`tests.conformance.shared.pretend_model`) emits
    only content/tool_calls; opencode 2.7.0's OpenAI-compatible provider maps
    a ``reasoning_content`` delta (``native.reasoningField``) to a reasoning
    part. This probe-local subclass adds that delta when a scripted step
    carries ``reasoning``; the shared module is untouched.
    """

    def _serve_chat_stream(
        self,
        entry: dict[str, Any],
        step: dict[str, Any],
        content: str,
        tool_calls: list[dict[str, Any]],
        finish_reason: str,
        usage: dict[str, Any],
        model_id: str,
    ) -> None:
        reasoning = str(step.get("reasoning") or "")
        if not reasoning:
            return super()._serve_chat_stream(
                entry, step, content, tool_calls, finish_reason, usage, model_id
            )
        self._start_sse()
        ident = self._chunk_identity(entry["seq"], model_id)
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
        self._sse(
            {
                **ident,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"reasoning_content": reasoning},
                        "finish_reason": None,
                    }
                ],
            }
        )
        chunk_delay = float(step.get("chunk_delay_s", 0) or 0)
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
            if chunk_delay > 0:
                time.sleep(chunk_delay)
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
            reasoning=reasoning,
        )


class _EventCollector:
    """Reads ``GET /api/event`` (Basic auth) in a daemon thread."""

    def __init__(self, base_url: str, password: str) -> None:
        self._url = base_url.rstrip("/") + "/api/event"
        self._headers = {
            "Authorization": _basic_auth(password),
            "Accept": "text/event-stream",
        }
        self._events: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="probe-event-collector", daemon=True
        )
        self._thread.start()

    def wait_connected(self, timeout_s: float = 10.0) -> bool:
        return self._connected.wait(timeout_s)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                request = urllib.request.Request(
                    self._url, headers=self._headers, method="GET"
                )
                with urllib.request.urlopen(request, timeout=60.0) as response:
                    self._connected.set()
                    for raw in response:
                        if self._stop.is_set():
                            return
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[len("data:") :])
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        with self._lock:
                            self._events.append(event)
            except Exception:  # noqa: BLE001 - evidence listener reconnects
                if self._stop.wait(0.2):
                    return

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def count(self) -> int:
        with self._lock:
            return len(self._events)

    def wait_for(
        self,
        predicate: Any,
        *,
        timeout_s: float = 30.0,
        since: int = 0,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout_s
        while True:
            for event in self.snapshot()[since:]:
                if predicate(event):
                    return event
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)


def _event_is(event: Any, event_type: str, session_id: str) -> bool:
    if not isinstance(event, dict) or event.get("type") != event_type:
        return False
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    return data.get("sessionID") == session_id


def _raw_get(url: str, password: str) -> tuple[int, str]:
    request = urllib.request.Request(
        url,
        headers={"Authorization": _basic_auth(password)},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=15.0) as response:
        status = int(response.status)
        body = response.read().decode("utf-8", "replace")
    return status, body


def _five_kind_sum(tokens: Any) -> int:
    """input + output + reasoning + cache.read + cache.write (2.7.0)."""
    if not isinstance(tokens, dict):
        return 0
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    total = 0
    for key in ("input", "output", "reasoning"):
        value = tokens.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    for key in ("read", "write"):
        value = cache.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


def _rmtree_force(path: Path) -> None:
    if not path.exists():
        return
    for root, _dirs, _files in os.walk(path):
        with contextlib.suppress(OSError):
            os.chmod(root, 0o755)
    shutil.rmtree(path, ignore_errors=True)


class _Checks:
    def __init__(self, logger: _Logger) -> None:
        self._logger = logger
        self.items: list[tuple[str, bool, str]] = []

    def add(self, name: str, passed: bool, detail: str) -> None:
        passed = bool(passed)
        self.items.append((name, passed, detail))
        verdict = "PASS" if passed else "FAIL"
        self._logger.log(f"CHECK {verdict} [{name}]: {detail}")

    def all_passed(self) -> bool:
        return bool(self.items) and all(passed for _name, passed, _detail in self.items)


def _wait_provider(
    client: ServeClient, logger: _Logger, timeout_s: float = 15.0
) -> dict[str, Any] | None:
    """Poll ``GET /api/model`` until the pretend provider/model is listed."""
    deadline = time.monotonic() + timeout_s
    last: list[Any] = []
    while True:
        try:
            last = client.providers()
        except Exception as exc:  # noqa: BLE001 - evidence poll
            logger.log(f"[provider] poll error: {exc}")
            last = []
        for entry in last:
            if not isinstance(entry, dict):
                continue
            if (
                entry.get("providerID") == "local-llm-proxy"
                and entry.get("modelID") == "testmodel"
            ):
                return entry
        if time.monotonic() >= deadline:
            logger.json("[provider] models not found", last)
            return None
        time.sleep(0.3)


def _read_context_usage(
    serve_url: str,
    session_id: str,
    password: str,
    logger: _Logger,
    label: str,
) -> tuple[str, dict[str, Any]]:
    """Raw + parsed ``GET /api/experimental/session/<id>/context/usage``."""
    url = f"{serve_url.rstrip('/')}/api/experimental/session/{session_id}/context/usage"
    status, raw = _raw_get(url, password)
    logger.log(f"[{label}] GET context/usage status={status} raw_bytes={len(raw)}")
    logger.log(f"[{label}] context/usage raw JSON: {raw}")
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = {}
    data = unwrap_data(payload) if isinstance(payload, dict) else {}
    if not isinstance(data, dict):
        data = {}
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    steps = data.get("steps") if isinstance(data.get("steps"), list) else []
    last_step = steps[-1] if steps and isinstance(steps[-1], dict) else {}
    logger.json(f"[{label}] context/usage window", window)
    logger.json(
        f"[{label}] context/usage summary",
        {
            "sessionID": data.get("sessionID"),
            "throughSeq": data.get("throughSeq"),
            "compacted": data.get("compacted"),
            "compactionCount": data.get("compactionCount"),
            "estimatedTotal": data.get("estimatedTotal"),
            "window": window,
            "last_step": last_step,
            "step_count": len(steps),
        },
    )
    return raw, data


def _context_equivalents(
    context_usage: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The context/usage numbers comparable with a step's five-kind sum."""
    window = (
        context_usage.get("window")
        if isinstance(context_usage.get("window"), dict)
        else {}
    )
    steps = (
        context_usage.get("steps")
        if isinstance(context_usage.get("steps"), list)
        else []
    )
    last_step = steps[-1] if steps and isinstance(steps[-1], dict) else {}
    last_step_sum = _five_kind_sum(
        {
            "input": last_step.get("input"),
            "output": last_step.get("output"),
            "reasoning": last_step.get("reasoning"),
            "cache": {
                "read": last_step.get("cacheRead"),
                "write": last_step.get("cacheWrite"),
            },
        }
    )
    window_sum = sum(
        value
        for value in (
            window.get("measured"),
            window.get("lastOutput"),
            window.get("lastReasoning"),
        )
        if isinstance(value, int) and not isinstance(value, bool)
    )
    return (
        {
            "window(measured+lastOutput+lastReasoning)": window_sum,
            "steps[-1](input+output+reasoning+cacheRead+cacheWrite)": last_step_sum,
            "estimatedTotal": context_usage.get("estimatedTotal"),
        },
        window,
    )


def _chat_request_summary(
    model: PretendModel, before_count: int
) -> list[dict[str, Any]]:
    entries = model.requests(chat=True)[before_count:]
    out: list[dict[str, Any]] = []
    for entry in entries:
        out.append(
            {
                "seq": entry.get("seq"),
                "path": entry.get("path"),
                "key": entry.get("key"),
                "step_kind": entry.get("step_kind"),
                "kind": entry.get("kind"),
                "response_status": entry.get("response_status"),
                "usage": entry.get("usage"),
                "reasoning": entry.get("reasoning"),
                "content_len": len(str(entry.get("content") or "")),
            }
        )
    return out


def _send_turn(
    client: ServeClient,
    model: PretendModel,
    session_id: str,
    events: _EventCollector,
    step: dict[str, Any],
    prompt: str,
    logger: _Logger,
    label: str,
) -> tuple[dict[str, Any] | None, int, int]:
    """Script one chat answer, send a prompt, wait busy->idle, return step.ended."""
    since = events.count()
    before_chat = model.request_count(chat=True)
    model.set_script([step])
    client.send_prompt(session_id, prompt)
    busy = client.wait_busy(session_id, timeout_s=20.0)
    idle = client.wait_idle(session_id, timeout_s=90.0)
    step_ended = events.wait_for(
        lambda ev: _event_is(ev, "session.step.ended", session_id),
        timeout_s=10.0,
        since=since,
    )
    after_chat = model.request_count(chat=True)
    logger.log(
        f"[{label}] busy={busy} idle={idle} chat_requests={before_chat}->{after_chat}"
    )
    new_requests = _chat_request_summary(model, before_chat)
    logger.json(f"[{label}] pretend chat requests", new_requests)
    if step_ended is None:
        logger.log(f"[{label}] NO session.step.ended event observed")
    else:
        logger.json(f"[{label}] session.step.ended raw", step_ended)
    usage_updates = [
        ev
        for ev in events.snapshot()[since:]
        if _event_is(ev, "session.usage.updated", session_id)
    ]
    for event in usage_updates:
        logger.json(f"[{label}] session.usage.updated raw", event)
    return step_ended, before_chat, after_chat


def _trial_citations(logger: _Logger) -> None:
    """Cite trial-events.txt lines proving the 2.7.0 event shapes."""
    if not TRIAL_EVENTS.is_file():
        logger.log(f"[trial] missing file: {TRIAL_EVENTS}")
        return
    logger.log(f"[trial] file={TRIAL_EVENTS}")
    found_step: tuple[int, str, dict[str, Any]] | None = None
    found_failed: tuple[int, str, dict[str, Any]] | None = None
    found_started: tuple[int, str] | None = None
    found_ended: tuple[int, str, dict[str, Any]] | None = None
    with TRIAL_EVENTS.open("r", encoding="utf-8", errors="replace") as fh:
        for lineno, raw in enumerate(fh, start=1):
            line = raw.rstrip("\n")
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[len("data:") :])
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if etype == "session.step.ended" and found_step is None:
                tokens = (
                    data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
                )
                output = tokens.get("output")
                reasoning = tokens.get("reasoning")
                if (
                    isinstance(output, int)
                    and output > 0
                    and isinstance(reasoning, int)
                    and reasoning > 0
                    and "total" not in tokens
                ):
                    found_step = (lineno, line, tokens)
            elif etype == "session.compaction.started" and found_started is None:
                found_started = (lineno, line)
            elif etype == "session.compaction.ended" and found_ended is None:
                found_ended = (lineno, line, data)
            elif etype == "session.compaction.failed" and found_failed is None:
                error = data.get("error") if isinstance(data.get("error"), dict) else {}
                if error.get("type") == "compaction.unavailable":
                    found_failed = (lineno, line, error)
    if found_step is not None:
        lineno, line, tokens = found_step
        logger.log(
            f"[trial] session.step.ended citation line {lineno}: "
            f"output={tokens.get('output')} reasoning={tokens.get('reasoning')} "
            f"keys={sorted(tokens.keys())} (no 'total'): {line}"
        )
    else:
        logger.log("[trial] no session.step.ended with output>0 reasoning>0 found")
    if found_failed is not None:
        lineno, line, error = found_failed
        logger.log(
            f"[trial] session.compaction.failed citation line {lineno} "
            f"error={json.dumps(error)}: {line}"
        )
    if found_started is not None:
        logger.log(
            f"[trial] session.compaction.started citation line {found_started[0]}: "
            f"{found_started[1][:500]}"
        )
    if found_ended is not None:
        lineno, _line, data = found_ended
        logger.log(
            f"[trial] session.compaction.ended citation line {lineno}: "
            f"reason={data.get('reason')!r} tokens={json.dumps(data.get('tokens'))} "
            f"text_prefix={str(data.get('text'))[:60]!r}"
        )


def _check_tokens_common(
    checks: _Checks,
    logger: _Logger,
    label: str,
    step_ended: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, int]:
    data = (
        step_ended.get("data")
        if isinstance(step_ended, dict) and isinstance(step_ended.get("data"), dict)
        else {}
    )
    tokens = data.get("tokens") if isinstance(data, dict) else None
    token_keys = sorted(tokens.keys()) if isinstance(tokens, dict) else []
    cache = (
        tokens.get("cache")
        if isinstance(tokens, dict) and isinstance(tokens.get("cache"), dict)
        else {}
    )
    cache_keys = sorted(cache.keys()) if isinstance(cache, dict) else []
    checks.add(
        f"{label} session.step.ended tokens present with keys input/output/reasoning/cache",
        isinstance(tokens, dict)
        and set(token_keys) == {"input", "output", "reasoning", "cache"},
        f"keys={token_keys} raw={json.dumps(tokens)}",
    )
    checks.add(
        f"{label} session.step.ended tokens has NO 'total'",
        isinstance(tokens, dict) and "total" not in tokens,
        f"keys={token_keys} raw={json.dumps(tokens)}",
    )
    checks.add(
        f"{label} cache has keys read/write",
        set(cache_keys) == {"read", "write"},
        f"cache_keys={cache_keys} cache={json.dumps(cache)}",
    )
    five = _five_kind_sum(tokens)
    logger.log(
        f"[{label}] tokens raw={json.dumps(tokens)} "
        f"five_kind_sum={five} "
        f"(input+output+reasoning+cache.read+cache.write)"
    )
    return (tokens if isinstance(tokens, dict) else None), five


def _check_context_usage(
    checks: _Checks,
    logger: _Logger,
    label: str,
    context_usage: dict[str, Any],
    five_kind_sum: int,
) -> None:
    equivalents, window = _context_equivalents(context_usage)
    matched = [
        name
        for name, value in equivalents.items()
        if isinstance(value, int)
        and not isinstance(value, bool)
        and value == five_kind_sum
    ]
    logger.log(
        f"[{label}] context/usage equivalents vs five_kind_sum={five_kind_sum}: "
        f"{json.dumps(equivalents, sort_keys=True)} matched={matched}"
    )
    checks.add(
        f"{label} five-kind sum == context/usage used-equivalent",
        bool(matched),
        f"five_kind_sum={five_kind_sum} equivalents={json.dumps(equivalents, sort_keys=True)} matched={matched}",
    )
    limit = window.get("limit")
    trigger = window.get("compactionTrigger")
    reserve = window.get("reserve")
    checks.add(
        f"{label} context/usage window {{limit:262144, compactionTrigger:222823, reserve:39321}}",
        limit == 262144 and trigger == 222823 and reserve == 39321,
        f"window={json.dumps(window, sort_keys=True)}",
    )


def main() -> int:
    started = time.time()
    log_path = REPO_ROOT / "dev" / "runs" / f"item5-item8-probe-{int(started)}.log"
    logger = _Logger(log_path)
    checks = _Checks(logger)
    logger.log(f"[probe] start unix={int(started)} log={log_path}")
    logger.log(f"[probe] repo={REPO_ROOT}")
    logger.log(f"[probe] trial_events={TRIAL_EVENTS}")

    model = PretendModel()
    model._httpd.RequestHandlerClass = _ReasoningHandler
    model.default_delay_s = 0.3
    model.start()
    logger.log(f"[pretend] base_url={model.base_url} models={model.models}")

    root = Path(tempfile.mkdtemp(prefix="opencode-item5-item8-"))
    logger.log(f"[temp] root={root}")
    srv = OpencodeServeProcess(root, model.base_url)
    events: _EventCollector | None = None
    try:
        serve_url = srv.start()
        logger.log(
            f"[serve] url={serve_url} binary={srv.binary} "
            f"password=<masked len={len(srv.password)}>"
        )
        client = ServeClient(
            serve_url, timeout=30.0, poll_interval=0.05, password=srv.password
        )
        health = client.health()
        logger.json("[info] GET /api/info", health)
        checks.add(
            "opencode version is 2.7.0",
            str(health.get("version")) == "2.7.0",
            f"version={health.get('version')!r}",
        )
        model_entry = _wait_provider(client, logger)
        logger.json("[provider] local-llm-proxy/testmodel entry", model_entry)
        checks.add(
            "provider model listed before prompt",
            model_entry is not None,
            f"entry={json.dumps(model_entry)}",
        )
        session_id = client.create_session(title="probe-item5-item8")
        logger.log(f"[session] id={session_id}")

        events = _EventCollector(serve_url, srv.password)
        events.start()
        connected = events.wait_connected(10.0)
        logger.log(f"[events] SSE connected={connected}")
        checks.add(
            "GET /api/event SSE connected",
            connected,
            f"connected={connected}",
        )

        # ── Item 8a: a clean-up with no tokens (fresh session, 0 messages) ──
        since = events.count()
        before_chat = model.request_count(chat=True)
        logger.log(
            f"[item8a] POST /api/session/{session_id}/compact on empty session; "
            f"chat_requests_before={before_chat} messages_before={len(client.get_messages(session_id))}"
        )
        client.compact(session_id)
        failed_fresh = events.wait_for(
            lambda ev: _event_is(ev, "session.compaction.failed", session_id),
            timeout_s=30.0,
            since=since,
        )
        idle_fresh = client.wait_idle(session_id, timeout_s=30.0)
        after_chat = model.request_count(chat=True)
        fresh_events = events.snapshot()[since:]
        started_fresh = next(
            (
                ev
                for ev in fresh_events
                if _event_is(ev, "session.compaction.started", session_id)
            ),
            None,
        )
        if started_fresh is not None:
            logger.json("[item8a] session.compaction.started raw", started_fresh)
        else:
            logger.log("[item8a] no session.compaction.started event observed")
        if failed_fresh is not None:
            logger.json("[item8a] session.compaction.failed raw", failed_fresh)
        else:
            logger.log("[item8a] NO session.compaction.failed event observed")
        logger.log(
            f"[item8a] idle={idle_fresh} chat_requests={before_chat}->{after_chat}"
        )
        logger.json(
            "[item8a] messages after cleanup",
            client.get_messages(session_id),
        )
        fresh_error = (
            ((failed_fresh or {}).get("data") or {}).get("error")
            if isinstance(failed_fresh, dict)
            else {}
        )
        if not isinstance(fresh_error, dict):
            fresh_error = {}
        checks.add(
            "item8 no-token cleanup -> session.compaction.failed "
            "error.type=='compaction.unavailable' message=='Nothing to compact yet'",
            isinstance(failed_fresh, dict)
            and fresh_error.get("type") == "compaction.unavailable"
            and fresh_error.get("message") == "Nothing to compact yet",
            f"error={json.dumps(fresh_error)} event_seen={failed_fresh is not None}",
        )
        checks.add(
            "item8 no-token cleanup is not a turn (0 new model chat requests)",
            after_chat == before_chat,
            f"chat_requests_before={before_chat} after={after_chat}",
        )

        # ── Item 5a: one turn with known usage (prompt 1000 incl 500 cached, completion 200) ──
        turn1_step = {
            "kind": "chat",
            "content": "ok",
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "cached_tokens": 500,
            },
            "delay_s": 0.3,
        }
        step1, _b1, _a1 = _send_turn(
            client,
            model,
            session_id,
            events,
            turn1_step,
            "probe item 5 turn 1: reply ok",
            logger,
            "turn1",
        )
        tokens1, five1 = _check_tokens_common(checks, logger, "item5-turn1", step1)
        checks.add(
            "item5-turn1 mapping: input=500 output=200 reasoning=0 cache.read=500 cache.write=0",
            tokens1
            == {
                "input": 500,
                "output": 200,
                "reasoning": 0,
                "cache": {"read": 500, "write": 0},
            },
            f"tokens={json.dumps(tokens1)}",
        )
        _raw1, ctx1 = _read_context_usage(
            serve_url, session_id, srv.password, logger, "turn1"
        )
        _check_context_usage(checks, logger, "item5-turn1", ctx1, five1)

        # ── Item 5b: reasoning turn (streamed reasoning_content + reasoning_tokens) ──
        turn2_step = {
            "kind": "chat",
            "content": "ok2",
            "reasoning": "Let me think briefly about the answer.",
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "cached_tokens": 500,
                "completion_tokens_details": {"reasoning_tokens": 40},
            },
            "delay_s": 0.3,
        }
        step2, _b2, _a2 = _send_turn(
            client,
            model,
            session_id,
            events,
            turn2_step,
            "probe item 5 turn 2: think then reply ok2",
            logger,
            "turn2",
        )
        tokens2, five2 = _check_tokens_common(checks, logger, "item5-turn2", step2)
        reasoning2 = tokens2.get("reasoning") if isinstance(tokens2, dict) else None
        output2 = tokens2.get("output") if isinstance(tokens2, dict) else None
        checks.add(
            "item5-turn2 fresh run records reasoning != 0 (reasoning_tokens=40 streamed)",
            isinstance(reasoning2, int) and reasoning2 > 0 and reasoning2 == 40,
            f"reasoning={reasoning2!r} tokens={json.dumps(tokens2)}",
        )
        checks.add(
            "item5-turn2 output excludes reasoning (output=200-40=160, distinct key from reasoning=40)",
            output2 == 160
            and reasoning2 == 40
            and isinstance(output2, int)
            and output2 != reasoning2,
            f"output={output2!r} reasoning={reasoning2!r} tokens={json.dumps(tokens2)}",
        )
        checks.add(
            "item5-turn2 five-kind sum unchanged by reasoning split (500+160+40+500=1200)",
            five2 == 1200 and five2 == five1,
            f"turn1_five={five1} turn2_five={five2} tokens={json.dumps(tokens2)}",
        )
        _raw2, ctx2 = _read_context_usage(
            serve_url, session_id, srv.password, logger, "turn2"
        )
        _check_context_usage(checks, logger, "item5-turn2", ctx2, five2)

        # ── Item 8b: a REAL compaction -> session.compaction.started -> .ended ──
        since3 = events.count()
        before_chat_3 = model.request_count(chat=True)
        model.set_script(
            [
                {
                    "kind": "chat",
                    "content": COMPACTION_SUMMARY_TEMPLATE,
                    "usage": {
                        "prompt_tokens": 1000,
                        "completion_tokens": 100,
                        "cached_tokens": 0,
                    },
                    "delay_s": 0.3,
                }
            ]
        )
        logger.log(
            f"[item8b] POST /api/session/{session_id}/compact with scripted "
            f"template summary; chat_requests_before={before_chat_3}"
        )
        client.compact(session_id)
        started3 = events.wait_for(
            lambda ev: _event_is(ev, "session.compaction.started", session_id),
            timeout_s=30.0,
            since=since3,
        )
        ended3 = events.wait_for(
            lambda ev: (
                _event_is(ev, "session.compaction.ended", session_id)
                or _event_is(ev, "session.compaction.failed", session_id)
            ),
            timeout_s=120.0,
            since=since3,
        )
        idle3 = client.wait_idle(session_id, timeout_s=60.0)
        after_chat_3 = model.request_count(chat=True)
        if started3 is not None:
            logger.json("[item8b] session.compaction.started raw", started3)
        else:
            logger.log("[item8b] NO session.compaction.started observed")
        if ended3 is not None:
            logger.json("[item8b] session.compaction.ended/failed raw", ended3)
        else:
            logger.log("[item8b] NO session.compaction.ended/failed observed")
        new_requests_3 = _chat_request_summary(model, before_chat_3)
        logger.json("[item8b] pretend chat requests during compaction", new_requests_3)
        logger.log(
            f"[item8b] idle={idle3} chat_requests={before_chat_3}->{after_chat_3}"
        )
        started_data3 = (
            started3.get("data")
            if isinstance(started3, dict) and isinstance(started3.get("data"), dict)
            else {}
        )
        ended_type3 = ended3.get("type") if isinstance(ended3, dict) else None
        ended_data3 = (
            ended3.get("data")
            if isinstance(ended3, dict) and isinstance(ended3.get("data"), dict)
            else {}
        )
        started_ms3 = started3.get("created") if isinstance(started3, dict) else None
        ended_ms3 = ended3.get("created") if isinstance(ended3, dict) else None
        logger.log(
            f"[item8b] sequence: started_type=session.compaction.started "
            f"started_created={started_ms3} started_reason={started_data3.get('reason')!r} "
            f"-> ended_type={ended_type3} ended_created={ended_ms3} "
            f"ended_reason={ended_data3.get('reason')!r}"
        )
        checks.add(
            "item8 real compaction: session.compaction.started -> session.compaction.ended (reason=manual)",
            isinstance(started3, dict)
            and isinstance(ended3, dict)
            and ended_type3 == "session.compaction.ended"
            and started_data3.get("reason") == "manual"
            and ended_data3.get("reason") == "manual"
            and isinstance(started_ms3, int)
            and isinstance(ended_ms3, int)
            and ended_ms3 >= started_ms3,
            f"started_created={started_ms3} ended_created={ended_ms3} "
            f"started_reason={started_data3.get('reason')!r} "
            f"ended_reason={ended_data3.get('reason')!r} ended_type={ended_type3!r}",
        )
        checks.add(
            "item8 real compaction made exactly 1 model chat request (the summarize pass)",
            after_chat_3 - before_chat_3 == 1,
            f"chat_requests={before_chat_3}->{after_chat_3} "
            f"requests={json.dumps(new_requests_3)}",
        )

        # ── Item 8c: ask again right after a completed compaction (trial shape) ──
        since4 = events.count()
        before_chat_4 = model.request_count(chat=True)
        model.set_script([])
        logger.log(
            f"[item8c] POST /api/session/{session_id}/compact again "
            f"(nothing new); chat_requests_before={before_chat_4}"
        )
        client.compact(session_id)
        failed4 = events.wait_for(
            lambda ev: _event_is(ev, "session.compaction.failed", session_id),
            timeout_s=30.0,
            since=since4,
        )
        idle4 = client.wait_idle(session_id, timeout_s=30.0)
        after_chat_4 = model.request_count(chat=True)
        started4 = next(
            (
                ev
                for ev in events.snapshot()[since4:]
                if _event_is(ev, "session.compaction.started", session_id)
            ),
            None,
        )
        if started4 is not None:
            logger.json("[item8c] session.compaction.started raw", started4)
        if failed4 is not None:
            logger.json("[item8c] session.compaction.failed raw", failed4)
        else:
            logger.log("[item8c] NO session.compaction.failed event observed")
        logger.log(
            f"[item8c] idle={idle4} chat_requests={before_chat_4}->{after_chat_4}"
        )
        error4 = (
            ((failed4 or {}).get("data") or {}).get("error")
            if isinstance(failed4, dict)
            else {}
        )
        if not isinstance(error4, dict):
            error4 = {}
        checks.add(
            "item8 post-compaction repeat cleanup -> compaction.unavailable 'Nothing to compact yet'",
            isinstance(failed4, dict)
            and error4.get("type") == "compaction.unavailable"
            and error4.get("message") == "Nothing to compact yet",
            f"error={json.dumps(error4)} event_seen={failed4 is not None}",
        )
        checks.add(
            "item8 post-compaction repeat cleanup made 0 model chat requests",
            after_chat_4 == before_chat_4,
            f"chat_requests={before_chat_4}->{after_chat_4}",
        )

        # ── Trial-events citations (item 5/8 reference shapes) ──
        _trial_citations(logger)

        # Summary of session event types seen on /api/event
        counts: dict[str, int] = {}
        for event in events.snapshot():
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if data.get("sessionID") == session_id:
                etype = str(event.get("type"))
                counts[etype] = counts.get(etype, 0) + 1
        logger.json("[events] session event type counts", counts)

        passed = sum(1 for _name, ok, _detail in checks.items if ok)
        logger.log(f"[probe] CHECKS {passed}/{len(checks.items)} passed")
        return 0 if checks.all_passed() else 1
    except Exception as exc:  # noqa: BLE001 - log evidence then fail
        logger.log(f"[probe] FATAL {type(exc).__name__}: {exc}")
        import traceback

        logger.log(traceback.format_exc())
        with contextlib.suppress(Exception):
            logger.log("[serve] log tail: " + srv.log_tail(2000))
        return 2
    finally:
        if events is not None:
            events.stop()
        with contextlib.suppress(Exception):
            srv.stop()
        with contextlib.suppress(Exception):
            model.stop()
        _rmtree_force(root)
        logger.log(f"[probe] done root_removed={not root.exists()} log={log_path}")
        logger.close()


if __name__ == "__main__":
    raise SystemExit(main())

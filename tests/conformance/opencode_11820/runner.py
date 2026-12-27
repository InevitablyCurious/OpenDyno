"""Conformance runner: real opencode 1.18.20 against a scripted pretend model.

Runs the eleven adapter-contract rows against the real ``opencode`` binary
(1.18.20) driven over its HTTP API, with a local OpenAI-format pretend model
and fully isolated state (temp dirs, free ports, child processes cleaned up).

One command::

    .venv/bin/python tests/conformance/opencode_11820/runner.py

Pass ``--keep`` to keep the temp root (opencode log, config, session DB).
The process exits 0 only when every row PASSes; a row that opencode 1.18.20
cannot satisfy is reported FAIL with its observed value and error.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import opencode_config as oc
from pretend_model import PretendModel

import harness.serve_client as serve_client_module
from harness.adapters.opencode_harness import OpencodeHarness
from harness.context_budget import context_limit_tokens
from harness.serve_client import ServeClient, ServeClientError

EXPECTED_VERSION = "1.18.20"
# Row 8 only: a short injected copy of ServeClient.summarize's timeout. The
# production value (harness/serve_client.py SUMMARIZE_TIMEOUT_S == 1200.0) is
# NEVER lowered globally; this is patched for the single compact() call.
ROW8_INJECTED_SUMMARIZE_TIMEOUT_S = 4.0
REFUSAL_TEXT = "I refuse to answer this request (conformance refusal)"


@dataclass
class RowResult:
    number: int
    description: str
    status: str  # PASS | FAIL
    evidence: str
    error: str = ""


@dataclass
class RowRecorder:
    number: int
    description: str
    notes: list[str] = field(default_factory=list)

    def note(self, text: str) -> None:
        self.notes.append(text)

    def require(self, condition: bool, message: str) -> None:
        if not condition:
            raise AssertionError(message)


@dataclass
class Ctx:
    model: PretendModel
    client: ServeClient
    harness: OpencodeHarness
    root: Path
    expected_version: str
    sessions: list[str] = field(default_factory=list)

    def open(self, title: str) -> str:
        sid = self.harness.open(title)
        self.sessions.append(sid)
        return sid


# ── shared helpers ──────────────────────────────────────────────────────────


def _wait_busy(client: ServeClient, session: str, timeout_s: float = 10.0) -> bool:
    """Confirm the serve picked the prompt up (opencode marks sessions busy only then)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if client.session_busy(session):
                return True
        except ServeClientError:
            pass
        time.sleep(0.05)
    return False


def _drive_turn(
    client: ServeClient,
    harness: OpencodeHarness,
    session: str,
    prompt: str,
    *,
    timeout_s: float = 60.0,
    compaction_watermark: int | None = None,
) -> tuple[bool, bool, str]:
    """Send one prompt, confirm busy, then wait for idle (or a wait reason)."""
    harness.send(session, prompt)
    saw_busy = _wait_busy(client, session)
    reached, reason = client.wait_idle_detailed(
        session, timeout_s=timeout_s, compaction_watermark=compaction_watermark
    )
    return saw_busy, reached, reason


def _wait_idle(client: ServeClient, session: str, timeout_s: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if not client.session_busy(session):
                return True
        except ServeClientError:
            pass
        time.sleep(0.05)
    return False


def _messages_chars(body: dict[str, Any]) -> int:
    return len(json.dumps(body.get("messages") or []))


def _nonsys_chars(body: dict[str, Any]) -> int:
    return sum(
        len(json.dumps(message))
        for message in body.get("messages") or []
        if message.get("role") != "system"
    )


def _settle_sessions(ctx: Ctx) -> None:
    """Best-effort cleanup between rows: release hangs, abort still-busy sessions."""
    ctx.model.release_hangs()
    for sid in list(ctx.sessions):
        with contextlib.suppress(Exception):
            if ctx.client.session_busy(sid):
                ctx.client.abort(sid)


# ── the eleven rows ─────────────────────────────────────────────────────────


def row_1(ctx: Ctx, row: RowRecorder) -> None:
    """answers normally → state idle, ended finished."""
    ctx.model.set_script(
        [
            {
                "content": "Hello from the pretend model.",
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-1")
    saw_busy, reached, reason = _drive_turn(
        ctx.client, ctx.harness, sid, "say hello", timeout_s=30
    )
    state = ctx.harness.state(sid)
    ended = ctx.harness.ended(sid)
    context = ctx.harness.context(sid)
    reqs = ctx.model.chat_requests(since=base)
    row.note(
        f"saw_busy={saw_busy} wait=({reached},{reason}) state={state!r} "
        f"ended=({ended.status!r},{ended.text!r}) context={context} chat_requests={len(reqs)}"
    )
    row.require(
        reached and reason == "idle", f"session did not reach idle: {reached},{reason}"
    )
    row.require(state == "idle", f"expected state 'idle', got {state!r}")
    row.require(
        ended.status == "finished",
        f"expected ended 'finished', got {ended.status!r} ({ended.text})",
    )
    row.require(len(reqs) == 1, f"expected 1 chat request, got {len(reqs)}")


def row_2(ctx: Ctx, row: RowRecorder) -> None:
    """two-request turn: 60,000 prompt then 100,000 prompt (90,000 cached) + 5,000 output."""
    ctx.model.set_script(
        [
            {
                "content": "",
                "tool_calls": [
                    {"name": "read", "arguments": {"filePath": "hello.txt"}}
                ],
                "usage": {"prompt_tokens": 60000, "completion_tokens": 100},
            },
            {
                "content": "Done reading.",
                "usage": {
                    "prompt_tokens": 100000,
                    "completion_tokens": 5000,
                    "cached_tokens": 90000,
                },
            },
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-2")
    _saw_busy, reached, reason = _drive_turn(
        ctx.client, ctx.harness, sid, "Please read hello.txt", timeout_s=60
    )
    reqs = ctx.model.chat_requests(since=base)
    context = ctx.harness.context(sid)
    msgs = ctx.client.get_messages(sid)
    newest_tokens = (msgs[-1].get("info") or {}).get("tokens")
    row.note(
        f"chat_requests={len(reqs)} first_tool_calls={len(reqs[0].get('tool_calls') or []) if reqs else None} "
        f"newest_tokens={json.dumps(newest_tokens, sort_keys=True)} context={context} "
        f"(sum=165000, no-cache=15000, no-output=100000)"
    )
    row.require(
        reached and reason == "idle", f"turn did not finish cleanly: {reached},{reason}"
    )
    row.require(len(reqs) == 2, f"expected 2 requests in one turn, got {len(reqs)}")
    row.require(
        len(reqs[0].get("tool_calls") or []) == 1,
        "first request was not answered with a tool call",
    )
    row.require(
        context.used == 105000,
        f"expected context().used == 105000 (100000 prompt incl 90000 cached + 5000 output), "
        f"got {context.used}",
    )


def row_3(ctx: Ctx, row: RowRecorder) -> None:
    """fails once with 503 then answers → state busy the whole time."""
    ctx.model.set_script(
        [
            {
                "kind": "error",
                "status": 503,
                "error_message": "pretend 503 (conformance retry)",
                "error_type": "server_error",
                "delay_s": 0.2,
            },
            {
                "content": "recovered answer",
                "usage": {"prompt_tokens": 200, "completion_tokens": 20},
            },
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-3")
    start_epoch = time.time()
    ctx.harness.send(sid, "retry test")
    busy_seen = False
    busy_at: float | None = None
    observations: list[tuple[float, bool]] = []
    final_answer_finished_at: float | None = None
    deadline = time.monotonic() + 40.0
    while time.monotonic() < deadline:
        try:
            busy = ctx.client.session_busy(sid)
        except ServeClientError:
            busy = True
        now = time.time()
        if busy:
            if not busy_seen:
                busy_at = now
            busy_seen = True
            observations.append((now, True))
        elif busy_seen:
            observations.append((now, False))
        for req in ctx.model.chat_requests(since=base):
            if req.get("content") == "recovered answer" and req.get("finished_at"):
                final_answer_finished_at = req["finished_at"]
        if (
            busy_seen
            and final_answer_finished_at is not None
            and not busy
            and now >= final_answer_finished_at
        ):
            break
        time.sleep(0.05)
    reqs = ctx.model.chat_requests(since=base)
    idle_obs = [round(t - start_epoch, 3) for t, busy in observations if not busy]
    early_idle = [
        round(t - start_epoch, 3)
        for t, busy in observations
        if (not busy)
        and final_answer_finished_at is not None
        and t < final_answer_finished_at
    ]
    ended = ctx.harness.ended(sid)
    row.note(
        f"requests={[(r.get('step_kind'), r.get('response_status'), r.get('content')) for r in reqs]} "
        f"busy_first_seen=+{round(busy_at - start_epoch, 3) if busy_at else None}s "
        f"polls={len(observations)} "
        f"final_answer_finished=+{round(final_answer_finished_at - start_epoch, 3) if final_answer_finished_at else None}s "
        f"idle_observations={idle_obs} early_idle_before_final={early_idle} "
        f"final_state={ctx.harness.state(sid)!r} ended={ended.status!r}"
    )
    row.require(
        len(reqs) == 2, f"expected 503 then answer (2 requests), got {len(reqs)}"
    )
    row.require(
        reqs[0].get("response_status") == 503,
        f"first response was not 503: {reqs[0].get('response_status')}",
    )
    row.require(
        reqs[1].get("kind") == "chat",
        f"second response was not an answer: {reqs[1].get('kind')}",
    )
    row.require(busy_seen, "session was never observed busy")
    row.require(
        final_answer_finished_at is not None, "the final answer was never served"
    )
    row.require(
        not early_idle,
        f"session reported idle before the final answer "
        f"(final answer served at +{round(final_answer_finished_at - start_epoch, 3)}s, "
        f"early idle at {early_idle})",
    )
    row.require(bool(idle_obs), "never observed idle after the final answer")
    row.require(
        ended.status == "finished", f"expected ended 'finished', got {ended.status!r}"
    )
    row.require(ctx.harness.state(sid) == "idle", "session not idle at end")


def row_4(ctx: Ctx, row: RowRecorder) -> None:
    """refuses for good → ended error carrying its text."""
    ctx.model.set_script(
        [
            {
                "kind": "error",
                "status": 400,
                "error_message": REFUSAL_TEXT,
                "error_type": "invalid_request_error",
                "error_code": "refusal",
                "repeat": True,
                "delay_s": 0.2,
            }
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-4")
    saw_busy, reached, reason = _drive_turn(
        ctx.client, ctx.harness, sid, "refuse me", timeout_s=30
    )
    reqs = ctx.model.chat_requests(since=base)
    ended = ctx.harness.ended(sid)
    row.note(
        f"saw_busy={saw_busy} wait=({reached},{reason}) chat_requests={len(reqs)} "
        f"ended=({ended.status!r},{ended.text!r})"
    )
    row.require(
        reached and reason == "idle",
        f"session did not settle to idle: {reached},{reason}",
    )
    row.require(
        len(reqs) == 1,
        f"expected a single refused request (no retries), got {len(reqs)}",
    )
    row.require(
        ended.status == "error",
        f"expected ended 'error', got {ended.status!r} ({ended.text})",
    )
    row.require(
        REFUSAL_TEXT in ended.text,
        f"expected refusal text {REFUSAL_TEXT!r} in ended.text, got {ended.text!r}",
    )


def row_5(ctx: Ctx, row: RowRecorder) -> None:
    """stops mid-answer, we abort → ended aborted; context().size is the last true one."""
    ctx.model.set_script(
        [
            {
                "content": "normal answer",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
            {
                "kind": "mid_stream",
                "partial_content": "I started answering but then I stopped...",
                "hold_s": 60.0,
            },
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-5")
    _drive_turn(ctx.client, ctx.harness, sid, "first turn", timeout_s=30)
    before_ctx = ctx.harness.context(sid)
    row.note(f"pre_abort context={before_ctx}")
    row.require(
        before_ctx.used == 1500, f"expected pre-abort used 1500, got {before_ctx.used}"
    )
    ctx.harness.send(sid, "second turn")
    deadline = time.monotonic() + 15.0
    partial_ready = False
    while time.monotonic() < deadline:
        reqs = ctx.model.chat_requests(since=base)
        if len(reqs) >= 2 and reqs[-1].get("partial_sent_at"):
            partial_ready = True
            break
        time.sleep(0.05)
    row.require(partial_ready, "the mid-stream partial response never appeared")
    row.note(
        f"mid_stream_partial_sent=True state_before_abort={ctx.harness.state(sid)!r}"
    )
    t0 = time.time()
    ctx.harness.abort(sid)
    _wait_idle(ctx.client, sid, timeout_s=15.0)
    abort_elapsed = time.time() - t0
    state = ctx.harness.state(sid)
    ended = ctx.harness.ended(sid)
    after_ctx = ctx.harness.context(sid)
    row.note(
        f"abort_elapsed={abort_elapsed:.2f}s state={state!r} ended=({ended.status!r},{ended.text!r}) "
        f"context={after_ctx} (pre_abort size={before_ctx.size}) observed_used={after_ctx.used!r}"
    )
    row.require(state == "idle", f"expected state 'idle' after abort, got {state!r}")
    row.require(
        ended.status == "aborted",
        f"expected ended 'aborted', got {ended.status!r} ({ended.text})",
    )
    row.require(
        after_ctx.size == before_ctx.size and after_ctx.size == oc.CONTEXT_WINDOW,
        f"expected context().size == last true one ({before_ctx.size}), got {after_ctx.size}",
    )


def row_6(ctx: Ctx, row: RowRecorder) -> None:
    """answers the compaction → compact() completed; smaller next request; same handle; no extra turn."""
    long_prompt = "P" * 6000
    long_answer = "A" * 6000
    ctx.model.set_script(
        [
            {
                "content": long_answer,
                "usage": {"prompt_tokens": 1500, "completion_tokens": 2000},
            },
            {
                "content": "SHORT SUMMARY",
                "usage": {"prompt_tokens": 500, "completion_tokens": 5},
            },
            {
                "content": "ok",
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-6")
    _drive_turn(ctx.client, ctx.harness, sid, long_prompt, timeout_s=30)
    first_ctx = ctx.harness.context(sid)
    pre_reqs = ctx.model.chat_requests(since=base)
    row.note(f"first_turn context={first_ctx} chat_requests={len(pre_reqs)}")
    row.require(
        len(pre_reqs) == 1, f"expected 1 pre-compaction request, got {len(pre_reqs)}"
    )
    row.require(
        first_ctx.used == 3500,
        f"expected used 3500 before compaction, got {first_ctx.used}",
    )
    pre_body = pre_reqs[-1].get("body") or {}
    pre_nonsys = _nonsys_chars(pre_body)
    pre_total = _messages_chars(pre_body)
    before_len = len(ctx.client.get_messages(sid))
    delta = ctx.client.open_delta_counter(sid)
    time.sleep(0.3)
    result = ctx.harness.compact(sid)
    time.sleep(0.3)
    asked_events = delta.compacted_count()
    delta.close()
    msgs_after_compact = ctx.client.get_messages(sid)
    newest_info = (
        (msgs_after_compact[-1].get("info") or {}) if msgs_after_compact else {}
    )
    row.note(
        f"pre_compaction_request: nonsys_chars={pre_nonsys} total_chars={pre_total}; "
        f"compact() -> {result}; asked_compaction_session_compacted_events={asked_events}; "
        f"messages {before_len}->{len(msgs_after_compact)} "
        f"newest_summary={newest_info.get('summary')!r} newest_finish={newest_info.get('finish')!r} "
        f"completed_compactions_since={ctx.client.completed_compactions_since(sid, before_len)}"
    )
    row.require(
        result.status == "completed",
        f"expected compact() completed, got {result.status!r}",
    )
    row.require(
        result.used_before == 3500,
        f"expected used_before 3500, got {result.used_before}",
    )
    row.require(
        len(msgs_after_compact) == before_len + 2,
        f"expected 2 messages added by compaction (user + summary), got {len(msgs_after_compact) - before_len}",
    )
    row.require(
        newest_info.get("summary") is True,
        "newest message after compact is not a summary",
    )
    row.require(
        newest_info.get("finish") == "stop" and not newest_info.get("error"),
        f"compaction summary not a completed receipt: finish={newest_info.get('finish')!r} error={newest_info.get('error')!r}",
    )
    row.require(
        ctx.client.completed_compactions_since(sid, before_len) == 1,
        "completed_compactions_since did not count exactly one completed compaction",
    )
    row.require(
        asked_events == 1,
        f"our asked summarize did NOT emit session.compacted as expected: count={asked_events}",
    )
    # same handle: the session id is unchanged and still works
    row.require(ctx.harness.state(sid) == "idle", "session not idle after compact()")
    row.require(
        ctx.harness.ended(sid).status == "finished",
        f"expected ended 'finished' after compact(), got {ctx.harness.ended(sid).status!r}",
    )
    # no extra turn: no request arrives after compact() until we send the next prompt
    count_right_after = ctx.model.request_count(chat=True)
    time.sleep(1.0)
    count_after_wait = ctx.model.request_count(chat=True)
    non_summary_assistants = [
        m
        for m in msgs_after_compact
        if (m.get("info") or {}).get("role") == "assistant"
        and (m.get("info") or {}).get("summary") is not True
    ]
    row.note(
        f"same_handle=True (session unchanged); no_extra_turn: requests_after_compact_wait=+{count_after_wait - count_right_after}, "
        f"non_summary_assistant_messages={len(non_summary_assistants)}"
    )
    row.require(
        count_after_wait == count_right_after,
        f"extra model turn after compact(): {count_after_wait - count_right_after} request(s)",
    )
    row.require(
        len(non_summary_assistants) == 1,
        f"expected 1 non-summary assistant message after compact(), got {len(non_summary_assistants)}",
    )
    # next request really smaller; the asked compaction is marked auto=false in
    # opencode's transcript, so it is never one of its own.
    own_before_next = len(ctx.harness.self_compactions(sid))
    ctx.harness.send(sid, "next")
    saw_busy = _wait_busy(ctx.client, sid, 10.0)
    reached, reason = ctx.client.wait_idle_detailed(
        sid, timeout_s=30, compaction_watermark=0
    )
    self_after = len(ctx.harness.self_compactions(sid))
    post_reqs = ctx.model.chat_requests(since=base)
    next_body = (post_reqs[-1].get("body") or {}) if post_reqs else {}
    post_nonsys = _nonsys_chars(next_body)
    post_total = _messages_chars(next_body)
    row.note(
        f"next_turn wait=({reached},{reason}) self_compactions_after_asked_compaction={self_after} "
        f"(own_before_next={own_before_next}); total_chat_requests={len(post_reqs)} "
        f"request_content={[str(r.get('content') or '')[:20] for r in post_reqs]}; "
        f"next_request_chars: nonsys {pre_nonsys}->{post_nonsys}, total {pre_total}->{post_total}"
    )
    row.require(saw_busy, "next turn never observed busy")
    row.require(
        reached and reason == "idle",
        f"next turn did not reach idle: {reached},{reason}",
    )
    row.require(
        self_after == own_before_next == 0,
        f"our asked compaction was counted as a self-compaction: {self_after}, before {own_before_next}",
    )
    row.require(
        len(post_reqs) == 3,
        f"expected exactly 3 requests (pre, compaction, next), got {len(post_reqs)}",
    )
    row.require(
        post_reqs[1].get("content") == "SHORT SUMMARY",
        "second request was not the compaction request",
    )
    row.require(
        post_nonsys < pre_nonsys,
        f"next request NOT smaller (non-system chars): {post_nonsys} >= {pre_nonsys}",
    )
    row.require(
        post_total < pre_total,
        f"next request NOT smaller (total chars): {post_total} >= {pre_total}",
    )
    row.require(
        ctx.harness.ended(sid).status == "finished",
        f"expected ended 'finished' on next turn, got {ctx.harness.ended(sid).status!r}",
    )


def row_7(ctx: Ctx, row: RowRecorder) -> None:
    """breaks/fails the compaction → compact() failed with a reason; session still works."""
    ctx.model.set_script(
        [
            {
                "content": "first answer",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            },
            {
                "kind": "error",
                "status": 400,
                "error_message": "compaction refused (conformance)",
                "error_type": "invalid_request_error",
                "repeat": True,
                "delay_s": 0.1,
            },
        ]
    )
    sid = ctx.open("conformance-row-7")
    _drive_turn(ctx.client, ctx.harness, sid, "start", timeout_s=30)
    pre_ctx = ctx.harness.context(sid)
    row.note(f"pre_compaction context={pre_ctx}")
    row.require(
        pre_ctx.used == 1200,
        f"expected used 1200 before compaction, got {pre_ctx.used}",
    )
    result = ctx.harness.compact(sid)
    state_after = ctx.harness.state(sid)
    row.note(f"compact() -> {result}; state_after={state_after!r}")
    row.require(
        result.status == "failed", f"expected compact() failed, got {result.status!r}"
    )
    row.require(
        bool(result.reason), "expected a non-empty failure reason from compact()"
    )
    row.require(
        state_after == "idle",
        f"expected state 'idle' after failed compaction, got {state_after!r}",
    )
    # session still works: a normal prompt gets answered on the same session
    ctx.model.replace_script(
        [
            {
                "content": "still works",
                "usage": {"prompt_tokens": 500, "completion_tokens": 50},
            }
        ]
    )
    before_recovery = ctx.model.request_count(chat=True)
    _drive_turn(ctx.client, ctx.harness, sid, "are you alive", timeout_s=30)
    state = ctx.harness.state(sid)
    ended = ctx.harness.ended(sid)
    after_ctx = ctx.harness.context(sid)
    msgs = ctx.client.get_messages(sid)
    assistant_texts = [
        part.get("text")
        for message in msgs
        if (message.get("info") or {}).get("role") == "assistant"
        for part in message.get("parts") or []
        if part.get("type") == "text"
    ]
    newest_summary_flag = (msgs[-1].get("info") or {}).get("summary") if msgs else None
    new_requests = ctx.model.request_count(chat=True) - before_recovery
    row.note(
        f"recovery: state={state!r} ended=({ended.status!r},{ended.text!r}) new_requests={new_requests} "
        f"context={after_ctx} answer_text_seen={'still works' in assistant_texts} "
        f"newest_assistant_summary_flag={newest_summary_flag!r}"
    )
    row.require(state == "idle", f"session not idle after recovery turn: {state!r}")
    row.require(
        ended.status == "finished",
        f"expected ended 'finished' on recovery turn, got {ended.status!r} ({ended.text})",
    )
    row.require(
        "still works" in assistant_texts,
        "session did not produce the recovery answer after failed compaction",
    )
    row.require(new_requests == 1, f"expected 1 recovery request, got {new_requests}")


def row_8(ctx: Ctx, row: RowRecorder) -> None:
    """never answers the compaction → compact() failed at the limit; idle afterwards."""
    model = ctx.model
    model.set_script(
        [
            {
                "content": "before hang",
                "usage": {"prompt_tokens": 800, "completion_tokens": 100},
            },
            {"kind": "hang", "hold_s": 60.0},
        ]
    )
    base = model.request_count(chat=True)
    sid = ctx.open("conformance-row-8")
    try:
        _drive_turn(ctx.client, ctx.harness, sid, "go", timeout_s=30)
        old_limit = serve_client_module.SUMMARIZE_TIMEOUT_S
        serve_client_module.SUMMARIZE_TIMEOUT_S = ROW8_INJECTED_SUMMARIZE_TIMEOUT_S
        try:
            t0 = time.monotonic()
            result = ctx.harness.compact(sid)
            elapsed = time.monotonic() - t0
        finally:
            serve_client_module.SUMMARIZE_TIMEOUT_S = old_limit
        state_after = ctx.harness.state(sid)
        time.sleep(1.0)
        state_held = ctx.harness.state(sid)
        reqs = model.chat_requests(since=base)
        row.note(
            f"injected SUMMARIZE_TIMEOUT_S={ROW8_INJECTED_SUMMARIZE_TIMEOUT_S}s "
            f"(production {old_limit}s); compact() -> {result}; elapsed={elapsed:.2f}s; "
            f"state_immediately_after={state_after!r}; state_after_1s_hold={state_held!r}; "
            f"chat_requests={[(r.get('step_kind'), r.get('hanging'), r.get('response_status')) for r in reqs]}"
        )
        row.require(
            result.status == "failed",
            f"expected compact() failed at the limit, got {result.status!r}",
        )
        row.require(
            "timed out" in result.reason.lower() or "timeout" in result.reason.lower(),
            f"expected a timeout reason, got {result.reason!r}",
        )
        row.require(
            elapsed >= ROW8_INJECTED_SUMMARIZE_TIMEOUT_S * 0.8,
            f"compact() returned before the injected limit: {elapsed:.2f}s < {ROW8_INJECTED_SUMMARIZE_TIMEOUT_S}s",
        )
        # opencode would retry a compaction that never answered: the adapter's
        # abort is what makes the session idle, and it has to stay idle.
        model.release_hangs()
        time.sleep(2.0)
        after = model.request_count(chat=True) - base
        row.note(f"requests after the abort: {after} (the turn and the compaction)")
        row.require(after == 2, f"opencode went on by itself: {after} requests")
        row.require(
            state_after == "idle" and ctx.harness.state(sid) == "idle",
            f"expected state 'idle' after compact() failed at the limit, got {state_after!r}",
        )
    finally:
        model.release_hangs()
        with contextlib.suppress(Exception):
            ctx.client.abort(sid)
        _wait_idle(ctx.client, sid, timeout_s=5.0)


def row_9(ctx: Ctx, row: RowRecorder) -> None:
    """size just below then just above opencode's self-compaction line → none, then exactly one; finished."""
    self_line = context_limit_tokens(oc.MODEL)
    row.note(
        f"opencode self-compaction line = context({oc.CONTEXT_WINDOW}) - "
        f"min(output({oc.OUTPUT_LIMIT}), 32000) = {self_line}"
    )
    row.require(
        self_line == 230144,
        f"expected self-compaction line 230144 from model limits, got {self_line}",
    )
    ctx.model.set_script(
        [
            {
                "content": "below line answer",
                "usage": {"prompt_tokens": 230000, "completion_tokens": 143},
            },
            {
                "content": "above line answer",
                "usage": {"prompt_tokens": 230000, "completion_tokens": 145},
            },
            {
                "content": "SELF COMPACT SUMMARY",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
            },
            {
                "content": "continued after compaction",
                "usage": {"prompt_tokens": 500, "completion_tokens": 50},
            },
            {
                "content": "extra fallback",
                "usage": {"prompt_tokens": 3000, "completion_tokens": 100},
            },
        ]
    )
    base = ctx.model.request_count(chat=True)
    sid = ctx.open("conformance-row-9")
    ctx.harness.send(sid, "below the line")
    busy_b = _wait_busy(ctx.client, sid, 10.0)
    reached_b, reason_b = ctx.client.wait_idle_detailed(
        sid, timeout_s=60, compaction_watermark=0
    )
    sc_b = len(ctx.harness.self_compactions(sid))
    ended_b = ctx.harness.ended(sid)
    ctx_b = ctx.harness.context(sid)
    reqs_b = ctx.model.chat_requests(since=base)
    msgs_b = ctx.client.get_messages(sid)
    row.note(
        f"below_line used=230143: busy={busy_b} wait=({reached_b},{reason_b}) "
        f"self_compactions={sc_b} ended={ended_b.status!r} context={ctx_b} "
        f"requests={[r.get('content') for r in reqs_b]} "
        f"summary_messages={sum(1 for m in msgs_b if (m.get('info') or {}).get('summary') is True)}"
    )
    row.require(busy_b, "below-line turn never observed busy")
    row.require(
        reached_b and reason_b == "idle",
        f"below-line turn did not reach idle: {reached_b},{reason_b}",
    )
    row.require(
        sc_b == 0,
        f"expected no self-compaction below the line (used=230143 < 230144), got {sc_b}",
    )
    row.require(
        ctx_b.used == 230143, f"expected below-line used 230143, got {ctx_b.used}"
    )
    row.require(
        ended_b.status == "finished",
        f"expected below-line ended 'finished', got {ended_b.status!r}",
    )
    row.require(
        len(reqs_b) == 1, f"expected 1 request below the line, got {len(reqs_b)}"
    )
    row.require(
        not any((m.get("info") or {}).get("summary") is True for m in msgs_b),
        "unexpected summary message below the self-compaction line",
    )

    ctx.harness.send(sid, "above the line")
    busy_a = _wait_busy(ctx.client, sid, 10.0)
    reached_a, reason_a = ctx.client.wait_idle_detailed(
        sid, timeout_s=120, compaction_watermark=0
    )
    own = ctx.harness.self_compactions(sid)
    sc_a = len(own)
    ended_a = ctx.harness.ended(sid)
    ctx_a = ctx.harness.context(sid)
    reqs_a = ctx.model.chat_requests(since=base)
    above_reqs = reqs_a[len(reqs_b) :]
    compaction_reqs = [
        r for r in above_reqs if r.get("content") == "SELF COMPACT SUMMARY"
    ]
    msgs_a = ctx.client.get_messages(sid)
    summary_msgs = [m for m in msgs_a if (m.get("info") or {}).get("summary") is True]
    row.note(
        f"above_line used=230145: busy={busy_a} wait=({reached_a},{reason_a}) "
        f"self_compactions={own} ended={ended_a.status!r} context={ctx_a} "
        f"above_requests={[r.get('content') for r in above_reqs]} "
        f"compaction_requests={len(compaction_reqs)} summary_messages={len(summary_msgs)}"
    )
    row.require(busy_a, "above-line turn never observed busy")
    row.require(
        reached_a and reason_a == "idle",
        f"above-line turn did not reach idle: {reached_a},{reason_a}",
    )
    row.require(
        sc_a == 1,
        f"expected exactly one self-compaction above the line (used=230145 >= 230144), got {sc_a}",
    )
    row.require(
        own[0].size_before == 230145 and own[0].duration_ms is not None,
        f"expected opencode's own size 230145 and a duration, got {own[0]}",
    )
    row.require(
        len(compaction_reqs) == 1,
        f"expected exactly one self-compaction model request, got {len(compaction_reqs)}",
    )
    row.require(
        len(summary_msgs) == 1,
        f"expected exactly one summary transcript message, got {len(summary_msgs)}",
    )
    row.require(
        ended_a.status == "finished",
        f"expected ended 'finished' after self-compaction, got {ended_a.status!r} ({ended_a.text})",
    )


def row_10(ctx: Ctx, row: RowRecorder) -> None:
    """nothing after a compaction → context() unknown, not the old number."""
    ctx.model.set_script(
        [
            {
                "content": "answer before compaction",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
            {
                "content": "SHORT SUMMARY",
                "usage": {"prompt_tokens": 500, "completion_tokens": 5},
            },
        ]
    )
    sid = ctx.open("conformance-row-10")
    _drive_turn(ctx.client, ctx.harness, sid, "hello", timeout_s=30)
    before = ctx.harness.context(sid)
    result = ctx.harness.compact(sid)
    after = ctx.harness.context(sid)
    msgs = ctx.client.get_messages(sid)
    newest_summary = (msgs[-1].get("info") or {}).get("summary") if msgs else None
    row.note(
        f"before={before} compact() -> {result} after={after} "
        f"newest_is_summary={newest_summary!r} old_number=1500"
    )
    row.require(
        before.used == 1500, f"expected used 1500 before compaction, got {before.used}"
    )
    row.require(
        result.status == "completed",
        f"expected compact() completed, got {result.status!r}",
    )
    row.require(
        newest_summary is True, "newest message after compaction is not a summary"
    )
    row.require(
        after.used is None,
        f"expected context().used unknown (None) after compaction, got {after.used!r} "
        f"(old number was 1500)",
    )
    row.require(
        after.size == oc.CONTEXT_WINDOW,
        f"expected context().size {oc.CONTEXT_WINDOW}, got {after.size}",
    )


def row_11(ctx: Ctx, row: RowRecorder) -> None:
    """reports the window → context().size equals the configured window (262144)."""
    ctx.model.set_script(
        [
            {
                "content": "window answer",
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        ]
    )
    sid = ctx.open("conformance-row-11")
    _drive_turn(ctx.client, ctx.harness, sid, "hi", timeout_s=30)
    context = ctx.harness.context(sid)
    window_probe = ctx.harness.window_probe()
    version_probe = ctx.harness.version_probe()
    row.note(
        f"context()={context} window_probe={window_probe} version_probe={version_probe!r} "
        f"configured limit.context={oc.CONTEXT_WINDOW} self_compacts_at={ctx.harness.statement.self_compacts_at}"
    )
    row.require(
        context.size == oc.CONTEXT_WINDOW == 262144,
        f"expected context().size == 262144, got {context.size}",
    )
    row.require(
        window_probe == oc.CONTEXT_WINDOW,
        f"expected window_probe == 262144, got {window_probe}",
    )
    row.require(
        version_probe == ctx.expected_version,
        f"expected version_probe == {ctx.expected_version!r}, got {version_probe!r}",
    )


ROWS: list[tuple[int, str, Callable[[Ctx, RowRecorder], None]]] = [
    (1, "answers normally -> state idle, ended finished", row_1),
    (
        2,
        "two-request turn (60,000 then 100,000 prompt w/ 90,000 cached + 5,000 output) -> context().used == 105,000",
        row_2,
    ),
    (3, "fails once with 503 then answers -> state busy the whole time", row_3),
    (4, "refuses for good -> ended error with its text", row_4),
    (
        5,
        "stops mid-answer, we abort -> ended aborted; context().size is the last true one",
        row_5,
    ),
    (
        6,
        "answers the compaction -> compact() completed; next request smaller; same handle; no extra turn",
        row_6,
    ),
    (
        7,
        "breaks/fails the compaction -> compact() failed with a reason; session still works",
        row_7,
    ),
    (
        8,
        "never answers the compaction -> compact() failed at the limit; idle afterwards",
        row_8,
    ),
    (
        9,
        "size just below then just above opencode's self-compaction line -> no, then exactly one; turn finished",
        row_9,
    ),
    (10, "nothing after a compaction -> context() unknown (not an old number)", row_10),
    (
        11,
        "reports the window -> context().size equals the configured window (262144)",
        row_11,
    ),
]


def _print_results(results: list[RowResult]) -> None:
    print()
    print("=" * 100)
    print("ELEVEN-ROW CONFORMANCE TABLE (opencode 1.18.20 vs scripted pretend model)")
    print("=" * 100)
    print(f"{'#':>2} | {'RESULT':6} | ROW")
    print("-" * 100)
    for result in results:
        print(f"{result.number:>2} | {result.status:6} | {result.description}")
        print(f"   evidence: {result.evidence}")
        if result.error:
            print(f"   error: {result.error}")
    print("-" * 100)
    passed = sum(1 for r in results if r.status == "PASS")
    failed = [r.number for r in results if r.status != "PASS"]
    print(f"SUMMARY: {passed}/{len(results)} PASS; FAIL rows: {failed or 'none'}")
    print("=" * 100)


def _print_assumption_2(results: list[RowResult]) -> None:
    row6 = next((r for r in results if r.number == 6), None)
    print()
    print("=" * 100)
    print("ASSUMPTION 2 EVIDENCE (asked vs self compaction marker)")
    print("=" * 100)
    if row6 is None:
        print("row 6 did not run")
        return
    print("row 6 evidence: " + row6.evidence)
    print(
        "Interpretation: opencode sends session.compacted for an asked compaction too, "
        "so that event can't tell the two apart. Its transcript can: the marker message's "
        "compaction part says auto=false for an asked one and auto=true for its own."
    )
    print("=" * 100)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the eleven-row opencode 1.18.20 conformance suite against a pretend model."
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the temp root (opencode config, DB, log) after the run",
    )
    args = parser.parse_args(argv)

    version_output = subprocess.run(
        [str(oc.OPENCODE_BIN), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if version_output != EXPECTED_VERSION:
        raise SystemExit(
            f"expected opencode {EXPECTED_VERSION}, binary reports {version_output!r} "
            f"({oc.OPENCODE_BIN})"
        )

    root = Path(tempfile.mkdtemp(prefix="opencode-11820-conformance-"))
    model = PretendModel().start()
    srv = oc.OpencodeServeProcess(root / "main-serve", model.base_url)
    results: list[RowResult] = []
    print(f"opencode binary: {oc.OPENCODE_BIN}")
    print(f"opencode --version: {version_output}")
    print(f"pretend model: {model.base_url}")
    print(f"temp root: {root}")
    try:
        setup_t0 = time.monotonic()
        serve_url = srv.start()
        setup_elapsed = time.monotonic() - setup_t0
        # The pretend server stands in for the model proxy too: its model list is where
        # harness.model_limits reads the window (harness/model_catalog.py).
        os.environ["BENCH_CONTROL_PROXY_URL"] = model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"
        client = ServeClient(serve_url, timeout=30.0, poll_interval=0.05)
        health = client.health()
        print(
            f"opencode serve: {serve_url} health={json.dumps(health)} "
            f"startup={setup_elapsed:.1f}s",
            flush=True,
        )
        harness = OpencodeHarness(client, model=oc.MODEL, version=version_output)
        ctx = Ctx(
            model=model,
            client=client,
            harness=harness,
            root=root,
            expected_version=version_output,
        )
        for number, description, func in ROWS:
            _settle_sessions(ctx)
            recorder = RowRecorder(number=number, description=description)
            print(f"[row {number}] running: {description}", flush=True)
            row_t0 = time.monotonic()
            try:
                func(ctx, recorder)
                status = "PASS"
                error = ""
            except AssertionError as exc:
                status = "FAIL"
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 - a crashing row is a FAIL with its error
                status = "FAIL"
                error = f"{type(exc).__name__}: {exc}"
            finally:
                _settle_sessions(ctx)
            row_elapsed = time.monotonic() - row_t0
            results.append(
                RowResult(
                    number=number,
                    description=description,
                    status=status,
                    evidence="; ".join(recorder.notes),
                    error=error,
                )
            )
            print(
                f"[row {number}] {status} ({row_elapsed:.1f}s)"
                + (f": {error}" if error else ""),
                flush=True,
            )
    finally:
        srv.stop()
        model.stop()
        if args.keep:
            print(f"kept temp root: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    _print_results(results)
    _print_assumption_2(results)
    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

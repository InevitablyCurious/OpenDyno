"""The 34 harness-neutral conformance rows; every row talks only to the driver
contract (:mod:`tests.conformance.shared.driver`), the scripted pretend model
(``driver.model``) and the harness contract (``driver.harness.*``). A row that
the harness cannot perform calls ``row.cant(...)`` and is reported CANT, never
FAIL.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tests.conformance.shared.driver import Driver
    from tests.conformance.shared.suite import RowRecorder

REFUSAL_TEXT = "I refuse to answer this request (conformance refusal)"
# Row 8 only: a short injected copy of the harness's compaction timeout. The
# production value is never lowered globally; this is patched per call.
ROW8_INJECTED_COMPACT_TIMEOUT_S = 4.0
# The scripted model's compaction answer for a driver whose primer carries no
# "summary" key (a harness that does not require a summary template).
DEFAULT_COMPACTION_SUMMARY = "SHORT SUMMARY"


def _compaction_summary(primer: dict[str, Any]) -> str:
    """The scripted model's compaction answer: the driver's primer ``summary``."""
    return str(primer.get("summary") or DEFAULT_COMPACTION_SUMMARY)


# ── step builders and small probes ──────────────────────────────────────────


def _usage_step(
    step: dict[str, Any],
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    cached_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    delay_s: float = 0.2,
) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }
    if cached_tokens is not None:
        usage["cached_tokens"] = cached_tokens
    if reasoning_tokens is not None:
        usage["reasoning_tokens"] = reasoning_tokens
    return {**step, "usage": usage, "delay_s": delay_s}


def _chat_step(
    content: str,
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    cached_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    delay_s: float = 0.2,
    **extra: Any,
) -> dict[str, Any]:
    return _usage_step(
        {"content": content, **extra},
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        reasoning_tokens=reasoning_tokens,
        delay_s=delay_s,
    )


def _tool_step(
    tool_calls: list[dict[str, Any]],
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    cached_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    delay_s: float = 0.2,
) -> dict[str, Any]:
    return _usage_step(
        {"tool_calls": tool_calls},
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        reasoning_tokens=reasoning_tokens,
        delay_s=delay_s,
    )


def _messages_chars(body: dict[str, Any]) -> int:
    return len(json.dumps(body.get("messages") or []))


def _nonsys_chars(body: dict[str, Any]) -> int:
    return sum(
        len(json.dumps(message))
        for message in body.get("messages") or []
        if message.get("role") != "system"
    )


def _helper_snapshot(driver: Driver, session: str) -> list[dict[str, Any]]:
    """One live.jsonl-shaped snapshot of the lead's helpers; never fails a row."""
    with contextlib.suppress(Exception):
        return driver.record_helper_lines(session)
    return []


def _trim_helper_lines(
    lines: list[dict[str, Any]], *, limit: int = 24
) -> list[dict[str, Any]]:
    """Keep the first line of each distinct whole-truth signature, small."""
    seen: set[tuple[Any, ...]] = set()
    kept: list[dict[str, Any]] = []
    for line in lines:
        signature = (
            line.get("helper_id"),
            line.get("round"),
            line.get("name"),
            line.get("agent"),
            line.get("state"),
            line.get("used"),
            line.get("size"),
            line.get("lead_waiting"),
            line.get("error"),
        )
        if signature in seen:
            continue
        seen.add(signature)
        kept.append(line)
        if len(kept) >= limit:
            break
    return kept


# ── the 34 rows ─────────────────────────────────────────────────────────────


def row_1(driver: Driver, row: RowRecorder) -> None:
    """answers normally → state idle, ended finished."""
    driver.model.set_script(
        [
            {
                "content": "Hello from the pretend model.",
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        ]
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-1")
    saw_busy, reached, reason = driver.send_and_wait(sid, "say hello", timeout_s=30)
    state = driver.harness.state(sid)
    ended = driver.harness.ended(sid)
    context = driver.harness.context(sid)
    reqs = driver.model.chat_requests(since=base)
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


def row_2(driver: Driver, row: RowRecorder) -> None:
    """two-request turn: 60,000 prompt then 100,000 prompt (90,000 cached) + 5,000 output."""
    driver.model.set_script(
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
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-2")
    _saw_busy, reached, reason = driver.send_and_wait(
        sid, "Please read hello.txt", timeout_s=60
    )
    reqs = driver.model.chat_requests(since=base)
    context = driver.harness.context(sid)
    msgs = driver.read_messages(sid)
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


def row_3(driver: Driver, row: RowRecorder) -> None:
    """fails once with 503 then answers → state busy the whole time."""
    driver.model.set_script(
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
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-3")
    start_epoch = time.time()
    driver.harness.send(sid, "retry test")
    busy_seen = False
    busy_at: float | None = None
    observations: list[tuple[float, bool]] = []
    final_answer_finished_at: float | None = None
    deadline = time.monotonic() + 40.0
    while time.monotonic() < deadline:
        busy = driver.session_busy(sid)
        now = time.time()
        if busy:
            if not busy_seen:
                busy_at = now
            busy_seen = True
            observations.append((now, True))
        elif busy_seen:
            observations.append((now, False))
        for req in driver.model.chat_requests(since=base):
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
    reqs = driver.model.chat_requests(since=base)
    idle_obs = [round(t - start_epoch, 3) for t, busy in observations if not busy]
    early_idle = [
        round(t - start_epoch, 3)
        for t, busy in observations
        if (not busy)
        and final_answer_finished_at is not None
        and t < final_answer_finished_at
    ]
    ended = driver.harness.ended(sid)
    row.note(
        f"requests={[(r.get('step_kind'), r.get('response_status'), r.get('content')) for r in reqs]} "
        f"busy_first_seen=+{round(busy_at - start_epoch, 3) if busy_at else None}s "
        f"polls={len(observations)} "
        f"final_answer_finished=+{round(final_answer_finished_at - start_epoch, 3) if final_answer_finished_at else None}s "
        f"idle_observations={idle_obs} early_idle_before_final={early_idle} "
        f"final_state={driver.harness.state(sid)!r} ended={ended.status!r}"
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
    row.require(driver.harness.state(sid) == "idle", "session not idle at end")


def row_4(driver: Driver, row: RowRecorder) -> None:
    """refuses for good → ended error carrying its text."""
    driver.model.set_script(
        [
            {
                "kind": "error",
                "status": 400,
                "error_message": REFUSAL_TEXT,
                "error_type": "invalid_request_error",
                "error_code": "refusal",
                "repeat": True,
                "delay_s": 0.0,
            }
        ]
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-4")
    saw_busy, reached, reason = driver.send_and_wait(sid, "refuse me", timeout_s=30)
    reqs = driver.model.chat_requests(since=base)
    ended = driver.harness.ended(sid)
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


def row_5(driver: Driver, row: RowRecorder) -> None:
    """stops mid-answer, we abort → ended aborted; context().size is the last true one."""
    driver.model.set_script(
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
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-5")
    driver.send_and_wait(sid, "first turn", timeout_s=30)
    before_ctx = driver.harness.context(sid)
    row.note(f"pre_abort context={before_ctx}")
    row.require(
        before_ctx.used == 1500, f"expected pre-abort used 1500, got {before_ctx.used}"
    )
    driver.harness.send(sid, "second turn")
    deadline = time.monotonic() + 15.0
    partial_ready = False
    while time.monotonic() < deadline:
        reqs = driver.model.chat_requests(since=base)
        if len(reqs) >= 2 and reqs[-1].get("partial_sent_at"):
            partial_ready = True
            break
        time.sleep(0.05)
    row.require(partial_ready, "the mid-stream partial response never appeared")
    row.note(
        f"mid_stream_partial_sent=True state_before_abort={driver.harness.state(sid)!r}"
    )
    t0 = time.time()
    driver.harness.abort(sid)
    driver.wait_idle(sid, timeout_s=15.0)
    abort_elapsed = time.time() - t0
    state = driver.harness.state(sid)
    ended = driver.harness.ended(sid)
    after_ctx = driver.harness.context(sid)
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
        after_ctx.size == before_ctx.size and after_ctx.size == driver.context_window,
        f"expected context().size == last true one ({before_ctx.size}), got {after_ctx.size}",
    )


def row_6(driver: Driver, row: RowRecorder) -> None:
    """answers the compaction → compact() completed; smaller next request; same handle; no extra turn."""
    if not driver.harness.statement.can_compact:
        row.cant("harness cannot compact (can_compact is False)")
    if not driver.compact_reaches_model:
        row.cant(
            "Hermes manual compress is message-count-gated (noops below ~8 messages); "
            "this row's short transcript cannot reach the model to summarize"
        )
    primer = driver.compaction_primer()
    long_prompt = primer["long_prompt"]
    long_answer = primer["long_answer"]
    summary = _compaction_summary(primer)
    driver.model.set_script(
        [
            {
                "content": long_answer,
                "usage": {"prompt_tokens": 1500, "completion_tokens": 2000},
            },
            {
                "content": summary,
                "usage": {"prompt_tokens": 500, "completion_tokens": 5},
            },
            {
                "content": "ok",
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            },
        ]
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-6")
    driver.send_and_wait(sid, long_prompt, timeout_s=30)
    first_ctx = driver.harness.context(sid)
    pre_reqs = driver.model.chat_requests(since=base)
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
    before_len = len(driver.read_messages(sid))
    delta = driver.open_compaction_counter(sid)
    time.sleep(0.3)
    result = driver.harness.compact(sid)
    time.sleep(0.3)
    asked_events = delta.compacted_count()
    delta.close()
    msgs_after_compact = driver.read_messages(sid)
    newest_info = (
        (msgs_after_compact[-1].get("info") or {}) if msgs_after_compact else {}
    )
    row.note(
        f"pre_compaction_request: nonsys_chars={pre_nonsys} total_chars={pre_total}; "
        f"compact() -> {result}; asked_compaction_session_compacted_events={asked_events}; "
        f"messages {before_len}->{len(msgs_after_compact)} "
        f"newest_summary={newest_info.get('summary')!r} newest_finish={newest_info.get('finish')!r} "
        f"completed_compactions_since={driver.completed_compactions_since(sid, before_len)}"
    )
    row.require(
        result.status == "completed",
        f"expected compact() completed, got {result.status!r}",
    )
    row.require(
        result.used_before == 3500,
        f"expected used_before 3500, got {result.used_before}",
    )
    if driver.compaction_summary_visible:
        row.require(
            len(msgs_after_compact)
            == before_len + driver.compaction_added_message_count,
            f"expected {driver.compaction_added_message_count} messages added by "
            f"compaction, got {len(msgs_after_compact) - before_len}",
        )
        row.require(
            newest_info.get("summary") is True,
            "newest message after compact is not a summary",
        )
        row.require(
            newest_info.get("finish") == "stop" and not newest_info.get("error"),
            f"compaction summary not a completed receipt: finish={newest_info.get('finish')!r} error={newest_info.get('error')!r}",
        )
    else:
        row.note(
            "compaction transcript shape not checked: this harness leaves no "
            f"summary message (messages {before_len}->{len(msgs_after_compact)})"
        )
    row.require(
        driver.completed_compactions_since(sid, before_len) == 1,
        "completed_compactions_since did not count exactly one completed compaction",
    )
    row.require(
        asked_events == 1,
        f"our asked compaction did NOT emit session.compaction.ended as expected: count={asked_events}",
    )
    # same handle: the session id is unchanged and still works
    row.require(driver.harness.state(sid) == "idle", "session not idle after compact()")
    row.require(
        driver.harness.ended(sid).status == "finished",
        f"expected ended 'finished' after compact(), got {driver.harness.ended(sid).status!r}",
    )
    # no extra turn: no request arrives after compact() until we send the next prompt
    count_right_after = driver.model.request_count(chat=True)
    time.sleep(1.0)
    count_after_wait = driver.model.request_count(chat=True)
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
    own_before_next = len(driver.harness.self_compactions(sid))
    driver.harness.send(sid, "next")
    saw_busy = driver.wait_busy(sid, 10.0)
    reached, reason = driver.wait_idle_detailed(
        sid, timeout_s=30, compaction_watermark=0
    )
    self_after = len(driver.harness.self_compactions(sid))
    post_reqs = driver.model.chat_requests(since=base)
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
        post_reqs[1].get("content") == summary,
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
        driver.harness.ended(sid).status == "finished",
        f"expected ended 'finished' on next turn, got {driver.harness.ended(sid).status!r}",
    )


def row_7(driver: Driver, row: RowRecorder) -> None:
    """breaks/fails the compaction → compact() failed with a reason; session still works."""
    if not driver.harness.statement.can_compact:
        row.cant("harness cannot compact (can_compact is False)")
    if not driver.compact_reaches_model:
        row.cant(
            "Hermes manual compress is message-count-gated (noops below ~8 messages); "
            "this row's short transcript cannot reach the model to summarize"
        )
    primer = driver.compaction_primer()
    driver.model.set_script(
        [
            {
                "content": primer["long_answer"],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            },
            {
                "kind": "error",
                "status": 400,
                "error_message": "compaction refused (conformance)",
                "error_type": "invalid_request_error",
                "repeat": True,
                "delay_s": 0.0,
            },
        ]
    )
    sid = driver.new_session("conformance-row-7")
    driver.send_and_wait(sid, primer["long_prompt"], timeout_s=30)
    pre_ctx = driver.harness.context(sid)
    row.note(f"pre_compaction context={pre_ctx}")
    row.require(
        pre_ctx.used == 1200,
        f"expected used 1200 before compaction, got {pre_ctx.used}",
    )
    result = driver.harness.compact(sid)
    state_after = driver.harness.state(sid)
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
    driver.model.replace_script(
        [
            {
                "content": "still works",
                "usage": {"prompt_tokens": 500, "completion_tokens": 50},
            }
        ]
    )
    before_recovery = driver.model.request_count(chat=True)
    driver.send_and_wait(sid, "are you alive", timeout_s=30)
    state = driver.harness.state(sid)
    ended = driver.harness.ended(sid)
    after_ctx = driver.harness.context(sid)
    msgs = driver.read_messages(sid)
    assistant_texts = [
        part.get("text")
        for message in msgs
        if (message.get("info") or {}).get("role") == "assistant"
        for part in message.get("parts") or []
        if part.get("type") == "text"
    ]
    newest_summary_flag = (msgs[-1].get("info") or {}).get("summary") if msgs else None
    new_requests = driver.model.request_count(chat=True) - before_recovery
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


def row_8(driver: Driver, row: RowRecorder) -> None:
    """never answers the compaction → compact() failed at the limit; idle afterwards."""
    if not driver.harness.statement.can_compact:
        row.cant("harness cannot compact (can_compact is False)")
    if not driver.compact_reaches_model:
        row.cant(
            "Hermes manual compress is message-count-gated (noops below ~8 messages); "
            "this row's short transcript cannot reach the model to summarize"
        )
    primer = driver.compaction_primer()
    model = driver.model
    model.set_script(
        [
            {
                "content": primer["long_answer"],
                "usage": {"prompt_tokens": 800, "completion_tokens": 100},
            },
            {"kind": "hang", "hold_s": 60.0},
        ]
    )
    base = model.request_count(chat=True)
    sid = driver.new_session("conformance-row-8")
    try:
        driver.send_and_wait(sid, primer["long_prompt"], timeout_s=30)
        with driver.inject_compact_timeout(ROW8_INJECTED_COMPACT_TIMEOUT_S):
            t0 = time.monotonic()
            result = driver.harness.compact(sid)
            elapsed = time.monotonic() - t0
        state_after = driver.harness.state(sid)
        time.sleep(1.0)
        state_held = driver.harness.state(sid)
        reqs = model.chat_requests(since=base)
        row.note(
            f"injected compact timeout={ROW8_INJECTED_COMPACT_TIMEOUT_S}s "
            f"(production {driver.compact_timeout_s}s); compact() -> {result}; elapsed={elapsed:.2f}s; "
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
            elapsed >= ROW8_INJECTED_COMPACT_TIMEOUT_S * 0.8,
            f"compact() returned before the injected limit: {elapsed:.2f}s < {ROW8_INJECTED_COMPACT_TIMEOUT_S}s",
        )
        # the harness would retry a compaction that never answered: the adapter's
        # abort is what makes the session idle, and it has to stay idle.
        model.release_hangs()
        time.sleep(2.0)
        after = model.request_count(chat=True) - base
        row.note(f"requests after the abort: {after} (the turn and the compaction)")
        row.require(after == 2, f"harness went on by itself: {after} requests")
        row.require(
            state_after == "idle" and driver.harness.state(sid) == "idle",
            f"expected state 'idle' after compact() failed at the limit, got {state_after!r}",
        )
    finally:
        model.release_hangs()
        with contextlib.suppress(Exception):
            driver.harness.abort(sid)
        driver.wait_idle(sid, timeout_s=5.0)


def row_9(driver: Driver, row: RowRecorder) -> None:
    """size just below then just above the harness's self-compaction line → none, then exactly one; finished."""
    if driver.harness.statement.self_compaction != "reported":
        row.cant(
            f"harness does not report its self-compaction line "
            f"(self_compaction={driver.harness.statement.self_compaction!r})"
        )
    self_line = driver.self_compacts_at
    primer = driver.compaction_primer()
    summary = _compaction_summary(primer)
    # Below the line: completion 0 keeps the newest turn's whole size exactly
    # self_line - 1 with its prompt under the line too, so a harness that
    # precomputes a background compaction near its line makes no extra request.
    below_used = self_line - 1
    above_used = self_line + 1
    row.note(
        f"self-compaction line = {self_line} (context window {driver.context_window})"
    )
    driver.model.set_script(
        [
            {
                "content": "below line answer",
                "usage": {
                    "prompt_tokens": self_line - 1,
                    "completion_tokens": 0,
                },
            },
            {
                # A tool call keeps the turn going for one more step, where the
                # harness evaluates its self-compaction line.
                "content": "above line answer",
                "tool_calls": [{"name": "read", "arguments": {"path": "hello.txt"}}],
                "usage": {
                    "prompt_tokens": self_line + 1 - 145,
                    "completion_tokens": 145,
                },
            },
            {
                "content": summary,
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
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-9")
    driver.harness.send(sid, "below the line")
    busy_b = driver.wait_busy(sid, 10.0)
    reached_b, reason_b = driver.wait_idle_detailed(
        sid, timeout_s=60, compaction_watermark=0
    )
    sc_b = len(driver.harness.self_compactions(sid))
    ended_b = driver.harness.ended(sid)
    ctx_b = driver.harness.context(sid)
    reqs_b = driver.model.chat_requests(since=base)
    msgs_b = driver.read_messages(sid)
    row.note(
        f"below_line used={below_used}: busy={busy_b} wait=({reached_b},{reason_b}) "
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
        f"expected no self-compaction below the line (used={below_used} < {self_line}), got {sc_b}",
    )
    row.require(
        ctx_b.used == below_used,
        f"expected below-line used {below_used}, got {ctx_b.used}",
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

    # The above-line turn runs on its own fresh session so the crossing turn's
    # assistant message stands before the compaction receipt (a harness may
    # drop the crossing step from a session that already has a previous turn).
    sid_above = driver.new_session("conformance-row-9-above")
    driver.harness.send(sid_above, "above the line")
    busy_a = driver.wait_busy(sid_above, 10.0)
    reached_a, reason_a = driver.wait_idle_detailed(
        sid_above, timeout_s=120, compaction_watermark=0
    )
    own = driver.harness.self_compactions(sid_above)
    sc_a = len(own)
    ended_a = driver.harness.ended(sid_above)
    ctx_a = driver.harness.context(sid_above)
    reqs_a = driver.model.chat_requests(since=base)
    above_reqs = reqs_a[len(reqs_b) :]
    compaction_reqs = [r for r in above_reqs if r.get("content") == summary]
    msgs_a = driver.read_messages(sid_above)
    summary_msgs = [m for m in msgs_a if (m.get("info") or {}).get("summary") is True]
    row.note(
        f"above_line used={above_used}: busy={busy_a} wait=({reached_a},{reason_a}) "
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
        f"expected exactly one self-compaction above the line (used={above_used} >= {self_line}), got {sc_a}",
    )
    row.require(
        own[0].size_before == above_used
        and (own[0].duration_ms is None or own[0].duration_ms >= 0),
        f"expected the harness's own size {above_used} and a valid duration, got {own[0]}",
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


def row_10(driver: Driver, row: RowRecorder) -> None:
    """nothing after a compaction → context() unknown, not the old number."""
    if not driver.compact_reaches_model:
        row.cant(
            "Hermes manual compress is message-count-gated (noops below ~8 messages); "
            "this row's short transcript cannot reach the model to summarize"
        )
    primer = driver.compaction_primer()
    summary = _compaction_summary(primer)
    driver.model.set_script(
        [
            {
                "content": primer["long_answer"],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            },
            {
                "content": summary,
                "usage": {"prompt_tokens": 500, "completion_tokens": 5},
            },
        ]
    )
    sid = driver.new_session("conformance-row-10")
    driver.send_and_wait(sid, primer["long_prompt"], timeout_s=30)
    before = driver.harness.context(sid)
    result = driver.harness.compact(sid)
    after = driver.harness.context(sid)
    msgs = driver.read_messages(sid)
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
    if driver.compaction_summary_visible:
        row.require(
            newest_summary is True, "newest message after compaction is not a summary"
        )
    else:
        row.note(
            "newest message after compaction is not a summary "
            f"(newest_is_summary={newest_summary!r}): this harness leaves no "
            "summary message; skipped"
        )
    row.require(
        after.used is None,
        f"expected context().used unknown (None) after compaction, got {after.used!r} "
        f"(old number was 1500)",
    )
    row.require(
        after.size == driver.context_window,
        f"expected context().size {driver.context_window}, got {after.size}",
    )


def row_11(driver: Driver, row: RowRecorder) -> None:
    """reports the window → context().size equals the configured window (262144)."""
    driver.model.set_script(
        [
            {
                "content": "window answer",
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        ]
    )
    sid = driver.new_session("conformance-row-11")
    driver.send_and_wait(sid, "hi", timeout_s=30)
    context = driver.harness.context(sid)
    window_probe = driver.read_window()
    version_probe = driver.read_version()
    row.note(
        f"context()={context} window_probe={window_probe} version_probe={version_probe!r} "
        f"configured limit.context={driver.context_window} self_compacts_at={driver.self_compacts_at}"
    )
    row.require(
        context.size == driver.context_window == 262144,
        f"expected context().size == 262144, got {context.size}",
    )
    row.require(
        window_probe == driver.context_window,
        f"expected window_probe == 262144, got {window_probe}",
    )
    row.require(
        version_probe == driver.expected_version,
        f"expected version_probe == {driver.expected_version!r}, got {version_probe!r}",
    )


# ── helpers rows ────────────────────────────────────────────────────────────
def row_12(driver: Driver, row: RowRecorder) -> None:
    """helpers off -> helper tool is not offered and nothing starts."""
    with driver.no_helpers_serve():
        driver.model.set_scripts(
            {
                None: [
                    _tool_step(
                        [
                            driver.helper_tool_call(
                                "Write one.txt", "[H1] write one.txt"
                            )
                        ],
                        prompt_tokens=20000,
                        delay_s=0.1,
                    ),
                    _chat_step("All done anyway.", prompt_tokens=20000, delay_s=0.1),
                ],
                "H1": [_chat_step("should not happen", prompt_tokens=100, delay_s=0.1)],
            }
        )
        base = driver.model.request_count(chat=True)
        sid = driver.new_session("conformance-row-12")
        driver.harness.send(sid, "do the work")
        saw_busy = driver.wait_busy(sid, 10.0)
        reached = driver.wait_family_idle(sid, timeout_s=20.0)
        reqs = driver.model.chat_requests(since=base)
        tools_have_task = []
        for request in reqs:
            body = request.get("body") or {}
            names = [
                tool.get("function", {}).get("name")
                for tool in body.get("tools") or []
                if isinstance(tool, dict)
            ]
            tools_have_task.append(driver.helper_tool_name in names)
        children = driver.children(sid)
        helpers = driver.harness.helpers(sid)
        state = driver.harness.state(sid)
        ended = driver.harness.ended(sid)
        h1_requests = driver.model.chat_requests(since=base, key="H1")
        row.note(
            f"saw_busy={saw_busy} wait_idle={reached} state={state!r} ended={ended.status!r} "
            f"children={children} helpers={helpers} requests={len(reqs)} "
            f"tools_have_task={tools_have_task} h1_requests={len(h1_requests)}"
        )
        row.require(saw_busy, "lead never observed busy")
        row.require(reached, "lead turn never settled idle")
        row.require(len(reqs) >= 1, "the lead's model was never asked")
        row.require(
            not any(tools_have_task),
            f"with helpers denied the helper tool was still offered: {tools_have_task}",
        )
        row.require(not children, f"a child session was created: {children}")
        row.require(not helpers, f"helpers() not empty: {helpers}")
        row.require(
            ended.status == "finished",
            f"expected ended 'finished', got {ended.status!r} ({ended.text})",
        )
        row.require(state == "idle", f"expected state 'idle', got {state!r}")
        row.require(
            not h1_requests, f"the helper conversation was asked: {h1_requests}"
        )


def row_13(driver: Driver, row: RowRecorder) -> None:
    """one helper: lead 20,000; helper 60,000 then 90,000; newest, not a sum."""
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Write one.txt", "[H1] write one.txt")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                _tool_step(
                    [{"name": "read", "arguments": {"filePath": "hello.txt"}}],
                    prompt_tokens=60000,
                    delay_s=0.3,
                ),
                _chat_step("helper done", prompt_tokens=90000, delay_s=2.0),
            ],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-13")
    driver.harness.send(sid, "do the work")
    saw_busy = driver.wait_busy(sid, 10.0)
    helper_used_trace: list[int | None] = []
    working_states: set[str] = set()
    captured: list[dict[str, Any]] = []
    last_snapshot = 0.0
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        state = driver.harness.state(sid)
        now = time.monotonic()
        if helpers and now - last_snapshot >= 0.15:
            last_snapshot = now
            captured.extend(_helper_snapshot(driver, sid))
        if helpers:
            helper = helpers[0]
            helper_used_trace.append(helper.used)
            if helper.state == "working":
                working_states.add(state)
        if (
            helpers
            and all(item.state == "finished" for item in helpers)
            and state == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.05)
    captured.extend(_helper_snapshot(driver, sid))
    driver.save_helper_fixture(13, _trim_helper_lines(captured))
    helpers = driver.harness.helpers(sid)
    expected_name = driver.expected_helper_name("Write one.txt", "[H1] write one.txt")
    context = driver.harness.context(sid)
    ended = driver.harness.ended(sid)
    state = driver.harness.state(sid)
    h1_requests = driver.model.chat_requests(since=base, key="H1")
    observed: list[int] = []
    for value in helper_used_trace:
        if value is not None and (not observed or observed[-1] != value):
            observed.append(value)
    row.note(
        f"saw_busy={saw_busy} state={state!r} helpers={[(h.name, h.state, h.used) for h in helpers]} "
        f"observed_used_trace={observed} working_states={sorted(working_states)} "
        f"lead_context={context} ended={ended.status!r} h1_requests={len(h1_requests)}"
    )
    row.require(saw_busy, "lead never observed busy")
    row.require(len(helpers) == 1, f"expected one helper, got {len(helpers)}")
    helper = helpers[0]
    row.require(
        helper.name == expected_name,
        f"expected helper name {expected_name!r}, got {helper.name!r}",
    )
    row.require(
        helper.state == "finished",
        f"expected helper finished, got {helper.state!r} ({helper.error})",
    )
    row.require(
        working_states
        and working_states <= {"busy", "waiting"}
        and "idle" not in working_states,
        f"state while the helper worked was not busy/waiting: {sorted(working_states)}",
    )
    row.require(
        observed == [60000, 90000],
        f"expected helper used to go 60000 then 90000 (never 150000), got {observed} "
        f"(raw trace tail {helper_used_trace[-8:]})",
    )
    row.require(
        helper.used == 90000,
        f"expected newest helper used 90000, got {helper.used}",
    )
    row.require(
        context.used == 20000,
        f"expected lead context().used 20000 (its own only), got {context.used}",
    )
    row.require(
        ended.status == "finished",
        f"expected lead ended 'finished', got {ended.status!r} ({ended.text})",
    )
    row.require(
        len(h1_requests) == 2,
        f"expected two helper requests keyed H1, got {len(h1_requests)}",
    )


def row_14(driver: Driver, row: RowRecorder) -> None:
    """three helpers at once, ending in another order; each keeps its numbers."""
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    driver.helper_tool_calls(
                        [
                            ("Rules", "[H1] rules"),
                            ("Page", "[H2] page"),
                            ("Server", "[H3] server"),
                        ]
                    ),
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [_chat_step("A done", prompt_tokens=1100, delay_s=2.5)],
            "H2": [_chat_step("B done", prompt_tokens=2200, delay_s=0.5)],
            "H3": [_chat_step("C done", prompt_tokens=3300, delay_s=1.5)],
        }
    )
    sid = driver.new_session("conformance-row-14")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    all_working_at_once = False
    captured: list[dict[str, Any]] = []
    last_snapshot = 0.0
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        now = time.monotonic()
        if helpers and now - last_snapshot >= 0.15:
            last_snapshot = now
            captured.extend(_helper_snapshot(driver, sid))
        if len(helpers) == 3 and all(item.state == "working" for item in helpers):
            all_working_at_once = True
        if (
            len(helpers) == 3
            and all(item.state in ("finished", "error", "aborted") for item in helpers)
            and driver.harness.state(sid) == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.03)
    captured.extend(_helper_snapshot(driver, sid))
    driver.save_helper_fixture(14, _trim_helper_lines(captured))
    helpers = driver.harness.helpers(sid)
    by_name = {item.name: item for item in helpers}
    started_order = [item.name for item in helpers]
    ended_order = [item.name for item in sorted(helpers, key=lambda h: h.ended or 0)]
    expected_used = {
        driver.expected_helper_name("Rules", "[H1] rules"): 1100,
        driver.expected_helper_name("Page", "[H2] page"): 2200,
        driver.expected_helper_name("Server", "[H3] server"): 3300,
    }
    row.note(
        f"helpers={[(h.id, h.name, h.state, h.used) for h in helpers]} "
        f"distinct_ids={len({h.id for h in helpers})} all_working_at_once={all_working_at_once} "
        f"started_order={started_order} ended_order={ended_order} "
        f"state={driver.harness.state(sid)!r} ended={driver.harness.ended(sid).status!r}"
    )
    row.require(len(helpers) == 3, f"expected three helpers, got {len(helpers)}")
    row.require(
        len({item.id for item in helpers}) == 3, "helper ids are not three distinct ids"
    )
    row.require(all_working_at_once, "never saw all three working at one moment")
    row.require(
        started_order != ended_order,
        f"helpers ended in the same order they started: {started_order}",
    )
    for name, expected in expected_used.items():
        helper = by_name.get(name)
        row.require(helper is not None, f"helper {name!r} missing: {helpers}")
        row.require(
            helper.state == "finished",
            f"helper {name!r} not finished: {helper.state!r} ({helper.error})",
        )
        row.require(
            helper.used == expected,
            f"helper {name!r} expected used {expected}, got {helper.used}",
        )
    row.require(
        driver.harness.state(sid) == "idle",
        f"expected state idle, got {driver.harness.state(sid)!r}",
    )
    row.require(
        driver.harness.ended(sid).status == "finished",
        f"expected lead finished, got {driver.harness.ended(sid).status!r}",
    )


def row_15(driver: Driver, row: RowRecorder) -> None:
    """one of three helpers fails for good (400): that one error, others finished."""
    refusal = "bad request from the model"
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                        driver.helper_tool_call("Server", "[H3] server"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [_chat_step("A done", prompt_tokens=1100, delay_s=1.0)],
            "H2": [
                {
                    "kind": "error",
                    "status": 400,
                    "error_message": refusal,
                    "error_type": "invalid_request_error",
                    "repeat": True,
                    "delay_s": 0.0,
                }
            ],
            "H3": [_chat_step("C done", prompt_tokens=3300, delay_s=1.5)],
        }
    )
    sid = driver.new_session("conformance-row-15")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    captured: list[dict[str, Any]] = []
    last_snapshot = 0.0
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        now = time.monotonic()
        if helpers and now - last_snapshot >= 0.15:
            last_snapshot = now
            captured.extend(_helper_snapshot(driver, sid))
        if (
            len(helpers) == 3
            and all(item.state in ("finished", "error", "aborted") for item in helpers)
            and driver.harness.state(sid) == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.05)
    captured.extend(_helper_snapshot(driver, sid))
    driver.save_helper_fixture(15, _trim_helper_lines(captured))
    helpers = driver.harness.helpers(sid)
    by_name = {item.name: item for item in helpers}
    ended = driver.harness.ended(sid)
    state = driver.harness.state(sid)
    row.note(
        f"helpers={[(h.name, h.state, (h.error or '')[:80]) for h in helpers]} "
        f"lead_state={state!r} lead_ended={ended.status!r} h2_requests={len(driver.model.chat_requests(key='H2'))}"
    )
    row.require(len(helpers) == 3, f"expected three helpers, got {len(helpers)}")
    failed_name = driver.expected_helper_name("Page", "[H2] page")
    failed = by_name.get(failed_name)
    row.require(failed is not None, f"helper {failed_name!r} missing: {helpers}")
    row.require(
        failed.state == "error",
        f"expected failed helper state 'error', got {failed.state!r}",
    )
    row.require(
        refusal in (failed.error or ""),
        f"expected failure text {refusal!r} on helper, got {failed.error!r}",
    )
    for name, expected in (
        (driver.expected_helper_name("Rules", "[H1] rules"), 1100),
        (driver.expected_helper_name("Server", "[H3] server"), 3300),
    ):
        helper = by_name.get(name)
        row.require(helper is not None, f"helper {name!r} missing")
        row.require(
            helper.state == "finished",
            f"helper {name!r} expected finished, got {helper.state!r} ({helper.error})",
        )
        row.require(
            helper.used == expected,
            f"helper {name!r} expected used {expected}, got {helper.used}",
        )
    row.require(state == "idle", f"expected lead/idle, got {state!r}")
    row.require(
        ended.status == "finished",
        f"expected lead ended 'finished', got {ended.status!r} ({ended.text})",
    )


def row_16(driver: Driver, row: RowRecorder) -> None:
    """stop one helper alone -> that one aborted; the lead goes on."""
    if not driver.stop_one_supported:
        row.cant("harness cannot stop one helper alone")
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                {
                    "kind": "mid_stream",
                    "partial_content": "working",
                    "hold_s": 30.0,
                    "delay_s": 0.2,
                }
            ],
            "H2": [_chat_step("B done", prompt_tokens=2200, delay_s=1.5)],
        }
    )
    sid = driver.new_session("conformance-row-16")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    stopped_id = ""
    rules_name = driver.expected_helper_name("Rules", "[H1] rules")
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        rules = next((h for h in helpers if h.name == rules_name), None)
        if rules is not None and rules.state == "working":
            stopped_id = rules.id
            driver.harness.stop_helper(sid, rules.id)
            break
        time.sleep(0.02)
    reached = driver.wait_family_idle(sid, timeout_s=20.0)
    driver.model.release_hangs()
    helpers = driver.harness.helpers(sid)
    by_name = {item.name: item for item in helpers}
    ended = driver.harness.ended(sid)
    row.note(
        f"stopped_helper={stopped_id} reached_idle={reached} "
        f"helpers={[(h.name, h.state, h.id == stopped_id) for h in helpers]} "
        f"lead_ended={ended.status!r}"
    )
    row.require(stopped_id, f"never found helper {rules_name!r} working to stop")
    row.require(reached, "family never settled idle after stop_helper")
    stopped = by_name.get(rules_name)
    other = by_name.get(driver.expected_helper_name("Page", "[H2] page"))
    row.require(
        stopped is not None and other is not None, f"helpers missing: {helpers}"
    )
    row.require(
        stopped.state == "aborted",
        f"expected stopped helper 'aborted', got {stopped.state!r} ({stopped.error})",
    )
    row.require(
        other.state == "finished",
        f"expected other helper 'finished', got {other.state!r} ({other.error})",
    )
    row.require(
        ended.status == "finished",
        f"expected lead ended 'finished' after one helper stopped, got {ended.status!r} ({ended.text})",
    )


def row_17(driver: Driver, row: RowRecorder) -> None:
    """lead aborted while three work: all aborted, idle, nothing new for 15 s,
    and the helper's background command stops writing."""
    marker = driver.root / "row17-loop.log"
    command = f"while true; do date >> {marker}; sleep 0.2; done"
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    driver.helper_tool_calls(
                        [
                            ("Rules", "[H1] rules"),
                            ("Page", "[H2] page"),
                            ("Server", "[H3] server"),
                        ]
                    ),
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("never", prompt_tokens=20000, delay_s=0.2),
            ],
            "H1": [
                _tool_step(
                    [
                        {
                            "name": driver.shell_tool_name,
                            "arguments": {"command": command},
                        }
                    ],
                    prompt_tokens=1100,
                    delay_s=0.2,
                ),
                _chat_step("done", prompt_tokens=1200, delay_s=0.2),
            ],
            "H2": [
                {
                    "kind": "mid_stream",
                    "partial_content": "working",
                    "hold_s": 30.0,
                    "delay_s": 0.2,
                }
            ],
            "H3": [
                {
                    "kind": "mid_stream",
                    "partial_content": "working",
                    "hold_s": 30.0,
                    "delay_s": 0.2,
                }
            ],
        }
    )
    sid = driver.new_session("conformance-row-17")
    try:
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        grew = 0
        last_size = -1
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            helpers = driver.harness.helpers(sid)
            if len(helpers) == 3 and marker.exists():
                size = marker.stat().st_size
                if size > last_size:
                    grew += 1
                    last_size = size
                if grew >= 2 and all(item.state == "working" for item in helpers):
                    break
            time.sleep(0.05)
        while_helpers = driver.harness.helpers(sid)
        t_abort = time.monotonic()
        driver.harness.abort(sid)
        idle_deadline = time.monotonic() + 15.0
        while time.monotonic() < idle_deadline:
            helpers_now = driver.harness.helpers(sid)
            if (
                driver.harness.state(sid) == "idle"
                and len(helpers_now) == 3
                and all(item.state == "aborted" for item in helpers_now)
            ):
                break
            time.sleep(0.05)
        state_after = driver.harness.state(sid)
        helpers_after = driver.harness.helpers(sid)
        ended_after = driver.harness.ended(sid)
        abort_settle_s = time.monotonic() - t_abort
        time.sleep(1.0)
        size_before_watch = marker.stat().st_size if marker.exists() else 0
        base_requests = driver.model.request_count(chat=True)
        max_size_during_watch = size_before_watch
        new_requests_during_watch = 0
        watch_end = time.monotonic() + 15.0
        while time.monotonic() < watch_end:
            size_now = marker.stat().st_size if marker.exists() else 0
            max_size_during_watch = max(max_size_during_watch, size_now)
            new_requests_during_watch = max(
                new_requests_during_watch,
                driver.model.request_count(chat=True) - base_requests,
            )
            time.sleep(0.25)
        row.note(
            f"helpers_working_before_abort="
            f"{[(h.name, h.state) for h in while_helpers]} abort_settle_s={abort_settle_s:.2f} "
            f"state_after={state_after!r} lead_ended=({ended_after.status!r},{ended_after.text!r}) "
            f"helpers_after={[(h.name, h.state) for h in helpers_after]} "
            f"file_size[{size_before_watch}->{max_size_during_watch}] "
            f"new_chat_requests_during_15s={new_requests_during_watch}"
        )
        row.require(
            state_after == "idle", f"expected idle after abort, got {state_after!r}"
        )
        row.require(
            ended_after.status == "aborted",
            f"expected lead ended 'aborted', got {ended_after.status!r} ({ended_after.text})",
        )
        row.require(
            len(helpers_after) == 3, f"expected 3 helpers, got {len(helpers_after)}"
        )
        row.require(
            all(h.state == "aborted" for h in helpers_after),
            f"not all helpers aborted: {[(h.name, h.state) for h in helpers_after]}",
        )
        row.require(
            new_requests_during_watch == 0,
            f"new model requests arrived in the 15 s after abort: {new_requests_during_watch}",
        )
        row.require(
            max_size_during_watch == size_before_watch,
            f"helper's background command kept writing after abort: "
            f"file grew {size_before_watch}->{max_size_during_watch}",
        )
    finally:
        driver.model.release_hangs()
        with contextlib.suppress(Exception):
            subprocess.run(
                ["pkill", "-f", str(marker)],
                capture_output=True,
                check=False,
            )


def row_18(driver: Driver, row: RowRecorder) -> None:
    """a helper compacts itself: lead's self_compactions empty, context unchanged,
    helper goes on under the same id."""
    if not driver.helper_self_compaction_visible:
        row.cant(
            "the harness does not report a helper's self-compaction "
            "(nothing shows it compacted); it is invisible"
        )
    primer = driver.compaction_primer()
    background = driver.harness.statement.helper_kind == "background"
    if background:
        # 2.7.0 helpers are background: the lead answers its own turn while
        # the helper runs, the helper's self-compaction summarises under the
        # [H1] marker, and its post-compaction continuation (no [H1] marker)
        # falls back to the default queue; the lead is woken when it ends.
        lead_steps = [
            _tool_step(
                [driver.helper_tool_call("Rules", "[H1] rules")],
                prompt_tokens=20000,
                delay_s=0.2,
            ),
            _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
            _chat_step("A done after compacting.", prompt_tokens=15000, delay_s=0.2),
            _chat_step(
                "Woken by the helper.",
                prompt_tokens=20000,
                delay_s=0.2,
                repeat=True,
            ),
        ]
        helper_steps = [
            {
                "content": primer["long_answer"],
                "tool_calls": [
                    {"name": "read", "arguments": {"filePath": "hello.txt"}}
                ],
                "usage": {
                    "prompt_tokens": primer["self_compact_tokens"],
                    "completion_tokens": 0,
                },
                "delay_s": 0.3,
            },
            _chat_step(
                "A done.",
                prompt_tokens=primer["self_compact_tokens"],
                delay_s=0.2,
            ),
            _chat_step(
                _compaction_summary(primer),
                prompt_tokens=primer["self_compact_tokens"],
                delay_s=0.3,
            ),
        ]
    else:
        lead_steps = [
            _tool_step(
                [driver.helper_tool_call("Rules", "[H1] rules")],
                prompt_tokens=20000,
                delay_s=0.2,
            ),
            # The helper's post-compaction continuation loses the [H1]
            # marker (its first user message becomes "What did we do so
            # far?"); its own X-Session-Id header is unscripted, so it falls
            # back to the default queue here.
            _chat_step("A done after compacting.", prompt_tokens=15000, delay_s=0.2),
            _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
        ]
        helper_steps = [
            {
                "content": primer["long_answer"],
                "tool_calls": [
                    {"name": "read", "arguments": {"filePath": "hello.txt"}}
                ],
                "usage": {
                    "prompt_tokens": primer["self_compact_tokens"],
                    "completion_tokens": 0,
                },
                "delay_s": 0.3,
            },
            _chat_step(
                "SUMMARY of work",
                prompt_tokens=primer["self_compact_tokens"],
                delay_s=0.3,
            ),
        ]
    driver.model.set_scripts({None: lead_steps, "H1": helper_steps})
    sid = driver.new_session("conformance-row-18")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    lead_context_used: set[int] = set()
    helper_ids_seen: set[str] = set()
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        for item in helpers:
            helper_ids_seen.add(item.id)
        with contextlib.suppress(Exception):
            used = driver.harness.context(sid).used
            if used is not None:
                lead_context_used.add(used)
        if (
            helpers
            and all(item.state == "finished" for item in helpers)
            and driver.harness.state(sid) == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.05)
    helpers = driver.harness.helpers(sid)
    lead_context = driver.harness.context(sid)
    lead_self = driver.harness.self_compactions(sid)
    ended = driver.harness.ended(sid)
    children = driver.children(sid)
    summary_messages = []
    helper_texts = []
    if helpers:
        for message in driver.read_messages(helpers[0].id):
            info = message.get("info") or {}
            if info.get("summary") is True:
                summary_messages.append(message)
            if info.get("role") == "assistant":
                helper_texts.extend(
                    part.get("text")
                    for part in message.get("parts") or []
                    if isinstance(part, dict) and part.get("type") == "text"
                )
    h1_requests = driver.model.chat_requests(key="H1")
    row.note(
        f"helpers={[(h.id, h.name, h.state, h.used) for h in helpers]} "
        f"children={children} helper_ids_seen={sorted(helper_ids_seen)} "
        f"lead_self_compactions={len(lead_self)} lead_context={lead_context} "
        f"lead_context_seen={sorted(lead_context_used)} "
        f"helper_summary_messages={len(summary_messages)} "
        f"helper_continued_text={'A done after compacting.' in helper_texts} "
        f"h1_requests={len(h1_requests)} lead_ended={ended.status!r}"
    )
    row.require(len(helpers) == 1, f"expected one helper, got {len(helpers)}")
    row.require(
        len(children) == 1 and helpers[0].id == children[0],
        f"helper did not continue under the same id: children={children}, helpers={helpers}",
    )
    row.require(
        len(helper_ids_seen) == 1,
        f"helper id changed during its compaction: {sorted(helper_ids_seen)}",
    )
    row.require(
        helpers[0].state == "finished",
        f"expected helper finished, got {helpers[0].state!r} ({helpers[0].error})",
    )
    row.require(
        len(summary_messages) >= 1,
        "the helper's transcript has no summary message (it did not compact)",
    )
    row.require(
        "A done after compacting." in helper_texts,
        "the helper did not go on under the same id after compacting",
    )
    row.require(not lead_self, f"lead self_compactions not empty: {lead_self}")
    row.require(
        lead_context.used == 20000 and lead_context_used <= {20000},
        f"lead context changed: final={lead_context}, seen={sorted(lead_context_used)}",
    )
    row.require(
        ended.status == "finished",
        f"expected lead ended 'finished', got {ended.status!r} ({ended.text})",
    )


def row_19(driver: Driver, row: RowRecorder) -> None:
    """lead's turn ends while a helper works (joined, held 20 s): state never
    says idle before everything is over."""
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [_chat_step("helper done", prompt_tokens=9000, delay_s=20.0)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-19")
    driver.harness.send(sid, "do the work")
    saw_busy = driver.wait_busy(sid, 10.0)
    # The poll itself is state() every ~10 ms (one GET while the lead is busy);
    # the heavier helpers()/ended() reads only run when state() first says idle.
    deadline = time.monotonic() + 10.0
    saw_helper_working = False
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        if helpers:
            saw_helper_working = any(item.state == "working" for item in helpers)
            break
        time.sleep(0.05)
    started = time.monotonic()
    observations = 0
    early_idle: list[tuple[float, list[str], str]] = []
    deadline = started + 45.0
    while time.monotonic() < deadline:
        state = driver.harness.state(sid)
        observations += 1
        if state != "idle":
            time.sleep(0.01)
            continue
        helpers = driver.harness.helpers(sid)
        lead_ended = driver.harness.ended(sid)
        over = (
            bool(helpers)
            and all(item.state == "finished" for item in helpers)
            and lead_ended.status == "finished"
        )
        if over:
            break
        early_idle.append(
            (
                round(time.monotonic() - started, 3),
                [item.state for item in helpers],
                lead_ended.status,
            )
        )
        time.sleep(0.01)
    elapsed = time.monotonic() - started
    helpers = driver.harness.helpers(sid)
    state = driver.harness.state(sid)
    ended = driver.harness.ended(sid)
    h1_reqs = driver.model.chat_requests(since=base, key="H1")
    hold_s = None
    if h1_reqs and h1_reqs[-1].get("finished_at"):
        hold_s = round(h1_reqs[-1]["finished_at"] - h1_reqs[-1]["time"], 2)
    row.note(
        f"saw_busy={saw_busy} observations={observations} elapsed={elapsed:.2f}s "
        f"helper_hold_s={hold_s} saw_helper_working={saw_helper_working} "
        f"early_idle={early_idle} state={state!r} "
        f"helpers={[(h.name, h.state) for h in helpers]} ended={ended.status!r}"
    )
    row.require(saw_busy, "lead never observed busy")
    row.require(saw_helper_working, "never saw the helper working")
    row.require(
        not early_idle,
        f"state said 'idle' before everything was over: {early_idle}",
    )
    row.require(
        state == "idle",
        f"did not settle idle after helper and lead finished: {state!r}",
    )
    row.require(
        len(helpers) == 1 and helpers[0].state == "finished",
        f"expected one finished helper, got {helpers}",
    )
    row.require(
        ended.status == "finished",
        f"expected lead ended 'finished', got {ended.status!r} ({ended.text})",
    )
    row.require(
        hold_s is not None and hold_s >= 18.0,
        f"helper answer was not held ~20 s: hold_s={hold_s}",
    )


def row_20(driver: Driver, row: RowRecorder) -> None:
    """helper streaming 15 s over a 5 s stall limit is not stalled; a silent
    helper is."""
    if not driver.helper_stream_progress_visible:
        row.cant(
            "Hermes reports a helper only at step boundaries (subagent.* events), "
            "never per streamed chunk, so a 5s stall wait cannot tell a streaming "
            "helper from a silent one"
        )
    chunks = ["chunk "] * 30
    background = driver.harness.statement.helper_kind == "background"
    lead_steps: list[dict[str, Any]] = [
        _tool_step(
            [driver.helper_tool_call("Streamer", "[H1] stream")],
            prompt_tokens=20000,
            delay_s=0.2,
        ),
        _chat_step("Round one done.", prompt_tokens=20000, delay_s=0.2),
    ]
    if background:
        # A background helper finishing wakes the lead into its own turn
        # before the row sends its next prompt.
        lead_steps.append(
            _chat_step("Woken by the helper.", prompt_tokens=20000, delay_s=0.2)
        )
    lead_steps.extend(
        [
            _tool_step(
                [driver.helper_tool_call("Silent", "[H2] silent")],
                prompt_tokens=20000,
                delay_s=0.2,
            ),
            _chat_step("never", prompt_tokens=20000, delay_s=0.2),
        ]
    )
    driver.model.set_scripts(
        {
            None: lead_steps,
            "H1": [
                {
                    "content": "".join(chunks),
                    "chunks": chunks,
                    "chunk_delay_s": 0.5,
                    "usage": {"prompt_tokens": 9000, "completion_tokens": 30},
                    "delay_s": 0.2,
                }
            ],
            "H2": [
                {
                    "kind": "mid_stream",
                    "partial_content": "thinking",
                    "hold_s": 60.0,
                    "delay_s": 0.2,
                }
            ],
        }
    )
    sid = driver.new_session("conformance-row-20")
    try:
        driver.harness.send(sid, "stream a while")
        driver.wait_busy(sid, 10.0)
        deadline = time.monotonic() + 10.0
        helper_ids: list[str] = []
        while time.monotonic() < deadline:
            helper_ids = [h.id for h in driver.harness.helpers(sid)]
            if helper_ids:
                break
            time.sleep(0.02)
        t_one = time.monotonic()
        reached_one, reason_one = driver.wait_idle_detailed(
            sid,
            timeout_s=40.0,
            stall_timeout_s=5.0,
            progress_interval_s=1.0,
            helper_ids=helper_ids,
        )
        elapsed_one = time.monotonic() - t_one
        helpers_one = driver.harness.helpers(sid)
        then_ended = driver.harness.ended(sid)
        row.require(
            reached_one and reason_one == "idle",
            f"streaming helper was called {reason_one!r} instead of idle "
            f"(reached={reached_one}, elapsed={elapsed_one:.2f}s, "
            f"helpers={helpers_one}, ended={then_ended.status!r})",
        )
        row.require(
            elapsed_one >= 12.0,
            f"streaming helper did not work long enough over the 5 s limit: {elapsed_one:.1f}s",
        )

        base_two = driver.model.request_count(chat=True)
        driver.harness.send(sid, "now be silent")
        driver.wait_busy(sid, 10.0)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if driver.model.chat_requests(since=base_two, key="H2"):
                break
            time.sleep(0.02)
        helper_ids_two = [h.id for h in driver.harness.helpers(sid)]
        t_two = time.monotonic()
        reached_two, reason_two = driver.wait_idle_detailed(
            sid,
            timeout_s=25.0,
            stall_timeout_s=5.0,
            progress_interval_s=1.0,
            helper_ids=helper_ids_two,
        )
        elapsed_two = time.monotonic() - t_two
        helpers_two = driver.harness.helpers(sid)
        row.note(
            f"streaming helper: reached={reached_one} reason={reason_one!r} "
            f"elapsed={elapsed_one:.2f}s helpers={[(h.name, h.state, h.used) for h in helpers_one]} "
            f"lead_ended={then_ended.status!r}; silent helper: reached={reached_two} "
            f"reason={reason_two!r} elapsed={elapsed_two:.2f}s "
            f"helpers={[(h.name, h.state) for h in helpers_two]}"
        )
        row.require(
            len(helpers_one) >= 1
            and any(
                h.name == driver.expected_helper_name("Streamer", "[H1] stream")
                and h.state == "finished"
                for h in helpers_one
            ),
            f"streaming helper not finished: {helpers_one}",
        )
        silent_reasons = ("stalled", "model_silent") if background else ("stalled",)
        row.require(
            not reached_two and reason_two in silent_reasons,
            f"expected the silent helper wait to return one of {silent_reasons}, got "
            f"reached={reached_two} reason={reason_two!r}",
        )
    finally:
        driver.model.release_hangs()
        with contextlib.suppress(Exception):
            driver.harness.abort(sid)


def row_21(driver: Driver, row: RowRecorder) -> None:
    """same helper gets work twice (task_id): same id, round 2, two starts/ends."""
    if not driver.helper_reuse_supported:
        row.cant("harness cannot give one helper work a second time (reuse)")
    base = driver.model.request_count(chat=True)

    def second_round(body: dict[str, Any]) -> dict[str, Any]:
        helper_id = driver.helper_id_from_request(body)
        return _tool_step(
            [
                driver.helper_tool_call(
                    "Rules again", "[H1] rules again", task_id=helper_id
                )
            ],
            prompt_tokens=21000,
            delay_s=0.2,
        )

    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                second_round,
                _chat_step("All done.", prompt_tokens=22000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=22000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                _chat_step("A done once.", prompt_tokens=9000, delay_s=0.5),
                _chat_step("A done twice.", prompt_tokens=9900, delay_s=0.5),
            ],
        }
    )
    sid = driver.new_session("conformance-row-21")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    captured: list[dict[str, Any]] = []
    last_snapshot = 0.0
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        now = time.monotonic()
        if helpers and now - last_snapshot >= 0.15:
            last_snapshot = now
            captured.extend(_helper_snapshot(driver, sid))
        if (
            helpers
            and all(item.state == "finished" for item in helpers)
            and helpers[0].round >= 2
            and driver.harness.state(sid) == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.05)
    captured.extend(_helper_snapshot(driver, sid))
    driver.save_helper_fixture(21, _trim_helper_lines(captured))
    helpers = driver.harness.helpers(sid)
    children = driver.children(sid)
    h1_requests = driver.model.chat_requests(since=base, key="H1")
    lead_msgs = driver.read_messages(sid)
    task_parts = [
        part
        for message in lead_msgs
        for part in message.get("parts") or []
        if isinstance(part, dict)
        and part.get("type") == "tool"
        and part.get("tool") == driver.helper_tool_name
    ]
    helper = helpers[0] if helpers else None
    helper_assistant = []
    if helper is not None:
        helper_assistant = [
            message
            for message in driver.read_messages(helper.id)
            if (message.get("info") or {}).get("role") == "assistant"
        ]
    row.note(
        f"helpers={[(h.id, h.round, h.state, h.used) for h in helpers]} children={children} "
        f"task_parts={[(p.get('state') or {}).get('status') for p in task_parts]} "
        f"task_meta_ids={sorted({str(((p.get('state') or {}).get('metadata') or {}).get('sessionID')) for p in task_parts})} "
        f"h1_requests={len(h1_requests)} helper_assistant_messages={len(helper_assistant)} "
        f"lead_ended={driver.harness.ended(sid).status!r}"
    )
    row.require(len(helpers) == 1, f"expected one helper entry, got {len(helpers)}")
    row.require(
        helper is not None and helper.id == children[0] and len(children) == 1,
        f"expected the same single helper id, got helpers={helpers} children={children}",
    )
    row.require(helper.round == 2, f"expected helper round 2, got {helper.round}")
    row.require(
        helper.state == "finished" and helper.used == 9900,
        f"expected finished helper used 9900 (newest), got {helper.state!r}, used={helper.used}",
    )
    row.require(
        len(h1_requests) == 2,
        f"expected two helper model requests keyed H1, got {len(h1_requests)}",
    )
    row.require(
        len(task_parts) == 2,
        f"expected two task starts for the same helper, got {len(task_parts)}",
    )
    for part in task_parts:
        state = part.get("state") or {}
        timing = state.get("time") or {}
        row.require(
            state.get("status") == "completed"
            and timing.get("start") is not None
            and timing.get("end") is not None,
            f"task part lacks a completed start/end: {state}",
        )
        row.require(
            (state.get("metadata") or {}).get("sessionID") == helper.id,
            f"task part points at another helper: {state}",
        )
    row.require(
        len(helper_assistant) == 2,
        f"expected two helper ends (assistant messages), got {len(helper_assistant)}",
    )
    row.require(
        driver.harness.ended(sid).status == "finished",
        f"expected lead finished, got {driver.harness.ended(sid).status!r}",
    )


def row_22(driver: Driver, row: RowRecorder) -> None:
    """event connection cut while one helper starts and another ends; after
    reconnect helpers() is complete and right."""
    if not driver.event_reconnect_supported:
        row.cant("harness has no event connection to cut and reconnect")
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [_chat_step("A done", prompt_tokens=1100, delay_s=3.0)],
            "H2": [_chat_step("B done", prompt_tokens=2200, delay_s=0.8)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-22")
    driver.open_events()
    cut_at: float | None = None
    started = time.monotonic()
    try:
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            helpers = driver.harness.helpers(sid)
            h2_reqs = driver.model.chat_requests(since=base, key="H2")
            h2_finished = bool(h2_reqs and h2_reqs[-1].get("finished_at"))
            if (
                len(helpers) == 2
                and h2_finished
                and any(h.state == "working" for h in helpers)
            ):
                cut_at = round(time.monotonic() - started, 3)
                driver.cut_events()
                break
            time.sleep(0.02)
        reached = driver.wait_family_idle(sid, timeout_s=20.0)
    finally:
        with contextlib.suppress(Exception):
            driver.cut_events()
    fresh_harness = driver.fresh_harness()
    fresh_children = driver.children(sid)
    fresh_helpers = fresh_harness.helpers(sid)
    ended = fresh_harness.ended(sid)
    by_name = {item.name: item for item in fresh_helpers}
    row.note(
        f"connection_cut_at={cut_at}s reached_idle={reached} "
        f"reconnected_children={fresh_children} "
        f"reconnected_helpers={[(h.id, h.name, h.state, h.used) for h in fresh_helpers]} "
        f"lead_ended={ended.status!r}"
    )
    row.require(cut_at is not None, "event connection was never cut mid-turn")
    row.require(reached, "turn never settled idle after reconnect")
    row.require(
        len(fresh_children) == 2,
        f"expected two children after reconnect, got {fresh_children}",
    )
    row.require(
        len(fresh_helpers) == 2
        and {h.id for h in fresh_helpers} == set(fresh_children),
        f"helpers() incomplete after reconnect: {fresh_helpers} vs children {fresh_children}",
    )
    for name, expected in (
        (driver.expected_helper_name("Rules", "[H1] rules"), 1100),
        (driver.expected_helper_name("Page", "[H2] page"), 2200),
    ):
        helper = by_name.get(name)
        row.require(helper is not None, f"helper {name!r} missing after reconnect")
        row.require(
            helper.state == "finished" and helper.used == expected,
            f"helper {name!r} wrong after reconnect: state={helper.state!r} used={helper.used}",
        )
    row.require(
        ended.status == "finished",
        f"expected lead finished after reconnect, got {ended.status!r}",
    )


def row_23(driver: Driver, row: RowRecorder) -> None:
    """every request of a helper asks for the model its setup gives it (else the lead's)."""
    if not driver.session_id_on_model_requests:
        row.cant(
            "Hermes stamps no session id on model requests (no x-session-id header), "
            "so the lead conversation is not keyed by session id"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
            ],
            "H1": [_chat_step("A done", prompt_tokens=1100, delay_s=0.5)],
            "H2": [_chat_step("B done", prompt_tokens=2200, delay_s=0.8)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-23")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    reached = driver.wait_family_idle(sid, timeout_s=20.0)
    reqs = driver.model.chat_requests(since=base)
    lead_reqs = [r for r in reqs if str(r.get("key")) not in {"H1", "H2"}]
    helper_reqs = [r for r in reqs if str(r.get("key")) in {"H1", "H2"}]
    models = sorted({str((r.get("body") or {}).get("model")) for r in reqs})
    lead_models = sorted({str((r.get("body") or {}).get("model")) for r in lead_reqs})
    helper_request_models = sorted(
        {str((r.get("body") or {}).get("model")) for r in helper_reqs}
    )
    hosts = sorted({str(request.get("host")) for request in reqs})
    paths = sorted({str(request.get("path")) for request in reqs})
    keys = sorted({str(request.get("key")) for request in reqs})
    helpers = driver.harness.helpers(sid)
    helper_models = [helper.model for helper in helpers]
    expected_host = driver.served_model_address()
    row.note(
        f"reached_idle={reached} requests={len(reqs)} models={models} "
        f"lead_models={lead_models} helper_request_models={helper_request_models} "
        f"helper_models={helper_models} hosts={hosts} paths={paths} keys={keys}"
    )
    row.require(reached, "family never settled idle")
    row.require(len(reqs) >= 4, f"expected lead + helper requests, got {len(reqs)}")
    row.require(
        bool(lead_reqs)
        and all(
            str((r.get("body") or {}).get("model")) == driver.model_id
            for r in lead_reqs
        ),
        f"not every lead request asked for the lead's model ({driver.model_id}): "
        f"{lead_models}",
    )
    row.require(
        bool(helper_reqs)
        and all(
            str((r.get("body") or {}).get("model")) == driver.model_id
            for r in helper_reqs
        ),
        f"not every helper request asked for the default (lead's) model "
        f"({driver.model_id}): {helper_request_models}",
    )
    row.require(
        bool(helpers)
        and all(
            helper.model is not None
            and (helper.model == driver.model_id or driver.model_id in helper.model)
            for helper in helpers
        ),
        f"every helper should report model {driver.model_id!r}: {helper_models}",
    )
    row.require(
        hosts == [expected_host],
        f"requests did not all use the same address ({expected_host}): {hosts}",
    )
    row.require(
        paths == ["/v1/chat/completions"],
        f"unexpected request paths: {paths}",
    )
    row.require(
        sid in keys and "H1" in keys and "H2" in keys,
        f"expected lead and both helper conversations in {keys}",
    )


def row_24(driver: Driver, row: RowRecorder) -> None:
    """a helper's helper is shown under the right parent, or refused by the harness itself."""
    if not driver.helper_transcript_visible:
        row.cant(
            "Hermes does not expose a helper's transcript (empty by design), so the "
            "refusal text cannot be read; Hermes refuses nesting at the tool layer "
            "(a helper has no delegate_task)"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                _tool_step(
                    [driver.helper_tool_call("Sub", "[H2] sub")],
                    prompt_tokens=9000,
                    delay_s=0.2,
                ),
                _chat_step("A done.", prompt_tokens=9500, delay_s=0.2),
                # A background nested helper wakes its parent when it ends.
                _chat_step(
                    "H1 woken by H2.", prompt_tokens=9600, delay_s=0.2, repeat=True
                ),
            ],
            "H2": [_chat_step("B done", prompt_tokens=5000, delay_s=0.2)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-24")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    reached = driver.wait_family_idle(sid, timeout_s=20.0)
    helpers = driver.harness.helpers(sid)
    helper = next(
        (item for item in helpers if item.level == 1),
        helpers[0] if helpers else None,
    )
    grandchild_children = driver.children(helper.id) if helper else []
    grandchild = next(
        (
            item
            for item in helpers
            if helper is not None and item.parent == helper.id and item.level == 2
        ),
        None,
    )
    h2_requests = driver.model.chat_requests(since=base, key="H2")
    refusal_texts: list[str] = []
    helper_messages = driver.read_messages(helper.id) if helper else []
    for message in helper_messages:
        for part in message.get("parts") or []:
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            state = part.get("state") or {}
            inputs = state.get("input") or {}
            text = " ".join(
                str(value)
                for value in (
                    state.get("error"),
                    state.get("output"),
                    inputs.get("error"),
                )
                if value
            )
            if (
                part.get("tool") == "invalid"
                or inputs.get("tool") == driver.helper_tool_name
                or driver.helper_tool_name in text
            ):
                refusal_texts.append(text)
    helper_reqs = driver.model.chat_requests(since=base, key="H1")
    helper_tools = []
    if helper_reqs:
        body = helper_reqs[0].get("body") or {}
        helper_tools = [
            tool.get("function", {}).get("name")
            for tool in body.get("tools") or []
            if isinstance(tool, dict)
        ]
    levels = driver.harness.statement.helper_levels
    nesting_allowed = levels is None or levels >= 2
    row.note(
        f"reached_idle={reached} helper_levels={levels} nesting_allowed={nesting_allowed} "
        f"helpers={[(h.id, h.parent, h.level, h.name, h.state) for h in helpers]} "
        f"grandchild_children={grandchild_children} h2_requests={len(h2_requests)} "
        f"nested_helper="
        f"{None if grandchild is None else (grandchild.id, grandchild.parent, grandchild.level, grandchild.state)} "
        f"helper_tools_has_task={driver.helper_tool_name in helper_tools} "
        f"refusal={refusal_texts[:1]}"
    )
    row.require(reached, "turn never settled idle")
    row.require(helper is not None, f"no helper record: {helpers}")
    row.require(
        helper is not None and helper.state == "finished",
        f"expected the lead's helper finished, got {helper}",
    )
    row.require(
        driver.harness.ended(sid).status == "finished",
        f"expected lead finished, got {driver.harness.ended(sid).status!r}",
    )
    if nesting_allowed:
        row.require(
            grandchild is not None,
            f"helper_levels={levels!r} allows nesting but no level-2 helper under "
            f"{helper.id if helper else None}: {helpers}",
        )
        row.require(
            bool(h2_requests),
            "nesting allowed but the nested helper's conversation was never asked "
            f"(h2_requests={len(h2_requests)})",
        )
    else:
        row.require(
            len(helpers) == 1,
            f"helper_levels={levels!r} refuses nesting; expected the lead's one helper, "
            f"got {helpers}",
        )
        row.require(
            not grandchild_children and not h2_requests,
            f"the helper got a helper of its own: children={grandchild_children}, "
            f"H2 requests={len(h2_requests)}",
        )
        refusals = driver.expected_helper_refusals()
        row.require(
            any(
                any(refusal.lower() in text.lower() for refusal in refusals)
                for text in refusal_texts
            ),
            f"no expected refusal text ({refusals}) in helper transcript: {refusal_texts}",
        )


def row_25(driver: Driver, row: RowRecorder) -> None:
    """a helper leaves a background command running and ends: it is written down."""
    if not driver.harness.statement.background_job_accounting:
        row.cant(
            "this harness does not account for a helper's background jobs "
            "(background_job_accounting is False); a container helper's pid is "
            "also not visible to the host"
        )
    pidfile = driver.root / "row25-bg.pid"
    command = "sleep 30"
    shell_call = driver.background_shell_tool_call(command, pidfile)
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                _tool_step(
                    [shell_call],
                    prompt_tokens=9000,
                    delay_s=0.2,
                ),
                _chat_step("A done.", prompt_tokens=9500, delay_s=0.2),
            ],
        }
    )
    sid = driver.new_session("conformance-row-25")
    pid = 0
    try:
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        reached = driver.wait_family_idle(sid, timeout_s=20.0)
        time.sleep(0.3)
        helpers = driver.harness.helpers(sid)
        helper = helpers[0] if helpers else None
        ended = driver.harness.ended(sid)
        state = driver.harness.state(sid)
        pid_text = pidfile.read_text().strip() if pidfile.exists() else ""
        pid = int(pid_text) if pid_text.isdigit() else 0
        alive = False
        if pid:
            probe = subprocess.run(
                ["ps", "-p", str(pid), "-o", "stat="],
                capture_output=True,
                text=True,
                check=False,
            )
            alive = probe.returncode == 0 and bool(probe.stdout.strip())
        leftover_in_record = bool(
            helper is not None and (helper.error or helper.state != "finished")
        )
        leftover_in_state = state != "idle"
        row.note(
            f"reached_idle={reached} pid={pid} sleep_alive_after_helper_end={alive} "
            f"helper={(helper.state, helper.error) if helper else None} "
            f"leftover_in_record={leftover_in_record} harness_state={state!r} "
            f"state_says_leftover={leftover_in_state} lead_ended={ended.status!r}"
        )
        row.require(reached, "turn never settled idle")
        row.require(
            alive,
            f"background sleep pid={pid} did not survive the helper's end; "
            f"setup failed (helpers={helpers})",
        )
        row.require(helper is not None, "no helper record")
        row.require(
            leftover_in_record and leftover_in_state,
            f"leftover background process pid={pid} still running after helper "
            f"finished but not written down: helper.state={helper.state!r} "
            f"helper.error={helper.error!r} harness.state={state!r} "
            f"(idle says quiet={state == 'idle'})",
        )
    finally:
        if pid:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(pid, signal.SIGTERM)
                time.sleep(0.1)
                os.kill(pid, signal.SIGKILL)


def row_26(driver: Driver, row: RowRecorder) -> None:
    """model service refuses a helper (401): a retry harness recovers (N 401s then
    200, never stalled/error during the refusal), a refuse-at-once harness ends the
    helper's turn at once (one 401, helper errors, the lead is woken and goes on)."""
    retries = driver.compact_retry_count()
    refuse_at_once = retries <= 0
    refusal = {
        "kind": "error",
        "status": 401,
        "error_message": "try later",
        "delay_s": 0.0,
    }
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [dict(refusal) for _ in range(1 if refuse_at_once else retries)]
            + [_chat_step("A done.", prompt_tokens=9000, delay_s=0.3)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-26")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    deadline = time.monotonic() + 10.0
    helper_ids: list[str] = []
    while time.monotonic() < deadline:
        helper_ids = [h.id for h in driver.harness.helpers(sid)]
        if helper_ids:
            break
        time.sleep(0.02)

    if refuse_at_once:
        reached, reason = driver.wait_idle_detailed(
            sid,
            timeout_s=40.0,
            stall_timeout_s=10.0,
            progress_interval_s=0.5,
            helper_ids=helper_ids,
        )
        helpers = driver.harness.helpers(sid)
        ended = driver.harness.ended(sid)
        state = driver.harness.state(sid)
        h1_reqs = driver.model.chat_requests(since=base, key="H1")
        helper = helpers[0] if helpers else None
        helper_error = helper.error if helper is not None else None
        row.note(
            f"refuse-at-once wait=({reached},{reason!r}) h1_requests="
            f"{[(r.get('response_status'), r.get('kind')) for r in h1_reqs]} "
            f"helpers={[(h.name, h.state, h.used, h.error) for h in helpers]} "
            f"state={state!r} lead_ended={ended.status!r}"
        )
        row.require(
            reached and reason == "idle",
            f"wait during the refusal returned ({reached},{reason!r}) instead of idle",
        )
        row.require(
            reason != "stalled",
            f"the wait called the refusing helper stalled: {reason!r}",
        )
        # The refusal was actually played: ONE 401 answered, never asked again.
        row.require(
            [r.get("response_status") for r in h1_reqs] == [401],
            f"expected exactly one played 401 refusal, got "
            f"{[r.get('response_status') for r in h1_reqs]}",
        )
        row.require(
            len(h1_reqs) == 1,
            f"expected no second helper request after the refusal, got {len(h1_reqs)}",
        )
        # The helper is NOT a clean finish: its turn ended in error carrying the
        # refusal, never "finished", never stuck working/unknown.
        row.require(
            helper is not None and helper.state == "error",
            f"expected the helper to end in error, got "
            f"{None if helper is None else (helper.state, helper.error)}",
        )
        row.require(
            "401" in (helper_error or "") or "provider.auth" in (helper_error or ""),
            f"helper error did not carry the 401/provider.auth refusal: {helper_error!r}",
        )
        # The lead was woken by the helper's error and went on to finish.
        row.require(
            ended.status == "finished" and state == "idle",
            f"expected lead finished/idle after the helper error, got "
            f"{ended.status!r}/{state!r} ({ended.text})",
        )
        return

    observations: list[tuple[list[str], bool, str]] = []
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            with contextlib.suppress(Exception):
                helpers = driver.harness.helpers(sid)
                h1_reqs = driver.model.chat_requests(since=base, key="H1")
                refusing = not any(
                    request.get("response_status") == 200 for request in h1_reqs
                )
                observations.append(
                    (
                        [item.state for item in helpers],
                        refusing,
                        driver.harness.ended(sid).status,
                    )
                )
            stop.wait(0.05)

    watcher = threading.Thread(target=watch, name="row26-watch", daemon=True)
    watcher.start()
    try:
        reached, reason = driver.wait_idle_detailed(
            sid,
            timeout_s=40.0,
            stall_timeout_s=10.0,
            progress_interval_s=0.5,
            helper_ids=helper_ids,
        )
    finally:
        stop.set()
        watcher.join(timeout=2.0)
    helpers = driver.harness.helpers(sid)
    ended = driver.harness.ended(sid)
    state = driver.harness.state(sid)
    h1_reqs = driver.model.chat_requests(since=base, key="H1")
    bad_during_refusal = [
        (states, lead_status)
        for states, refusing, lead_status in observations
        if refusing
        and states
        and any(item in ("finished", "error", "aborted") for item in states)
    ]
    bad_lead_during_refusal = [
        lead_status
        for states, refusing, lead_status in observations
        if refusing and states and lead_status == "error"
    ]
    row.note(
        f"wait=({reached},{reason!r}) h1_requests="
        f"{[(r.get('response_status'), r.get('kind')) for r in h1_reqs]} "
        f"observations={len(observations)} refusal_observations="
        f"{sum(1 for _, refusing, _ in observations if refusing)} "
        f"bad_during_refusal={bad_during_refusal[:3]} "
        f"bad_lead_during_refusal={bad_lead_during_refusal[:3]} "
        f"helpers={[(h.name, h.state, h.used, h.error) for h in helpers]} "
        f"state={state!r} lead_ended={ended.status!r}"
    )
    row.require(
        reached and reason == "idle",
        f"wait during refusal returned ({reached},{reason!r}) instead of idle",
    )
    row.require(
        reason != "stalled", f"the wait called the refusing helper stalled: {reason!r}"
    )
    row.require(
        not bad_during_refusal,
        f"helper looked finished/error during the refusal: {bad_during_refusal[:3]}",
    )
    row.require(
        not bad_lead_during_refusal,
        f"lead ended error during the refusal: {bad_lead_during_refusal[:3]}",
    )
    expected_refusals = [401] * retries
    row.require(
        len(h1_reqs) >= retries + 1
        and [r.get("response_status") for r in h1_reqs[:retries]] == expected_refusals
        and h1_reqs[-1].get("response_status") == 200,
        f"expected {','.join(str(s) for s in expected_refusals)} then a 200 answer: "
        f"{[r.get('response_status') for r in h1_reqs]}",
    )
    row.require(
        len(helpers) == 1
        and helpers[0].state == "finished"
        and helpers[0].used == 9000,
        f"helper did not eventually finish normally: {helpers}",
    )
    row.require(
        ended.status == "finished" and state == "idle",
        f"expected lead finished/idle, got {ended.status!r}/{state!r}",
    )


def row_27(driver: Driver, row: RowRecorder) -> None:
    """more helpers wanted than allowed (cap 2): permission=ask gate holds them;
    never more than N work at once, all done, nobody stalled."""
    if not driver.external_hold:
        row.cant("harness cannot hold helper starts for an external permission gate")
    with driver.held_serve():
        cap = 2
        driver.model.set_scripts(
            {
                None: [
                    _tool_step(
                        [
                            driver.helper_tool_call(f"Part {i}", f"[H{i}] work")
                            for i in range(1, 6)
                        ],
                        prompt_tokens=20000,
                        delay_s=0.2,
                    ),
                    _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                    # A background helper wakes the lead when it ends.
                    _chat_step(
                        "Woken by the helper.",
                        prompt_tokens=20000,
                        delay_s=0.2,
                        repeat=True,
                    ),
                ],
                **{
                    f"H{i}": [
                        _chat_step(
                            f"{i} done.",
                            prompt_tokens=9000 + i * 100,
                            delay_s=1.2,
                        )
                    ]
                    for i in range(1, 6)
                },
            }
        )
        sid = driver.new_session("conformance-row-27")
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        asks_descriptions: set[str] = set()
        max_working = 0
        all_done = False
        started = time.monotonic()
        deadline = started + 40.0
        while time.monotonic() < deadline:
            pending = driver.pending_helper_asks()
            for ask in pending:
                asks_descriptions.add(str(ask.get("description")))
            driver.admit_helpers(cap=cap)
            max_working = max(max_working, driver.working_helpers(sid))
            helpers = driver.harness.helpers(sid)
            if (
                len(helpers) == 5
                and all(
                    item.state in ("finished", "error", "aborted") for item in helpers
                )
                and driver.harness.state(sid) == "idle"
                and driver.harness.ended(sid).status == "finished"
            ):
                all_done = True
                break
            time.sleep(0.03)
        helpers = driver.harness.helpers(sid)
        ended = driver.harness.ended(sid)
        state = driver.harness.state(sid)
        admissions = list(driver.admit_log)
        replied = {str(entry.get("id")) for entry in admissions}
        row.note(
            f"cap={cap} all_done={all_done} max_working_at_once={max_working} "
            f"permission_replies={len(replied)} "
            f"admissions={[(a.get('at'), a.get('description'), a.get('status'), a.get('working')) for a in admissions]} "
            f"asks={sorted(asks_descriptions)} "
            f"helpers={[(h.name, h.state, h.used, h.error) for h in helpers]} "
            f"state={state!r} lead_ended={ended.status!r} "
            f"stalled_signals=0 (manual permission gate loop)"
        )
        row.require(all_done, "the gated turn did not finish cleanly before timeout")
        row.require(
            max_working <= cap,
            f"more than {cap} helpers worked at once: saw {max_working}",
        )
        row.require(max_working >= 1, "never saw any helper working")
        row.require(
            len(helpers) == 5,
            f"expected all five helpers listed, got {len(helpers)}",
        )
        row.require(
            all(item.state == "finished" for item in helpers),
            f"not all helpers finished (nobody stalled/error/aborted): "
            f"{[(h.name, h.state, h.error) for h in helpers]}",
        )
        row.require(
            len(replied) == 5,
            f"expected five permission replies (one per task ask), got {len(replied)}",
        )
        row.require(
            state == "idle" and ended.status == "finished",
            f"expected lead finished/idle, got {ended.status!r}/{state!r}",
        )


def row_28(driver: Driver, row: RowRecorder) -> None:
    """totals: served tokens == adapter/transcript figures, every request once."""
    if not driver.transcript_per_request:
        row.cant(
            "Hermes's transcript is one assistant message per turn carrying the "
            "turn's summed usage, and a helper's transcript is empty by design, so "
            "per-request transcript totals cannot be matched to served requests "
            "(and the lead is not keyed by session id)"
        )
    background = driver.harness.statement.helper_kind == "background"
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("First", "[H1] first"),
                        driver.helper_tool_call("Second", "[H2] second"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                # A background helper wakes the lead when it ends.
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ],
            "H1": [
                _tool_step(
                    [{"name": "read", "arguments": {"filePath": "hello.txt"}}],
                    prompt_tokens=60000,
                    delay_s=0.3,
                ),
                _chat_step("H1 done.", prompt_tokens=90000, delay_s=0.5),
            ],
            "H2": [
                _tool_step(
                    [{"name": "read", "arguments": {"filePath": "hello.txt"}}],
                    prompt_tokens=7000,
                    delay_s=0.2,
                ),
                _chat_step("H2 done.", prompt_tokens=11000, delay_s=0.4),
            ],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-28")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        helpers = driver.harness.helpers(sid)
        if (
            len(helpers) == 2
            and all(item.state == "finished" for item in helpers)
            and driver.harness.state(sid) == "idle"
            and driver.harness.ended(sid).status == "finished"
        ):
            break
        time.sleep(0.05)
    helpers = driver.harness.helpers(sid)
    served = driver.model.chat_requests(since=base)
    served_by_key: dict[str, list[int]] = {}
    for request in served:
        key = str(request.get("key"))
        total = int((request.get("usage") or {}).get("total_tokens", 0) or 0)
        served_by_key.setdefault(key, []).append(total)
    keys = set(served_by_key)
    lead_keys = keys - {"H1", "H2"}
    lead_key = next(iter(lead_keys)) if len(lead_keys) == 1 else ""

    def assistant_totals(session_id: str) -> list[int]:
        found: list[int] = []
        for message in driver.read_messages(session_id):
            info = message.get("info") or {}
            if info.get("role") != "assistant":
                continue
            tokens = info.get("tokens") or {}
            found.append(int(tokens.get("total", 0) or 0))
        return found

    lead_figures = assistant_totals(sid)
    helper_by_name = {item.name: item for item in helpers}
    helper_names = (
        driver.expected_helper_name("First", "[H1] first"),
        driver.expected_helper_name("Second", "[H2] second"),
    )
    helper_figures: dict[str, list[int]] = {}
    helper_used: dict[str, int | None] = {}
    for name in helper_names:
        helper = helper_by_name.get(name)
        if helper is not None:
            helper_figures[name] = assistant_totals(helper.id)
            helper_used[name] = helper.used
    served_total = sum(total for totals in served_by_key.values() for total in totals)
    transcript_total = sum(lead_figures) + sum(
        total for totals in helper_figures.values() for total in totals
    )
    contract_figures = {
        "lead": driver.harness.context(sid).used,
        **helper_used,
    }
    contract_newest_total = sum(
        value for value in contract_figures.values() if value is not None
    )
    row.note(
        f"served_requests={len(served)} served_by_key={served_by_key} "
        f"lead_key==session:{lead_key == sid} lead_figures={lead_figures} "
        f"helper_figures={helper_figures} served_total={served_total} "
        f"lead+helpers_transcript_total={transcript_total} "
        f"contract_figures(newest)={contract_figures} "
        f"contract_newest_total={contract_newest_total}"
    )
    row.require(
        len(helpers) == 2 and all(item.state == "finished" for item in helpers),
        f"expected two finished helpers, got {helpers}",
    )
    row.require(
        lead_key == sid and keys == {sid, "H1", "H2"},
        f"unexpected conversation keys: lead_key={lead_key!r} keys={sorted(keys)} sid={sid}",
    )
    expected_lead_requests = 2 + (len(helpers) if background else 0)
    expected_total = expected_lead_requests + 2 + 2
    row.require(
        len(served) == expected_total,
        f"expected {expected_total} served chat requests ({expected_lead_requests} lead "
        f"+ 2 + 2 helpers), got {len(served)}",
    )
    row.require(
        len(lead_figures) == len(served_by_key.get(lead_key, [])),
        f"lead transcript figures {lead_figures} do not match served "
        f"{served_by_key.get(lead_key)}",
    )
    row.require(
        lead_figures == served_by_key.get(lead_key),
        f"lead transcript figures {lead_figures} != served {served_by_key.get(lead_key)}",
    )
    for name, key in ((helper_names[0], "H1"), (helper_names[1], "H2")):
        figures = helper_figures.get(name, [])
        row.require(
            figures == served_by_key.get(key),
            f"helper {name} figures {figures} != served {served_by_key.get(key)}",
        )
    row.require(
        transcript_total == served_total,
        f"lead figures + helpers figures ({transcript_total}) != served total "
        f"({served_total})",
    )
    all_served_totals = sorted(
        total for totals in served_by_key.values() for total in totals
    )
    all_transcript_totals = sorted(
        lead_figures + [total for totals in helper_figures.values() for total in totals]
    )
    row.require(
        all_transcript_totals == all_served_totals,
        f"every request was not counted exactly once: transcript "
        f"{all_transcript_totals} != served {all_served_totals}",
    )
    row.require(
        contract_figures.get("lead") == served_by_key[lead_key][-1],
        f"lead context().used {contract_figures.get('lead')} is not the newest "
        f"lead request {served_by_key[lead_key][-1]}",
    )
    for name, key in ((helper_names[0], "H1"), (helper_names[1], "H2")):
        row.require(
            contract_figures.get(name) == served_by_key[key][-1],
            f"helper {name} used {contract_figures.get(name)} is not the newest "
            f"request {served_by_key[key][-1]}",
        )


def row_29(driver: Driver, row: RowRecorder) -> None:
    """lead goes on calling the model while its helpers do — lead and helper contexts stay apart."""
    if driver.harness.statement.helper_kind != "background":
        row.cant(
            f"lead-waits harness ({driver.harness.statement.helper_kind!r}): "
            "the lead cannot go on calling the model while helpers work"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("Lead went on.", prompt_tokens=21000, delay_s=0.2),
                _chat_step("Woken by the helper.", prompt_tokens=22000, delay_s=0.2),
            ],
            "H1": [_chat_step("A done", prompt_tokens=60000, delay_s=3.0)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-29")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    reached = driver.wait_family_idle(sid, timeout_s=30.0)
    helpers = driver.harness.helpers(sid)
    helper = helpers[0] if helpers else None
    reqs = driver.model.chat_requests(since=base)
    lead_reqs = driver.model.chat_requests(since=base, key=sid)
    h1_reqs = driver.model.chat_requests(since=base, key="H1")
    keys = sorted({str(r.get("key")) for r in reqs})
    h1_finished_at = h1_reqs[0].get("finished_at") if h1_reqs else None
    overlapped = bool(
        h1_finished_at
        and len(lead_reqs) >= 2
        and (lead_reqs[1].get("time") or 0) < h1_finished_at
    )
    lead_context = driver.harness.context(sid)
    newest_lead_total = int(
        ((lead_reqs[-1].get("usage") or {}).get("total_tokens", 0) or 0)
        if lead_reqs
        else 0
    )
    helper_used = helper.used if helper is not None else None
    row.note(
        f"reached_idle={reached} keys={keys} lead_requests={len(lead_reqs)} "
        f"h1_requests={len(h1_reqs)} lead_second_before_h1_end={overlapped} "
        f"lead_context={lead_context} newest_lead_total={newest_lead_total} "
        f"helper_used={helper_used} helpers={[(h.name, h.state) for h in helpers]}"
    )
    row.require(reached, "family never settled idle")
    row.require(
        len(helpers) == 1 and helper is not None,
        f"expected one helper, got {helpers}",
    )
    row.require(
        helper.state == "finished",
        f"expected helper finished, got {helper.state!r} ({helper.error})",
    )
    row.require(
        len(h1_reqs) == 1,
        f"expected one helper model request, got {len(h1_reqs)}",
    )
    row.require(
        overlapped,
        "the lead did not call the model while the helper was still working "
        f"(lead_requests={len(lead_reqs)}, h1_finished_at={h1_finished_at})",
    )
    row.require(
        keys == sorted({sid, "H1"}),
        f"expected the lead's requests keyed under {sid} and the helper's under H1, "
        f"got {keys}",
    )
    row.require(
        helper_used == 60000,
        f"expected helper used 60000 (its own newest request), got {helper_used}",
    )
    row.require(
        lead_context.used == newest_lead_total,
        f"lead context().used {lead_context.used} is not its own newest request "
        f"{newest_lead_total}",
    )
    row.require(
        lead_context.used is not None and lead_context.used != helper_used,
        f"lead and helper contexts are not apart: lead={lead_context.used} "
        f"helper={helper_used}",
    )


def row_30(driver: Driver, row: RowRecorder) -> None:
    """helpers end at different times and wake the lead more than once — one turn, one grade, after the last."""
    if driver.harness.statement.helper_kind != "background":
        row.cant(
            f"lead-waits harness ({driver.harness.statement.helper_kind!r}): "
            "helpers cannot outlive the lead's turn to wake it later"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                _chat_step("Woken by H1.", prompt_tokens=21000, delay_s=0.2),
                _chat_step("Woken by H2.", prompt_tokens=22000, delay_s=0.2),
            ],
            "H1": [_chat_step("A done", prompt_tokens=1100, delay_s=1.0)],
            "H2": [_chat_step("B done", prompt_tokens=2200, delay_s=2.5)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-30")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    started = time.monotonic()
    early_idle: list[tuple[float, list[str], str]] = []
    deadline = started + 30.0
    while time.monotonic() < deadline:
        state = driver.harness.state(sid)
        if state != "idle":
            time.sleep(0.05)
            continue
        helpers_now = driver.harness.helpers(sid)
        ended_now = driver.harness.ended(sid)
        if (
            len(helpers_now) == 2
            and all(
                item.state in ("finished", "error", "aborted") for item in helpers_now
            )
            and ended_now.status == "finished"
            and len(driver.model.chat_requests(since=base, key=sid)) >= 4
        ):
            break
        early_idle.append(
            (
                round(time.monotonic() - started, 3),
                [item.state for item in helpers_now],
                ended_now.status,
            )
        )
        time.sleep(0.05)
    reached = driver.wait_family_idle(sid, timeout_s=10.0)
    helpers = driver.harness.helpers(sid)
    ended = driver.harness.ended(sid)
    state = driver.harness.state(sid)
    lead_reqs = driver.model.chat_requests(since=base, key=sid)
    h1_reqs = driver.model.chat_requests(since=base, key="H1")
    h2_reqs = driver.model.chat_requests(since=base, key="H2")
    wake_reqs = lead_reqs[2:]
    ended_times = [helper.ended for helper in helpers]
    row.note(
        f"reached_idle={reached} state={state!r} lead_ended={ended.status!r} "
        f"helpers={[(h.name, h.state, h.ended) for h in helpers]} "
        f"lead_requests={len(lead_reqs)} wake_requests={len(wake_reqs)} "
        f"h1_requests={len(h1_reqs)} h2_requests={len(h2_reqs)} "
        f"early_idle={early_idle[:3]}"
    )
    row.require(
        reached and state == "idle", f"family never settled idle: state={state!r}"
    )
    row.require(
        len(helpers) == 2 and all(item.state == "finished" for item in helpers),
        f"expected two finished helpers, got {helpers}",
    )
    row.require(
        len(h1_reqs) == 1 and len(h2_reqs) == 1,
        f"expected one model request per helper, got h1={len(h1_reqs)} "
        f"h2={len(h2_reqs)}",
    )
    row.require(
        len(ended_times) == 2
        and all(value is not None for value in ended_times)
        and ended_times[0] != ended_times[1],
        f"helpers did not end at different times: {ended_times}",
    )
    row.require(
        len(wake_reqs) >= 2,
        f"lead was woken {len(wake_reqs)} time(s), expected more than once "
        f"(lead_requests={len(lead_reqs)})",
    )
    row.require(
        not early_idle,
        f"family reported idle/done before the last helper's wake: {early_idle[:3]}",
    )
    row.require(
        ended.status == "finished",
        f"expected lead finished after the last wake, got {ended.status!r} ({ended.text})",
    )
    count_after = driver.model.request_count(chat=True)
    time.sleep(1.0)
    row.require(
        driver.model.request_count(chat=True) == count_after
        and driver.harness.state(sid) == "idle"
        and driver.harness.ended(sid).status == "finished",
        "the lead was woken or graded again after the last helper finished",
    )


def row_31(driver: Driver, row: RowRecorder) -> None:
    """stop while the lead is quiet and helpers work — afterwards nobody works, nobody is woken, the pretend model hears nothing more."""
    if driver.harness.statement.helper_kind != "background":
        row.cant(
            f"lead-waits harness ({driver.harness.statement.helper_kind!r}): "
            "the lead cannot be quiet while its helpers still work"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [
                        driver.helper_tool_call("Rules", "[H1] rules"),
                        driver.helper_tool_call("Page", "[H2] page"),
                    ],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                _chat_step("never woken", prompt_tokens=21000, delay_s=0.2),
            ],
            "H1": [
                {
                    "kind": "mid_stream",
                    "partial_content": "working",
                    "hold_s": 30.0,
                    "delay_s": 0.2,
                }
            ],
            "H2": [
                {
                    "kind": "mid_stream",
                    "partial_content": "working",
                    "hold_s": 30.0,
                    "delay_s": 0.2,
                }
            ],
        }
    )
    sid = driver.new_session("conformance-row-31")
    try:
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            helpers_poll = driver.harness.helpers(sid)
            lead_ended = driver.harness.ended(sid)
            if (
                len(helpers_poll) == 2
                and all(item.state == "working" for item in helpers_poll)
                and lead_ended.status == "finished"
            ):
                break
            time.sleep(0.05)
        helpers_before = driver.harness.helpers(sid)
        lead_ended_before = driver.harness.ended(sid)
        driver.harness.abort(sid)
        reached = driver.wait_family_idle(sid, timeout_s=15.0)
        state_after = driver.harness.state(sid)
        helpers_after = driver.harness.helpers(sid)
        base_requests = driver.model.request_count(chat=True)
        still_quiet = True
        new_requests = 0
        watch_end = time.monotonic() + 10.0
        while time.monotonic() < watch_end:
            with contextlib.suppress(Exception):
                if driver.harness.state(sid) != "idle":
                    still_quiet = False
                if any(item.state == "working" for item in driver.harness.helpers(sid)):
                    still_quiet = False
            new_requests = max(
                new_requests,
                driver.model.request_count(chat=True) - base_requests,
            )
            time.sleep(0.25)
        row.note(
            f"reached_idle={reached} state_after={state_after!r} "
            f"helpers_before={[(h.name, h.state) for h in helpers_before]} "
            f"lead_ended_before_abort={lead_ended_before.status!r} "
            f"helpers_after={[(h.name, h.state) for h in helpers_after]} "
            f"still_quiet_10s={still_quiet} new_chat_requests_10s={new_requests}"
        )
        row.require(
            len(helpers_before) == 2
            and all(item.state == "working" for item in helpers_before),
            "setup: expected both helpers working while the lead was quiet, "
            f"got {helpers_before}",
        )
        row.require(
            lead_ended_before.status == "finished",
            "setup: expected the lead quiet/finished before abort, got "
            f"{lead_ended_before.status!r}",
        )
        row.require(
            reached and state_after == "idle",
            f"expected idle after abort, got {state_after!r}",
        )
        row.require(
            len(helpers_after) == 2
            and all(item.state == "aborted" for item in helpers_after),
            f"not all helpers aborted: {[(h.name, h.state) for h in helpers_after]}",
        )
        row.require(still_quiet, "family did not stay quiet for the 10 s after abort")
        row.require(
            new_requests == 0,
            f"new model requests arrived in the 10 s after abort: {new_requests}",
        )
    finally:
        driver.model.release_hangs()
        with contextlib.suppress(Exception):
            driver.harness.abort(sid)


def row_32(driver: Driver, row: RowRecorder) -> None:
    """a helper hands work to its own helpers and goes quiet — not done until they are, and it was woken by them."""
    levels = driver.harness.statement.helper_levels
    kind = driver.harness.statement.helper_kind
    if levels is not None and levels < 2:
        row.cant(
            f"harness allows only {levels} helper level(s): "
            "a helper cannot have helpers of its own"
        )
    if kind != "background":
        row.cant(
            f"lead-waits harness ({kind!r}): "
            "a helper cannot outlive its turn to be woken by its own helpers"
        )
    driver.model.set_scripts(
        {
            None: [
                _tool_step(
                    [driver.helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                _chat_step("Woken by H1.", prompt_tokens=21000, delay_s=0.2),
            ],
            "H1": [
                _tool_step(
                    [driver.helper_tool_call("Sub", "[H2] sub")],
                    prompt_tokens=9000,
                    delay_s=0.2,
                ),
                _chat_step("H1 quiet.", prompt_tokens=9500, delay_s=0.2),
                _chat_step("H1 woken by H2.", prompt_tokens=9600, delay_s=0.2),
            ],
            "H2": [_chat_step("H2 done.", prompt_tokens=5000, delay_s=3.0)],
        }
    )
    base = driver.model.request_count(chat=True)
    sid = driver.new_session("conformance-row-32")
    driver.harness.send(sid, "do the work")
    driver.wait_busy(sid, 10.0)
    started = time.monotonic()
    early_idle: list[tuple[float, list[str]]] = []
    deadline = started + 30.0
    while time.monotonic() < deadline:
        state = driver.harness.state(sid)
        helpers_now = driver.harness.helpers(sid)
        over = (
            len(helpers_now) >= 2
            and all(
                item.state in ("finished", "error", "aborted") for item in helpers_now
            )
            and driver.harness.ended(sid).status == "finished"
            and len(driver.model.chat_requests(since=base, key="H1")) >= 3
        )
        if state == "idle":
            if over:
                break
            early_idle.append(
                (
                    round(time.monotonic() - started, 3),
                    [item.state for item in helpers_now],
                )
            )
        time.sleep(0.05)
    reached = driver.wait_family_idle(sid, timeout_s=10.0)
    helpers = driver.harness.helpers(sid)
    lead_helper = next(
        (item for item in helpers if item.level == 1),
        helpers[0] if helpers else None,
    )
    grandchild = next(
        (
            item
            for item in helpers
            if lead_helper is not None
            and item.parent == lead_helper.id
            and item.level == 2
        ),
        None,
    )
    ended = driver.harness.ended(sid)
    state = driver.harness.state(sid)
    h1_reqs = driver.model.chat_requests(since=base, key="H1")
    h2_reqs = driver.model.chat_requests(since=base, key="H2")
    h2_finished_at = h2_reqs[-1].get("finished_at") if h2_reqs else None
    h1_woken = bool(
        h2_finished_at and any((r.get("time") or 0) > h2_finished_at for r in h1_reqs)
    )
    row.note(
        f"reached_idle={reached} state={state!r} lead_ended={ended.status!r} "
        f"helpers={[(h.id, h.parent, h.level, h.name, h.state) for h in helpers]} "
        f"h1_requests={len(h1_reqs)} h2_requests={len(h2_reqs)} "
        f"h1_woken_by_h2={h1_woken} early_idle={early_idle[:3]}"
    )
    row.require(
        reached and state == "idle" and ended.status == "finished",
        f"family did not finish: idle={reached} state={state!r} "
        f"lead_ended={ended.status!r}",
    )
    row.require(
        lead_helper is not None and grandchild is not None,
        f"expected the lead's helper and a level-2 helper under it: {helpers}",
    )
    row.require(
        lead_helper is not None and lead_helper.state == "finished",
        f"expected the lead's helper finished, got {lead_helper}",
    )
    row.require(
        grandchild is not None and grandchild.state == "finished",
        f"expected the nested helper finished, got {grandchild}",
    )
    row.require(
        bool(h2_reqs) and bool(h1_reqs),
        f"expected both helper conversations asked: h1={len(h1_reqs)} "
        f"h2={len(h2_reqs)}",
    )
    row.require(
        h1_woken,
        "the lead's helper was not woken by its own helper after going quiet "
        f"(h1_requests={len(h1_reqs)}, h2_finished_at={h2_finished_at})",
    )
    row.require(
        not early_idle,
        f"family reported idle/done before its nested helpers finished: "
        f"{early_idle[:3]}",
    )


def row_33(driver: Driver, row: RowRecorder) -> None:
    """an unlisted version is refused by name."""
    from harness.harness_versions import proven_version, refusal_text

    made_up = "9.9.9"
    refusal = refusal_text(driver.harness_name, made_up)
    proven_refusal = refusal_text(driver.harness_name, driver.expected_version)
    proven = proven_version(driver.harness_name, driver.expected_version)
    row.note(
        f"harness={driver.harness_name} unlisted={made_up!r} refusal={refusal!r} "
        f"proven_version={driver.expected_version!r} "
        f"proven_refusal_is_none={proven_refusal is None} "
        f"proven_entry={proven is not None}"
    )
    row.require(refusal is not None, f"unlisted version {made_up!r} was not refused")
    row.require(
        made_up in refusal,
        f"refusal did not name the version {made_up!r}: {refusal!r}",
    )
    row.require(
        "prove" in refusal.lower(),
        f"refusal did not say how to prove a new version: {refusal!r}",
    )
    row.require(
        "conformance" in refusal.lower(),
        f"refusal did not name the conformance rows: {refusal!r}",
    )
    row.require(
        proven_refusal is None,
        f"proven version {driver.expected_version!r} was refused: {proven_refusal!r}",
    )
    row.require(
        proven is not None,
        f"proven version {driver.expected_version!r} has no registry entry",
    )


def row_34(driver: Driver, row: RowRecorder) -> None:
    """lead on one pretend model, helper on another with a smaller window — both recorded with the right model, helper context counts against its own window, per-model token counts add up."""
    if not driver.multi_model_supported:
        row.cant("harness cannot serve the lead and a helper on different models")
    helper_model_id = "testmodel-small"
    helper_window = 100000
    with driver.multi_model_serve(helper_model_id, helper_window):
        driver.model.set_scripts(
            {
                None: [
                    _tool_step(
                        [driver.helper_tool_call("Small helper", "[H1] small")],
                        prompt_tokens=20000,
                        delay_s=0.2,
                    ),
                    _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                    # A background helper wakes the lead when it ends.
                    _chat_step(
                        "Woken by the helper.",
                        prompt_tokens=20000,
                        delay_s=0.2,
                        repeat=True,
                    ),
                ],
                "H1": [
                    _tool_step(
                        [{"name": "read", "arguments": {"filePath": "hello.txt"}}],
                        prompt_tokens=30000,
                        delay_s=0.3,
                    ),
                    _chat_step("H1 done.", prompt_tokens=50000, delay_s=0.5),
                ],
            }
        )
        base = driver.model.request_count(chat=True)
        sid = driver.new_session("conformance-row-34")
        driver.harness.send(sid, "do the work")
        driver.wait_busy(sid, 10.0)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            helpers_poll = driver.harness.helpers(sid)
            if (
                len(helpers_poll) == 1
                and all(item.state == "finished" for item in helpers_poll)
                and driver.harness.state(sid) == "idle"
                and driver.harness.ended(sid).status == "finished"
            ):
                break
            time.sleep(0.05)
        reached = driver.wait_family_idle(sid, timeout_s=10.0)
        helpers = driver.harness.helpers(sid)
        helper = helpers[0] if helpers else None
        ended = driver.harness.ended(sid)
        state = driver.harness.state(sid)
        served = driver.model.chat_requests(since=base)
        served_by_model: dict[str, list[int]] = {}
        for request in served:
            model = str((request.get("body") or {}).get("model"))
            total = int((request.get("usage") or {}).get("total_tokens", 0) or 0)
            served_by_model.setdefault(model, []).append(total)
        lead_reqs = driver.model.chat_requests(since=base, key=sid)
        helper_reqs = driver.model.chat_requests(since=base, key="H1")

        def assistant_totals(session_id: str) -> list[int]:
            found: list[int] = []
            for message in driver.read_messages(session_id):
                info = message.get("info") or {}
                if info.get("role") != "assistant":
                    continue
                tokens = info.get("tokens") or {}
                found.append(int(tokens.get("total", 0) or 0))
            return found

        lead_figures = assistant_totals(sid)
        helper_figures = assistant_totals(helper.id) if helper is not None else []
        lead_models = sorted(
            {str((r.get("body") or {}).get("model")) for r in lead_reqs}
        )
        helper_request_models = sorted(
            {str((r.get("body") or {}).get("model")) for r in helper_reqs}
        )
        lead_model_totals = [
            total
            for model, totals in served_by_model.items()
            if model == driver.model_id
            for total in totals
        ]
        helper_model_totals = [
            total
            for model, totals in served_by_model.items()
            if model != driver.model_id and helper_model_id in model
            for total in totals
        ]
        served_total = sum(
            total for totals in served_by_model.values() for total in totals
        )
        unknown_models = [
            model
            for model in served_by_model
            if model != driver.model_id and helper_model_id not in model
        ]
        row.note(
            f"reached_idle={reached} state={state!r} lead_ended={ended.status!r} "
            f"helpers={[(h.id, h.name, h.state, h.model, h.size, h.used) for h in helpers]} "
            f"served_by_model={served_by_model} lead_figures={lead_figures} "
            f"helper_figures={helper_figures} lead_models={lead_models} "
            f"helper_request_models={helper_request_models} "
            f"helper_model_id={helper_model_id!r} helper_window={helper_window}"
        )
        row.require(
            reached and state == "idle",
            f"family never settled idle: state={state!r}",
        )
        row.require(
            len(helpers) == 1 and helper is not None and helper.state == "finished",
            f"expected one finished helper, got {helpers}",
        )
        row.require(
            helper.model is not None and helper_model_id in helper.model,
            "expected the helper's recorded model to contain "
            f"{helper_model_id!r}, got {helper.model!r}",
        )
        row.require(
            bool(lead_reqs)
            and all(
                str((r.get("body") or {}).get("model")) == driver.model_id
                for r in lead_reqs
            ),
            f"not every lead request asked for {driver.model_id!r}: {lead_models}",
        )
        row.require(
            bool(helper_reqs)
            and all(
                helper_model_id in str((r.get("body") or {}).get("model"))
                for r in helper_reqs
            ),
            "not every helper request asked for a model containing "
            f"{helper_model_id!r}: {helper_request_models}",
        )
        row.require(
            helper.size == helper_window,
            f"expected helper context size {helper_window} (its own model's window), "
            f"got {helper.size}",
        )
        row.require(
            not unknown_models,
            f"served requests on unexpected models: {unknown_models} "
            f"({served_by_model})",
        )
        row.require(
            sum(lead_model_totals) == sum(lead_figures),
            f"lead model token sum {sum(lead_model_totals)} != lead transcript "
            f"figures {lead_figures}",
        )
        row.require(
            sum(helper_model_totals) == sum(helper_figures),
            f"helper model token sum {sum(helper_model_totals)} != helper transcript "
            f"figures {helper_figures}",
        )
        row.require(
            served_total == sum(lead_figures) + sum(helper_figures),
            f"grand total served {served_total} != lead {sum(lead_figures)} + "
            f"helper {sum(helper_figures)}",
        )
        row.require(
            ended.status == "finished",
            f"expected lead ended 'finished', got {ended.status!r} ({ended.text})",
        )
        row.require(
            bool(served) and all(r.get("response_status") == 200 for r in served),
            "a request in the row was not answered 200 (script exhausted?): "
            f"{[(r.get('response_status'), r.get('kind')) for r in served]}",
        )


ROWS: list[tuple[int, str, Any]] = [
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
        "size just below then just above the harness's self-compaction line -> no, then exactly one; turn finished",
        row_9,
    ),
    (10, "nothing after a compaction -> context() unknown (not an old number)", row_10),
    (
        11,
        "reports the window -> context().size equals the configured window (262144)",
        row_11,
    ),
    (
        12,
        "helpers off (subagent=deny) -> helper tool not offered, nothing starts, turn finished",
        row_12,
    ),
    (
        13,
        "one helper (lead 20,000; helper 60,000 then 90,000) -> newest used, lead context own only",
        row_13,
    ),
    (
        14,
        "three helpers at once ending in another order -> three ids, all working, own numbers",
        row_14,
    ),
    (
        15,
        "one of three helpers fails for good (400) -> that one error, others finished, lead goes on",
        row_15,
    ),
    (
        16,
        "stop one helper alone -> that one aborted, the lead goes on",
        row_16,
    ),
    (
        17,
        "lead aborted while three work (one loops a file) -> all aborted, idle, quiet 15 s, file stops",
        row_17,
    ),
    (
        18,
        "helper compacts itself -> lead self_compactions empty, context unchanged, same helper id goes on",
        row_18,
    ),
    (
        19,
        "lead turn ends while a helper works (held 20 s) -> state never idle before everything is over",
        row_19,
    ),
    (
        20,
        "helper streams 15 s over a 5 s stall limit -> not stalled; a silent helper is",
        row_20,
    ),
    (
        21,
        "same helper twice (task_id reuse) -> same id, round 2, two starts and two ends",
        row_21,
    ),
    (
        22,
        "event connection cut while helpers start/end -> after reconnect helpers() complete and right",
        row_22,
    ),
    (
        23,
        "every request of a helper asks for the model its setup gives it (else the lead's) on the same address",
        row_23,
    ),
    (
        24,
        "a helper's helper is shown under the right parent, or refused by the harness itself",
        row_24,
    ),
    (
        25,
        "helper leaves a background command running and ends -> written down and idle says so",
        row_25,
    ),
    (
        26,
        "model service refuses a helper (401): retry harness recovers, refuse-at-once ends the helper turn in error -> refusal played and counted, never stalled, lead goes on",
        row_26,
    ),
    (
        27,
        "more helpers wanted than allowed (cap 2, task=ask gate) -> never over cap, all done, nobody stalled",
        row_27,
    ),
    (
        28,
        "totals -> served tokens equal lead + helpers figures, every request counted exactly once",
        row_28,
    ),
    (
        29,
        "lead goes on calling the model while its helpers do -> lead and helper contexts stay apart",
        row_29,
    ),
    (
        30,
        "helpers end at different times and wake the lead more than once -> one turn, one grade, after the last",
        row_30,
    ),
    (
        31,
        "stop while the lead is quiet and helpers work -> afterwards nobody works, nobody is woken, the model hears nothing",
        row_31,
    ),
    (
        32,
        "a helper hands work to its own helpers and goes quiet -> not done until they are, and it was woken by them",
        row_32,
    ),
    (
        33,
        "an unlisted version is refused by name, with how to prove it via the conformance rows",
        row_33,
    ),
    (
        34,
        "lead on one pretend model, helper on another smaller window -> right models, own window, per-model totals add up",
        row_34,
    ),
]

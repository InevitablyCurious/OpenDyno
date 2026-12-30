"""Capture scenarios: grader verdict sequences and pretend-model scripts.

Each scenario names the grader verdicts to play, when the capture stops, the
model's scripted answers, and any rig patches/env it needs.

The three phase scenarios write real code in phase 1 so the clean pass is a
CLEAN pass (no unbuilt-nudge re-drive): the first model turn calls opencode's
``write`` tool with an absolute path under the runner's worktree, which
opencode executes, and every later turn answers "ok".

The recovery-nudge scenarios make the REAL opencode + ServeClient classify a
turn terminal so the harness sends its own recovery nudge:

* ``recovery-step-without-code`` -- a plain chat answer with no tool call, so
  ``_code_state`` is unchanged and the unbuilt nudge is prepended to the chunk
  prompt (up to ``_MAX_UNBUILT_HANDOVERS`` times).
* ``recovery-cut-off`` -- a 400 relay stream death (``relay_stream_incomplete``)
  -> ``cut-off.md``.
* ``recovery-cap-cutoff`` -- ``finish_reason=length`` at 32,000 output tokens,
  which opencode persists as a ``step-finish`` part ``reason:length`` with
  ``info.tokens.output == 32000`` -> ``cap-cutoff.md``.
* ``recovery-dead-connection`` -- a provider-outage error text
  (``upstream provider``) -> ``connection.md`` + ``_wait_for_service``.
* ``recovery-loop-error`` -- a 400 ``relay_loop_detected`` error text ->
  ``loop.md``.
* ``recovery-hung-command`` -- a bash tool call that keeps running past the
  (lowered) stall bound -> ``stall.md``.
* ``recovery-service-off`` -- the same provider outage, with the service never
  coming back: the capture stops during ``_wait_for_service``, before the
  nudge is sent to the model.

NOTE ON ERROR SHAPES. opencode retries a provider error it reads as transient
(5xx, or prose such as "temporarily unavailable" / "service unavailable" /
"overloaded") with exponential backoff, so the request never settles and no
error reaches the transcript. The terminal error steps therefore use HTTP 400
with ``error_type: invalid_request_error`` (a request fault opencode does not
retry) carrying the relay/provider signature the harness classifier reads.
"""

from __future__ import annotations

import base64
import importlib
import json
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    verdicts: tuple[Any, ...]
    stop_after_drive: str | None
    script_builder: Callable[[Any], list[dict[str, Any]]]
    # Compaction line the runner runs with: a whole-number percentage 1-99 of
    # the context window, or None (off). A new build phase compacts whenever
    # this is on and the session holds > 0 tokens; inside a phase only strictly
    # above the line.
    compact_line: int | None = None
    rig_patches: Callable[[Any, Any], None] | None = None
    env: dict[str, str] = field(default_factory=dict)
    # Moment label that must appear on at least one recorded request for the
    # scenario to count as FIRED. None means the scenario has its own
    # scenario-specific expectation in run_capture.py.
    expect_moment: str | None = None
    # Best-effort capture: if the nudge does not fire, skip the golden file
    # instead of failing the run.
    best_effort: bool = False


# ── shared script pieces ────────────────────────────────────────────────────


def _plain_ok(*, repeat: bool = True) -> dict[str, Any]:
    return {
        "kind": "chat",
        "repeat": repeat,
        "content": "ok",
        "usage": {"prompt_tokens": 1000, "completion_tokens": 10},
        "delay_s": 3.0,
    }


def _write_engine_step(state: Any) -> Any:
    """A callable step that writes `src/engine.ts` via the real write tool."""

    def _write_step(_body: dict[str, Any]) -> dict[str, Any]:
        worktree = getattr(state, "worktree", None)
        if worktree is None:
            raise RuntimeError(
                "capture worktree is not known yet; HostOpencodeCell.__enter__ "
                "records it before the first drive"
            )
        target = Path(worktree) / "src" / "engine.ts"
        target.parent.mkdir(parents=True, exist_ok=True)
        return {
            "kind": "chat",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_write_engine_1",
                    "name": "write",
                    "arguments": {
                        "path": str(target),
                        "content": (
                            "// Phase 1 engine: written by the scripted model.\n"
                            "export const ENGINE_WRITTEN = true;\n"
                        ),
                    },
                }
            ],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 30},
            # Stay streaming longer than ServeClient's 2 s busy poll so the
            # drive observes busy instead of timing out 60 s on wait_busy.
            "delay_s": 3.0,
        }

    return _write_step


def _engine_write_then_ok(state: Any) -> list[dict[str, Any]]:
    """First model turn writes `src/engine.ts` (real opencode write tool), then ok."""
    return [_write_engine_step(state), _plain_ok()]


def _terminal_error_step(error_message: str, *, delay_s: float = 3.0) -> dict[str, Any]:
    """A non-retried 400 error that opencode persists in `info.error`."""
    return {
        "kind": "error",
        "status": 400,
        "error_type": "invalid_request_error",
        "error_message": error_message,
        "delay_s": delay_s,
    }


def _outage_error_step(*, delay_s: float = 3.0) -> dict[str, Any]:
    """A provider-unavailable error text that opencode does not retry."""
    return _terminal_error_step(
        "The upstream provider did not accept the request.", delay_s=delay_s
    )


# ── recovery scenario scripts ───────────────────────────────────────────────


def _step_without_code(state: Any) -> list[dict[str, Any]]:
    """Answer in prose only; no tool call, so `_code_state` never changes."""
    return [
        {
            "kind": "chat",
            "repeat": True,
            "content": (
                "I have reviewed the build requirements and will write the engine next."
            ),
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
            "delay_s": 3.0,
        }
    ]


def _cut_off(state: Any) -> list[dict[str, Any]]:
    """Relay stream death first, then the write that finishes the phase."""
    return [
        _terminal_error_step("relay_stream_incomplete"),
        _write_engine_step(state),
        _plain_ok(),
    ]


def _cap_cutoff(state: Any) -> list[dict[str, Any]]:
    """A `length` finish at the 32,000 output cap, then the write."""
    return [
        {
            "kind": "chat",
            "content": "partial answer text",
            "finish_reason": "length",
            "usage": {"prompt_tokens": 1000, "completion_tokens": 32000},
            "delay_s": 3.0,
        },
        _write_engine_step(state),
        _plain_ok(),
    ]


def _loop_error(state: Any) -> list[dict[str, Any]]:
    """A relay loop-guard error text, then the write."""
    return [
        _terminal_error_step("relay_loop_detected n=40 limit=3"),
        _write_engine_step(state),
        _plain_ok(),
    ]


def _dead_connection(state: Any) -> list[dict[str, Any]]:
    """A provider outage, then the write after the connection nudge."""
    return [
        _outage_error_step(),
        _write_engine_step(state),
        _plain_ok(),
    ]


def _service_refuses_at_once(state: Any) -> list[dict[str, Any]]:
    """A service that is off answers 401 at once, and 2.7.0 ends the turn on it
    without another try: it is over before anybody has looked."""
    return [
        {"kind": "error", "status": 401, "message": "login", "delay_s": 0.0},
        _write_engine_step(state),
        _plain_ok(),
    ]


def _service_off(state: Any) -> list[dict[str, Any]]:
    """A provider outage with the service never coming back (capture stops)."""
    return [
        _outage_error_step(),
        _write_engine_step(state),
        _plain_ok(),
    ]


def _hung_command(state: Any) -> list[dict[str, Any]]:
    """A bash tool call that keeps running past the stall bound, then the write."""

    def _bash_step(_body: dict[str, Any]) -> dict[str, Any]:
        worktree = getattr(state, "worktree", None)
        if worktree is None:
            raise RuntimeError(
                "capture worktree is not known yet; HostOpencodeCell.__enter__ "
                "records it before the first drive"
            )
        pid_file = Path(worktree) / "stall-tool.pid"
        state.pid_files.append(pid_file)
        return {
            "kind": "chat",
            "tool_calls": [
                {
                    "id": "call_shell_1",
                    "name": "shell",
                    "arguments": {
                        # Records its own PID so the rig can reap it if the
                        # harness abort does not. 120 s outlives the first two
                        # 30 s progress ticks (the first tick sees the pre-tool
                        # transcript and resets the stall deadline; the stall
                        # fires on the second tick, ~60 s in).
                        "command": (f"sh -c 'echo $$ > {pid_file}; exec sleep 120'"),
                        "timeout": 600000,
                    },
                }
            ],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
            "delay_s": 3.0,
        }

    return [_bash_step, _write_engine_step(state), _plain_ok()]


# ── compaction scenario scripts ─────────────────────────────────────────────
#
# Compaction is the harness's own send-point call: `_compact_before_send` ->
# `compact_if_needed` -> `should_compact`. It POSTs `/session/{sid}/summarize`
# (a real model summarize request) BEFORE the prompt goes out. The model's
# answer is the row-6 SHORT SUMMARY shape: one chat answer, which opencode
# persists as a completed `summary: true` assistant message.


def _summary_answer() -> dict[str, Any]:
    """The model's answer to opencode's summarize request.

    opencode 2.7.0 rejects a compaction summary that lacks the "##" section
    headings of its required template ("Compaction summary did not match the
    required template") and retries once, so the scripted answer carries them.
    """
    return {
        "kind": "chat",
        "content": (
            "## Objective\n"
            "- conformance compaction\n"
            "## Requirements\n"
            "- (none)\n"
            "## Decisions\n"
            "- (none)\n"
            "## Work State\n"
            "- (none)\n"
            "## Next Move\n"
            "1. (none)\n"
            "## Relevant Files\n"
            "- (none)\n"
        ),
        "usage": {"prompt_tokens": 500, "completion_tokens": 5},
        "delay_s": 3.0,
    }


def _large_context_ok() -> dict[str, Any]:
    """The phase-1 follow-up reports a huge context (190,200 tokens).

    Over the 70% line (70 * 262,144 / 100 = 183,500.8, so 183,501 is the first
    token over) and under opencode's own self-compaction line (222,823, 85% of
    the context window), so the harness's send-point check fires on the next
    in-phase message and opencode leaves the transcript alone.
    """
    return {
        "kind": "chat",
        "content": "ok",
        "usage": {"prompt_tokens": 190000, "completion_tokens": 200},
        "delay_s": 3.0,
    }


def _compact_before_phase(state: Any) -> list[dict[str, Any]]:
    """Phase 1 write then ok; the phase-2 summarize answer; its build answer."""
    return [
        _write_engine_step(state),
        # Not repeating: the next model request is the summarize, not another ok.
        _plain_ok(repeat=False),
        _summary_answer(),
        _plain_ok(),
    ]


def _compact_above_line(state: Any) -> list[dict[str, Any]]:
    """Phase 1 writes, then its follow-up reports ~190k tokens; the feedback
    round's send point is over the line, so it summarizes before the prompt."""
    return [
        _write_engine_step(state),
        _large_context_ok(),
        _summary_answer(),
        _plain_ok(),
    ]


# ── recovery rig patches ────────────────────────────────────────────────────


def _patch_dead_connection(patcher: Any, state: Any) -> None:
    """Never sleep the 15/30/60/120 s outage backoff; service back on probe 2."""
    patcher.setattr(state.runner, "_provider_backoff", lambda seconds: None)
    state.model_answers = [False, True]


def _patch_service_off(patcher: Any, state: Any) -> None:
    """No backoff sleep; answer off for a few probes, then stop the capture."""
    from tests.conformance.golden.rig import StopCapture

    patcher.setattr(state.runner, "_provider_backoff", lambda seconds: None)
    calls = {"count": 0}

    def _answers() -> bool:
        calls["count"] += 1
        if calls["count"] > 3:
            raise StopCapture("service-off")
        return False

    state.model_answers = _answers


def _patch_stall_timeout(patcher: Any, state: Any) -> None:
    """Lower the turn stall bound to 3 s (the module constant is read once)."""
    constants = importlib.import_module("harness.adapters.challenge.constants")
    serve = importlib.import_module("harness.adapters.challenge.serve")
    patcher.setattr(constants, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)
    patcher.setattr(serve, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)


# ── Part-A row scenarios (O2, O3, O8) ───────────────────────────────────────
#
# Driven by `tests/conformance/part_a/serve_drive_rows.py`. O3 and O8 run
# through the golden capture rig (`run_capture`); O2's script builder is
# consumed by the part_a driver, which stops the session mid-work and then
# sends a fresh prompt on the same session. None of these are part of the
# golden reference capture (run_capture.py's SCENARIOS tuple is unchanged).


def _part_a_message_summary(messages: list[Any]) -> dict[str, Any]:
    """A small JSON-safe summary of the assistant/idle transcript endings."""
    assistants: list[dict[str, Any]] = []
    idles: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("type") == "assistant":
            tokens = (
                message.get("tokens") if isinstance(message.get("tokens"), dict) else {}
            )
            assistants.append(
                {
                    "finish": message.get("finish"),
                    "output": int(tokens.get("output", 0) or 0),
                    "reasoning": int(tokens.get("reasoning", 0) or 0),
                    "error": message.get("error"),
                }
            )
        elif message.get("type") == "idle":
            idles.append(
                {
                    "outcome": message.get("outcome"),
                    "error": message.get("error"),
                }
            )
    return {"assistants": assistants, "idles": idles}


def _part_a_watch_execution_events(
    client: Any, session_id: str
) -> tuple[threading.Event, threading.Thread, list[str]]:
    """Listen on ``GET /api/event`` for this session's execution events."""
    seen: list[str] = []
    stop = threading.Event()
    url = client._url("/api/event")
    password = getattr(client, "_password", None)
    headers: dict[str, str] = {}
    if password is not None:
        token = base64.b64encode(f"opencode:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"

    def _run() -> None:
        while not stop.is_set():
            try:
                request = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(request, timeout=1.0) as response:
                    for raw in response:
                        if stop.is_set():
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
                        kind = str(event.get("type") or "")
                        if not kind.startswith("session.execution"):
                            continue
                        data = (
                            event.get("data")
                            if isinstance(event.get("data"), dict)
                            else {}
                        )
                        event_sid = data.get("sessionID")
                        if isinstance(event_sid, str) and event_sid != session_id:
                            continue
                        if kind not in seen:
                            seen.append(kind)
            except Exception:  # noqa: BLE001 - evidence listener never raises
                if stop.wait(0.1):
                    return

    thread = threading.Thread(target=_run, name="part-a-execution-events", daemon=True)
    thread.start()
    return stop, thread, seen


def _patch_part_a_drive_capture(patcher: Any, state: Any) -> None:
    """Record each drive's stats + transcript summary and the grade time."""
    real_drive = state.runner._run_opencode_serve

    def _wrapped(**kwargs: Any) -> Any:
        started = time.time()
        session_id = kwargs.get("session_id")
        client = getattr(state.runner, "_serve_client", None)
        stop = None
        watcher = None
        execution_events: list[str] = []
        if client is not None and session_id:
            stop, watcher, execution_events = _part_a_watch_execution_events(
                client, str(session_id)
            )
        try:
            stats = real_drive(**kwargs)
        finally:
            if stop is not None:
                time.sleep(0.05)
                stop.set()
                if watcher is not None:
                    watcher.join(timeout=2.0)
        ended = time.time()
        session_id = session_id or getattr(stats, "session_id", None)
        messages: list[Any] = []
        if client is not None and session_id:
            try:
                messages = client.get_messages(session_id)
            except Exception:  # noqa: BLE001 - evidence capture never masks the drive
                messages = []
        state.timeline.append(
            {
                "event": "part-a-drive",
                "phase": kwargs.get("phase"),
                "start_time": started,
                "end_time": ended,
                "exit_code": stats.exit_code,
                "killed_reason": stats.killed_reason,
                "turns": stats.turns,
                "cap_cutoffs": stats.cap_cutoffs,
                "cap_cutoffs_nudged": stats.cap_cutoffs_nudged,
                "provider_truncations": stats.provider_truncations,
                "output_tokens": stats.output_tokens,
                "turn_anomalies": [dict(a) for a in stats.turn_anomalies],
                "transcript": _part_a_message_summary(messages),
                "execution_events": list(execution_events),
            }
        )
        return stats

    patcher.setattr(state.runner, "_run_opencode_serve", _wrapped)
    real_grader = state.grader

    def _grade(**kwargs: Any) -> Any:
        report = real_grader(**kwargs)
        state.timeline.append(
            {
                "event": "part-a-grade",
                "time": time.time(),
                "verdict": report.get("verdict"),
            }
        )
        return report

    patcher.setattr(state.runner, "_run_gate_report", _grade)


def _part_a_o2_stop_resume(state: Any) -> list[dict[str, Any]]:
    """A long-running background shell, then a hanging model answer so the
    stop lands mid-work (busy turn with the shell running)."""

    def _long_shell(_body: dict[str, Any]) -> dict[str, Any]:
        worktree = getattr(state, "worktree", None)
        if worktree is None:
            raise RuntimeError(
                "part-a O2 worktree is not known yet; HostOpencodeCell.__enter__ "
                "records it before the first prompt"
            )
        pid_file = Path(worktree) / "o2.pid"
        state.pid_files.append(pid_file)
        return {
            "kind": "chat",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_o2_shell_1",
                    "name": "shell",
                    "arguments": {
                        "command": f"sh -c 'echo $$ > {pid_file}; exec sleep 300'",
                        "timeout": 600000,
                        "background": True,
                    },
                }
            ],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
            "delay_s": 0.3,
        }

    return [_long_shell, {"kind": "hang", "hold_s": 60.0}]


def _part_a_o3_cap_cutoff_always(state: Any) -> list[dict[str, Any]]:
    """Every answer is cut at the 32,000 output cap (`finish_reason=length`)."""
    return [
        {
            "kind": "chat",
            "repeat": True,
            "content": "partial answer text",
            "finish_reason": "length",
            "usage": {"prompt_tokens": 1000, "completion_tokens": 32000},
            "delay_s": 0.3,
        }
    ]


def _part_a_o8_background_20s(state: Any) -> list[dict[str, Any]]:
    """Launch a ~20 s background shell, write the engine, answer; the
    background result wakes the agent for one more answer in the same turn."""

    def _background_shell(_body: dict[str, Any]) -> dict[str, Any]:
        worktree = getattr(state, "worktree", None)
        if worktree is None:
            raise RuntimeError(
                "part-a O8 worktree is not known yet; HostOpencodeCell.__enter__ "
                "records it before the first drive"
            )
        pid_file = Path(worktree) / "o8.pid"
        marker = Path(worktree) / "o8.bg"
        state.pid_files.append(pid_file)
        return {
            "kind": "chat",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_o8_shell_1",
                    "name": "shell",
                    "arguments": {
                        "command": (
                            f"sh -c 'echo $$ > {pid_file}; sleep 20; "
                            f"echo bg-done > {marker}'"
                        ),
                        "timeout": 600000,
                        "background": True,
                    },
                }
            ],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
            "delay_s": 0.3,
        }

    return [_background_shell, _write_engine_step(state), _plain_ok()]


# ── Part-B row scenario (O1) ────────────────────────────────────────────────
#
# Driven by `tests/conformance/part_b/golden_rows.py` via the golden capture
# rig (`run_capture`). Phase 1's code is written by a HELPER: the lead's first
# turn calls opencode's `subagent` tool (a `tool_calls` step), which the golden
# rig's `task_permission="allow"` starts at once; the helper's own conversation
# (the `[H1]` marker) writes `src/engine.ts` via the real write tool and then
# answers "ok". 2.7.0 helpers always run in the background, so the lead answers
# "ok" (repeat) both after the launch and after opencode's synthetic
# `<background-result kind="subagent">` message wakes it. Not part of the golden
# reference capture (run_capture.py's SCENARIOS tuple is unchanged).


def _part_b_o1_helper_in_phase(state: Any) -> list[dict[str, Any]]:
    """Phase-1 work delegated to a helper; only opencode's own result is new."""
    from tests.conformance.opencode_270.driver import OpencodeDriver

    # ``helper_tool_call`` is a method; only the class attribute is read, so an
    # instance that never started a serve builds the exact ``subagent`` call.
    helper_call = OpencodeDriver.__new__(OpencodeDriver).helper_tool_call(
        "Engine writer", "[H1] write engine"
    )
    # The helper's conversation has its own queue, keyed by the `[H1]` marker in
    # its first user message. `set_script_for` touches only the "H1" queue;
    # `run_capture` then sets the default (None) queue from what we return.
    state.pretend_model.set_script_for("H1", [_write_engine_step(state), _plain_ok()])
    return [
        {
            "kind": "chat",
            "content": "",
            "tool_calls": [helper_call],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
            "delay_s": 3.0,
        },
        _plain_ok(),
    ]


SCENARIOS: dict[str, ScenarioSpec] = {
    "phase-pass-at-once": ScenarioSpec(
        name="phase-pass-at-once",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_engine_write_then_ok,
    ),
    "phase-fail-then-pass": ScenarioSpec(
        name="phase-fail-then-pass",
        verdicts=("FAIL", "PASS"),
        stop_after_drive=None,
        script_builder=_engine_write_then_ok,
    ),
    "phase-fail-again": ScenarioSpec(
        name="phase-fail-again",
        verdicts=("FAIL", "FAIL"),
        # Grade 1 FAIL -> feedback-1, grade 2 FAIL -> feedback-2; stop after
        # the second repair round before a third grade would run.
        stop_after_drive="feedback-2",
        script_builder=_engine_write_then_ok,
    ),
    "recovery-step-without-code": ScenarioSpec(
        name="recovery-step-without-code",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_step_without_code,
    ),
    "recovery-cut-off": ScenarioSpec(
        name="recovery-cut-off",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_cut_off,
        expect_moment="recovery-cut-off",
    ),
    "recovery-cap-cutoff": ScenarioSpec(
        name="recovery-cap-cutoff",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_cap_cutoff,
        expect_moment="recovery-cap-cutoff",
        best_effort=True,
    ),
    "recovery-dead-connection": ScenarioSpec(
        name="recovery-dead-connection",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_dead_connection,
        rig_patches=_patch_dead_connection,
        expect_moment="recovery-connection",
    ),
    "recovery-loop-error": ScenarioSpec(
        name="recovery-loop-error",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_loop_error,
        expect_moment="recovery-loop",
    ),
    "recovery-hung-command": ScenarioSpec(
        name="recovery-hung-command",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_hung_command,
        rig_patches=_patch_stall_timeout,
        env={"BENCH_TURN_STALL_TIMEOUT_S": "3"},
        expect_moment="recovery-stall",
    ),
    "recovery-service-refuses-at-once": ScenarioSpec(
        name="recovery-service-refuses-at-once",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_service_refuses_at_once,
        rig_patches=_patch_dead_connection,
        expect_moment="recovery-connection",
    ),
    "recovery-service-off": ScenarioSpec(
        name="recovery-service-off",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_service_off,
        rig_patches=_patch_service_off,
    ),
    "compact-before-phase": ScenarioSpec(
        name="compact-before-phase",
        verdicts=("PASS", "PASS"),
        # Phase 1 passes; phase 2's `new_phase=True` drive compacts before its
        # build prompt, then the drive returns and the capture stops.
        stop_after_drive="initial-chunk-2",
        script_builder=_compact_before_phase,
        compact_line=70,
        expect_moment="compact-initial-chunk-2",
    ),
    "compact-above-line": ScenarioSpec(
        name="compact-above-line",
        verdicts=("FAIL", "PASS"),
        # Grade 1 FAIL -> feedback-1. Its send point is inside the phase
        # (`new_phase=False`) and over the 70% line, so it compacts before the
        # feedback prompt; the capture stops after that drive.
        stop_after_drive="feedback-1",
        script_builder=_compact_above_line,
        compact_line=70,
        expect_moment="compact-feedback-1",
    ),
    # Part-A rows (tests/conformance/part_a/serve_drive_rows.py).
    "part-a-o2-stop-resume": ScenarioSpec(
        name="part-a-o2-stop-resume",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_part_a_o2_stop_resume,
    ),
    "part-a-o3-cap-cutoff-always": ScenarioSpec(
        name="part-a-o3-cap-cutoff-always",
        verdicts=("FAIL",),
        # Grade 1 is scripted FAIL; the capture stops after the first feedback
        # drive so the repeated cap cut-off does not loop forever.
        stop_after_drive="feedback-1",
        script_builder=_part_a_o3_cap_cutoff_always,
        rig_patches=_patch_part_a_drive_capture,
    ),
    "part-a-o8-background-20s": ScenarioSpec(
        name="part-a-o8-background-20s",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_part_a_o8_background_20s,
        rig_patches=_patch_part_a_drive_capture,
    ),
    # Part-B row (tests/conformance/part_b/golden_rows.py, O1).
    "part-b-o1-helper-in-phase": ScenarioSpec(
        name="part-b-o1-helper-in-phase",
        verdicts=("PASS",),
        stop_after_drive=None,
        script_builder=_part_b_o1_helper_in_phase,
    ),
}


def scenario_spec(name: str) -> ScenarioSpec:
    try:
        return SCENARIOS[name]
    except KeyError:
        raise ValueError(
            f"unknown capture scenario {name!r}; known: {sorted(SCENARIOS)}"
        ) from None

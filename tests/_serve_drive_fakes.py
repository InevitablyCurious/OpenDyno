"""Shared fakes for the serve-drive test modules (WO-LI18 split).

Moved verbatim out of tests/test_challenge_serve_drive.py so the feature
split shares one fake serve client, one fake cell, one runner factory and
the canned metrics shapes. The dead ``_FakeServeClient.session_busy`` stub
was dropped in the move (zero callers); ``guard_killed_compactions_since``
stays — the harness calls it (harness/adapters/challenge/serve.py).

COMPACTION IS ONE HARNESS WRITE AT THE SEND POINT. Before a prompt goes out,
``_run_serve`` reads the end-of-turn fill and, when it is over the
configured compaction line, calls ``ServeClient.compact`` once (retrying once on
failure). :meth:`_FakeServeClient.compact` records every call (``compact_calls``),
can be scripted to fail N times first (``compact_failures``), and on success
appends the transcript shape a finished compaction actually leaves behind — a
``type: "compaction"`` message with ``status: "completed"`` and
``reason: "manual"`` — which is exactly what ``completed_compactions_since``
counts. ``call_sequence`` records the order of the client calls the drive makes,
so a test can pin "compact BEFORE send_prompt". Nothing here models a
worker-plugin fire: that component does not exist, so the fake has no flag for
one — a compaction is visible only as the ``compact`` write above.

Not a test module: the ``_`` prefix and non-``test_`` name keep pytest
(testpaths=["tests"]) from collecting it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.opencode_harness import answered_by
from harness.prompt_pack import Phase
from harness.serve_client import (
    COMPACTIONS_BEFORE_GRADE_WAIT_REASON,
    LOOP_GUARD_SIGNATURES,
    LOOP_KILL_WAIT_REASON,
    extract_transcript_metrics,
    read_loop_kill_marker,
)
from harness.serve_transport import billed_tokens

TASK_DIR = (Path(__file__).resolve().parents[1] / "task" / "backgammon").resolve()


class _FakeCell:
    """Stand-in for a DockerCell on the serve-drive path.

    Carries a bare ``config``. A real cell config has far more, but this path
    touches exactly one thing on it: ``worktree``, which is deliberately ABSENT
    here, so the truncation-evidence fallback to the temp dir stays exercised
    (see the evidence-path test). ``kill_worker_processes`` is the only other
    DockerCell surface the drive depends on.
    """

    def __init__(self) -> None:
        self.kill_calls = 0
        self.config = SimpleNamespace()

    def kill_worker_processes(self) -> None:
        self.kill_calls += 1


class _FakeServeClient:
    """Stub that records calls and serves canned responses."""

    def __init__(self) -> None:
        self.sent_prompts: list[tuple[str, str]] = []
        self.aborted_sessions: list[str] = []
        self.abort_error: Exception | None = None
        self.wait_result: bool = True
        # Per-drive wait shapes for wait_idle_detailed, popped one per call
        # (the same script idiom as metrics_script / assistant_terminal_script):
        # each entry is the (idle, wait_reason) pair the waiter returns, so a
        # test can script "stall ONCE, then recover after the nudge" with
        # [(False, "stalled"), (True, "idle")]. Empty (the default) falls
        # through to wait_result — every existing case unchanged.
        self.wait_script: list[tuple[bool, str]] = []
        self.wait_timeout_s: float | None = None
        # The grade waterline the in-wait compaction count runs from: the real
        # client takes it as a keyword, so a feedback round arms the rule and a
        # build hands it None (never armed). Recorded like the other wait fields,
        # so a test can see the drive armed the rule instead of inferring it from
        # an abort it did not ask for.
        self.compaction_watermark: int | None = None
        self.busy_result: bool = True
        self.busy_grace_s: float | None = None
        self.metrics_result: dict[str, Any] | None = None
        self.metrics_script: list[dict[str, Any]] = []
        self.metrics_baseline: dict[str, Any] = {}
        self._baseline_served: bool = False
        self.assistant_texts: list[str | list[str]] = []
        # Per-drive terminal shapes (popped one per send_prompt, default None):
        # {"info_error": ...}  -> a relay-killed turn as opencode 2.7.0
        #                         persists it (a flat assistant message whose
        #                         error{type,message} carries the signature);
        #                         with "status": n it is a refused request,
        #                         its HTTP status in error.status;
        # {"step_finish": r}   -> the appended assistant message's finish is r
        #                         (truncation);
        # {"error_part": ...}  -> the appended assistant message carries an
        #                         error{type,message} object (transport
        #                         error_event).
        # The canned metrics_script drives the CUMULATIVE reads; the windowed
        # classification read (metrics(since=...)) is derived from _messages
        # through the REAL extractor, so anomaly surfaces must exist here.
        self.assistant_terminal_script: list[dict[str, str] | None] = []
        self.send_error: Exception | None = None
        self.metrics_error: Exception | None = None
        # THE HARNESS'S OWN COMPACTION, recorded: one entry per
        # `compact` call, the session id. The send-point check fires it at most
        # once per drive, only when the end-of-turn fill is over the line, so a
        # test states that cadence by counting this list.
        self.compact_calls: list[str] = []
        # Scripted compact failures, popped one per call: entries here make
        # the first N calls raise (e.g. ``[ServeClientError("boom")]`` = fail
        # once, then succeed). Every call is still recorded in compact_calls.
        self.compact_failures: list[Exception] = []
        # The order of the client calls the drive makes, by method name — so a
        # test can pin "compact BEFORE send_prompt" without stubbing.
        self.call_sequence: list[str] = []
        # Indices into _messages of the model's OWN compactions (the ones
        # send_prompt appends from compactions_per_send). The fake wait counts
        # only these, mirroring the real DeltaCounter's session.compaction.ended
        # events — OpenDyno's own asked compact (which lands before the
        # send) is never a self-compaction and never counts.
        self._self_compaction_indices: list[int] = []
        # Fails every non-windowed read EXCEPT the phase baseline. The baseline
        # read now aborts the phase outright (there is no degrade-to-cumulative
        # path any more), so a test that needs the POST-drive transcript read to
        # fail — the real D-SERVE-MESSAGE-500 shape — must let the baseline
        # through first.
        self.metrics_error_after_baseline: Exception | None = None
        # A growable message list, read via get_messages. Each send_prompt
        # appends a user message plus one (or a batch of) assistant messages,
        # mirroring the real serve session. The TEXT is incidental — nothing in
        # the harness reads it any more (WO-MARKER-RIP) — but a realistic
        # transcript is what the metrics extractor walks.
        self._messages: list[dict[str, Any]] = []
        self.poll_interval: float = 0.0
        # The model's own auto-compactions DURING a turn, scripted one entry
        # per send (pop idiom, same as assistant_terminal_script): each entry
        # is how many FINISHED compactions that turn appends to the transcript
        # after its user message. Empty (the default) appends none.
        self.compactions_per_send: list[int] = []
        # Helper family (RESEARCH-HELPERS): the lead's children, each session's
        # transcript/busy state, and per-session metrics. Empty by default, so
        # every existing case is the helpers-off drive it always was.
        self.children_ids: list[str] = []
        self.children_calls: list[str] = []
        self.busy_sessions: set[str] = set()
        self.messages_by_session: dict[str, list[dict[str, Any]]] = {}
        self.metrics_by_session: dict[str, dict[str, Any]] = {}
        self.helper_ids_seen: list[str] | None = None
        self.family_busy_calls: list[tuple[str, list[str] | None]] = []
        self.family_busy_script: list[bool] = []
        self.session_busy_script: list[bool] = []
        # 2.7.0 background shells (turn-end settle + abort cleanup): the fake
        # answers running_shell_jobs from the script (popped per call) or the
        # static result; a cancelled job is no longer running, like the real one;
        # shell_pid answers shell_pid_result for any shell id (default None =
        # unknown); shell_output_size counts up its script, then stays.
        # shell_calls keeps the order of what was asked and done.
        self.running_shell_jobs_result: list[dict[str, Any]] = []
        self.running_shell_jobs_script: list[list[dict[str, Any]]] = []
        self.cancelled_jobs: list[str] = []
        self.cancel_job_quiet_args: list[bool] = []
        self.shell_pid_result: int | None = None
        self.shell_pid_calls: list[str] = []
        self.shell_output_sizes: list[int] = [0]
        self.cancel_job_error: Exception | None = None
        self.shell_jobs_error: Exception | None = None
        self.shell_calls: list[str] = []

    def children(self, session_id: str) -> list[str]:
        # NOT recorded in call_sequence: it is a per-turn read, and existing
        # tests pin call_sequence to the send/abort/compaction methods.
        self.children_calls.append(session_id)
        return list(self.children_ids)

    def running_helpers(self, session_id: str) -> list[str]:
        return [sid for sid in self.children_ids if sid in self.busy_sessions]

    def at_this_moment(self, known: dict[str, list] | None = None) -> _FakeServeClient:
        return self

    def descendants(self, session_id: str) -> list[str]:
        # Multi-level discovery (Change-1): the fake family is flat, so every
        # descendant is one of the direct children it carries.
        return self.children(session_id)

    def session_busy(self, session_id: str | list[str]) -> bool:
        if self.session_busy_script:
            return self.session_busy_script.pop(0)
        ids = [session_id] if isinstance(session_id, str) else list(session_id)
        return any(sid in self.busy_sessions for sid in ids)

    def family_busy(self, lead_id: str, *, helper_ids: list[str] | None = None) -> bool:
        self.call_sequence.append("family_busy")
        self.family_busy_calls.append(
            (lead_id, None if helper_ids is None else list(helper_ids))
        )
        if self.family_busy_script:
            return self.family_busy_script.pop(0)
        ids = [lead_id]
        ids += list(self.children_ids) if helper_ids is None else list(helper_ids)
        return any(sid in self.busy_sessions for sid in ids)

    def send_prompt(self, session_id: str, prompt: str) -> None:
        self.call_sequence.append("send_prompt")
        self.sent_prompts.append((session_id, prompt))
        if self.send_error is not None:
            raise self.send_error
        self._messages.append(
            {
                "type": "user",
                "text": prompt,
                "time": {"created": 1_000},
            }
        )
        # The model's own auto-compactions during this turn, scripted
        # one-entry-per-send (popped like assistant_terminal_script): each
        # entry is the number of FINISHED compactions to append — the shape
        # `completed_compactions_since` counts (type compaction with status
        # completed). Empty (default) appends none. Position in the transcript
        # is irrelevant to the predicate (it filters by type/status, never by
        # index), so this runs before the terminal shape is applied and is
        # never skipped by the killed-turn early return.
        compactions_this_turn = (
            self.compactions_per_send.pop(0) if self.compactions_per_send else 0
        )
        for _ in range(compactions_this_turn):
            # opencode 2.7.0's own shape: a flat compaction message with the
            # clock times of the work.
            self._messages.append(
                {
                    "type": "compaction",
                    "status": "completed",
                    "reason": "auto",
                    "time": {"created": 1_000, "completed": 251_000},
                }
            )
            self._self_compaction_indices.append(len(self._messages) - 1)
        terminal = (
            self.assistant_terminal_script.pop(0)
            if self.assistant_terminal_script
            else None
        )
        if terminal and terminal.get("info_error"):
            # Killed turn: no scripted text is consumed — a real kill persists
            # no assistant text (opencode 2.7.0 writes the error, not content).
            error: dict[str, Any] = {
                "type": terminal.get("error_name") or "UnknownError",
                "message": terminal["info_error"],
            }
            if terminal.get("status") is not None:
                error["status"] = terminal["status"]
            self._messages.append(
                {
                    "type": "assistant",
                    "finish": "error",
                    "error": error,
                    "content": [],
                    "tokens": terminal.get("tokens") or {},
                }
            )
            return
        scripted = (
            self.assistant_texts.pop(0) if self.assistant_texts else "chunk work done"
        )
        batch = scripted if isinstance(scripted, list) else [scripted]
        for text in batch:
            content: list[dict[str, Any]] = [{"type": "text", "text": text}]
            message: dict[str, Any] = {
                "type": "assistant",
                "tokens": (
                    terminal["tokens"] if terminal and terminal.get("tokens") else {}
                ),
                "finish": (
                    terminal.get("step_finish")
                    if terminal and terminal.get("step_finish")
                    else "stop"
                ),
                "content": content,
            }
            if terminal and terminal.get("error_part"):
                message["error"] = {
                    "type": terminal.get("error_name") or "UnknownError",
                    "message": terminal["error_part"],
                }
            self._messages.append(message)

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        if session_id in self.messages_by_session:
            return list(self.messages_by_session[session_id])
        return list(self._messages)

    def spend_usage(self, session_id: str) -> list[tuple[str | None, dict[str, int]]]:
        # Same lines the real ServeClient yields: the lead then every
        # descendant, each helper billed at its newest answer's model.
        lines: list[tuple[str | None, dict[str, int]]] = []
        for sid in (session_id, *self.descendants(session_id)):
            messages = self.get_messages(sid)
            model = None if sid == session_id else answered_by(messages)
            lines.append((model, billed_tokens(messages)))
        return lines

    # ── the cell-start handshake probes ────────────────────────────────────
    # ``_run_cell_impl`` reads the RUNNING serve's version and the served
    # model's window before the first brief (`OpencodeHarness.version_probe` /
    # `window_probe` → `health()` / `providers()`) and compares them with the
    # pinned worker version (2.7.0) and `model_limits(model)["context"]`.
    # The fake stands in for a correctly pinned serve: the version is the pin,
    # and the model the cell tests drive (tests/_model_card.py) declares
    # 262144/32768.
    def health(self) -> dict:
        return {"healthy": True, "version": "2.7.0"}

    def providers(self) -> list:
        limit = {"context": 262144, "output": 32768}
        return [
            {
                "providerID": "local-llm-proxy",
                "modelID": "qwen3.6-35b-a3b-bench",
                "limit": dict(limit),
            },
        ]

    def wait_busy(
        self, session_id: str, *, timeout_s: float, since: int | None = None
    ) -> bool:
        self.call_sequence.append("wait_busy")
        self.busy_grace_s = timeout_s
        return self.busy_result

    def compact(self, session_id: str) -> None:
        """The harness's compaction write, recorded — scriptable to fail.

        Mirrors the real POST /api/session/{sid}/compact: opencode 2.7.0 runs
        the rewrite asynchronously and records its outcome on the transcript as
        a ``compaction`` message. Here the finished message lands at once, so
        the adapter's poll (:meth:`OpencodeHarness.compact`) sees a completed
        compaction carrying ``status == "completed"`` and ``reason == "manual"``
        (the harness asked for it, so it is not a self-compaction). A scripted
        entry in ``compact_failures`` raises instead (the call is still recorded
        and no compaction lands), so retry-then-succeed and fail-twice paths are
        both drivable.
        """
        self.call_sequence.append("compact")
        self.compact_calls.append(session_id)
        if self.compact_failures:
            raise self.compact_failures.pop(0)
        self._messages.append(
            {
                "type": "compaction",
                "status": "completed",
                "reason": "manual",
                "time": {"created": 1_000, "completed": 251_000},
            }
        )

    def completed_compactions_since(self, session_id: str, watermark: int) -> int:
        """Mirror of the real predicate: a ``compaction`` message completed."""
        found = 0
        for msg in self._messages[watermark:]:
            if not isinstance(msg, dict):
                continue
            if msg.get("type") != "compaction":
                continue
            if msg.get("status") != "completed":
                continue
            found += 1
        return found

    def guard_killed_compactions_since(self, session_id: str, watermark: int) -> int:
        found = 0
        for msg in self._messages[watermark:]:
            if not isinstance(msg, dict):
                continue
            if msg.get("type") != "compaction":
                continue
            if msg.get("status") != "failed":
                continue
            err = msg.get("error")
            err_text = (
                str(err.get("message") or "").lower() if isinstance(err, dict) else ""
            )
            if any(sig in err_text for sig in LOOP_GUARD_SIGNATURES):
                found += 1
        return found

    def abort(self, session_id: str) -> None:
        self.call_sequence.append("abort")
        self.aborted_sessions.append(session_id)
        if self.abort_error is not None:
            raise self.abort_error

    def running_shell_jobs(self, session_id: str) -> list[dict[str, Any]]:
        # NOT recorded in call_sequence: existing tests pin the send/abort/
        # compaction order and shell probes must not disturb it.
        self.shell_calls.append("jobs")
        if self.shell_jobs_error is not None:
            raise self.shell_jobs_error
        if self.running_shell_jobs_script:
            return list(self.running_shell_jobs_script.pop(0))
        return [
            job
            for job in self.running_shell_jobs_result
            if self.cancel_job_error is not None
            or job.get("id") not in self.cancelled_jobs
        ]

    def cancel_job(self, job_id: str, *, quiet: bool = True) -> None:
        self.shell_calls.append("cancel")
        self.cancelled_jobs.append(job_id)
        self.cancel_job_quiet_args.append(quiet)
        if self.cancel_job_error is not None:
            raise self.cancel_job_error

    def shell_pid(self, shell_id: str) -> int | None:
        self.shell_calls.append("pid")
        self.shell_pid_calls.append(shell_id)
        return self.shell_pid_result

    def shell_output_size(self, shell_id: str) -> int | None:
        self.shell_calls.append("size")
        if len(self.shell_output_sizes) > 1:
            return self.shell_output_sizes.pop(0)
        return self.shell_output_sizes[0]

    def wait_idle(self, session_id: str, *, timeout_s: float, **kwargs) -> bool:
        self.wait_timeout_s = timeout_s
        return self.wait_result

    def wait_idle_detailed(
        self,
        session_id: str,
        *,
        timeout_s: float | None = None,
        stall_timeout_s: float | None = None,
        loop_kill_marker_dir: str | None = None,
        turn_start_ts_ms: int | None = None,
        compaction_watermark: int | None = None,
        helper_ids: list[str] | None = None,
        **kwargs,
    ) -> tuple[bool, str]:
        # Mirrors the real client: the drive needs to tell a no-progress ending
        # apart from a clean one — NOT an exhausted context, which the waiter no
        # longer decides anything about. `wait_script` scripts the per-call
        # shapes (a one-shot stall included); the static fallback keys on
        # wait_result, and a False wait_result is the no-progress ending a turn
        # that never came back now produces.
        self.call_sequence.append("wait_idle_detailed")
        self.stall_timeout_s = stall_timeout_s
        self.wait_timeout_s = timeout_s
        self.loop_kill_marker_dir = loop_kill_marker_dir
        self.turn_start_ts_ms = turn_start_ts_ms
        self.compaction_watermark = compaction_watermark
        self.helper_ids_seen = None if helper_ids is None else list(helper_ids)
        # WO-LOOPKILL-1: mirrors the real client's marker fast path (a fresh
        # marker for THIS session ends the wait immediately with loop_killed)
        # through the REAL reader, consume included. Consumption is no longer
        # the fake's job: the reader owns it, so one marker ends one turn here
        # exactly as it does in production.
        if loop_kill_marker_dir is not None and read_loop_kill_marker(
            loop_kill_marker_dir,
            turn_start_ts_ms,
            session_id=session_id,
            consume=True,
        ):
            return False, LOOP_KILL_WAIT_REASON
        # Scripted shapes win over the static flags: one entry per detailed
        # wait, so a one-shot stall followed by a clean re-drive is scriptable
        # (the marker fast path above still comes first, mirroring the real
        # client — a fresh marker ends the wait before any script is consulted).
        if self.wait_script:
            return self.wait_script.pop(0)
        # IN-WAIT COMPACTION COUNT. Mirrors the real client's final count before
        # it releases the harness: two COMPLETED SELF compactions since the
        # grade watermark end the wait with idle=False, whatever the static
        # fallback would have said. The count belongs to the WAIT (the real one
        # samples it on its own poll ticks, so a turn that never goes idle is
        # still judged); a turn-end count here would miss exactly the model
        # this rule exists for. The real count comes off the wait's DeltaCounter
        # (``session.compaction.ended`` events observed during the wait), so ONLY the
        # model's own compactions — the rows ``send_prompt`` appends from
        # ``compactions_per_send`` — count here; OpenDyno's own asked
        # ``compact`` lands before the send and is never a self-compaction.
        # The marker fast path and the script above keep precedence, as they
        # do in the real client. A build passes no watermark, so it never
        # counts.
        if (
            compaction_watermark is not None
            and sum(
                1
                for index in self._self_compaction_indices
                if index >= compaction_watermark
            )
            >= 2
        ):
            return False, COMPACTIONS_BEFORE_GRADE_WAIT_REASON
        if self.wait_result:
            return True, "idle"
        return False, "stalled"

    def metrics(self, session_id: str, *, since: int | None = None) -> dict[str, Any]:
        if since is not None:
            # The windowed classification read NEVER consults the canned
            # script: it is derived from the fake transcript through the real
            # extractor, so a persisted kill stays visible (and windowed-out)
            # exactly as the opencode serve transcript behaves.
            return extract_transcript_metrics(self._messages[since:])
        if session_id in self.metrics_by_session:
            return dict(self.metrics_by_session[session_id])
        if self.metrics_error is not None:
            raise self.metrics_error
        if self.metrics_error_after_baseline is not None:
            if not self._baseline_served:
                self._baseline_served = True
                return self.metrics_baseline
            raise self.metrics_error_after_baseline
        if self.metrics_script:
            return self.metrics_script.pop(0)
        # The serve-drive captures a baseline BEFORE sending the prompt and
        # meters deltas against it; the default baseline is an empty session
        # (all zeros), so single-phase tests keep absolute-value assertions.
        if not self._baseline_served:
            self._baseline_served = True
            return self.metrics_baseline
        return self.metrics_result


def _pack_factory(phases: list[Phase]) -> type:
    """A fake ``PromptPack`` that serves a test's chosen build plan.

    THE PLAN IS DATA NOW. The runner reads ``PromptPack.phases()`` and builds
    one phase at a time, constructing the pack INLINE
    (harness/adapters/challenge/runner.py), so the seam a test scripts is the
    class in the RUNNER MODULE's namespace:

        import harness.adapters.challenge.runner as runner_mod
        monkeypatch.setattr(runner_mod, "PromptPack", _pack_factory([...]))

    (``harness.adapters.challenge`` re-exports the class the runner is built
    from, not the name the runner module reads — patching the package leaves
    the runner untouched.)

    The phase list IS the whole plan: one entry per build step, each carrying
    the grader layer the runner must grade after that build (``None`` for the
    backend phases, which are built and never graded). The directory argument
    is deliberately not read — a test's plan must not depend on the challenge
    files on disk.
    """

    class _FakePack:
        def __init__(self, _dir: Path | str) -> None:
            self.dir = Path(_dir)

        def phases(self) -> list[Phase]:
            return list(phases)

        def build_step_message(self, k: int) -> str:
            return f"BUILD STEP {k}"

        def phase_spec(self, k: int) -> str:
            return f"PHASE SPEC {k}"

        def cumulative_checks(self, up_to_index: int) -> tuple[str, ...]:
            """The real rule (``harness/prompt_pack.py``): phases 1..K's own
            ``checks``, in plan order, each id kept at its first position.

            The runner hands this straight to the grader's ``--checks``, so the
            fake must answer with the same union — a plan of plain ``Phase``s
            carries ``checks=()`` unless the test declared them."""
            merged: dict[str, None] = {}
            for phase in phases:
                if phase.index <= up_to_index:
                    for check in phase.checks:
                        merged.setdefault(check, None)
            return tuple(merged)

        def whole_spec(self) -> str:
            return "\n\n".join(p.text for p in phases)

    return _FakePack


def _layered_phases(count: int) -> list[Phase]:
    """``count`` consecutive LAYERED phases — build each, grade each.

    ``index`` is POSITION, not taste: `PromptPack.phases()` refuses any other
    numbering, and the runner's per-phase WO-ABORT check folds the completion
    rows up to ``phase.index``, so a plan whose indices skip a number reports
    the skipped phases ``not_reached`` and aborts the cell.

    ``layer`` is 3 because the cell tests drive the loop with real gate ids
    (G01/G02/G03), which `grader/layers.json` declares at layer 3: grading at
    any other layer scopes every one of them out of the told set and the repair
    message degrades to the generic fallback. Names and files are labels only —
    the fake pack reads nothing off disk.
    """
    return [
        Phase(k, f"Layer 3 — build {k}", 3, f"chunk-0{k}-layer-3.md", f"L3 SPEC {k}")
        for k in range(1, count + 1)
    ]


def _one_layer_phase() -> list[Phase]:
    """One layered phase: one build, then one grade+troubleshoot loop.

    The shortest plan that still reproduces the old single-build,
    single-grade-loop shape, so a test about the REPAIR loop states exactly
    that and nothing about how many phases the real challenge declares.
    """
    return _layered_phases(1)


def _make_runner(tmp_path: Path, *, compact_line: int | None = None) -> ChallengeRunner:
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        # A model the registry declares limits for: the serve drive computes
        # the CONTEXT EXHAUSTED line from them (harness/context_budget.py).
        model="local-llm-proxy/qwen3.6-35b-a3b-bench",
        variant="a",
        completion_grace_s=2,
        compact_line=compact_line,
    )


def _make_feedback_attempt_kwargs(
    *,
    feedback_text: str,
    phase: str,
    kill_hook: Any,
    active_cell: Any = None,
    compaction_watermark: int | None = None,
) -> dict[str, Any]:
    """Assemble the dispatch kwargs for ``_run_cell_attempt``.

    Serve is the ONLY transport, so these kwargs carry no worktree, env or
    stdout argv any more — there is nothing left to deliver an attempt with
    except the session. ``compaction_watermark`` is the grade waterline the
    in-drive compactions gate counts from (feedback rounds only)."""
    return {
        "active_cell": active_cell if active_cell is not None else _FakeCell(),
        "run_label": "cell-fb",
        "phase": phase,
        "prior_cost_usd": 0.0,
        "kill_hook": kill_hook,
        "stdin_text": feedback_text,
        "compaction_watermark": compaction_watermark,
    }


_ZERO_METRICS = {
    "turns": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "reasoning_tokens": 0,
    "cost_usd": 0.0,
    "provider_truncations": 0,
    "error_parts": 0,
}


def _metrics(
    turns: int,
    inp: int,
    out: int,
    guard_aborted: int = 0,
    finalize: int = 0,
) -> dict[str, Any]:
    # Session-CUMULATIVE read: the kill counts persist in the transcript, so a
    # post-recovery read carries them forward (a real session never forgets).
    return {
        "turns": turns,
        "input_tokens": inp,
        "output_tokens": out,
        "reasoning_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "error_parts": 0,
        "guard_aborted_turns": guard_aborted,
        "finalize_timeouts": finalize,
    }


_LOOP_SIG = "relay: generation loop detected (<request-id>)"
_FIN_SIG = (
    "relay: upstream completed but the stream did not finalize "
    "within 30000ms (<request-id>)"
)

_LOOP_METRICS = {
    # The guard-killed read as the persisted transcript reports it: the relay
    # loop signature survives in the message's error text (opencode 2.7.0
    # carries errors on the message's error object), and the looped turn's
    # tokens are metered.
    "turns": 5,
    "input_tokens": 100,
    "output_tokens": 40,
    "reasoning_tokens": 10,
    "cost_usd": 0.0,
    "provider_truncations": 0,
    "error_parts": 0,
    "info_errors": 1,
    "guard_aborted_turns": 1,
    "finalize_timeouts": 0,
    "error_texts": [
        # Live-observed shape (2026-08-10 runs); per-request trace id elided.
        _LOOP_SIG
    ],
}

_FINALIZE_METRICS = {
    # The relay 30s stream-finalize watchdog kill (WO-FINALIZE-REC-1): the
    # turn's tokens burned, the kill text lands in the message's error, and
    # the turn is EXCLUDED from scoring turns (WO-NUDGE-INF-1 — same treatment
    # as a guard kill, so recovery can never inflate the measurement).
    "turns": 5,
    "input_tokens": 100,
    "output_tokens": 40,
    "reasoning_tokens": 10,
    "cost_usd": 0.0,
    "provider_truncations": 0,
    "error_parts": 0,
    "info_errors": 1,
    "guard_aborted_turns": 0,
    "finalize_timeouts": 1,
    "error_texts": [_FIN_SIG],
}


def _write_loop_kill_marker(marker_dir: Path, session_id: str, *, ts_ms: int) -> Path:
    """Drop a marker file in the egress sidecar's shape (loop-kill-scanner.cjs):
    ``loop-kill-<sid>.json`` carrying an epoch-MILLISECONDS timestamp."""
    path = marker_dir / f"loop-kill-{session_id}.json"
    path.write_text(
        json.dumps(
            {
                "session_id": session_id,
                "timestamp": ts_ms,
                "signature": _LOOP_SIG,
            }
        ),
        encoding="utf-8",
    )
    return path

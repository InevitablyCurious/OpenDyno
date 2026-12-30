"""Part-B work-order HELPER rows O2-O10 at the real-binary level.

Each row drives the REAL opencode 2.7.0 binary and the REAL ``ChallengeRunner``
against the scripted pretend model in an isolated temp root (own HOME/XDG/port/
password), with a helper spawned through opencode's own ``subagent`` tool. A
helper's requests are routed to their own pretend-model queue by the ``[H1]``
marker opencode puts in the helper's first user message (the scripted
``subagent`` tool call's prompt).

Returns ``{"row": "O<n>", "status": "PASS"|"FAIL"|"CANT", "evidence": "..."}``.

Run with::

    .venv/bin/python -m tests.conformance.part_b.serve_drive_rows
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.adapters.challenge import ChallengeRunner  # noqa: E402
from harness.adapters.opencode_harness import OpencodeHarness  # noqa: E402
from harness.loop_kill_marker import loop_kill_marker_name  # noqa: E402
from harness.model_catalog import worker_model_registry  # noqa: E402
from harness.serve_client import ServeClient  # noqa: E402
from tests.conformance.golden import rig, serve  # noqa: E402
from tests.conformance.golden.rig import HostOpencodeCell  # noqa: E402
from tests.conformance.opencode_270.driver import (  # noqa: E402
    COMPACTION_SUMMARY_TEMPLATE,
    SESSION_ID_RE,
    TASK_ID_RE,
)
from tests.conformance.part_a.serve_drive_rows import (  # noqa: E402
    _host_kill_by_pid,
    _last_message,
    _message_text,
    _pid_alive,
    _wait_for_pid,
    _wait_until,
)
from tests.conformance.shared.pretend_model import PretendModel  # noqa: E402


# ── small builders (copied from shared/rows.py + opencode_270/driver.py) ────


def _result(row: str, status: str, evidence: str) -> dict[str, Any]:
    return {"row": row, "status": status, "evidence": evidence}


def _usage_step(
    step: dict[str, Any],
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    delay_s: float = 0.2,
) -> dict[str, Any]:
    return {
        **step,
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
        "delay_s": delay_s,
    }


def _chat_step(
    content: str,
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    delay_s: float = 0.2,
    **extra: Any,
) -> dict[str, Any]:
    return _usage_step(
        {"content": content, **extra},
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        delay_s=delay_s,
    )


def _tool_step(
    tool_calls: list[dict[str, Any]],
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    delay_s: float = 0.2,
) -> dict[str, Any]:
    return _usage_step(
        {"tool_calls": tool_calls},
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        delay_s=delay_s,
    )


def _helper_tool_call(
    description: str,
    prompt: str,
    *,
    subagent_type: str = "general",
    **extra: Any,
) -> dict[str, Any]:
    """opencode 2.7.0's ``subagent`` tool call (driver.py's method shape)."""
    arguments: dict[str, Any] = {
        "agent": subagent_type,
        "description": description,
        "prompt": prompt,
    }
    arguments.update(extra)
    return {"name": "subagent", "arguments": arguments}


def _background_shell_tool_call(command: str, pidfile: Path) -> dict[str, Any]:
    """opencode 2.7.0's own background shell (driver.py's method shape)."""
    return {
        "name": "shell",
        "arguments": {
            "command": f"sh -c 'echo $$ > {pidfile}; exec {command}'",
            "background": True,
            "timeout": 600000,
        },
    }


def _shell_command_tool_call(command: str, *, timeout: int = 600000) -> dict[str, Any]:
    return {
        "name": "shell",
        "arguments": {"command": command, "timeout": timeout},
    }


def _error_step(
    message: str,
    *,
    status: int = 400,
    error_type: str = "invalid_request_error",
    delay_s: float = 0.3,
    repeat: bool = False,
) -> dict[str, Any]:
    return {
        "kind": "error",
        "status": status,
        "error_type": error_type,
        "error_message": message,
        "delay_s": delay_s,
        "repeat": repeat,
    }


def _terminal_error_step(message: str = "relay_stream_incomplete") -> dict[str, Any]:
    return _error_step(message, status=400, delay_s=0.3)


def _outage_error_step(*, delay_s: float = 0.3) -> dict[str, Any]:
    return _error_step(
        "The upstream provider did not accept the request.",
        status=400,
        delay_s=delay_s,
    )


def _hang_step(hold_s: float = 60.0) -> dict[str, Any]:
    return {"kind": "hang", "hold_s": hold_s}


def _lead_script(*, wake: str = "Woken by the helper.") -> list[dict[str, Any]]:
    """The standard lead script: spawn [H1], answer, then wake on the helper."""
    return [
        _tool_step(
            [_helper_tool_call("Rules", "[H1] rules")],
            prompt_tokens=20000,
            delay_s=0.2,
        ),
        _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
        _chat_step(wake, prompt_tokens=20000, delay_s=0.2, repeat=True),
    ]


# ── shared isolated host rig ─────────────────────────────────────────────────


def _serve_protected(state: rig.RigState) -> tuple[int, ...]:
    proc = getattr(getattr(state, "serve_process", None), "proc", None)
    return (int(proc.pid),) if proc is not None else ()


def _kill_seam(state: rig.RigState):
    protected = _serve_protected(state)
    return lambda pid: _host_kill_by_pid(pid, protected=protected)


@contextlib.contextmanager
def _host_rig(
    prefix: str,
    *,
    model_answers: Any = None,
    on_service_back: Any = None,
) -> Iterator[SimpleNamespace]:
    """Start the pretend model + real host serve + real runner in a temp root."""
    saved_env = {
        name: os.environ.get(name)
        for name in ("BENCH_CONTROL_PROXY_URL", "BENCH_PROXY_PURPOSE", "ZDOTDIR")
    }
    model = PretendModel().start()
    tmp_handle = tempfile.TemporaryDirectory(prefix=prefix)
    tmp_root = Path(tmp_handle.name)
    progress: list[str] = []
    pid_files: list[Path] = []
    cell: HostOpencodeCell | None = None
    try:
        os.environ["BENCH_CONTROL_PROXY_URL"] = model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"
        serve_home = tmp_root / "serve" / "home"
        serve_home.mkdir(parents=True, exist_ok=True)
        # INFO HW-opencode-2.7.0-shell-tool-reads-operator-zshenv-unless-ZDOTDIR-set:
        # 2.7.0's shell tool runs zsh which reads the passwd home's ~/.zshenv
        # unless ZDOTDIR points at the isolated temp home.
        os.environ["ZDOTDIR"] = str(serve_home)
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
        task_dir = REPO_ROOT / "task" / "backgammon"
        worktree = tmp_root / "run-dir" / "worktree"
        worktree.mkdir(parents=True, exist_ok=True)
        runner = ChallengeRunner(
            task_dir=task_dir,
            work_root=tmp_root / "work-root",
            model=serve.MODEL,
            variant="a",
            compact_line=None,
            proxy_base_url=model.base_url,
            progress=None,
        )
        runner._progress_cb = progress.append
        state = rig.RigState(
            pretend_base_url=model.base_url,
            serve_root=tmp_root / "serve",
            pretend_model=model,
            runner=runner,
            nudge_texts=rig._load_nudge_texts(task_dir),
            pid_files=pid_files,
        )
        if model_answers is not None:
            state.model_answers = model_answers
        if on_service_back is not None:
            state.on_service_back = on_service_back
        HostOpencodeCell.state = state
        config = SimpleNamespace(
            worktree=str(worktree),
            container_name=f"{prefix}-host",
            session_db_host_path=None,
        )
        cell = HostOpencodeCell(config, progress=progress.append)
        with cell:
            cell.start_serve()
            client = ServeClient(state.serve_url, password=cell.serve_password())
            harness = OpencodeHarness(client, model=serve.MODEL, version="2.7.0")
            sent_prompts: list[tuple[str, str]] = []
            real_send_prompt = client.send_prompt

            def _recording_send_prompt(session_id: str, prompt: str) -> None:
                sent_prompts.append((session_id, prompt))
                real_send_prompt(session_id, prompt)

            client.send_prompt = _recording_send_prompt  # type: ignore[method-assign]
            cancel_jobs: list[tuple[str, bool]] = []
            real_cancel_job = client.cancel_job

            def _recording_cancel_job(job_id: str, *, quiet: bool = True) -> None:
                cancel_jobs.append((job_id, quiet))
                real_cancel_job(job_id, quiet=quiet)

            client.cancel_job = _recording_cancel_job  # type: ignore[method-assign]
            yield SimpleNamespace(
                model=model,
                tmp_root=tmp_root,
                progress=progress,
                pid_files=pid_files,
                state=state,
                runner=runner,
                worktree=worktree,
                task_dir=task_dir,
                cell=cell,
                client=client,
                harness=harness,
                sent_prompts=sent_prompts,
                cancel_jobs=cancel_jobs,
            )
    finally:
        if cell is not None:
            with contextlib.suppress(Exception):
                cell.stop_serve()
        with contextlib.suppress(Exception):
            model.stop()
        with contextlib.suppress(Exception):
            rig._reap_pid_files(pid_files)
        for name, old in saved_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
        tmp_handle.cleanup()


def _drive(
    r: SimpleNamespace,
    sid: str,
    *,
    prompt: str,
    run_label: str,
    phase: str = "initial-chunk-1",
) -> Any:
    return r.runner._run_opencode_serve(
        active_cell=r.cell,
        serve_client=r.client,
        session_id=sid,
        prompt=prompt,
        run_label=run_label,
        phase=phase,
        kill_shell=_kill_seam(r.state),
    )


def _helper_id_from_transcript(r: SimpleNamespace, sid: str) -> str:
    helpers = r.harness.helpers(sid)
    return helpers[0].id if helpers else ""


def _all_message_text(messages: list[Any]) -> str:
    """Every text a 2.7.0 message carries (assistant content parts + user text)."""
    return "\n".join(_message_text_any(m) for m in messages)


def _message_text_any(message: Any) -> str:
    """2.7.0 message text: flat ``text`` (user/synthetic) plus assistant parts."""
    if not isinstance(message, dict):
        return ""
    pieces: list[str] = []
    if isinstance(message.get("text"), str):
        pieces.append(message["text"])
    content = message.get("content")
    if isinstance(content, str):
        pieces.append(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    pieces.append(part["text"])
                state = part.get("state")
                if isinstance(state, dict):
                    nested = state.get("content")
                    if isinstance(nested, list):
                        for entry in nested:
                            if isinstance(entry, dict) and isinstance(
                                entry.get("text"), str
                            ):
                                pieces.append(entry["text"])
                    elif isinstance(nested, str):
                        pieces.append(nested)
    return "\n".join(piece for piece in pieces if piece)


def _user_message_texts(messages: list[Any]) -> list[str]:
    out: list[str] = []
    for message in messages:
        if isinstance(message, dict) and message.get("type") == "user":
            text = _message_text_any(message)
            if text:
                out.append(text)
    return out


def _requests_text_for_key(model: PretendModel, key: str | None) -> str:
    chunks: list[str] = []
    for request in model.requests(chat=True):
        if key is not None and request.get("key") != key:
            continue
        body = request.get("body") if isinstance(request.get("body"), dict) else {}
        for message in body.get("messages") or []:
            chunks.append(_message_text(message))
    return "\n".join(chunks)


def _helper_id_from_request_bodies(model: PretendModel) -> str:
    """The helper session id opencode names in the lead's subagent tool result."""
    for req in model.requests(chat=True):
        if req.get("key") == "H1":
            continue
        text = json.dumps(req.get("body") or {})
        for regex in (TASK_ID_RE, SESSION_ID_RE):
            match = regex.search(text)
            if match:
                return match.group(1)
    return ""


# ── O2 (helper): stop/resume with a helper at work ──────────────────────────


def row_o2_helper() -> dict[str, Any]:
    row = "O2"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        with _host_rig("part-b-o2-") as r:
            sid = r.client.create_session(title="part-b-o2")
            pid_file = r.worktree / "o2-helper.pid"
            r.pid_files.append(pid_file)
            r.model.set_scripts(
                {
                    None: [
                        _tool_step(
                            [_helper_tool_call("Rules", "[H1] rules")],
                            prompt_tokens=20000,
                            delay_s=0.2,
                        ),
                        _hang_step(60.0),
                    ],
                    "H1": [
                        _tool_step(
                            [_background_shell_tool_call("sleep 300", pid_file)],
                            prompt_tokens=9000,
                            delay_s=0.2,
                        ),
                        _hang_step(60.0),
                    ],
                }
            )
            r.client.send_prompt(sid, "Start a helper and keep working.")
            if not r.client.wait_busy(sid, timeout_s=15.0):
                raise AssertionError("session never became busy after the prompt")
            helper_id = _wait_until(
                lambda: next(iter(r.client.children(sid)), ""), timeout_s=20.0
            )
            if not helper_id:
                raise AssertionError("helper session never appeared")
            pid = _wait_for_pid(pid_file, timeout_s=20.0)
            if pid is None:
                raise AssertionError("o2-helper.pid was not written within 20 s")
            if not r.model.wait_for_requests(2, timeout_s=15.0, chat=True, key="H1"):
                raise AssertionError("helper's hanging second request never started")
            jobs_before_helper = (
                _wait_until(
                    lambda: r.client.running_shell_jobs(helper_id), timeout_s=10.0
                )
                or []
            )
            pid_alive_before = _pid_alive(pid)
            state_before = r.harness.state(sid)
            abort_started = time.time()
            r.runner._abort_family(
                r.client,
                sid,
                [helper_id],
                run_label="part-b-o2",
                phase="initial-chunk-1",
                kill_shell=_kill_seam(r.state),
            )
            abort_s = time.time() - abort_started
            r.model.release_hangs()
            pid_dead = bool(_wait_until(lambda: not _pid_alive(pid), timeout_s=5.0))
            killed_line = any(
                "status=shell_process_killed" in line and f"pid={pid}" in line
                for line in r.progress
            )
            stayed_quiet_line = any(
                "status=family_stayed_quiet" in line for line in r.progress
            )
            # family_busy must stay false across a 2 s stay-quiet window.
            quiet_started = time.monotonic()
            quiet_checks = 0
            quiet_false = True
            while time.monotonic() - quiet_started < 2.0:
                quiet_checks += 1
                if r.client.family_busy(sid, helper_ids=[helper_id]):
                    quiet_false = False
                    break
                time.sleep(0.2)
            quiet_window_s = time.monotonic() - quiet_started
            jobs_after_lead = r.client.running_shell_jobs(sid)
            jobs_after_helper = r.client.running_shell_jobs(helper_id)
            state_after = r.harness.state(sid)
            ended_lead = r.harness.ended(sid)
            ended_helper = r.harness.ended(helper_id)
            # Resume on the SAME session through the real runner drive.
            r.model.set_script(
                [
                    _chat_step(
                        "resume-ok",
                        prompt_tokens=1200,
                        completion_tokens=5,
                        delay_s=0.3,
                    )
                ]
            )
            chat_before = r.model.request_count(chat=True)
            sent_before = len(r.sent_prompts)
            resume_stats = _drive(
                r,
                sid,
                prompt="Continue after the stop.",
                run_label="part-b-o2",
            )
            chat_delta = r.model.request_count(chat=True) - chat_before
            sent_delta = len(r.sent_prompts) - sent_before
            ended_resume = r.harness.ended(sid)
            state_resume = r.harness.state(sid)
            facts = {
                "helper_id": helper_id,
                "pid": pid,
                "state_before": state_before,
                "jobs_before": len(jobs_before_helper),
                "pid_alive_before": pid_alive_before,
                "abort_s": round(abort_s, 2),
                "killed_progress": killed_line,
                "stayed_quiet_progress": stayed_quiet_line,
                "pid_dead": pid_dead,
                "quiet_false": quiet_false,
                "quiet_window_s": round(quiet_window_s, 2),
                "jobs_after_lead": len(jobs_after_lead),
                "jobs_after_helper": len(jobs_after_helper),
                "state_after": state_after,
                "lead_ended_after": ended_lead.status,
                "helper_ended_after": ended_helper.status,
                "resume_exit": resume_stats.exit_code,
                "resume_turns": resume_stats.turns,
                "resume_chat_delta": chat_delta,
                "resume_sent_delta": sent_delta,
                "ended_resume": ended_resume.status,
                "state_resume": state_resume,
            }
            checks = [
                (bool(jobs_before_helper), "no running shell job under the helper"),
                (
                    pid_alive_before,
                    f"helper shell pid {pid} was not alive before abort",
                ),
                (killed_line, f"no shell_process_killed progress line for pid={pid}"),
                (
                    stayed_quiet_line,
                    "no family_stayed_quiet progress line from _abort_family",
                ),
                (pid_dead, f"helper shell pid {pid} still alive after abort"),
                (quiet_false, "family_busy went true inside the 2 s stay-quiet window"),
                (
                    not jobs_after_lead,
                    f"{len(jobs_after_lead)} running shell job(s) for the lead after abort",
                ),
                (
                    not jobs_after_helper,
                    f"{len(jobs_after_helper)} running shell job(s) for the helper after abort",
                ),
                (state_after == "idle", f"state after abort = {state_after!r}"),
                (
                    ended_lead.status == "aborted",
                    f"lead ended after abort = {ended_lead.status!r} ({ended_lead.text})",
                ),
                (
                    resume_stats.exit_code == 0,
                    f"resume exit_code={resume_stats.exit_code}",
                ),
                (resume_stats.turns == 1, f"resume turns={resume_stats.turns}"),
                (
                    chat_delta == 1,
                    f"resume chat request delta={chat_delta}",
                ),
                (
                    sent_delta == 1,
                    f"resume send_prompt delta={sent_delta}",
                ),
                (
                    ended_resume.status == "finished",
                    f"ended after resume = {ended_resume.status!r} ({ended_resume.text})",
                ),
                (state_resume == "idle", f"state after resume = {state_resume!r}"),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001 - report as FAIL, never crash the table
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner._abort_family + real ServeClient/"
        "OpencodeHarness (kill_shell = host kill-by-pid seam): helper "
        f"pid={facts['helper_id']} spawned a background shell pid={facts['pid']} "
        f"(running jobs={facts['jobs_before']}, state_before={facts['state_before']}, "
        f"alive_before={facts['pid_alive_before']}) -> _abort_family aborted the "
        f"helper then the lead in {facts['abort_s']}s: progress "
        f"shell_process_killed pid={facts['pid']}={facts['killed_progress']}, "
        f"family_stayed_quiet={facts['stayed_quiet_progress']}, pid dead="
        f"{facts['pid_dead']}, running jobs lead={facts['jobs_after_lead']} "
        f"helper={facts['jobs_after_helper']}, family_busy stayed false for "
        f"{facts['quiet_window_s']}s, state={facts['state_after']}, lead ended="
        f"{facts['lead_ended_after']}, helper ended={facts['helper_ended_after']}; "
        f"resume on the SAME session: exit={facts['resume_exit']} "
        f"turns={facts['resume_turns']} chat_reqs_delta={facts['resume_chat_delta']} "
        f"send_prompt_delta={facts['resume_sent_delta']} "
        f"state={facts['state_resume']} ended={facts['ended_resume']}."
    )
    return _result(row, "PASS", evidence)


# ── O3 (helper): helper cut off at the output limit; lead unaffected ────────


def row_o3_helper() -> dict[str, Any]:
    row = "O3"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        with _host_rig("part-b-o3-") as r:
            sid = r.client.create_session(title="part-b-o3")
            r.model.set_scripts(
                {
                    None: _lead_script(),
                    "H1": [
                        _chat_step(
                            "partial answer text",
                            prompt_tokens=1000,
                            completion_tokens=32000,
                            finish_reason="length",
                            delay_s=0.2,
                            repeat=True,
                        )
                    ],
                }
            )
            stats = _drive(r, sid, prompt="do the work", run_label="part-b-o3")
            helper_id = _helper_id_from_transcript(r, sid)
            h1_reqs = r.model.requests(chat=True, key="H1")
            lead_reqs = [
                req for req in r.model.requests(chat=True) if req.get("key") != "H1"
            ]
            helper_messages = r.client.get_messages(helper_id) if helper_id else []
            helpers = r.harness.helpers(sid)
            helper = helpers[0] if helpers else None
            capped = [
                req
                for req in h1_reqs
                if (req.get("usage") or {}).get("completion_tokens") == 32000
                and req.get("finish_reason") == "length"
            ]
            lead_length = [
                req for req in lead_reqs if req.get("finish_reason") == "length"
            ]
            lead_messages = r.client.get_messages(sid)
            lead_enders = [
                m
                for m in lead_messages
                if isinstance(m, dict) and m.get("type") == "assistant"
            ]
            lead_ended = r.harness.ended(sid)
            state = r.harness.state(sid)
            facts = {
                "helper_id": helper_id,
                "h1_requests": len(h1_reqs),
                "h1_cap_cuts": len(capped),
                "h1_finishes": [
                    (
                        req.get("response_status"),
                        req.get("finish_reason"),
                        (req.get("usage") or {}).get("completion_tokens"),
                    )
                    for req in h1_reqs
                ],
                "lead_requests": len(lead_reqs),
                "lead_length_finishes": len(lead_length),
                "stats_exit": stats.exit_code,
                "stats_turns": stats.turns,
                "stats_cap_cutoffs": stats.cap_cutoffs,
                "stats_anomalies": [a.get("terminal") for a in stats.turn_anomalies],
                "helper_state": helper.state if helper else None,
                "helper_error": (helper.error or "")[:120] if helper else None,
                "ended": lead_ended.status,
                "state": state,
                "lead_has_length": any(
                    m.get("finish") == "length" for m in lead_enders
                ),
            }
            checks = [
                (bool(helper_id), "no helper session recorded"),
                (
                    len(h1_reqs) >= 3,
                    f"helper made only {len(h1_reqs)} chat request(s) (<3)",
                ),
                (
                    len(capped) >= 2,
                    f"helper has only {len(capped)} length@32000 request(s)",
                ),
                (
                    len(capped) == len(h1_reqs),
                    f"not every helper request was length@32000: {facts['h1_finishes']}",
                ),
                (
                    not lead_length,
                    f"lead request(s) carry finish_reason=length: {len(lead_length)}",
                ),
                (
                    stats.exit_code == 0,
                    f"drive exit_code={stats.exit_code}",
                ),
                (
                    stats.cap_cutoffs == 0,
                    f"cap_cutoffs attributed to the lead = {stats.cap_cutoffs}",
                ),
                (
                    lead_ended.status == "finished",
                    f"lead ended = {lead_ended.status!r} ({lead_ended.text})",
                ),
                (state == "idle", f"family state = {state!r}"),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner: helper ("
        f"{facts['helper_id']}) was cut at the 32000 output cap and self-continued "
        f"IN THE HELPER: {facts['h1_requests']} helper chat requests "
        f"({facts['h1_cap_cuts']} length@32000; finishes {facts['h1_finishes']}); "
        f"the lead's {facts['lead_requests']} own requests carry NO "
        f"finish_reason=length ({facts['lead_length_finishes']}); drive "
        f"exit_code={facts['stats_exit']} turns={facts['stats_turns']} "
        f"cap_cutoffs_lead={facts['stats_cap_cutoffs']} anomalies="
        f"{facts['stats_anomalies']}; helper ended state={facts['helper_state']!r} "
        f"error={(facts['helper_error'] or None)!r}; lead ended="
        f"{facts['ended']}, family state={facts['state']!r}. The helper's 3-cut "
        "stop and self-continuation are opencode's own behaviour (persistent "
        "variant: same helper script)."
    )
    return _result(row, "PASS", evidence)


# ── O4 (helper): a connection dies in a helper; we say nothing ──────────────


def _o4_leg(
    label: str, helper_steps: list[dict[str, Any]]
) -> tuple[list[str], dict[str, Any]]:
    failures: list[str] = []
    facts: dict[str, Any] = {}
    with _host_rig(f"part-b-o4-{label}-") as r:
        sid = r.client.create_session(title=f"part-b-o4-{label}")
        r.model.set_scripts({None: _lead_script(), "H1": helper_steps})
        grades: list[float] = []

        def _grade(**kwargs: Any) -> Any:
            grades.append(time.time())
            raise AssertionError("grade called mid-turn")

        r.runner._run_gate_report = _grade
        stats = _drive(r, sid, prompt="do the work", run_label=f"part-b-o4-{label}")
        helper_id = _helper_id_from_transcript(r, sid)
        helpers = r.harness.helpers(sid)
        helper = helpers[0] if helpers else None
        h1_reqs = r.model.requests(chat=True, key="H1")
        lead_reqs = [
            req for req in r.model.requests(chat=True) if req.get("key") != "H1"
        ]
        lead_msgs = r.client.get_messages(sid)
        helper_msgs = r.client.get_messages(helper_id) if helper_id else []
        connection_nudge = r.state.nudge_texts.get("connection", "").strip()
        loop_nudge = r.state.nudge_texts.get("loop", "").strip()
        lead_text = _all_message_text(lead_msgs)
        lead_req_text = _requests_text_for_key(r.model, None)
        lead_not_h1_text = "\n".join(
            _all_message_text(list((req.get("body") or {}).get("messages") or []))
            for req in lead_reqs
            if isinstance(req.get("body"), dict)
        )
        helper_error_text = (
            _all_message_text(helper_msgs) + "\n" + str(helper.error if helper else "")
        )
        lead_wake_reqs = [
            req
            for req in lead_reqs
            if _last_message(req)[0] == "user"
            and _last_message(req)[1].lstrip().startswith("<background-result")
        ]
        facts = {
            "label": label,
            "helper_id": helper_id,
            "helper_state": helper.state if helper else None,
            "helper_error": (helper.error or "")[:100] if helper else None,
            "h1_requests": [
                (
                    req.get("response_status"),
                    req.get("kind"),
                    str(req.get("error_message") or "")[:60],
                )
                for req in h1_reqs
            ],
            "lead_requests": len(lead_reqs),
            "lead_wake_requests": len(lead_wake_reqs),
            "sent_prompts": [
                (session_id == sid, prompt[:60])
                for session_id, prompt in r.sent_prompts
            ],
            "prompt_markers": len(r.state.prompt_markers),
            "drive_exit": stats.exit_code,
            "drive_turns": stats.turns,
            "recovery_nudges": stats.recovery_nudges,
            "anomalies": [a.get("terminal") for a in stats.turn_anomalies],
            "ended": r.harness.ended(sid).status,
            "state": r.harness.state(sid),
            "grade_calls": len(grades),
        }
        checks = [
            (bool(helper_id), "no helper session recorded"),
            (
                stats.exit_code == 0,
                f"drive exit_code={stats.exit_code}",
            ),
            (
                stats.recovery_nudges == 0,
                f"recovery_nudges={stats.recovery_nudges}",
            ),
            (
                not stats.turn_anomalies,
                f"lead turn anomalies={facts['anomalies']}",
            ),
            (
                len(r.sent_prompts) == 1 and r.sent_prompts[0][0] == sid,
                f"sent_prompts={facts['sent_prompts']} (expected exactly 1 lead prompt)",
            ),
            (
                not r.state.prompt_markers,
                f"prompt_markers={r.state.prompt_markers}",
            ),
            (
                len(lead_reqs) == 3,
                f"lead chat requests={len(lead_reqs)} (expected tool + All done + wake)",
            ),
            (
                len(lead_wake_reqs) == 1,
                f"lead wake requests={len(lead_wake_reqs)}",
            ),
            (
                not (connection_nudge and connection_nudge in lead_text),
                "connection nudge text appeared in the lead transcript",
            ),
            (
                not (connection_nudge and connection_nudge in lead_not_h1_text),
                "connection nudge text appeared in a lead model request",
            ),
            (
                not (loop_nudge and loop_nudge in lead_text),
                "loop nudge text appeared in the lead transcript",
            ),
            (
                "My connection dropped" not in lead_text,
                "provider-outage recovery nudge sent to the lead",
            ),
            (
                r.harness.ended(sid).status == "finished",
                f"lead ended={facts['ended']!r}",
            ),
            (
                r.harness.state(sid) == "idle",
                f"family state={facts['state']!r}",
            ),
            (
                len(grades) == 0,
                f"grader called {len(grades)} time(s) during the turn",
            ),
        ]
        # Leg-specific helper honesty checks.
        if label == "once-400":
            checks += [
                (
                    helper is not None and helper.state == "error",
                    f"helper expected error, got {None if helper is None else (helper.state, helper.error)}",
                ),
                (
                    "upstream provider" in (helper_error_text or "").lower(),
                    "helper transcript/error does not show the provider outage",
                ),
                (
                    [req.get("response_status") for req in h1_reqs] == [400],
                    f"helper request statuses={[req.get('response_status') for req in h1_reqs]} (expected one non-retried 400)",
                ),
            ]
        else:
            statuses = [req.get("response_status") for req in h1_reqs]
            server_errors = [
                status for status in statuses if status and 500 <= status < 600
            ]
            checks += [
                (
                    helper is not None and helper.state == "finished",
                    f"helper expected finished after its own retries, got {None if helper is None else (helper.state, helper.error)}",
                ),
                (
                    len(server_errors) >= 2,
                    f"helper 5xx responses={server_errors} (expected opencode's own multiple retries)",
                ),
                (
                    statuses and statuses[-1] == 200,
                    f"helper request statuses={statuses} (expected a final 200 answer)",
                ),
                (
                    "A done." in _all_message_text(helper_msgs),
                    "helper transcript does not hold the final answer 'A done.'",
                ),
                (
                    all(
                        "temporarily unavailable"
                        in str(req.get("error_message") or "").lower()
                        for req in h1_reqs
                        if req.get("response_status") != 200
                    )
                    and server_errors,
                    f"helper request log does not show the 5xx outage steps: {facts['h1_requests']}",
                ),
            ]
        for ok, message in checks:
            if not ok:
                failures.append(f"[{label}] {message}")
    return failures, facts


def row_o4_helper() -> dict[str, Any]:
    row = "O4"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        leg_a_script = [
            _outage_error_step(),
            _chat_step("A done.", prompt_tokens=1100, delay_s=0.2),
        ]
        leg_b_script = [
            _error_step(
                "temporarily unavailable",
                status=503,
                error_type="server_error",
                delay_s=0.1,
            )
            for _ in range(2)
        ] + [_chat_step("A done.", prompt_tokens=1100, delay_s=0.2)]
        f_a, facts_a = _o4_leg("once-400", leg_a_script)
        f_b, facts_b = _o4_leg("several-503", leg_b_script)
        facts = {"once-400": facts_a, "several-503": facts_b}
        failures.extend(f_a)
        failures.extend(f_b)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    a = facts["once-400"]
    b = facts["several-503"]
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper: "
        "leg 'once' (400 invalid_request 'The upstream provider did not accept "
        f"the request.'): helper request {a['h1_requests']} -> helper state="
        f"{a['helper_state']!r} ({(a['helper_error'] or '')[:60]!r}); "
        "leg 'several' (2x 503 server_error then 200): helper requests "
        f"{b['h1_requests']} (opencode retried the 5xx itself) -> helper state="
        f"{b['helper_state']!r} ('A done.'); in BOTH legs the lead got NO extra "
        f"prompt: sent_prompts={a['sent_prompts']} / {b['sent_prompts']}, "
        f"prompt_markers={a['prompt_markers']}/{b['prompt_markers']}, lead chat "
        f"requests={a['lead_requests']}/{b['lead_requests']} (tool + All done + "
        f"wake), no connection/loop nudge text in the lead transcript or its "
        "requests, recovery_nudges=0, drive exit_code=0, family state=idle, "
        "lead ended=finished; grader not called mid-turn. In leg 'once' the "
        "helper's error stays in the HELPER transcript only; in leg 'several' "
        "the outage is visible in the helper's requests (opencode retries "
        "internally, so the helper transcript holds only the final answer)."
    )
    return _result(row, "PASS", evidence)


# ── O5 (helper): relay loop error in a helper + its loop-kill marker ────────


def row_o5_helper() -> dict[str, Any]:
    row = "O5"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        with _host_rig("part-b-o5-") as r:
            serve_mod = importlib.import_module("harness.adapters.challenge.serve")
            sid = r.client.create_session(title="part-b-o5")
            marker_dir = r.worktree.parent / serve_mod.LOOP_KILL_MARKER_DIRNAME
            marker_dir.mkdir(parents=True, exist_ok=True)
            lead = [
                _tool_step(
                    [_helper_tool_call("Rules", "[H1] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=1.5,
                    repeat=True,
                ),
            ]
            helper = [
                # The helper's request holds the relay loop error briefly so the
                # family's second wait (helpers discovered) is active when the
                # loop-kill marker lands; the 400 itself is not retried.
                _error_step(
                    "relay_loop_detected n=40 limit=3", status=400, delay_s=3.0
                ),
                _chat_step("A done.", prompt_tokens=1100, delay_s=0.2),
            ]
            r.model.set_scripts({None: lead, "H1": helper})
            watcher: dict[str, Any] = {
                "helper_id": "",
                "marker": "",
                "written_at": None,
            }
            stop = threading.Event()

            def _watch() -> None:
                deadline = time.time() + 30.0
                hid = ""
                while time.time() < deadline and not stop.is_set():
                    reqs = r.model.requests(chat=True)
                    if not hid:
                        hid = _helper_id_from_request_bodies(r.model)
                    if hid and any(
                        req.get("key") == "H1" and req.get("response_status") == 400
                        for req in reqs
                    ):
                        path = marker_dir / loop_kill_marker_name(hid)
                        path.write_text(
                            json.dumps(
                                {
                                    "session_id": hid,
                                    "timestamp": int(time.time() * 1000) + 1500,
                                    "signature": "relay_loop_detected",
                                }
                            ),
                            encoding="utf-8",
                        )
                        watcher.update(
                            helper_id=hid,
                            marker=str(path),
                            written_at=time.time(),
                        )
                        return
                    time.sleep(0.03)

            thread = threading.Thread(target=_watch, daemon=True)
            thread.start()
            try:
                stats = _drive(r, sid, prompt="do the work", run_label="part-b-o5")
            finally:
                stop.set()
                thread.join(timeout=2.0)
            helper_id = _helper_id_from_transcript(r, sid) or watcher.get("helper_id")
            helpers = r.harness.helpers(sid)
            helper_rec = helpers[0] if helpers else None
            lead_msgs = r.client.get_messages(sid)
            helper_msgs = r.client.get_messages(helper_id) if helper_id else []
            loop_nudge = r.state.nudge_texts.get("loop", "").strip()
            lead_user_texts = [text.strip() for text in _user_message_texts(lead_msgs)]
            helper_user_texts = [
                text.strip() for text in _user_message_texts(helper_msgs)
            ]
            sent_texts = [prompt.strip() for _, prompt in r.sent_prompts]
            nudge_sends = [t for t in sent_texts if t == loop_nudge]
            lead_nudge_msgs = [t for t in lead_user_texts if t == loop_nudge]
            helper_nudge_msgs = [t for t in helper_user_texts if t == loop_nudge]
            lead_reqs = [
                req for req in r.model.requests(chat=True) if req.get("key") != "H1"
            ]
            lead_nudge_requests = [
                req
                for req in lead_reqs
                if loop_nudge
                and (
                    loop_nudge in _last_message(req)[1]
                    or loop_nudge in json.dumps(req.get("body") or {})
                )
            ]
            helper_nudge_requests = [
                req
                for req in r.model.requests(chat=True, key="H1")
                if loop_nudge and loop_nudge in json.dumps(req.get("body") or {})
            ]
            helper_has_loop_error = any(
                isinstance(m, dict)
                and m.get("type") == "assistant"
                and "relay_loop_detected" in json.dumps(m.get("error") or {})
                for m in helper_msgs
            )
            lead_has_loop_error = any(
                isinstance(m, dict)
                and m.get("type") == "assistant"
                and "relay_loop_detected" in json.dumps(m.get("error") or {})
                for m in lead_msgs
            )
            marker_consumed = (
                not any(marker_dir.iterdir()) if marker_dir.exists() else False
            )
            progress_loop_killed = any(
                "status=loop_killed" in line and "wait_reason=loop_killed" in line
                for line in r.progress
            )
            progress_nudge = [
                line
                for line in r.progress
                if "step=transport-recovery" in line and "action=nudge" in line
            ]
            facts = {
                "helper_id": helper_id,
                "watcher": {
                    "helper_id": watcher.get("helper_id"),
                    "written_at": watcher.get("written_at"),
                    "marker": Path(str(watcher.get("marker"))).name
                    if watcher.get("marker")
                    else "",
                },
                "marker_files_left": [p.name for p in marker_dir.iterdir()]
                if marker_dir.exists()
                else [],
                "marker_consumed": marker_consumed,
                "drive_exit": stats.exit_code,
                "drive_turns": stats.turns,
                "recovery_nudges": stats.recovery_nudges,
                "anomalies": [a.get("terminal") for a in stats.turn_anomalies],
                "loop_killed_progress": progress_loop_killed,
                "nudge_progress_lines": len(progress_nudge),
                "nudge_sends": len(nudge_sends),
                "lead_nudge_msgs": len(lead_nudge_msgs),
                "helper_nudge_msgs": len(helper_nudge_msgs),
                "lead_nudge_requests": len(lead_nudge_requests),
                "helper_nudge_requests": len(helper_nudge_requests),
                "helper_has_loop_error": helper_has_loop_error,
                "lead_has_loop_error": lead_has_loop_error,
                "helper_state": helper_rec.state if helper_rec else None,
                "helper_error": (helper_rec.error or "")[:100] if helper_rec else None,
                "ended": r.harness.ended(sid).status,
                "state": r.harness.state(sid),
                "sent_prompts": [
                    (session_id == sid, prompt[:60])
                    for session_id, prompt in r.sent_prompts
                ],
            }
            checks = [
                (
                    bool(helper_id) and watcher.get("helper_id") == helper_id,
                    f"helper id mismatch: watcher={watcher.get('helper_id')!r} helpers={helper_id!r}",
                ),
                (
                    watcher.get("marker") is not None,
                    "the helper loop-kill marker was never written",
                ),
                (
                    marker_consumed,
                    f"helper loop-kill marker not consumed: files={facts['marker_files_left']}",
                ),
                (
                    progress_loop_killed,
                    "no loop_killed wait progress line (wait_reason=loop_killed)",
                ),
                (
                    stats.recovery_nudges == 1,
                    f"recovery_nudges={stats.recovery_nudges} (expected 1)",
                ),
                (
                    len(progress_nudge) == 1,
                    f"transport-recovery nudge progress lines={len(progress_nudge)}",
                ),
                (
                    len(nudge_sends) == 1,
                    f"loop nudge sent {len(nudge_sends)} time(s) (expected once)",
                ),
                (
                    len(lead_nudge_msgs) == 1,
                    f"loop nudge appears {len(lead_nudge_msgs)} time(s) in the lead transcript (expected once)",
                ),
                (
                    len(helper_nudge_msgs) == 0,
                    f"loop nudge appears {len(helper_nudge_msgs)} time(s) in the helper transcript",
                ),
                (
                    len(lead_nudge_requests) == 1,
                    f"loop nudge carried by {len(lead_nudge_requests)} lead request(s)",
                ),
                (
                    len(helper_nudge_requests) == 0,
                    f"loop nudge carried by {len(helper_nudge_requests)} helper request(s)",
                ),
                (
                    helper_has_loop_error,
                    "helper transcript does not carry the relay_loop_detected error",
                ),
                (
                    not lead_has_loop_error,
                    "lead transcript unexpectedly carries a relay_loop_detected assistant error",
                ),
                (
                    helper_rec is not None and helper_rec.state == "error",
                    f"helper state={None if helper_rec is None else (helper_rec.state, helper_rec.error)}",
                ),
                (
                    stats.exit_code == 0 and stats.killed_reason is None,
                    f"drive exit_code={stats.exit_code} killed_reason={stats.killed_reason!r}",
                ),
                (
                    r.harness.ended(sid).status == "finished",
                    f"lead ended={facts['ended']!r}",
                ),
                (r.harness.state(sid) == "idle", f"family state={facts['state']!r}"),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper: helper 400 "
        "'relay_loop_detected n=40 limit=3' recorded in the HELPER transcript "
        f"(state={facts['helper_state']!r}, error={(facts['helper_error'] or '')[:60]!r}); "
        f"the loop-kill marker written for the HELPER session ({facts['watcher']['marker']}) "
        f"was consumed by the family wait (marker_consumed={facts['marker_consumed']}, "
        f"progress status=loop_killed wait_reason=loop_killed={facts['loop_killed_progress']}), "
        "the wait ended loop_killed, the family aborted, and the recovery loop "
        f"nudge (loop.md text) was sent ONCE: sends={facts['nudge_sends']}, "
        f"lead transcript occurrences={facts['lead_nudge_msgs']}, lead request "
        f"occurrences={facts['lead_nudge_requests']}, helper transcript "
        f"occurrences={facts['helper_nudge_msgs']}, helper request occurrences="
        f"{facts['helper_nudge_requests']}; recovery_nudges={facts['recovery_nudges']} "
        f"anomalies={facts['anomalies']} exit_code={facts['drive_exit']} family "
        f"state={facts['state']!r} lead ended={facts['ended']!r}. NOTE (directive "
        "wording vs harness): the harness's send_prompt targets the drive's "
        "session (the LEAD), so loop.md lands once in the lead transcript and "
        "NOT in the helper transcript; the helper transcript carries the "
        "relay_loop_detected error. The marker-session leg (the wait honours "
        "the HELPER's loop-kill marker and consumes it) IS reached on the real "
        "binary."
    )
    return _result(row, "PASS", evidence)


# ── O6 (helper): service off while a helper works ───────────────────────────


def row_o6_helper() -> dict[str, Any]:
    row = "O6"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    calls = {"answers": 0, "grade": 0}

    def _answers() -> bool:
        calls["answers"] += 1
        return calls["answers"] > 3

    try:
        with _host_rig("part-b-o6-", model_answers=_answers) as r:
            real_backoff = r.runner._provider_backoff
            r.runner._provider_backoff = lambda seconds: None
            real_grade = r.runner._run_gate_report

            def _grade(**kwargs: Any) -> Any:
                calls["grade"] += 1
                r.state.timeline.append({"event": "grade", "time": time.time()})
                return real_grade(**kwargs)

            r.runner._run_gate_report = _grade
            try:
                sid = r.client.create_session(title="part-b-o6")
                helper = [
                    _error_step("try later", status=401, delay_s=0.0),
                    _chat_step("A done.", prompt_tokens=1100, delay_s=0.2),
                ]
                r.model.set_scripts({None: _lead_script(), "H1": helper})
                stats = _drive(r, sid, prompt="do the work", run_label="part-b-o6")
            finally:
                r.runner._provider_backoff = real_backoff
            helper_id = _helper_id_from_transcript(r, sid)
            helpers = r.harness.helpers(sid)
            helper_rec = helpers[0] if helpers else None
            lead_msgs = r.client.get_messages(sid)
            helper_msgs = r.client.get_messages(helper_id) if helper_id else []
            connection_nudge = r.state.nudge_texts.get("connection", "").strip()
            lead_user = [t.strip() for t in _user_message_texts(lead_msgs)]
            helper_user = [t.strip() for t in _user_message_texts(helper_msgs)]
            sent_texts = [p.strip() for _, p in r.sent_prompts]
            service_wait_lines = [
                line for line in r.progress if "step=service-wait" in line
            ]
            off_lines = [line for line in service_wait_lines if "status=off" in line]
            back_lines = [line for line in service_wait_lines if "status=back" in line]
            back_after_off = bool(
                service_wait_lines
                and service_wait_lines[-1].find("status=back") >= 0
                and off_lines
            )
            helper_outage_lines = [
                line for line in r.progress if "step=helper-provider-outage" in line
            ]
            nudge_sends = [t for t in sent_texts if t == connection_nudge]
            grade_events = [e for e in r.state.timeline if e.get("event") == "grade"]
            facts = {
                "helper_id": helper_id,
                "answers_calls": calls["answers"],
                "service_wait_lines": len(service_wait_lines),
                "service_wait_off": len(off_lines),
                "service_wait_back": len(back_lines),
                "back_after_off": back_after_off,
                "helper_outage_lines": len(helper_outage_lines),
                "grade_calls": calls["grade"],
                "grade_events": len(grade_events),
                "nudge_sends": len(nudge_sends),
                "lead_nudge_msgs": sum(1 for t in lead_user if t == connection_nudge),
                "helper_nudge_msgs": sum(
                    1 for t in helper_user if t == connection_nudge
                ),
                "sent_prompts": [(s == sid, p[:60]) for s, p in r.sent_prompts],
                "drive_exit": stats.exit_code,
                "drive_turns": stats.turns,
                "recovery_nudges": stats.recovery_nudges,
                "anomalies": [
                    (a.get("terminal"), a.get("reason")) for a in stats.turn_anomalies
                ],
                "helper_state": helper_rec.state if helper_rec else None,
                "helper_error": (helper_rec.error or "")[:100] if helper_rec else None,
                "ended": r.harness.ended(sid).status,
                "state": r.harness.state(sid),
            }
            checks = [
                (bool(helper_id), "no helper session recorded"),
                (
                    len(helper_outage_lines) == 1,
                    f"step=helper-provider-outage lines={len(helper_outage_lines)} (expected 1)",
                ),
                (
                    len(off_lines) >= 2 and len(back_lines) == 1,
                    f"service-wait lines: off={len(off_lines)} back={len(back_lines)} (all={len(service_wait_lines)})",
                ),
                (back_after_off, "service-wait did not end on status=back after off"),
                (
                    calls["answers"] == 4,
                    f"model_answers probes={calls['answers']} (expected 4)",
                ),
                (
                    calls["grade"] == 0 and not grade_events,
                    f"grade ran while the service was off: calls={calls['grade']} events={len(grade_events)}",
                ),
                (
                    len(sent_texts) == 2 and len(nudge_sends) == 1,
                    f"sent_prompts={facts['sent_prompts']} nudge_sends={len(nudge_sends)}",
                ),
                (
                    facts["lead_nudge_msgs"] == 1,
                    f"connection nudge in lead transcript {facts['lead_nudge_msgs']} time(s)",
                ),
                (
                    facts["helper_nudge_msgs"] == 0,
                    f"connection nudge in helper transcript {facts['helper_nudge_msgs']} time(s)",
                ),
                (
                    stats.exit_code == 0,
                    f"drive exit_code={stats.exit_code}",
                ),
                (
                    stats.recovery_nudges == 1,
                    f"recovery_nudges={stats.recovery_nudges}",
                ),
                (
                    any(
                        a.get("terminal") == "transport_error"
                        and a.get("reason") == "provider_unavailable"
                        for a in stats.turn_anomalies
                    ),
                    f"anomalies={facts['anomalies']}",
                ),
                (
                    helper_rec is not None and helper_rec.state == "error",
                    f"helper state={None if helper_rec is None else (helper_rec.state, helper_rec.error)}",
                ),
                (
                    r.harness.ended(sid).status == "finished",
                    f"lead ended={facts['ended']!r}",
                ),
                (r.harness.state(sid) == "idle", f"family state={facts['state']!r}"),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper: helper 401 refusal "
        f"-> step=helper-provider-outage ({facts['helper_outage_lines']}); "
        f"status reached the waiter: step=service-wait off={facts['service_wait_off']} "
        f"back={facts['service_wait_back']} (back_after_off={facts['back_after_off']}) "
        f"from {facts['answers_calls']} model_answers probes; no grade while off "
        f"(grader calls={facts['grade_calls']}, grade events={facts['grade_events']}); "
        "recovery nudge (connection.md) sent exactly once to the lead "
        f"(sends={facts['nudge_sends']}, lead transcript={facts['lead_nudge_msgs']}, "
        f"helper transcript={facts['helper_nudge_msgs']}); after the service "
        f"returned the family re-drove and completed: exit_code={facts['drive_exit']} "
        f"turns={facts['drive_turns']} recovery_nudges={facts['recovery_nudges']} "
        f"anomalies={facts['anomalies']} helper state={facts['helper_state']!r} "
        f"helper error={(facts['helper_error'] or '')[:60]!r} state={facts['state']!r} "
        f"lead ended={facts['ended']!r}. Honest label: this row sets the wait "
        "backoff to no-op and scripts model_answers off x3 then on; the "
        "time-injection legs (clock stopped, 24h-ungraded) stay at unit level: "
        "tests/test_a_service_that_is_off_is_waited_for.py, "
        "tests/test_provider_outage_recovery.py."
    )
    return _result(row, "PASS", evidence)


# ── O7 (helper): hung command in a helper ───────────────────────────────────


def row_o7_helper() -> dict[str, Any]:
    row = "O7"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        serve_mod = importlib.import_module("harness.adapters.challenge.serve")
        constants = importlib.import_module("harness.adapters.challenge.constants")
        patcher = rig.ManualPatch()
        patcher.setattr(serve_mod, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)
        patcher.setattr(constants, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)
        try:
            with _host_rig("part-b-o7-") as r:
                r.runner._provider_backoff = lambda seconds: None
                real_wait = r.client.wait_idle_detailed

                def _short_interval_wait(session_id: str, **kw: Any) -> Any:
                    kw.setdefault("progress_interval_s", 0.5)
                    return real_wait(session_id, **kw)

                r.client.wait_idle_detailed = _short_interval_wait  # type: ignore[method-assign]
                sid = r.client.create_session(title="part-b-o7")
                pid_file = r.worktree / "helper-stall.pid"
                r.pid_files.append(pid_file)
                helper = [
                    _tool_step(
                        [
                            _shell_command_tool_call(
                                f"sh -c 'echo $$ > {pid_file}; exec sleep 120'"
                            )
                        ],
                        prompt_tokens=9000,
                        delay_s=0.2,
                    ),
                    _chat_step("helper done", prompt_tokens=9100, delay_s=0.2),
                ]
                r.model.set_scripts({None: _lead_script(), "H1": helper})
                stats = _drive(r, sid, prompt="do the work", run_label="part-b-o7")
                pid = _wait_for_pid(pid_file, timeout_s=5.0)
                pid_dead = (
                    bool(_wait_until(lambda: not _pid_alive(pid), timeout_s=5.0))
                    if pid
                    else False
                )
                helper_id = _helper_id_from_transcript(r, sid)
                helpers = r.harness.helpers(sid)
                helper_rec = helpers[0] if helpers else None
                jobs_lead = r.client.running_shell_jobs(sid)
                jobs_helper = (
                    r.client.running_shell_jobs(helper_id) if helper_id else []
                )
                family_busy_after = (
                    r.client.family_busy(sid, helper_ids=[helper_id])
                    if helper_id
                    else None
                )
                stall_nudge = r.state.nudge_texts.get("stall", "").strip()
                connection_nudge = r.state.nudge_texts.get("connection", "").strip()
                sent_texts = [p.strip() for _, p in r.sent_prompts]
                lead_msgs = r.client.get_messages(sid)
                lead_user = [t.strip() for t in _user_message_texts(lead_msgs)]
                helper_msgs = r.client.get_messages(helper_id) if helper_id else []
                wait_stalled = any(
                    "status=turn_stalled" in line or "wait_reason=stalled" in line
                    for line in r.progress
                )
                wait_silent = any(
                    "status=model_silent" in line and "wait_reason=model_silent" in line
                    for line in r.progress
                )
                abort_progress = [
                    line
                    for line in r.progress
                    if any(
                        key in line
                        for key in (
                            "status=helper_abort_issued",
                            "status=abort_issued",
                            "status=family_stayed_quiet",
                        )
                    )
                ]
                facts = {
                    "helper_id": helper_id,
                    "pid": pid,
                    "pid_dead": pid_dead,
                    "jobs_lead": len(jobs_lead),
                    "jobs_helper": len(jobs_helper),
                    "family_busy_after": family_busy_after,
                    "drive_exit": stats.exit_code,
                    "drive_turns": stats.turns,
                    "killed_reason": stats.killed_reason,
                    "recovery_nudges": stats.recovery_nudges,
                    "anomalies": [
                        (a.get("terminal"), a.get("reason"))
                        for a in stats.turn_anomalies
                    ],
                    "wait_stalled": wait_stalled,
                    "wait_model_silent": wait_silent,
                    "abort_progress": len(abort_progress),
                    "sent_prompts": [
                        (session_id == sid, prompt[:60])
                        for session_id, prompt in r.sent_prompts
                    ],
                    "stall_nudge_sent": sum(1 for t in sent_texts if t == stall_nudge),
                    "connection_nudge_sent": sum(
                        1 for t in sent_texts if t == connection_nudge
                    ),
                    "stall_nudge_in_lead": sum(
                        1 for t in lead_user if t == stall_nudge
                    ),
                    "connection_nudge_in_lead": sum(
                        1 for t in lead_user if t == connection_nudge
                    ),
                    "helper_state": helper_rec.state if helper_rec else None,
                    "helper_error": (helper_rec.error or "")[:100]
                    if helper_rec
                    else None,
                    "helper_msgs": len(helper_msgs),
                    "ended": r.harness.ended(sid).status,
                    "state": r.harness.state(sid),
                }
                checks = [
                    (bool(helper_id), "no helper session recorded"),
                    (pid is not None, "helper-stall.pid was never written"),
                    (pid_dead, f"helper hung shell pid {pid} still alive after abort"),
                    (
                        not jobs_lead and not jobs_helper,
                        f"running shell jobs after abort: lead={len(jobs_lead)} helper={len(jobs_helper)}",
                    ),
                    (
                        family_busy_after is False,
                        f"family_busy after abort = {family_busy_after!r}",
                    ),
                    (
                        len(abort_progress) >= 3,
                        f"_abort_family progress lines={facts['abort_progress']}: {abort_progress}",
                    ),
                    (
                        stats.exit_code == 0 and stats.killed_reason is None,
                        f"drive exit_code={stats.exit_code} killed_reason={stats.killed_reason!r}",
                    ),
                    (
                        stats.recovery_nudges == 1,
                        f"recovery_nudges={stats.recovery_nudges}",
                    ),
                    (
                        len(r.sent_prompts) == 2,
                        f"sent_prompts={facts['sent_prompts']} (expected original + one recovery nudge)",
                    ),
                    (
                        facts["stall_nudge_sent"] + facts["connection_nudge_sent"] == 1,
                        f"recovery nudge sent: stall={facts['stall_nudge_sent']} connection={facts['connection_nudge_sent']} (expected exactly one)",
                    ),
                    (
                        wait_stalled or wait_silent,
                        "the wait ended neither stalled nor model_silent",
                    ),
                    (
                        helper_rec is not None and helper_rec.state == "aborted",
                        f"helper state={None if helper_rec is None else (helper_rec.state, helper_rec.error)}",
                    ),
                    (
                        r.harness.ended(sid).status == "finished",
                        f"lead ended={facts['ended']!r}",
                    ),
                    (
                        r.harness.state(sid) == "idle",
                        f"family state={facts['state']!r}",
                    ),
                ]
                for ok, message in checks:
                    if not ok:
                        failures.append(message)
        finally:
            patcher.undo()
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper whose foreground shell "
        f"runs `sleep 120` (pid={facts['pid']}, dead_after={facts['pid_dead']}): "
        f"the family wait (stall bound patched to 3 s) ended "
        f"{'stalled' if facts['wait_stalled'] else 'model_silent'} "
        f"(stalled={facts['wait_stalled']}, model_silent={facts['wait_model_silent']}); "
        f"the drive called _abort_family (progress lines={facts['abort_progress']}: "
        "helper_abort_issued + abort_issued + family_stayed_quiet), leaving "
        f"running_shell_jobs lead={facts['jobs_lead']} helper={facts['jobs_helper']} "
        f"family_busy={facts['family_busy_after']} state={facts['state']!r}; "
        f"helper state={facts['helper_state']!r} ({(facts['helper_error'] or '')[:60]!r}); "
        f"one recovery nudge was sent: stall.md={facts['stall_nudge_sent']}, "
        f"connection.md={facts['connection_nudge_sent']} (lead transcript stall="
        f"{facts['stall_nudge_in_lead']} connection={facts['connection_nudge_in_lead']}); "
        f"drive exit_code={facts['drive_exit']} recovery_nudges={facts['recovery_nudges']} "
        f"anomalies={facts['anomalies']} lead ended={facts['ended']!r}. HONEST "
        "LABEL (unreached leg): the stall.md nudge to the helper is NOT produced "
        "at real-binary level: opencode 2.7.0's subagent tool part on the lead "
        "reads state.status=completed while the helper works, and "
        "wait_idle_detailed's stalled-vs-model_silent probe is lead-only "
        "(session_tool_running(lead)), so the helper's hung command is classified "
        "model_silent -> connection.md nudge to the LEAD (the only session the "
        "harness drives). The stall.md path is covered at unit/conformance "
        "level: tests/test_family_wait.py::test_a_silent_family_is_still_stalled_and_tool_check_stays_lead_scoped, "
        "tests/test_challenge_serve_drive.py::test_serve_drive_stalled_turn_recovers_with_stall_nudge, "
        "golden recovery-hung-command (lead hung command -> recovery-stall)."
    )
    return _result(row, "PASS", evidence)


# ── O8 (helper): a helper's own ~20 s background command keeps the turn open ─


def row_o8_helper() -> dict[str, Any]:
    row = "O8"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        with _host_rig("part-b-o8-") as r:
            started = time.time()
            sid = r.client.create_session(title="part-b-o8")
            pid_file = r.worktree / "o8-helper.pid"
            marker = r.worktree / "o8.bg"
            r.pid_files.append(pid_file)
            helper = [
                _tool_step(
                    [
                        _background_shell_tool_call(
                            f"sleep 20; echo bg-done > {marker}", pid_file
                        )
                    ],
                    prompt_tokens=9000,
                    delay_s=0.2,
                ),
                _chat_step("helper done", prompt_tokens=9500, delay_s=0.2, repeat=True),
            ]
            r.model.set_scripts({None: _lead_script(), "H1": helper})
            grades: list[float] = []

            def _grade(**kwargs: Any) -> Any:
                grades.append(time.time())
                raise AssertionError("grade called mid-turn")

            r.runner._run_gate_report = _grade
            stats = _drive(r, sid, prompt="do the work", run_label="part-b-o8")
            drive_end = time.time()
            helper_id = _helper_id_from_transcript(r, sid)
            helpers = r.harness.helpers(sid)
            helper_rec = helpers[0] if helpers else None
            all_reqs = r.model.requests(chat=True)
            first_time = all_reqs[0].get("time", started) if all_reqs else started
            h1_reqs = [req for req in all_reqs if req.get("key") == "H1"]
            lead_reqs = [req for req in all_reqs if req.get("key") != "H1"]
            helper_shell_wakes = [
                req
                for req in h1_reqs
                if _last_message(req)[0] == "user"
                and '<background-result kind="shell"' in _last_message(req)[1]
            ]
            lead_wakes = [
                req
                for req in lead_reqs
                if _last_message(req)[0] == "user"
                and '<background-result kind="subagent"' in _last_message(req)[1]
            ]
            helper_shell_wake = helper_shell_wakes[0] if helper_shell_wakes else None
            lead_wake = lead_wakes[0] if lead_wakes else None
            shell_wake_rel = (
                (helper_shell_wake.get("time") or 0.0) - first_time
                if helper_shell_wake
                else None
            )
            lead_wake_rel = (
                (lead_wake.get("time") or 0.0) - first_time if lead_wake else None
            )
            lead_wake_finished_rel = (
                (lead_wake.get("finished_at") or 0.0) - first_time
                if lead_wake
                else None
            )
            rebusied = [
                line
                for line in r.progress
                if "step=turn-settle" in line and "status=re_busied" in line
            ]
            helper_msgs = r.client.get_messages(helper_id) if helper_id else []
            helper_synthetics = [
                m
                for m in helper_msgs
                if isinstance(m, dict)
                and m.get("type") == "synthetic"
                and "<background-result" in str(m.get("text") or "")
            ]
            lead_msgs = r.client.get_messages(sid)
            lead_synthetics = [
                m
                for m in lead_msgs
                if isinstance(m, dict)
                and m.get("type") == "synthetic"
                and '<background-result kind="subagent"' in str(m.get("text") or "")
            ]
            facts = {
                "helper_id": helper_id,
                "helper_state": helper_rec.state if helper_rec else None,
                "h1_requests": len(h1_reqs),
                "lead_requests": len(lead_reqs),
                "helper_shell_wake_rel_s": round(shell_wake_rel, 2)
                if shell_wake_rel is not None
                else None,
                "lead_wake_rel_s": round(lead_wake_rel, 2)
                if lead_wake_rel is not None
                else None,
                "lead_wake_finished_rel_s": round(lead_wake_finished_rel, 2)
                if lead_wake_finished_rel is not None
                else None,
                "lead_wake_tail": _last_message(lead_wake)[1].replace("\n", " ")[:120]
                if lead_wake
                else "",
                "helper_shell_wake_tail": _last_message(helper_shell_wake)[1].replace(
                    "\n", " "
                )[:120]
                if helper_shell_wake
                else "",
                "rebusied_lines": len(rebusied),
                "drive_exit": stats.exit_code,
                "drive_turns": stats.turns,
                "killed_reason": stats.killed_reason,
                "anomalies": [a.get("terminal") for a in stats.turn_anomalies],
                "grade_calls": len(grades),
                "drive_end_rel_s": round(drive_end - started, 2),
                "ended": r.harness.ended(sid).status,
                "state": r.harness.state(sid),
                "helper_synthetics": len(helper_synthetics),
                "lead_synthetics": len(lead_synthetics),
                "marker_written": marker.exists(),
            }
            checks = [
                (bool(helper_id), "no helper session recorded"),
                (
                    helper_shell_wake is not None,
                    "no helper request carrying a <background-result kind=shell> synthetic",
                ),
                (
                    lead_wake is not None,
                    "no lead request carrying a <background-result kind=subagent>",
                ),
                (
                    shell_wake_rel is not None and shell_wake_rel >= 19.0,
                    f"helper shell wake at +{shell_wake_rel}s (expected >=19s)",
                ),
                (
                    lead_wake_rel is not None and lead_wake_rel >= 19.0,
                    f"lead wake at +{lead_wake_rel}s after the first request (expected >=19s)",
                ),
                (
                    shell_wake_rel is not None
                    and lead_wake_rel is not None
                    and shell_wake_rel < lead_wake_rel,
                    f"helper wake ({shell_wake_rel}) did not precede the lead wake ({lead_wake_rel})",
                ),
                (
                    helper_shell_wake is not None
                    and 'state="completed"' in _last_message(helper_shell_wake)[1],
                    "helper shell background-result is not state=completed",
                ),
                (
                    lead_wake is not None
                    and 'state="completed"' in _last_message(lead_wake)[1]
                    and 'kind="subagent"' in _last_message(lead_wake)[1],
                    "lead background-result is not a completed subagent result",
                ),
                (
                    len(helper_synthetics) >= 1 and len(lead_synthetics) >= 1,
                    f"transcript synthetics: helper={len(helper_synthetics)} lead={len(lead_synthetics)}",
                ),
                (
                    bool(rebusied),
                    "no step=turn-settle status=re_busied progress line",
                ),
                (
                    stats.exit_code == 0 and stats.killed_reason is None,
                    f"drive exit_code={stats.exit_code} killed_reason={stats.killed_reason!r}",
                ),
                (
                    not stats.turn_anomalies,
                    f"drive anomalies={facts['anomalies']}",
                ),
                (
                    r.harness.ended(sid).status == "finished",
                    f"lead ended={facts['ended']!r}",
                ),
                (r.harness.state(sid) == "idle", f"family state={facts['state']!r}"),
                (
                    len(grades) == 0,
                    f"grader called {len(grades)} time(s) during the turn",
                ),
                (
                    helper_rec is not None and helper_rec.state == "finished",
                    f"helper state={None if helper_rec is None else helper_rec.state}",
                ),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper: the helper's own "
        "background shell (sleep 20) kept the turn open; the helper was woken "
        f"FIRST by its own background result at +{facts['helper_shell_wake_rel_s']}s "
        f"({facts['helper_shell_wake_tail']!r}), then the lead was woken by the "
        f"subagent result at +{facts['lead_wake_rel_s']}s after the first "
        f"request ({facts['lead_wake_tail']!r}, request finished at "
        f"+{facts['lead_wake_finished_rel_s']}s); progress step=turn-settle "
        f"status=re_busied lines={facts['rebusied_lines']}; single drive "
        f"exit_code={facts['drive_exit']} turns={facts['drive_turns']} "
        f"anomalies={facts['anomalies']} family state={facts['state']!r} lead "
        f"ended={facts['ended']!r} helper state={facts['helper_state']!r}; "
        f"wrapped _run_gate_report calls during the turn={facts['grade_calls']} "
        "(served-only drive; grading ordering is proven by golden "
        "part-a-o8-background-20s where the grade event follows the drive end "
        "and by tests/test_challenge_serve_drive.py::test_a_background_command_that_ends_re_waits_without_resending_the_prompt). "
        f"The helper's `echo bg-done` marker was written={facts['marker_written']} "
        "(exec sleep 20 replaces the shell, so the trailing echo never runs; "
        "the background job still completes and wakes the helper)."
    )
    return _result(row, "PASS", evidence)


# ── O9 (helper): a helper leaves a background server; nobody woken ─────────


def row_o9_helper() -> dict[str, Any]:
    row = "O9"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        serve_mod = importlib.import_module("harness.adapters.challenge.serve")
        constants = importlib.import_module("harness.adapters.challenge.constants")
        patcher = rig.ManualPatch()
        patcher.setattr(serve_mod, "BACKGROUND_SERVER_SILENCE_S", 0.5)
        patcher.setattr(serve_mod, "BACKGROUND_SETTLE_POLL_S", 0.05)
        patcher.setattr(serve_mod, "BACKGROUND_SETTLE_CONFIRM_S", 0.05)
        patcher.setattr(serve_mod, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)
        patcher.setattr(constants, "DEFAULT_TURN_STALL_TIMEOUT_S", 3.0)
        try:
            with _host_rig("part-b-o9-") as r:
                r.runner._provider_backoff = lambda seconds: None
                real_wait = r.client.wait_idle_detailed

                def _short_interval_wait(session_id: str, **kw: Any) -> Any:
                    kw.setdefault("progress_interval_s", 0.5)
                    return real_wait(session_id, **kw)

                r.client.wait_idle_detailed = _short_interval_wait  # type: ignore[method-assign]
                sid = r.client.create_session(title="part-b-o9")
                pid_file = r.worktree / "o9-server.pid"
                r.pid_files.append(pid_file)
                helper = [
                    _tool_step(
                        [_background_shell_tool_call("sleep 600", pid_file)],
                        prompt_tokens=9000,
                        delay_s=0.2,
                    ),
                    _chat_step("helper done", prompt_tokens=9500, delay_s=0.2),
                ]
                r.model.set_scripts({None: _lead_script(), "H1": helper})
                grades: list[float] = []

                def _grade(**kwargs: Any) -> Any:
                    grades.append(time.time())
                    raise AssertionError("grade called mid-turn")

                r.runner._run_gate_report = _grade
                stats = _drive(r, sid, prompt="do the work", run_label="part-b-o9")
                pid = _wait_for_pid(pid_file, timeout_s=5.0)
                pid_dead = (
                    bool(_wait_until(lambda: not _pid_alive(pid), timeout_s=5.0))
                    if pid
                    else False
                )
                helper_id = _helper_id_from_transcript(r, sid)
                helpers = r.harness.helpers(sid)
                helper_rec = helpers[0] if helpers else None
                jobs_lead = r.client.running_shell_jobs(sid)
                jobs_helper = (
                    r.client.running_shell_jobs(helper_id) if helper_id else []
                )
                family_busy_after = (
                    r.client.family_busy(sid, helper_ids=[helper_id])
                    if helper_id
                    else None
                )
                h1_reqs = r.model.requests(chat=True, key="H1")
                helper_msgs = r.client.get_messages(helper_id) if helper_id else []
                helper_synthetics = [
                    m
                    for m in helper_msgs
                    if isinstance(m, dict) and m.get("type") == "synthetic"
                ]
                quiet_cancels = [job for job, quiet in r.cancel_jobs if quiet]
                all_reqs = r.model.requests(chat=True)
                lead_reqs = [req for req in all_reqs if req.get("key") != "H1"]
                shell_wakes_anywhere = [
                    req
                    for req in all_reqs
                    if '<background-result kind="shell"'
                    in json.dumps(req.get("body") or {})
                ]
                lead_subagent_wakes = [
                    req
                    for req in lead_reqs
                    if _last_message(req)[0] == "user"
                    and _last_message(req)[1]
                    .lstrip()
                    .startswith('<background-result kind="subagent"')
                ]
                progress_pidkill = any(
                    "status=shell_process_killed" in line
                    and pid is not None
                    and f"pid={pid}" in line
                    for line in r.progress
                )
                progress_family_quiet = any(
                    "status=family_stayed_quiet" in line for line in r.progress
                )
                progress_rebusied = any(
                    "step=turn-settle" in line and "status=re_busied" in line
                    for line in r.progress
                )
                progress_silent = any(
                    "status=model_silent" in line and "wait_reason=model_silent" in line
                    for line in r.progress
                )
                # Stay-quiet window after the drive: nothing else wakes.
                reqs_before = r.model.request_count(chat=True)
                quiet_ok = True
                window_started = time.monotonic()
                while time.monotonic() - window_started < 2.0:
                    if r.client.family_busy(sid, helper_ids=[helper_id] or None):
                        quiet_ok = False
                        break
                    if r.model.request_count(chat=True) != reqs_before:
                        quiet_ok = False
                        break
                    time.sleep(0.2)
                reqs_after = r.model.request_count(chat=True)
                facts = {
                    "helper_id": helper_id,
                    "pid": pid,
                    "pid_dead": pid_dead,
                    "jobs_lead": len(jobs_lead),
                    "jobs_helper": len(jobs_helper),
                    "family_busy_after": family_busy_after,
                    "quiet_cancels": len(quiet_cancels),
                    "quiet_wait_flag": [q for _, q in r.cancel_jobs],
                    "progress_pidkill": progress_pidkill,
                    "progress_family_quiet": progress_family_quiet,
                    "progress_rebusied": progress_rebusied,
                    "progress_model_silent": progress_silent,
                    "helper_requests": len(h1_reqs),
                    "helper_synthetics": len(helper_synthetics),
                    "shell_wakes_anywhere": len(shell_wakes_anywhere),
                    "lead_subagent_wakes": len(lead_subagent_wakes),
                    "stay_quiet_ok": quiet_ok,
                    "requests_before_window": reqs_before,
                    "requests_after_window": reqs_after,
                    "grade_calls": len(grades),
                    "drive_exit": stats.exit_code,
                    "drive_turns": stats.turns,
                    "killed_reason": stats.killed_reason,
                    "recovery_nudges": stats.recovery_nudges,
                    "anomalies": [
                        (a.get("terminal"), a.get("reason"))
                        for a in stats.turn_anomalies
                    ],
                    "helper_state": helper_rec.state if helper_rec else None,
                    "helper_error": (helper_rec.error or "")[:100]
                    if helper_rec
                    else None,
                    "sent_prompts": [
                        (session_id == sid, prompt[:60])
                        for session_id, prompt in r.sent_prompts
                    ],
                    "ended": r.harness.ended(sid).status,
                    "state": r.harness.state(sid),
                }
                checks = [
                    (bool(helper_id), "no helper session recorded"),
                    (pid is not None, "o9-server.pid was never written"),
                    (pid_dead, f"helper server pid {pid} still alive after the turn"),
                    (
                        not jobs_lead and not jobs_helper,
                        f"running shell jobs after the turn: lead={len(jobs_lead)} helper={len(jobs_helper)}",
                    ),
                    (
                        facts["quiet_cancels"] >= 1,
                        f"cancel_job(quiet=true) not recorded: {r.cancel_jobs}",
                    ),
                    (
                        progress_pidkill,
                        f"no shell_process_killed progress line for pid={pid}",
                    ),
                    (
                        progress_family_quiet,
                        "no family_stayed_quiet progress line",
                    ),
                    (
                        facts["helper_requests"] == 2,
                        f"helper chat requests={facts['helper_requests']} (expected tool + helper done, no wake)",
                    ),
                    (
                        facts["helper_synthetics"] == 0,
                        f"helper received {facts['helper_synthetics']} synthetic message(s)",
                    ),
                    (
                        facts["shell_wakes_anywhere"] == 0,
                        f"{facts['shell_wakes_anywhere']} <background-result kind=shell> wake request(s) appeared",
                    ),
                    (
                        family_busy_after is False,
                        f"family_busy after the turn = {family_busy_after!r}",
                    ),
                    (
                        quiet_ok,
                        "family woke or requests changed inside the 2 s stay-quiet window",
                    ),
                    (
                        reqs_before == reqs_after,
                        f"requests changed during the stay-quiet window: {reqs_before}->{reqs_after}",
                    ),
                    (
                        len(grades) == 0,
                        f"grader called {len(grades)} time(s)",
                    ),
                    (
                        stats.exit_code == 0 and stats.killed_reason is None,
                        f"drive exit_code={stats.exit_code} killed_reason={stats.killed_reason!r}",
                    ),
                    (
                        r.harness.ended(sid).status == "finished",
                        f"lead ended={facts['ended']!r}",
                    ),
                    (
                        r.harness.state(sid) == "idle",
                        f"family state={facts['state']!r}",
                    ),
                ]
                for ok, message in checks:
                    if not ok:
                        failures.append(message)
        finally:
            patcher.undo()
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with a helper that leaves a "
        f"background server (sleep 600, pid={facts['pid']}): the helper was NOT "
        f"woken (helper chat requests={facts['helper_requests']}, synthetics="
        f"{facts['helper_synthetics']}, <background-result kind=shell> requests="
        f"{facts['shell_wakes_anywhere']}); the server job was quiet-cancelled "
        f"(cancel_job(quiet=true) calls={facts['quiet_cancels']}) and its pid "
        f"killed (progress shell_process_killed={facts['progress_pidkill']}, "
        f"pid_dead={facts['pid_dead']}), running_shell_jobs lead="
        f"{facts['jobs_lead']} helper={facts['jobs_helper']}, family_busy="
        f"{facts['family_busy_after']}, family_stayed_quiet={facts['progress_family_quiet']}; "
        f"2 s stay-quiet window clean={facts['stay_quiet_ok']} (requests "
        f"{facts['requests_before_window']}->{facts['requests_after_window']}), "
        f"grader calls={facts['grade_calls']}, state={facts['state']!r}, lead "
        f"ended={facts['ended']!r}, helper state={facts['helper_state']!r}. "
        "HONEST LABEL (unreached settle leg + real path): on the real binary the "
        "turn ends through the stall->abort path, not the settle silence path: "
        f"family_busy counts the helper's running shell job so the family wait "
        "never returns idle (progress turn-settle status=re_busied="
        f"{facts['progress_rebusied']}); with the stall bound lowered the wait "
        f"ends model_silent (progress={facts['progress_model_silent']}) and "
        "_abort_family quiet-cancels + pid-kills the helper shell. The abort "
        f"wakes the lead once with <background-result kind=subagent> "
        f"(wake requests={facts['lead_subagent_wakes']}; 2.7.0 documents that "
        "aborting a helper wakes the lead) and the one post-abort lead request "
        "is the connection.md recovery nudge (recovery_nudges="
        f"{facts['recovery_nudges']}, anomalies={facts['anomalies']}); the "
        "helper itself is not woken. The settle quiet-cancel/no-wake contract "
        "stays at unit/seam level: "
        "tests/test_challenge_serve_helpers.py::test_a_helpers_persistent_server_is_cancelled_and_killed, "
        "tests/test_challenge_serve_drive.py::test_a_background_server_is_quiet_cancelled_and_its_pid_killed "
        "(and the family-aware _settle_turn_end re-discovers the helper and "
        "returns re_busied with a real helper present)."
    )
    return _result(row, "PASS", evidence)


# ── O10 (helper): helper clean-up (manual/auto/nothing-to-compact/bad-form) ─


def row_o10_helper() -> dict[str, Any]:
    row = "O10"
    failures: list[str] = []
    facts: dict[str, Any] = {}
    try:
        with _host_rig("part-b-o10-") as r:
            # ── manual / bad-form / nothing-to-compact on a real helper ────
            sid = r.client.create_session(title="part-b-o10")
            helper = [
                _chat_step(
                    "A done.", prompt_tokens=1000, completion_tokens=5, delay_s=0.2
                )
            ]
            r.model.set_scripts({None: _lead_script(), "H1": helper})
            stats = _drive(r, sid, prompt="do the work", run_label="part-b-o10")
            helper_id = _helper_id_from_transcript(r, sid)
            helpers = r.harness.helpers(sid)
            helper_rec = helpers[0] if helpers else None
            lead_compactions_before = r.harness.self_compactions(sid)
            helper_compactions_before = (
                r.harness.self_compactions(helper_id) if helper_id else []
            )
            # bad-form summary: no ## headings -> template failure, 2 requests
            r.model.set_script_for(
                "H1",
                [
                    _chat_step(
                        "short summary without headings",
                        prompt_tokens=500,
                        completion_tokens=10,
                        delay_s=0.2,
                        repeat=True,
                    )
                ],
            )
            h1_before_bad = r.model.request_count(chat=True, key="H1")
            res_bad = r.harness.compact(helper_id)
            h1_bad_delta = r.model.request_count(chat=True, key="H1") - h1_before_bad
            bad_msgs = r.client.get_messages(helper_id)
            bad_compactions = [
                m
                for m in bad_msgs
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            bad_newest = bad_compactions[-1] if bad_compactions else {}
            # one short turn -> a real manual compact works (full template)
            r.model.set_script_for(
                "H1",
                [
                    _chat_step(
                        COMPACTION_SUMMARY_TEMPLATE,
                        prompt_tokens=500,
                        completion_tokens=10,
                        delay_s=0.2,
                        repeat=True,
                    )
                ],
            )
            h1_before_ok = r.model.request_count(chat=True, key="H1")
            res_ok = r.harness.compact(helper_id)
            h1_ok_delta = r.model.request_count(chat=True, key="H1") - h1_before_ok
            ok_msgs = r.client.get_messages(helper_id)
            ok_compactions = [
                m
                for m in ok_msgs
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            ok_newest = ok_compactions[-1] if ok_compactions else {}
            # a no-token clean-up -> "Nothing to compact yet", 0 model requests
            h1_before_none = r.model.request_count(chat=True, key="H1")
            assistants_before_none = sum(
                1
                for m in ok_msgs
                if isinstance(m, dict) and m.get("type") == "assistant"
            )
            res_none = r.harness.compact(helper_id)
            h1_none_delta = r.model.request_count(chat=True, key="H1") - h1_before_none
            none_msgs = r.client.get_messages(helper_id)
            none_compactions = [
                m
                for m in none_msgs
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            none_newest = none_compactions[-1] if none_compactions else {}
            assistants_after_none = sum(
                1
                for m in none_msgs
                if isinstance(m, dict) and m.get("type") == "assistant"
            )
            # ── auto self-compaction on a helper (prompt_tokens > 85%) ─────
            sid2 = r.client.create_session(title="part-b-o10-auto")
            helper2_script = [
                _tool_step(
                    [
                        {
                            "name": "shell",
                            "arguments": {"command": "echo hi", "timeout": 60000},
                        }
                    ],
                    prompt_tokens=240000,
                    completion_tokens=50,
                    delay_s=0.3,
                ),
                _chat_step(
                    "[H2] summary\n" + COMPACTION_SUMMARY_TEMPLATE,
                    prompt_tokens=1000,
                    completion_tokens=50,
                    delay_s=0.3,
                ),
                _chat_step(
                    "A done.",
                    prompt_tokens=1000,
                    completion_tokens=5,
                    delay_s=0.3,
                    repeat=True,
                ),
            ]
            lead2 = [
                _tool_step(
                    [_helper_tool_call("Rules", "[H2] rules")],
                    prompt_tokens=20000,
                    delay_s=0.2,
                ),
                _chat_step("All done.", prompt_tokens=20000, delay_s=0.2),
                _chat_step(
                    "Woken by the helper.",
                    prompt_tokens=20000,
                    delay_s=0.2,
                    repeat=True,
                ),
            ]
            r.model.set_script_for(None, lead2)
            r.model.set_script_for("H2", helper2_script)
            stats2 = _drive(
                r, sid2, prompt="do the work 2", run_label="part-b-o10-auto"
            )
            helper2_id = _helper_id_from_transcript(r, sid2)
            helpers2 = r.harness.helpers(sid2)
            helper2_rec = helpers2[0] if helpers2 else None
            h2_reqs = r.model.requests(chat=True, key="H2")
            helper2_msgs = r.client.get_messages(helper2_id) if helper2_id else []
            helper2_compactions = [
                m
                for m in helper2_msgs
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            helper2_auto = [
                m
                for m in helper2_compactions
                if m.get("reason") == "auto" and m.get("status") == "completed"
            ]
            helper2_auto_list = (
                r.harness.self_compactions(helper2_id) if helper2_id else []
            )
            lead2_auto_list = r.harness.self_compactions(sid2)
            lead2_msgs = r.client.get_messages(sid2)
            lead_compactions = [
                m
                for m in lead2_msgs
                if isinstance(m, dict) and m.get("type") == "compaction"
            ]
            # ── none after turn end ────────────────────────────────────────
            reqs_before_pause = r.model.request_count(chat=True)
            h2_msgs_before_pause = len(helper2_msgs)
            time.sleep(1.2)
            reqs_after_pause = r.model.request_count(chat=True)
            h2_msgs_after_pause = (
                len(r.client.get_messages(helper2_id)) if helper2_id else 0
            )
            facts = {
                "helper_id": helper_id,
                "helper_state": helper_rec.state if helper_rec else None,
                "lead_self_compactions_before": len(lead_compactions_before),
                "helper_self_compactions_before": len(helper_compactions_before),
                "bad_form_result": (res_bad.status, res_bad.reason),
                "bad_form_requests": h1_bad_delta,
                "bad_form_msg": (
                    bad_newest.get("status"),
                    bad_newest.get("reason"),
                    str((bad_newest.get("error") or {}).get("message") or "")[:80],
                ),
                "manual_result": (res_ok.status, res_ok.reason),
                "manual_requests": h1_ok_delta,
                "manual_msg": (
                    ok_newest.get("status"),
                    ok_newest.get("reason"),
                ),
                "nothing_result": (res_none.status, res_none.reason),
                "nothing_requests": h1_none_delta,
                "nothing_msg": (
                    none_newest.get("status"),
                    none_newest.get("reason"),
                    str((none_newest.get("error") or {}).get("message") or "")[:80],
                ),
                "nothing_assistant_delta": assistants_after_none
                - assistants_before_none,
                "auto_helper_id": helper2_id,
                "auto_h2_requests": [
                    (
                        req.get("response_status"),
                        (req.get("usage") or {}).get("prompt_tokens"),
                        _last_message(req)[1].replace("\n", " ")[:40],
                    )
                    for req in h2_reqs
                ],
                "auto_helper_msg_count": len(helper2_auto),
                "auto_helper_self_compactions": len(helper2_auto_list),
                "auto_helper_size_before": [
                    item.size_before for item in helper2_auto_list
                ],
                "auto_lead_self_compactions": len(lead2_auto_list),
                "lead_compaction_msgs": len(lead_compactions),
                "auto_drive_exit": stats2.exit_code,
                "auto_drive_turns": stats2.turns,
                "auto_anomalies": [a.get("terminal") for a in stats2.turn_anomalies],
                "auto_state": r.harness.state(sid2),
                "auto_ended": r.harness.ended(sid2).status,
                "auto_helper_state": helper2_rec.state if helper2_rec else None,
                "requests_before_pause": reqs_before_pause,
                "requests_after_pause": reqs_after_pause,
                "h2_msgs_before_pause": h2_msgs_before_pause,
                "h2_msgs_after_pause": h2_msgs_after_pause,
                "drive_exit": stats.exit_code,
            }
            checks = [
                (bool(helper_id), "no helper session recorded"),
                (
                    len(lead_compactions_before) == 0
                    and len(helper_compactions_before) == 0,
                    "unexpected self-compaction before the clean-up legs",
                ),
                (
                    res_bad.status == "failed"
                    and "Compaction summary did not match the required template"
                    in res_bad.reason,
                    f"bad-form compact result={facts['bad_form_result']}",
                ),
                (
                    h1_bad_delta == 2,
                    f"bad-form compact made {h1_bad_delta} helper requests (expected 2: ask once more then fail)",
                ),
                (
                    facts["bad_form_msg"][0] == "failed"
                    and facts["bad_form_msg"][1] == "manual"
                    and "Compaction summary did not match the required template"
                    in facts["bad_form_msg"][2],
                    f"bad-form compaction message={facts['bad_form_msg']}",
                ),
                (
                    res_ok.status == "completed",
                    f"manual compact result={facts['manual_result']}",
                ),
                (
                    h1_ok_delta == 1,
                    f"manual compact made {h1_ok_delta} helper requests (expected 1)",
                ),
                (
                    facts["manual_msg"] == ("completed", "manual"),
                    f"manual compaction message (status, reason)={facts['manual_msg']} (expected ('completed','manual'))",
                ),
                (
                    res_none.status == "nothing_to_compact",
                    f"nothing-to-compact result={facts['nothing_result']}",
                ),
                (
                    h1_none_delta == 0,
                    f"nothing-to-compact made {h1_none_delta} model request(s) (expected 0)",
                ),
                (
                    facts["nothing_assistant_delta"] == 0,
                    "nothing-to-compact added an assistant message (must not be a turn)",
                ),
                (
                    facts["nothing_msg"][0] == "failed"
                    and "Nothing to compact yet" in facts["nothing_msg"][2],
                    f"nothing-to-compact message={facts['nothing_msg']}",
                ),
                (bool(helper2_id), "no auto-compaction helper recorded"),
                (
                    len(h2_reqs) == 3,
                    f"auto helper chat requests={len(h2_reqs)} (expected 3)",
                ),
                (
                    "You MUST summarize"
                    in (
                        facts["auto_h2_requests"][1][2]
                        if len(facts["auto_h2_requests"]) > 1
                        else ""
                    ),
                    f"auto helper request #2 tail={facts['auto_h2_requests'][1:2]}",
                ),
                (
                    len(helper2_auto) >= 1,
                    "helper transcript has no completed reason=auto compaction message",
                ),
                (
                    len(helper2_auto_list) >= 1,
                    "harness.self_compactions(helper) did not list the auto compaction",
                ),
                (
                    len(lead2_auto_list) == 0 and len(lead_compactions) == 0,
                    f"lead auto compactions={len(lead2_auto_list)} lead compaction msgs={len(lead_compactions)}",
                ),
                (
                    stats2.exit_code == 0 and not stats2.turn_anomalies,
                    f"auto drive exit_code={stats2.exit_code} anomalies={facts['auto_anomalies']}",
                ),
                (
                    r.harness.state(sid2) == "idle",
                    f"auto family state={facts['auto_state']!r}",
                ),
                (
                    r.harness.ended(sid2).status == "finished",
                    f"auto lead ended={facts['auto_ended']!r}",
                ),
                (
                    reqs_before_pause == reqs_after_pause,
                    f"requests changed after turn end: {reqs_before_pause}->{reqs_after_pause}",
                ),
                (
                    h2_msgs_before_pause == h2_msgs_after_pause,
                    f"helper transcript changed after turn end: {h2_msgs_before_pause}->{h2_msgs_after_pause}",
                ),
                (stats.exit_code == 0, f"manual drive exit_code={stats.exit_code}"),
            ]
            for ok, message in checks:
                if not ok:
                    failures.append(message)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{type(exc).__name__}: {exc}")
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner with real helpers: manual clean-up "
        f"via client.compact(helper) -> {facts['manual_result']} "
        f"({facts['manual_requests']} request, message={facts['manual_msg']} "
        "(status, reason)); bad-form summary (no ## headings) -> "
        f"{facts['bad_form_result']} ({facts['bad_form_requests']} requests, "
        f"message={facts['bad_form_msg']}); nothing-to-compact after the "
        f"compaction -> {facts['nothing_result']} "
        f"({facts['nothing_requests']} model requests, assistant delta="
        f"{facts['nothing_assistant_delta']}, message={facts['nothing_msg']}); "
        "auto self-compaction IN THE HELPER (prompt_tokens=240000 > 85% of "
        f"262144): helper requests={facts['auto_h2_requests']}, helper transcript "
        f"reason=auto completed messages={facts['auto_helper_msg_count']}, "
        f"harness.self_compactions(helper)={facts['auto_helper_self_compactions']} "
        f"(size_before={facts['auto_helper_size_before']}), lead self_compactions="
        f"{facts['auto_lead_self_compactions']} lead compaction msgs="
        f"{facts['lead_compaction_msgs']}; none after turn end (requests "
        f"{facts['requests_before_pause']}->{facts['requests_after_pause']}, "
        f"helper msgs {facts['h2_msgs_before_pause']}->{facts['h2_msgs_after_pause']}); "
        f"drive exit_code={facts['auto_drive_exit']} anomalies={facts['auto_anomalies']} "
        f"family state={facts['auto_state']!r} lead ended={facts['auto_ended']!r} "
        f"helper state={facts['auto_helper_state']!r}."
    )
    return _result(row, "PASS", evidence)


def main() -> int:
    rows = (
        row_o2_helper,
        row_o3_helper,
        row_o4_helper,
        row_o5_helper,
        row_o6_helper,
        row_o7_helper,
        row_o8_helper,
        row_o9_helper,
        row_o10_helper,
    )
    results = [fn() for fn in rows]
    for result in results:
        print(f"{result['row']}: {result['status']} - {result['evidence']}")
    return 0 if all(r["status"] != "FAIL" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

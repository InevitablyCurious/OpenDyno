"""Part-A work-order rows O2, O3 and O8 at the real-binary level.

Each row drives the REAL opencode 2.7.0 binary and the REAL ChallengeRunner
against the scripted pretend model, and returns a result dict
``{"row": "O2"|"O3"|"O8", "status": "PASS"|"FAIL"|"CANT", "evidence": "..."}``.

* O2 (stop and resume) is driven interactively: the golden host cell starts
  the real serve, a scripted turn launches a long-running background `shell`
  command and then hangs mid-answer; the real ``ChallengeRunner._abort_family``
  stop path aborts the session (capturing the shell pid first and handing it to
  the kill seam), the recorded pid is verified dead, and a fresh prompt on the
  SAME session is driven through ``ChallengeRunner._run_opencode_serve``.
* O3 (answer cut at the output limit) runs the golden capture scenario
  ``part-a-o3-cap-cutoff-always`` (every answer finishes ``length`` at 32000).
* O8 (background command taking ~20 s) runs ``part-a-o8-background-20s``.

Run with::

    .venv/bin/python -m tests.conformance.part_a.serve_drive_rows
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.adapters.challenge import ChallengeRunner  # noqa: E402
from harness.adapters.opencode_harness import OpencodeHarness  # noqa: E402
from harness.model_catalog import worker_model_registry  # noqa: E402
from harness.serve_client import ServeClient  # noqa: E402
from tests.conformance.golden import rig, scenarios, serve  # noqa: E402
from tests.conformance.golden.rig import run_capture  # noqa: E402
from tests.conformance.shared.pretend_model import PretendModel  # noqa: E402

# ── small helpers ───────────────────────────────────────────────────────────


def _result(row: str, status: str, evidence: str) -> dict[str, Any]:
    return {"row": row, "status": status, "evidence": evidence}


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


def _last_message(request: dict[str, Any]) -> tuple[str, str]:
    body = request.get("body") if isinstance(request.get("body"), dict) else {}
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    if not messages:
        return "", ""
    tail = messages[-1]
    role = str(tail.get("role")) if isinstance(tail, dict) else ""
    return role, _message_text(tail)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        out = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return True
    if not out:
        return False
    return not out.startswith("Z")


def _wait_until(
    predicate: Callable[[], Any],
    *,
    timeout_s: float,
    poll_s: float = 0.05,
) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(poll_s)
    return predicate()


def _wait_for_pid(pid_file: Path, *, timeout_s: float) -> int | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            raw = pid_file.read_text(encoding="utf-8").strip()
        except OSError:
            raw = ""
        if raw.isdigit():
            pid = int(raw)
            if pid > 0:
                return pid
        time.sleep(0.05)
    return None


def _host_kill_by_pid(pid: int, *, protected: tuple[int, ...] = ()) -> None:
    """Host stand-in for DockerCell.kill_shell: kill one pid tree by number.

    Never kills a protected serve pid. Mirrors the production seam's refusal
    to kill the serve tree and its descendant walk, by number only.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if pid in protected:
        return
    order: list[int] = []

    def _walk(p: int) -> None:
        if p in protected or p in order:
            return
        order.append(p)
        try:
            kids = subprocess.run(
                ["pgrep", "-P", str(p)],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.split()
        except OSError:
            kids = []
        for kid in kids:
            if kid.isdigit():
                _walk(int(kid))

    _walk(pid)
    for p in reversed(order):
        for sig, wait_s in ((signal.SIGTERM, 0.1), (signal.SIGKILL, 0.0)):
            try:
                os.kill(p, sig)
            except (ProcessLookupError, OSError):
                break
            if wait_s:
                time.sleep(wait_s)


# ── O2: stop and resume ─────────────────────────────────────────────────────


def row_o2() -> dict[str, Any]:
    row = "O2"
    spec = scenarios.scenario_spec("part-a-o2-stop-resume")
    task_dir = REPO_ROOT / "task" / "backgammon"
    saved_env = {
        name: os.environ.get(name)
        for name in ("BENCH_CONTROL_PROXY_URL", "BENCH_PROXY_PURPOSE")
    }
    model = PretendModel().start()
    tmp_handle = tempfile.TemporaryDirectory(prefix="part-a-o2-")
    tmp_root = Path(tmp_handle.name)
    progress: list[str] = []
    pid_files: list[Path] = []
    failures: list[str] = []
    facts: dict[str, Any] = {}
    cell: rig.HostOpencodeCell | None = None
    state: rig.RigState | None = None
    try:
        os.environ["BENCH_CONTROL_PROXY_URL"] = model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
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
        rig.HostOpencodeCell.state = state
        config = SimpleNamespace(
            worktree=str(worktree),
            container_name="part-a-o2-host",
            session_db_host_path=None,
        )
        cell = rig.HostOpencodeCell(config, progress=progress.append)
        with cell:
            cell.start_serve()
            client = ServeClient(state.serve_url, password=cell.serve_password())
            harness = OpencodeHarness(client, model=serve.MODEL, version="2.7.0")
            sid = client.create_session(title="part-a-o2")
            model.set_script(spec.script_builder(state))
            client.send_prompt(sid, "Run the long command in the background.")
            if not client.wait_busy(sid, timeout_s=15.0):
                raise AssertionError("session never became busy after the prompt")
            pid = _wait_for_pid(worktree / "o2.pid", timeout_s=20.0)
            if pid is None:
                raise AssertionError("o2.pid was not written within 20 s")
            if not model.wait_for_requests(2, timeout_s=10.0, chat=True):
                raise AssertionError(
                    "second model request (the hanging mid-work turn) never started"
                )
            jobs_before = (
                _wait_until(lambda: client.running_shell_jobs(sid), timeout_s=5.0) or []
            )
            pid_alive_before = _pid_alive(pid)
            state_before = harness.state(sid)
            protected: tuple[int, ...] = ()
            if state.serve_process is not None and state.serve_process.proc is not None:
                protected = (int(state.serve_process.proc.pid),)
            abort_started = time.time()
            runner._abort_family(
                client,
                sid,
                [],
                run_label="part-a-o2",
                phase="initial-chunk-1",
                kill_shell=lambda p: _host_kill_by_pid(p, protected=protected),
            )
            abort_s = time.time() - abort_started
            model.release_hangs()
            pid_dead = bool(_wait_until(lambda: not _pid_alive(pid), timeout_s=5.0))
            dead_s = time.time() - abort_started
            idle_reached, idle_reason = client.wait_idle_detailed(
                sid, timeout_s=10.0, stall_timeout_s=10.0
            )
            state_after = harness.state(sid)
            ended_after = harness.ended(sid)
            jobs_after = client.running_shell_jobs(sid)
            killed_line = any(
                "status=shell_process_killed" in line and f"pid={pid}" in line
                for line in progress
            )
            transcript = client.get_messages(sid)
            idle_outcomes = [
                m.get("outcome")
                for m in transcript
                if isinstance(m, dict) and m.get("type") == "idle"
            ]
            # Resume on the SAME session through the real runner drive.
            model.set_script(
                [
                    {
                        "kind": "chat",
                        "content": "resume-ok",
                        "usage": {"prompt_tokens": 1200, "completion_tokens": 5},
                        "delay_s": 0.3,
                    }
                ]
            )
            chat_before = model.request_count(chat=True)
            resume_stats = runner._run_opencode_serve(
                active_cell=cell,
                serve_client=client,
                session_id=sid,
                prompt="Continue after the stop.",
                run_label="part-a-o2",
                phase="initial-chunk-1",
            )
            chat_delta = model.request_count(chat=True) - chat_before
            ended_resume = harness.ended(sid)
            state_resume = harness.state(sid)
            facts = {
                "pid": pid,
                "state_before": state_before,
                "jobs_before": len(jobs_before),
                "pid_alive_before": pid_alive_before,
                "abort_s": round(abort_s, 2),
                "dead_s": round(dead_s, 2),
                "killed_progress": killed_line,
                "pid_dead": pid_dead,
                "jobs_after": len(jobs_after),
                "idle": (idle_reached, idle_reason),
                "state_after": state_after,
                "ended_after": ended_after.status,
                "idle_outcomes": idle_outcomes,
                "resume_exit": resume_stats.exit_code,
                "resume_turns": resume_stats.turns,
                "resume_chat_delta": chat_delta,
                "ended_resume": ended_resume.status,
                "state_resume": state_resume,
            }
            checks = [
                (bool(jobs_before), "no running shell job before the abort"),
                (pid_alive_before, f"shell pid {pid} was not alive before abort"),
                (killed_line, f"no shell_process_killed progress line for pid={pid}"),
                (pid_dead, f"shell pid {pid} still alive after abort"),
                (not jobs_after, f"{len(jobs_after)} running shell job(s) after abort"),
                (
                    idle_reached and idle_reason == "idle",
                    f"session idle wait = {(idle_reached, idle_reason)}",
                ),
                (state_after == "idle", f"state after abort = {state_after!r}"),
                (
                    ended_after.status == "aborted",
                    f"ended after abort = {ended_after.status!r} ({ended_after.text})",
                ),
                (
                    resume_stats.exit_code == 0,
                    f"resume exit_code={resume_stats.exit_code}",
                ),
                (resume_stats.turns == 1, f"resume turns={resume_stats.turns}"),
                (chat_delta == 1, f"resume chat request delta={chat_delta}"),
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
    finally:
        if cell is not None:
            try:
                cell.stop_serve()
            except Exception:  # noqa: BLE001
                pass
        try:
            model.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            rig._reap_pid_files(pid_files)
        except Exception:  # noqa: BLE001
            pass
        for name, old in saved_env.items():
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()
        tmp_handle.cleanup()
    if failures:
        return _result(row, "FAIL", "; ".join(failures) + f" | facts={facts}")
    evidence = (
        "real 2.7.0 + real ChallengeRunner._abort_family + real ServeClient/"
        "OpencodeHarness (kill_shell = host kill-by-pid seam mirroring "
        "DockerCell.kill_shell; HostOpencodeCell has no kill_shell): background "
        f"shell pid={facts['pid']} alive with {facts['jobs_before']} running job "
        f"and turn busy ({facts['state_before']}) -> abort issued, progress "
        f"shell_process_killed pid={facts['pid']}, pid dead in {facts['dead_s']}s, "
        f"running jobs={facts['jobs_after']}, state={facts['state_after']}, "
        f"ended={facts['ended_after']} (idle outcomes {facts['idle_outcomes']}); "
        "resume on the SAME session: exit="
        f"{facts['resume_exit']} turns={facts['resume_turns']} chat_reqs_delta="
        f"{facts['resume_chat_delta']} state={facts['state_resume']} "
        f"ended={facts['ended_resume']}. Other stop points unit/conformance-level: "
        "tests/test_challenge_serve_drive.py::test_abort_cancels_a_running_shell_job_and_kills_its_pid, "
        "conformance row 5 (stop mid-answer -> aborted), conformance row 8 "
        "(compaction never answers -> failed at limit, idle), "
        "tests/test_resume_from_checkpoint.py (resume); stop between two phases "
        "not produced at real-binary level (CANT/unit-level)."
    )
    return _result(row, "PASS", evidence)


# ── O3: answer cut at the output limit ──────────────────────────────────────


def row_o3() -> dict[str, Any]:
    row = "O3"
    try:
        model, timeline, _markers, progress = run_capture("part-a-o3-cap-cutoff-always")
    except Exception as exc:  # noqa: BLE001
        return _result(row, "FAIL", f"run_capture failed: {type(exc).__name__}: {exc}")
    failures: list[str] = []
    drives = [e for e in timeline if e.get("event") == "part-a-drive"]
    if not drives:
        return _result(row, "FAIL", f"no part-a-drive events in timeline: {timeline}")
    first = drives[0]
    reqs = model.requests(chat=True)
    if len(reqs) < 3:
        failures.append(f"first turn recorded only {len(reqs)} chat requests (<3)")
    first_turn = reqs[:3]
    for i, request in enumerate(first_turn):
        role, text = _last_message(request)
        if request.get("response_status") != 200:
            failures.append(f"request #{i + 1} status={request.get('response_status')}")
        if i == 0:
            if "output token limit" in text:
                failures.append(
                    "first request unexpectedly carries a synthetic continue"
                )
        else:
            if (
                role != "user"
                or "Your last response hit the output token limit" not in text
            ):
                failures.append(
                    f"request #{i + 1} missing synthetic output-limit continue message"
                )
    assistants = first.get("transcript", {}).get("assistants", [])
    idles = first.get("transcript", {}).get("idles", [])
    if len(assistants) != 3:
        failures.append(
            f"first turn persisted {len(assistants)} assistant messages (expected 3)"
        )
    for i, entry in enumerate(assistants):
        if entry.get("finish") != "length" or entry.get("output") != 32000:
            failures.append(
                f"assistant #{i + 1} finish={entry.get('finish')!r} "
                f"output={entry.get('output')} (expected length@32000)"
            )
    last_idle = idles[-1] if idles else {}
    err = last_idle.get("error") if isinstance(last_idle, dict) else None
    err_type = err.get("type") if isinstance(err, dict) else None
    err_msg = str(err.get("message") if isinstance(err, dict) else "")
    if last_idle.get("outcome") != "failed":
        failures.append(f"idle outcome after third cut = {last_idle.get('outcome')!r}")
    if err_type != "output-limit":
        failures.append(f"idle error type after third cut = {err_type!r}")
    if "truncated" not in err_msg.lower():
        failures.append(f"idle error message unexpected: {err_msg!r}")
    execution_events = first.get("execution_events") or []
    event_failed = any("session.execution.failed" in line for line in execution_events)
    if not event_failed:
        failures.append(
            f"session.execution.failed event not observed on /api/event "
            f"(saw {execution_events})"
        )
    if first.get("cap_cutoffs") != 3:
        failures.append(
            f"_OpencodeRunStats.cap_cutoffs={first.get('cap_cutoffs')} (expected 3)"
        )
    if first.get("cap_cutoffs_nudged") != 0:
        failures.append(
            f"_OpencodeRunStats.cap_cutoffs_nudged={first.get('cap_cutoffs_nudged')} "
            "(expected 0)"
        )
    if first.get("provider_truncations") != 0:
        failures.append(
            f"provider_truncations={first.get('provider_truncations')} (expected 0)"
        )
    if first.get("exit_code") != 0 or first.get("killed_reason") is not None:
        failures.append(
            f"first drive exit_code={first.get('exit_code')} "
            f"killed_reason={first.get('killed_reason')!r} (expected 0/None)"
        )
    anomaly_terminals = [
        str(a.get("terminal")) for a in first.get("turn_anomalies", [])
    ]
    if anomaly_terminals != ["cap_cutoff"]:
        failures.append(f"turn_anomalies terminals = {anomaly_terminals}")
    grades = [e for e in timeline if e.get("event") == "grade"]
    part_grades = [e for e in timeline if e.get("event") == "part-a-grade"]
    if not grades:
        failures.append("no grade event in timeline (cap cut-off was not graded)")
    elif grades[0].get("verdict") != "FAIL":
        failures.append(f"grade verdict = {grades[0].get('verdict')!r} (expected FAIL)")
    if not part_grades:
        failures.append("no part-a-grade event recorded")
    outage_markers = [
        line
        for line in progress
        if "step=service-wait" in line
        or "status=observation_lost" in line
        or "observation_lost=1" in line
        or "step=transport-recovery" in line
    ]
    if outage_markers:
        failures.append(f"outage/void progress markers present: {outage_markers[:2]}")
    initial_drives = [d for d in drives if d.get("phase") == "initial-chunk-1"]
    each_drive_cuts = [d.get("cap_cutoffs") for d in initial_drives]
    if any(v != 3 for v in each_drive_cuts):
        failures.append(f"per-drive cap_cutoffs = {each_drive_cuts}")
    if any(d.get("exit_code") != 0 for d in initial_drives):
        failures.append(
            f"pre-grade drive exit codes = {[d.get('exit_code') for d in initial_drives]}"
        )
    if failures:
        return _result(row, "FAIL", "; ".join(failures))
    evidence = (
        "real 2.7.0 + real ChallengeRunner: first turn = 3 chat requests in ONE "
        "drive (requests 2/3 carry synthetic 'Your last response hit the output "
        "token limit ...'), 3 assistant messages finish=length output=32000, "
        f"session idle outcome=failed error.type={err_type!r} ({err_msg!r}), "
        f"session.execution.failed observed on /api/event={event_failed}; "
        f"_OpencodeRunStats.cap_cutoffs={first.get('cap_cutoffs')} "
        f"cap_cutoffs_nudged={first.get('cap_cutoffs_nudged')} "
        f"provider_truncations={first.get('provider_truncations')} "
        f"turn_anomalies={anomaly_terminals} exit_code={first.get('exit_code')}; "
        f"grader invoked verdict={grades[0].get('verdict') if grades else None} "
        "with no service-wait/observation-lost/outage markers; "
        f"{len(initial_drives)} unbuilt-handover initial-chunk-1 drives before grade, "
        f"per-drive cap_cutoffs={each_drive_cuts}."
    )
    return _result(row, "PASS", evidence)


# ── O8: background command taking ~20 s ─────────────────────────────────────


def row_o8() -> dict[str, Any]:
    row = "O8"
    try:
        model, timeline, markers, progress = run_capture("part-a-o8-background-20s")
    except Exception as exc:  # noqa: BLE001
        return _result(row, "FAIL", f"run_capture failed: {type(exc).__name__}: {exc}")
    failures: list[str] = []
    drives = [e for e in timeline if e.get("event") == "part-a-drive"]
    if not drives:
        return _result(row, "FAIL", f"no part-a-drive events in timeline: {timeline}")
    first = drives[0]
    grades = [e for e in timeline if e.get("event") == "part-a-grade"]
    reqs = model.requests(chat=True)
    if len(reqs) < 2:
        return _result(row, "FAIL", f"only {len(reqs)} chat requests recorded")
    wake = None
    for request in reqs:
        role, text = _last_message(request)
        if role == "user" and "<background-result" in text:
            wake = request
            wake_text = text
            break
    if wake is None:
        failures.append(
            "no wake request carrying a synthetic <background-result> message; "
            f"tails={[(_last_message(r)[0], _last_message(r)[1][:60]) for r in reqs]}"
        )
    else:
        if 'kind="shell"' not in wake_text or 'state="completed"' not in wake_text:
            failures.append("background-result wake is not a completed shell result")
        first_time = reqs[0].get("time") or 0.0
        wake_time = wake.get("time") or 0.0
        wake_finished = wake.get("finished_at") or 0.0
        delay = wake_time - first_time
        if delay < 19.0:
            failures.append(f"background wake arrived after only {delay:.2f}s (<19s)")
        if not wake_finished or wake_finished < wake_time:
            failures.append("background wake request has no completion time")
        if first.get("end_time", 0.0) < wake_finished:
            failures.append(
                f"drive ended at {first.get('end_time')} before wake request finished "
                f"at {wake_finished}"
            )
        if not grades or grades[0].get("time", 0.0) < first.get("end_time", 0.0):
            failures.append(
                f"grade at {grades[0].get('time') if grades else None} did not follow "
                f"drive end {first.get('end_time')}"
            )
    if first.get("phase") != "initial-chunk-1":
        failures.append(f"first drive phase = {first.get('phase')!r}")
    pre_grade_drives = [
        d
        for d in drives
        if not grades or d.get("end_time", 0.0) <= grades[0].get("time", 0.0)
    ]
    if len(pre_grade_drives) != 1:
        failures.append(
            f"{len(pre_grade_drives)} drives before the grade (expected 1, same turn)"
        )
    if any(m.get("label", "").startswith("phase-1-build-handover") for m in markers):
        failures.append(
            f"unexpected handover prompt markers: {[m.get('label') for m in markers]}"
        )
    rebusy = [
        line
        for line in progress
        if "step=turn-settle" in line and "status=re_busied" in line
    ]
    if not rebusy:
        failures.append("no turn-settle status=re_busied progress line")
    if first.get("exit_code") != 0 or first.get("killed_reason") is not None:
        failures.append(
            f"first drive exit_code={first.get('exit_code')} "
            f"killed_reason={first.get('killed_reason')!r}"
        )
    if first.get("turn_anomalies"):
        failures.append(
            f"first drive anomalies={[a.get('terminal') for a in first['turn_anomalies']]}"
        )
    idle_outcomes = [
        i.get("outcome")
        for i in first.get("transcript", {}).get("idles", [])
        if isinstance(i, dict)
    ]
    if "succeeded" not in idle_outcomes:
        failures.append(f"transcript idle outcomes = {idle_outcomes}")
    if not grades or grades[0].get("verdict") != "PASS":
        failures.append(
            f"grade verdict = {grades[0].get('verdict') if grades else None!r}"
        )
    if failures:
        return _result(row, "FAIL", "; ".join(failures))
    delay = (wake.get("time") or 0.0) - (reqs[0].get("time") or 0.0)
    evidence = (
        "real 2.7.0 + real ChallengeRunner: background shell (sleep 20) launched "
        f"at req#1, turn answered and settled, then wake req#{wake.get('seq')} at "
        f'+{delay:.2f}s carries synthetic <background-result kind="shell" '
        'state="completed">; progress step=turn-settle status=re_busied; '
        f"single drive {first.get('phase')} (no handover markers) ended at "
        f"+{first.get('end_time', 0.0) - (reqs[0].get('time') or 0.0):.2f}s after "
        f"wake finished, grade at +{(grades[0].get('time', 0.0) - (reqs[0].get('time') or 0.0)):.2f}s "
        "after that; exit_code=0 turns="
        f"{first.get('turns')} idle={idle_outcomes} verdict={grades[0].get('verdict')}; "
        "supporting unit test: "
        "tests/test_challenge_serve_drive.py::test_a_background_command_that_ends_re_waits_without_resending_the_prompt."
    )
    return _result(row, "PASS", evidence)


def main() -> int:
    rows = (row_o2, row_o3, row_o8)
    results = [fn() for fn in rows]
    for result in results:
        print(f"{result['row']}: {result['status']} - {result['evidence']}")
    return 0 if all(r["status"] != "FAIL" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Host capture rig for the challenge runner.

Runs the REAL ``ChallengeRunner`` against the REAL host ``opencode serve``
binary (launched by :mod:`tests.conformance.golden.serve`) with a scripted
pretend HTTP model, and records every request the model receives.

Only the Docker container layer and the grader are scripted:

* ``DockerCell`` / ``docker_available`` / ``worker_image_fingerprint`` /
  ``ServeClient`` (late-bound on the ``harness.adapters.challenge`` package) are
  pointed at a host stand-in (:class:`HostOpencodeCell`) that starts the real
  host serve process.
* ``runner._run_gate_report`` is a scripted verdict sequence (``PASS`` / ``FAIL``)
  because the real grader runs in a Docker image that is not available here.
* Every harness prompt sent through ``ServeClient.send_prompt`` is recorded with
  a semantic moment label (``phase-1-build``, ``phase-1-feedback-attempt-1``,
  ...) and the model request count before it was sent; :mod:`export` uses those
  markers to tag each recorded request with its moment.

Everything that produces model-facing text -- the runner's Python code and the
real opencode binary -- stays real.
"""

from __future__ import annotations

import importlib
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from tests.conformance.golden.serve import (
    MODEL,
    OpencodeServeProcess,
    build_opencode_config,
)
from tests.conformance.shared.pretend_model import PretendModel

__all__ = [
    "HostOpencodeCell",
    "ManualPatch",
    "RigState",
    "StopCapture",
    "build_opencode_config",
    "grader_fail_report",
    "grader_pass_report",
    "patch_seams",
    "run_capture",
    "scripted_grader",
]

# A real backend gate of phase 1 (engine), as the grader names it. The repair
# message resolves its human line from `task/backgammon/prompts/failures/G-02.md`.
_REAL_FAIL_CHECK = "[G02] REQ-PIP — pip count"

# The build-step header (`harness/prompt_pack.py` `_BUILD_HEADER`): the phase
# the build prompt asks for. Used to label a request `phase-{K}-build`.
_BUILD_HEADER_RE = re.compile(r"This build has \d+ phases\. You are in phase (\d+):")

# The recovery nudge files under `task/backgammon/prompts/nudges/`. A prompt
# whose text matches one exactly is the drive re-driving itself after a loop,
# cut-off, cap cut-off, stall or provider outage.
_RECOVERY_NUDGE_KEYS = ("loop", "cut-off", "cap-cutoff", "stall", "connection")


def _load_nudge_texts(task_dir: Path) -> dict[str, str]:
    """The exact nudge texts the runner sends, read from the challenge pack."""
    from harness.prompt_pack import PromptPack

    pack = PromptPack(task_dir / "prompts")
    names = (*_RECOVERY_NUDGE_KEYS, "unbuilt")
    return {name: pack.nudge(f"nudges/{name}.md") for name in names}


class StopCapture(Exception):
    """Raised by the drive wrapper once the capture has seen what it wants."""


@dataclass
class RigState:
    """Mutable state shared by the host cell, the serve factory and the seams."""

    pretend_base_url: str
    serve_root: Path
    serve_url: str = ""
    serve_process: OpencodeServeProcess | None = None
    pretend_model: Any = None
    worktree: Path | None = None
    runner: Any = None
    grader: Callable[..., dict[str, Any]] | None = None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    progress: list[str] = field(default_factory=list)
    # Each harness prompt (send_prompt call) is recorded with its moment label
    # and the model request count BEFORE it is sent. Export uses these to give
    # every recorded chat request the moment that preceded it.
    prompt_markers: list[dict[str, Any]] = field(default_factory=list)
    drive_context: dict[str, Any] = field(default_factory=dict)
    nudge_texts: dict[str, str] = field(default_factory=dict)
    handover_counts: dict[str, int] = field(default_factory=dict)
    # Per-scenario model_answers() scripting for `_wait_for_service`: a queue
    # of booleans (the last value repeats once the queue is down to one) or a
    # callable returning the answer (and allowed to raise StopCapture to end a
    # capture DURING the service wait, before the nudge is ever sent).
    model_answers: list[bool] | Callable[[], bool] | None = None
    # Called once when a scripted model_answers() first returns True (the
    # service came back), e.g. to swap the pretend model's script so the nudge
    # turn gets a real answer after the outage step.
    on_service_back: Callable[[], None] | None = None
    # Pid files written by a scripted long-running tool command; every live
    # PID named here is reaped after the capture so no `sleep` outlives a run.
    pid_files: list[Path] = field(default_factory=list)

    def _current_request_count(self) -> int:
        model = self.pretend_model
        if model is None:
            return 0
        return int(model.request_count())

    def _label_prompt(self, prompt: str) -> str:
        """The stable semantic moment label for one harness prompt."""
        ctx = self.drive_context or {}
        phase = str(ctx.get("phase") or "")
        phase_index = ctx.get("phase_index")
        k = phase_index if isinstance(phase_index, int) else 1
        stripped = prompt.strip()

        for kind in _RECOVERY_NUDGE_KEYS:
            text = self.nudge_texts.get(kind)
            if text and stripped == text.strip():
                return f"recovery-{kind}"

        unbuilt = self.nudge_texts.get("unbuilt")
        if unbuilt and stripped.startswith(unbuilt.strip()):
            key = phase or "build"
            count = self.handover_counts.get(key, 0) + 1
            self.handover_counts[key] = count
            return f"phase-{k}-build-handover-{count}"

        if phase.startswith("feedback-"):
            attempt = phase.split("-", 1)[1]
            return f"phase-{k}-feedback-attempt-{attempt}"

        match = _BUILD_HEADER_RE.search(prompt)
        if match:
            return f"phase-{match.group(1)}-build"

        if phase.startswith("initial-chunk-"):
            return f"phase-{k}-build"
        if phase:
            return f"phase-{k}-{phase}"
        return "unlabeled"

    def record_prompt_marker(self, prompt: str) -> None:
        """Record one harness prompt BEFORE it is posted to the serve."""
        label = self._label_prompt(prompt)
        head = prompt.strip().splitlines()[0][:100] if prompt.strip() else ""
        self.prompt_markers.append(
            {
                "label": label,
                "after_seq": self._current_request_count(),
                "time": time.time(),
                "prompt_head": head,
            }
        )

    def record_compaction_marker(self) -> None:
        """Record a compaction moment marker before opencode is asked to compact."""
        ctx = self.drive_context or {}
        phase = str(ctx.get("phase") or "unknown")
        self.prompt_markers.append(
            {
                "label": f"compact-{phase}",
                "after_seq": self._current_request_count(),
                "time": time.time(),
                "prompt_head": "compaction",
            }
        )


class HostOpencodeCell:
    """Host stand-in for ``DockerCell``: same surface the runner/serve uses.

    The runner enters this as a context manager, calls ``start_serve()`` to
    launch the real host ``opencode serve``, then drives the serve client against
    ``state.serve_url``. ``__exit__`` stops the serve process.
    """

    state: RigState | None = None

    def __init__(
        self,
        config: Any,
        *,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        if HostOpencodeCell.state is None:
            raise RuntimeError(
                "HostOpencodeCell has no rig state; call patch_seams() first"
            )
        self.config = config
        self.container_name = getattr(config, "container_name", "")
        self.container_id: str | None = "host-opencode-serve"
        self.serve_pid: int | None = None
        self._progress_cb = progress
        self._serve: OpencodeServeProcess | None = None

    def __enter__(self) -> Self:
        worktree = Path(self.config.worktree).expanduser().resolve()
        worktree.mkdir(parents=True, exist_ok=True)
        state = HostOpencodeCell.state
        if state is not None:
            state.worktree = worktree
        if getattr(self.config, "session_db_host_path", None) is not None:
            Path(self.config.session_db_host_path).mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        self.stop_serve()
        return False

    def start_serve(self) -> None:
        if self._serve is not None:
            return
        state = HostOpencodeCell.state
        assert state is not None
        serve = OpencodeServeProcess(state.serve_root, state.pretend_base_url)
        serve.start()
        self._serve = serve
        self.serve_pid = serve.proc.pid if serve.proc is not None else None
        state.serve_process = serve
        state.serve_url = serve.serve_url

    def stop_serve(self) -> None:
        serve = self._serve
        self._serve = None
        self.serve_pid = None
        if serve is not None:
            serve.stop()
        state = HostOpencodeCell.state
        if state is not None and state.serve_process is serve:
            state.serve_process = None

    def exec_argv(self, inner_argv: list[str]) -> list[str]:
        return list(inner_argv)

    def serve_password(self) -> str:
        """The per-serve Basic-auth password (runner calls this after start_serve)."""
        serve = self._serve
        if serve is None:
            raise RuntimeError("host serve is not running; start_serve() first")
        return serve.password

    def worker_state(self) -> dict[str, Any]:
        return {"running": True, "exit_code": None, "detail": "host-serve"}

    def model_answers(self) -> bool:
        state = HostOpencodeCell.state
        answers = state.model_answers if state is not None else None
        if answers is None:
            return True
        if callable(answers):
            result = bool(answers())
        elif answers:
            # Keep the last entry sticky so a queued [False, True] answers
            # True forever once the service is back.
            result = bool(answers.pop(0) if len(answers) > 1 else answers[0])
        else:
            result = True
        if result and state is not None and state.on_service_back is not None:
            callback = state.on_service_back
            state.on_service_back = None
            callback()
        return result

    def kill_worker_processes(self) -> None:
        # No container processes to reap on the host; the per-attempt kill hook
        # is a no-op so the persistent host serve survives.
        return


class ManualPatch:
    """Minimal monkeypatch stand-in for a plain-script caller."""

    def __init__(self) -> None:
        self._undo: list[tuple[Any, str, Any, bool]] = []

    def setattr(self, target: Any, name: str, value: Any) -> None:
        sentinel = object()
        old = getattr(target, name, sentinel)
        self._undo.append((target, name, old, old is not sentinel))
        setattr(target, name, value)

    def undo(self) -> None:
        while self._undo:
            target, name, old, existed = self._undo.pop()
            if existed:
                setattr(target, name, old)
            else:
                try:
                    delattr(target, name)
                except AttributeError:
                    pass


def grader_pass_report() -> dict[str, Any]:
    """A clean PASS report in the shape the runner consumes."""
    return {
        "verdict": "PASS",
        "conformed": True,
        "problems": [],
        "failed_gates": [],
        "gate_results": None,
        "gate_totals": None,
        "n_problems": 0,
        "gradable": True,
    }


def grader_fail_report(check: str = _REAL_FAIL_CHECK) -> dict[str, Any]:
    """A FAIL report naming one real gate (proven shape: tests/test_pause_after_grade)."""
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [{"check": check}],
        "failed_gates": [check],
        "gate_results": None,
        "gate_totals": None,
        "n_problems": 1,
        "gradable": True,
    }


def _report_for_verdict(verdict: str) -> dict[str, Any]:
    normalized = verdict.strip().upper()
    if normalized == "PASS":
        return grader_pass_report()
    if normalized == "FAIL":
        return grader_fail_report()
    raise ValueError(f"unknown scripted verdict {verdict!r}; expected PASS or FAIL")


def scripted_grader(
    state: RigState | None = None,
    *,
    verdicts: Sequence[Any] | None = None,
) -> Callable[..., dict[str, Any]]:
    """Return a callable ``(**kwargs) -> dict`` that plays a sequence of verdicts.

    Each item is consumed per ``_run_gate_report`` call: ``"PASS"``/``"FAIL"``,
    a full report dict, or a callable taking the grade kwargs and returning a
    report. An unscripted grade raises (the loop may not grade more times than
    the scenario expected).
    """
    queue: list[Any] = list(verdicts) if verdicts is not None else ["PASS"]
    calls = 0

    def _grade(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if not queue:
            raise AssertionError(
                f"unexpected grade call #{calls} checks={kwargs.get('checks')}"
            )
        item = queue.pop(0)
        if callable(item):
            report = item(kwargs)
        elif isinstance(item, str):
            report = _report_for_verdict(item)
        elif isinstance(item, dict):
            report = dict(item)
        else:
            raise TypeError(f"unsupported scripted verdict {item!r}")
        if state is not None:
            state.timeline.append(
                {
                    "event": "grade",
                    "attempt": kwargs.get("attempt"),
                    "layer": kwargs.get("layer"),
                    "checks": list(kwargs.get("checks") or ()),
                    "verdict": report.get("verdict"),
                    "failed_gates": list(report.get("failed_gates") or ()),
                }
            )
        return dict(report)

    return _grade


def patch_seams(monkeypatch: Any, rig_state: RigState) -> None:
    """Patch the Docker/grader seams so the real runner runs on the host.

    The runner and bootstrap late-bind these names on the
    ``harness.adapters.challenge`` package, so they are patched there.
    """
    challenge_mod = importlib.import_module("harness.adapters.challenge")
    runner_mod = importlib.import_module("harness.adapters.challenge.runner")
    cell_isolation_mod = importlib.import_module("harness.cell_isolation")
    from harness.adapters.docker_worker import (
        DockerCellConfig as RealDockerCellConfig,
    )
    from harness.adapters.docker_worker import (
        ImageFingerprint,
    )
    from harness.serve_client import ServeClient as RealServeClient

    HostOpencodeCell.state = rig_state

    monkeypatch.setattr(challenge_mod, "docker_available", lambda: (True, "ok"))
    monkeypatch.setattr(
        challenge_mod,
        "worker_image_fingerprint",
        lambda *args, **kwargs: ImageFingerprint(
            image_id="sha256:host-capture-worker", created="host-capture"
        ),
    )
    monkeypatch.setattr(challenge_mod, "DockerCellConfig", RealDockerCellConfig)
    # A type (not a lambda): the runner checks ``isinstance(managed_cell, DockerCell)``.
    monkeypatch.setattr(challenge_mod, "DockerCell", HostOpencodeCell)

    def _serve_client_factory(base_url: str, **kwargs: Any) -> Any:
        # The runner passes its configured host port and its cell's serve
        # password; the real host serve listens on the free port
        # OpencodeServeProcess chose. Keep the cell's password (they match);
        # fall back to the serve process if a caller passed none.
        serve_process = rig_state.serve_process
        password = kwargs.get("password")
        if password is None and serve_process is not None:
            password = serve_process.password
        if password is not None:
            kwargs["password"] = password
        client = RealServeClient(rig_state.serve_url, **kwargs)
        real_send_prompt = client.send_prompt

        def _recording_send_prompt(session_id: str, prompt: str) -> None:
            rig_state.record_prompt_marker(prompt)
            real_send_prompt(session_id, prompt)

        client.send_prompt = _recording_send_prompt  # type: ignore[method-assign]
        return client

    monkeypatch.setattr(challenge_mod, "ServeClient", _serve_client_factory)

    # A compaction (any scenario with compact_line set) records a moment marker
    # before the harness asks opencode to summarize. The phase label comes from
    # the drive context (`compact-initial-chunk-2`, `compact-feedback-1`).
    from harness.adapters.opencode_harness import OpencodeHarness

    real_compact = OpencodeHarness.compact

    def _recording_compact(self: Any, session: str) -> Any:
        rig_state.record_compaction_marker()
        return real_compact(self, session)

    monkeypatch.setattr(OpencodeHarness, "compact", _recording_compact)

    real_run = subprocess.run

    def _run(args: Any, *pargs: Any, **kwargs: Any) -> Any:
        cmd = args if isinstance(args, (list, tuple)) else kwargs.get("args")
        if isinstance(cmd, (list, tuple)) and list(cmd[:3]) == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")
        return real_run(args, *pargs, **kwargs)

    # runner.py calls the shared ``subprocess`` module singleton; patch its run.
    monkeypatch.setattr(challenge_mod.subprocess, "run", _run)

    def _no_residue(*, container_name: str) -> None:
        return None

    monkeypatch.setattr(cell_isolation_mod, "assert_no_docker_residue", _no_residue)
    monkeypatch.setattr(runner_mod, "assert_no_docker_residue", _no_residue)

    runner = rig_state.runner
    if runner is not None:
        grader = rig_state.grader or scripted_grader(rig_state)
        rig_state.grader = grader
        monkeypatch.setattr(runner, "_assert_grader_image_current_once", lambda: None)
        monkeypatch.setattr(runner, "_run_gate_report", grader)


def _install_drive_wrapper(
    monkeypatch: Any,
    runner: Any,
    state: RigState,
    *,
    stop_after_drive: str | None,
) -> None:
    """Wrap the real drive to record the drive context and stop on request.

    Every drive records its current ``phase``, ``phase_index`` and ``attempt``
    on ``state.drive_context`` so the ``send_prompt`` wrapper can label each
    prompt's moment.

    Default (``stop_after_drive=None``): the phase-1 build drive(s) and any
    feedback/repair drives run for real; the first drive of a LATER build phase
    (``initial-chunk-2`` after phase 1 passed its grade) raises
    :class:`_StopCapture` before sending anything.

    ``stop_after_drive=<phase>``: stop right after the first drive with that
    phase name returns from the real drive (e.g. ``feedback-2`` to stop after
    the second repair round).
    """
    real_drive = runner._run_opencode_serve

    def _drive(**kwargs: Any) -> Any:
        phase = str(kwargs.get("phase") or "")
        phase_label = kwargs.get("phase_label") or {}
        prev_context = state.drive_context
        state.drive_context = {
            "phase": phase,
            "phase_index": phase_label.get("phase_index"),
            "attempt": kwargs.get("attempt"),
        }
        state.timeline.append(
            {
                "event": "drive-start",
                "phase": phase,
                "phase_index": phase_label.get("phase_index"),
            }
        )
        try:
            if (
                stop_after_drive is None
                and phase.startswith("initial-chunk-")
                and phase != "initial-chunk-1"
            ):
                raise StopCapture(phase)
            result = real_drive(**kwargs)
        finally:
            state.drive_context = prev_context
        state.timeline.append({"event": "drive-end", "phase": phase})
        if stop_after_drive is not None and phase == stop_after_drive:
            raise StopCapture(phase)
        return result

    monkeypatch.setattr(runner, "_run_opencode_serve", _drive)


def run_capture(
    scenario: str = "phase-pass-at-once",
    *,
    stop_after_drive: str | None = None,
) -> tuple[
    PretendModel,
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
]:
    """Run one capture scenario and return ``(model, timeline, prompt_markers, progress)``.

    The returned model still holds ``.requests`` -- the recording of every
    request it received. ``prompt_markers`` are the harness prompts in order,
    each with its moment label and the model request count before it was sent.
    ``progress`` is the runner's progress lines emitted during the run.
    """
    from tests.conformance.golden.scenarios import scenario_spec

    spec = scenario_spec(scenario)
    effective_stop = (
        stop_after_drive if stop_after_drive is not None else spec.stop_after_drive
    )
    repo_root = Path(__file__).resolve().parents[3]
    task_dir = repo_root / "task" / "backgammon"

    saved_env = {
        name: os.environ.get(name)
        for name in (
            "BENCH_CONTROL_PROXY_URL",
            "BENCH_PROXY_PURPOSE",
            *spec.env,
        )
    }
    for name, value in spec.env.items():
        os.environ[name] = value
    from harness.adapters.challenge import ChallengeRunner, ServeTransportError
    from harness.model_catalog import worker_model_registry

    pretend_model = PretendModel().start()

    patcher = ManualPatch()
    tmp_handle = tempfile.TemporaryDirectory(prefix="golden-capture-")
    tmp_root = Path(tmp_handle.name)
    state: RigState | None = None
    try:
        os.environ["BENCH_CONTROL_PROXY_URL"] = pretend_model.base_url
        os.environ["BENCH_PROXY_PURPOSE"] = "pretend"
        if hasattr(worker_model_registry, "cache_clear"):
            worker_model_registry.cache_clear()

        runner = ChallengeRunner(
            task_dir=task_dir,
            work_root=tmp_root / "work-root",
            model=MODEL,
            variant="a",
            compact_line=spec.compact_line,
            proxy_base_url=pretend_model.base_url,
            progress=None,
        )
        state = RigState(
            pretend_base_url=pretend_model.base_url,
            serve_root=tmp_root / "serve",
            pretend_model=pretend_model,
            runner=runner,
            nudge_texts=_load_nudge_texts(task_dir),
        )
        pretend_model.set_script(spec.script_builder(state))
        state.grader = scripted_grader(state, verdicts=spec.verdicts)
        runner._progress_cb = state.progress.append

        patch_seams(patcher, state)
        if spec.rig_patches is not None:
            spec.rig_patches(patcher, state)
        _install_drive_wrapper(patcher, runner, state, stop_after_drive=effective_stop)

        run_dir = tmp_root / "run-dir"
        try:
            runner.run_cell("capture-pass", run_dir, task_id="backgammon")
        except ServeTransportError as exc:
            if not isinstance(exc.__cause__, StopCapture):
                raise
        except StopCapture:
            pass
        state.timeline.append(
            {
                "event": "captured",
                "requests": pretend_model.request_count(chat=True),
            }
        )
        return pretend_model, state.timeline, state.prompt_markers, state.progress
    finally:
        try:
            if state is not None and state.serve_process is not None:
                state.serve_process.stop()
        finally:
            try:
                if state is not None:
                    _reap_pid_files(state.pid_files)
            finally:
                patcher.undo()
                pretend_model.stop()
                for name, old in saved_env.items():
                    if old is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = old
                if hasattr(worker_model_registry, "cache_clear"):
                    worker_model_registry.cache_clear()
                tmp_handle.cleanup()


def _reap_pid_files(pid_files: Sequence[Path]) -> None:
    """Kill any process a scripted long-running tool command left behind."""
    for pid_file in pid_files:
        try:
            raw = Path(pid_file).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        try:
            pid = int(raw.split()[0])
        except (ValueError, IndexError):
            continue
        if pid <= 0:
            continue
        for sig, wait_s in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 0.0)):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                break
            except OSError:
                break
            if wait_s:
                time.sleep(wait_s)

"""``every-idle``: the harness compacts once at the END of every feedback drive.

The named mode sits on top of ``after-build`` (the build boundary still
compacts — serve.py gates on ``self.compact != "off"``); what it adds is a
LOOP-level hook in ``_run_cell_impl``: after a troubleshooting drive returns and
its terminal checks pass, before the loop grades again,
``_compact_after_drive`` fires one ``summarize`` so the next round's problems
land in the compacted session.

Three contracts are pinned here, all through the real loop on hermetic fakes:

  (a) one harness compaction per feedback round — three failing grades then a
      pass is three drive-end compactions, all ``auto=False`` with the run's own
      provider/model;
  (b) a drive-end compaction NEVER trips the two-compactions rule: it runs
      BELOW the next grade's watermark, so ``compactions_since_grade`` (the
      in-drive count) never sees it and the cell does not end on
      ``compactions_before_grade``;
  (c) an abnormally-ended drive (``compactions_since_grade >= 2`` or a context
      that could not compact) hits a terminal ``break`` BEFORE the hook, so no
      drive-end compaction is attempted on a cell-terminal round.

Template: ``tests/test_pause_after_grade.py``'s ``_patch_fake_docker`` — a
hermetic ``ServeClient`` plus a scripted gate and a stubbed drive.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

import harness.adapters.challenge as challenge_mod
import harness.adapters.challenge.runner as runner_mod
from harness.adapters.challenge import ChallengeRunner, _OpencodeRunStats
from harness.adapters.docker_worker import ImageFingerprint
from tests._serve_drive_fakes import _one_layer_phase, _pack_factory

TASK_DIR = (Path(__file__).resolve().parents[1] / "task" / "backgammon").resolve()

PROVIDER = "local-llm-proxy"
MODEL = "qwen3.6-35b-a3b-bench"
SESSION_ID = "ses-ei"

REAL_CHECK = "[G02] REQ-PIP — pip count"


def _make_runner(tmp_path: Path) -> ChallengeRunner:
    # The shared fake's own model slug, so the summarize provider/model asserted
    # below is the run's real pair and not a test-only invention.
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model=f"{PROVIDER}/{MODEL}",
        completion_grace_s=2,
        compact="every-idle",
    )


def _stats(
    *,
    session_id: str = SESSION_ID,
    exit_code: int | None = 0,
    cost_usd: float = 0.0,
    killed_reason: str | None = None,
    compactions_since_grade: int = 0,
    context_exhausted: bool = False,
    context_peak_tokens: int | None = None,
    **kwargs: Any,
) -> _OpencodeRunStats:
    return _OpencodeRunStats(
        input_tokens=10,
        output_tokens=20,
        reasoning_tokens=5,
        turns=1,
        session_id=session_id,
        exit_code=exit_code,
        cost_usd=cost_usd,
        killed_reason=killed_reason,
        compactions_since_grade=compactions_since_grade,
        context_exhausted=context_exhausted,
        context_peak_tokens=context_peak_tokens,
        **kwargs,
    )


def _patch_fake_docker(monkeypatch: pytest.MonkeyPatch) -> type:
    """Fake docker + a hermetic serve client that RECORDS its compactions.

    The client class is returned so a test can reach the instance the runner
    constructed itself at cell open — that instance is where the harness's
    ``summarize`` writes land. ``summarize`` also appends the
    finished-compaction transcript row a real POST leaves behind, so
    ``completed_compactions_since`` can prove the write landed.
    """

    class _FakeDockerCellConfig:
        def __init__(
            self,
            *,
            worktree: Path,
            variant: str,
            container_name: str,
            output_token_max: int | None = None,
        ) -> None:
            self.worktree = worktree
            self.variant = variant
            self.container_name = container_name
            self.output_token_max = output_token_max

    class _FakeDockerCell:
        def __init__(self, config: _FakeDockerCellConfig, progress: Any) -> None:
            self.config = config
            self.progress = progress
            self.container_name = config.container_name

        def __enter__(self) -> "_FakeDockerCell":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            return False

        def start_serve(self) -> None:
            pass

        def kill_worker_processes(self) -> None:
            pass

    monkeypatch.setattr(challenge_mod, "DockerCellConfig", _FakeDockerCellConfig)
    monkeypatch.setattr(challenge_mod, "DockerCell", _FakeDockerCell)
    monkeypatch.setattr(challenge_mod, "docker_available", lambda: (True, "ok"))
    monkeypatch.setattr(
        challenge_mod,
        "worker_image_fingerprint",
        lambda: ImageFingerprint(
            image_id="sha256:fake-test-worker", created="2026-07-31T01:25:11Z"
        ),
    )
    real_run = challenge_mod.subprocess.run

    def _run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, list) and cmd and cmd[0] == "docker":
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="No such container"
            )
        return real_run(*args, **kwargs)

    monkeypatch.setattr(challenge_mod.subprocess, "run", _run)

    class _RecordingServeClient:
        instances: list["_RecordingServeClient"] = []

        def __init__(self, base_url: str, **kwargs: Any) -> None:
            self.base_url = base_url
            # (session_id, provider_id, model_id, auto) per harness write.
            self.summarize_calls: list[tuple[str, str, str, bool]] = []
            self._messages: list[dict[str, Any]] = []
            type(self).instances.append(self)

        def create_session(self, title: str | None = None) -> str:
            return SESSION_ID

        def get_messages(self, session_id: str) -> list[dict[str, Any]]:
            return list(self._messages)

        def completed_compactions_since(self, session_id: str, watermark: int) -> int:
            """The real predicate's shape: assistant + summary + finish."""
            found = 0
            for msg in self._messages[watermark:]:
                info = msg.get("info") if isinstance(msg, dict) else None
                if not isinstance(info, dict) or info.get("role") != "assistant":
                    continue
                if info.get("summary") is not True:
                    continue
                if not isinstance(info.get("finish"), str) or not info.get("finish"):
                    continue
                found += 1
            return found

        def summarize(
            self,
            session_id: str,
            *,
            provider_id: str,
            model_id: str,
            auto: bool = False,
        ) -> None:
            self.summarize_calls.append((session_id, provider_id, model_id, auto))
            self._messages.append(
                {
                    "info": {"role": "assistant", "summary": True, "finish": "stop"},
                    "parts": [],
                }
            )

    _RecordingServeClient.instances = []
    monkeypatch.setattr(challenge_mod, "ServeClient", _RecordingServeClient)
    return _RecordingServeClient


def _gate_sequence(fail_count: int):
    """A gate that FAILs ``fail_count`` times, then PASSes (observed, no cap)."""
    calls = {"count": 0}

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        calls["count"] += 1
        if calls["count"] > fail_count:
            return {
                "verdict": "PASS",
                "conformed": True,
                "problems": [],
                "failed_gates": [],
            }
        return {
            "verdict": "FAIL",
            "conformed": True,
            "problems": [{"check": REAL_CHECK}],
            "failed_gates": [REAL_CHECK],
        }

    return _fake_gate


def _drive_cell(
    runner: ChallengeRunner,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_grades: int,
    feedback_stats: Any = None,
) -> list[str]:
    """Wire a one-phase plan, a scripted gate and a stubbed drive; run the cell.

    ``feedback_stats(attempt)`` (optional) scripts a per-round drive result —
    the abnormal endings of (c). A BUILD drive always returns a clean stats, so
    the plan gets as far as the repair loop.
    """
    monkeypatch.setattr(runner_mod, "PromptPack", _pack_factory(_one_layer_phase()))
    monkeypatch.setattr(runner, "_run_gate_report", _gate_sequence(fail_grades))
    lines: list[str] = []
    runner._progress = lines.append  # type: ignore[method-assign]

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        phase = str(kwargs.get("phase") or "")
        if phase.startswith("feedback-") and feedback_stats is not None:
            attempt = int(phase.rsplit("-", 1)[-1])
            return feedback_stats(attempt)
        return _stats(session_id=SESSION_ID, exit_code=0, cost_usd=0.0)

    monkeypatch.setattr(runner, "_run_opencode_serve", _fake_opencode)
    return lines


def _drive_compaction_lines(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if "step=self-compact" in line and "phase=feedback-" in line
    ]


def _build_compaction_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if "step=self-compact" in line and "chunk=" in line]


# ── (a) ONE PER FEEDBACK ROUND ──────────────────────────────────────────────


def test_one_compaction_per_feedback_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three failing grades then a pass is three drive-end compactions.

    ``every-idle`` ALSO keeps the build boundary (the mode sits on top of
    ``after-build``), so the one-phase plan's single build chunk summarizes once
    too: four writes in total, three of them the drive-end hook (one per
    feedback round), every one ``auto=False`` with the run's own provider and
    model and the cell's session.
    """
    runner = _make_runner(tmp_path)
    serve_cls = _patch_fake_docker(monkeypatch)
    lines = _drive_cell(runner, monkeypatch, fail_grades=3)

    result = runner._run_cell_impl(
        run_label="every-idle-per-round",
        run_dir=tmp_path / "run-ei-a",
        task_id="backgammon",
    )

    client = serve_cls.instances[-1]
    assert result.verdict == "PASS"
    assert _drive_compaction_lines(lines) == [
        f"PROGRESS run_label=every-idle-per-round step=self-compact "
        f"phase=feedback-{attempt} status=compacted compactions=1"
        for attempt in (1, 2, 3)
    ], "exactly one drive-end compaction per feedback round, in attempt order"
    assert len(_build_compaction_lines(lines)) == 1, (
        "every-idle keeps the build boundary: the one-phase plan's single chunk"
    )
    assert client.summarize_calls == [(SESSION_ID, PROVIDER, MODEL, False)] * 4, (
        "one build write + one per feedback round, always auto=False"
    )
    assert client.completed_compactions_since(SESSION_ID, 0) == 4, (
        "every write landed as a finished compaction"
    )


# ── (b) A DRIVE-END COMPACTION IS INVISIBLE TO THE TWO-COMPACTIONS RULE ─────


def test_a_drive_end_compaction_never_trips_the_two_compactions_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two failing rounds under ``every-idle`` still end PASS, never
    ``compactions_before_grade``.

    The rule counts COMPACTIONS SINCE THE LAST GRADE, and the drive-end
    compaction runs after that grade's watermark was captured — so it sits below
    the next grade's watermark and can never be the second one. Proven on the
    transcript as well: the writes DID land, and the cell still passed.
    """
    runner = _make_runner(tmp_path)
    serve_cls = _patch_fake_docker(monkeypatch)
    lines = _drive_cell(runner, monkeypatch, fail_grades=2)

    result = runner._run_cell_impl(
        run_label="every-idle-no-trip",
        run_dir=tmp_path / "run-ei-b",
        task_id="backgammon",
    )

    client = serve_cls.instances[-1]
    assert result.verdict == "PASS"
    assert result.termination_reason != "compactions_before_grade", (
        "a harness drive-end compaction is not a stuck round"
    )
    assert result.attempts_to_green != "COMPACTIONS_BEFORE_GRADE"
    assert len(_drive_compaction_lines(lines)) == 2, (
        "two failing rounds, two drive-end compactions — enough to trip a rule "
        "that counted them"
    )
    assert client.completed_compactions_since(SESSION_ID, 0) == 3, (
        "1 build + 2 drive-end writes all landed on the transcript"
    )


# ── (c) AN ABNORMALLY-ENDED DRIVE SKIPS THE HOOK ────────────────────────────


def test_a_two_compactions_abort_skips_the_drive_end_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The in-drive count ends the cell BEFORE the hook can run.

    A feedback drive that reports ``compactions_since_grade >= 2`` maps to the
    ``compactions_before_grade`` terminal inside the loop's terminal checks, and
    those ``break`` before the ``every-idle`` block — so the round summarizes
    nothing, and the only write in the cell is the build's own.
    """
    runner = _make_runner(tmp_path)
    serve_cls = _patch_fake_docker(monkeypatch)
    lines = _drive_cell(
        runner,
        monkeypatch,
        fail_grades=1,
        feedback_stats=lambda attempt: _stats(
            session_id=SESSION_ID, exit_code=0, compactions_since_grade=2
        ),
    )

    result = runner._run_cell_impl(
        run_label="every-idle-abort",
        run_dir=tmp_path / "run-ei-c1",
        task_id="backgammon",
    )

    client = serve_cls.instances[-1]
    assert result.termination_reason == "compactions_before_grade"
    assert result.attempts_to_green == "COMPACTIONS_BEFORE_GRADE"
    assert _drive_compaction_lines(lines) == [], (
        "the terminal break precedes the every-idle hook"
    )
    assert client.summarize_calls == [(SESSION_ID, PROVIDER, MODEL, False)], (
        "only the build boundary summarized; the aborted feedback round did not"
    )


def test_a_context_exhausted_drive_skips_the_drive_end_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A context too large to compact cannot be compacted at the drive end.

    ``context_exhausted`` is the other terminal that ``break``s before the
    ``every-idle`` block, so this round summarizes nothing either.
    """
    runner = _make_runner(tmp_path)
    serve_cls = _patch_fake_docker(monkeypatch)
    lines = _drive_cell(
        runner,
        monkeypatch,
        fail_grades=1,
        feedback_stats=lambda attempt: _stats(
            session_id=SESSION_ID, exit_code=0, context_exhausted=True
        ),
    )

    result = runner._run_cell_impl(
        run_label="every-idle-exhausted",
        run_dir=tmp_path / "run-ei-c2",
        task_id="backgammon",
    )

    client = serve_cls.instances[-1]
    assert result.termination_reason == "context_exhausted"
    assert _drive_compaction_lines(lines) == []
    assert client.summarize_calls == [(SESSION_ID, PROVIDER, MODEL, False)]

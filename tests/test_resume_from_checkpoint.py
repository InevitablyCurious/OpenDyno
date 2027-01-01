"""RESUME FROM A CHECK-POINT — the dev loop's step 6 (the operator, 2026-11-11).

After a grader fix the run continues from the check-point where the wrong grade
was given, never from zero. What these tests state:

  (a) seeding makes the worktree EXACTLY the captured tree: a scaffold file the
      model deleted stays deleted, the cell's own AGENTS.md is kept, and a
      directory that is not a check-point is refused;
  (b) a check-point records the build phase and layer it was graded at;
  (c) a resumed cell builds nothing up to its check-point's phase, starts that
      phase at its GRADE, re-hands the phase header + whole spec in the first
      message (a fresh session), marks those phases "seeded", and says it is
      not a measurement (resume.json);
  (d) a resume is refused without the operator pause, and on a phase that
      contradicts the check-point.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge import ChallengeRunner, _OpencodeRunStats
from harness.adapters.challenge.runner import opendyno_run_name
from harness.checkpoint import (
    CheckpointSeedError,
    record_checkpoint,
    seed_worktree_from_checkpoint,
)
from harness.prompt_pack import PromptPack
from harness.setup import SetupInUse
from tests.test_challenge_cell_loop import TASK_DIR, _patch_fake_docker, _stats
from tests.test_layered_sequence import _L1_PROBLEM, _PASS, L1_CHECK, _roster


def _checkpoint(
    root: Path,
    files: dict[str, str],
    *,
    fingerprint: str | None = "opencode@2.7.0",
    **meta: Any,
) -> Path:
    if fingerprint is not None:
        (root / "fingerprint.json").write_text(
            json.dumps({"values": {"harness": fingerprint}}), encoding="utf-8"
        )
    cp = root / "checkpoints" / "cp-03"
    for rel, text in files.items():
        (cp / "tree" / rel).parent.mkdir(parents=True, exist_ok=True)
        (cp / "tree" / rel).write_text(text, encoding="utf-8")
    (cp / "cp.json").write_text(
        json.dumps({"attempt": 3, "phase": "feedback-2", "state_hash": "h3", **meta}),
        encoding="utf-8",
    )
    return cp


# ── (a) SEEDING ──────────────────────────────────────────────────────────────


def test_seeding_reproduces_the_captured_tree_exactly(tmp_path: Path) -> None:
    cp = _checkpoint(tmp_path, {"a.txt": "model's a", "sub/b.txt": "model's b"})
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / "AGENTS.md").write_text("harness", encoding="utf-8")
    (worktree / "a.txt").write_text("scaffold a", encoding="utf-8")
    (worktree / "deleted-by-model.txt").write_text("scaffold", encoding="utf-8")

    meta = seed_worktree_from_checkpoint(worktree=worktree, cp_dir=cp)

    assert (worktree / "a.txt").read_text(encoding="utf-8") == "model's a"
    assert (worktree / "sub" / "b.txt").read_text(encoding="utf-8") == "model's b"
    # The model deleted it before the check-point: it must stay deleted.
    assert not (worktree / "deleted-by-model.txt").exists()
    # The harness's own file is the cell's, never the check-point's.
    assert (worktree / "AGENTS.md").read_text(encoding="utf-8") == "harness"
    assert meta["attempt"] == 3 and meta["dir"] == str(cp.resolve())


def test_a_directory_that_is_not_a_checkpoint_is_refused(tmp_path: Path) -> None:
    (tmp_path / "not-a-cp").mkdir()
    with pytest.raises(CheckpointSeedError):
        seed_worktree_from_checkpoint(worktree=tmp_path, cp_dir=tmp_path / "not-a-cp")


# ── (b) RECORDING ────────────────────────────────────────────────────────────


def test_a_checkpoint_records_its_build_phase_and_layer(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "x.txt").write_text("x", encoding="utf-8")
    entry = record_checkpoint(
        run_dir=tmp_path,
        worktree=worktree,
        attempt=1,
        phase="initial",
        state_hash="abc",
        run_id="r",
        build_phase=4,
        layer=1,
    )
    assert entry is not None
    assert (entry["build_phase"], entry["layer"]) == (4, 1)
    cp_json = json.loads((tmp_path / "checkpoints" / "cp-01" / "cp.json").read_text())
    assert (cp_json["build_phase"], cp_json["layer"]) == (4, 1)


# ── (c)/(d) THE RESUMED CELL ─────────────────────────────────────────────────


def _resumed_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cp: Path,
    **kw: Any,
) -> ChallengeRunner:
    _patch_fake_docker(monkeypatch)
    runner = ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model="local-llm-proxy/qwen3.6-35b-a3b-bench",
        pause_after_grade=True,
        resume_checkpoint=cp,
        **kw,
    )
    runner.gate_roster_path = _roster(tmp_path)
    return runner


def _scaffold_checkpoint(tmp_path: Path, **meta: Any) -> Path:
    """A check-point whose tree is the real scaffold plus one file of the
    model's, so nothing the cell reads is missing."""
    cp = _checkpoint(tmp_path, {"MODEL_WROTE_THIS.txt": "layer 1 work"}, **meta)
    shutil.copytree(TASK_DIR / "scaffold", cp / "tree", dirs_exist_ok=True)
    return cp


def test_a_resumed_cell_starts_at_its_checkpoints_grade(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Resume at phase 4 (board and side panel, layer: null): phases 1-4 are
    never driven, phase 4 is graded by its checks first, its first repair
    message re-hands the phase-4 header and the whole spec, and phases 5-14
    are the builds sent."""
    cp = _scaffold_checkpoint(tmp_path, build_phase=4, layer=None)
    runner = _resumed_runner(tmp_path, monkeypatch, cp)

    drives: list[tuple[str, str]] = []

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        drives.append((str(kwargs.get("phase") or ""), str(kwargs.get("prompt") or "")))
        return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)

    grades: list[Any] = []

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        grades.append(kwargs.get("layer"))
        if len(grades) == 1:
            return {
                "verdict": "FAIL",
                "conformed": True,
                "problems": [dict(_L1_PROBLEM)],
                "failed_gates": [L1_CHECK],
            }
        return dict(_PASS)

    monkeypatch.setattr(runner, "_run_serve", _fake_opencode)
    monkeypatch.setattr(runner, "_run_gate_report", _fake_gate)
    monkeypatch.setattr(runner, "_run_operator_pause", lambda **_: 0.0)

    run_dir = tmp_path / "resumed"
    result = runner._run_cell_impl(
        run_label="resumed", run_dir=run_dir, task_id="backgammon"
    )

    builds = [phase for phase, _ in drives if phase.startswith("initial-chunk-")]
    # Nothing up to the check-point's phase is built; phases 5-14 are.
    assert builds == [f"initial-chunk-{k}" for k in range(5, 15)]
    # The first grade is the check-point's own phase, with no layer.
    assert grades[0] is None
    # The first message the fresh session receives is the repair after that
    # grade, and it carries the phase-4 header and the whole spec.
    first_prompt = drives[0][1]
    assert not drives[0][0].startswith("initial-chunk-")
    assert first_prompt.startswith(
        PromptPack(TASK_DIR / "prompts").build_step_message(4)
    )
    # The model's code was the worktree.
    assert (run_dir / "worktree" / "MODEL_WROTE_THIS.txt").read_text() == "layer 1 work"
    # Seeded, not complete: nothing was driven for phases 1-4 here.
    assert result.build_chunks is not None
    assert [row["state"] for row in result.build_chunks] == ["seeded"] * 4 + [
        "complete"
    ] * 10
    # And it says what it is.
    marker = json.loads((run_dir / "resume.json").read_text())
    assert marker["measurement"] is False and marker["build_phase"] == 4


def test_a_backend_phase_checkpoint_resumes_to_its_grade(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Resume at phase 2 — a BACKEND phase (``layer: null``), graded since
    a8c6bc9 — is accepted and starts at that phase's grade like a layer resume.

    Since backend phases are graded and check-pointed, a check-point whose
    ``build_phase`` is 2 must resume: phases 1-2 are seeded (never driven),
    phase 2 is graded by its CUMULATIVE check set with NO ``--layer`` flag, its
    first failed grade repairs in the fresh session, and the cell then builds
    phases 3-14. The refusal this test used to hit is gone.
    """
    cp = _scaffold_checkpoint(tmp_path, build_phase=2, layer=None)
    runner = _resumed_runner(tmp_path, monkeypatch, cp)

    drives: list[tuple[str, str]] = []

    def _fake_opencode(**kwargs: Any) -> _OpencodeRunStats:
        drives.append((str(kwargs.get("phase") or ""), str(kwargs.get("prompt") or "")))
        return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)

    # (layer, checks) of every grade, in order: layer is None for a backend
    # phase, and the check set is the phase's cumulative one.
    grades: list[tuple[int | None, tuple[str, ...] | None]] = []

    def _fake_gate(**kwargs: Any) -> dict[str, Any]:
        grades.append((kwargs.get("layer"), kwargs.get("checks")))
        if len(grades) == 1:
            return {
                "verdict": "FAIL",
                "conformed": True,
                "problems": [dict(_L1_PROBLEM)],
                "failed_gates": [L1_CHECK],
            }
        return dict(_PASS)

    monkeypatch.setattr(runner, "_run_serve", _fake_opencode)
    monkeypatch.setattr(runner, "_run_gate_report", _fake_gate)
    monkeypatch.setattr(runner, "_run_operator_pause", lambda **_: 0.0)

    run_dir = tmp_path / "resumed-backend"
    # The old guard raised ValueError here; a backend-phase check-point is a
    # graded check-point like any other.
    result = runner._run_cell_impl(
        run_label="resumed-backend", run_dir=run_dir, task_id="backgammon"
    )

    # (1)/(3) The resumed (backend) phase WAS graded — with no layer and with
    # the cumulative check set phases 1..2 declare.
    assert grades, "the backend-phase check-point was never graded"
    expected_checks = PromptPack(TASK_DIR / "prompts").cumulative_checks(2)
    assert grades[0][0] is None
    assert grades[0][1] == expected_checks
    # (2) Phase 1 is seeded, never rebuilt: the first build driven is phase 3.
    builds = [phase for phase, _ in drives if phase.startswith("initial-chunk-")]
    assert builds == [f"initial-chunk-{index}" for index in range(3, 15)]
    # (4) The repair loop ran like a layer's: the first message is the repair
    # after the failed grade, carrying the phase-2 header and the whole spec.
    first_prompt = drives[0][1]
    assert not drives[0][0].startswith("initial-chunk-")
    assert first_prompt.startswith(
        PromptPack(TASK_DIR / "prompts").build_step_message(2)
    )
    # The model's code was the worktree (the helper's sentinel file).
    model_file = run_dir / "worktree" / "MODEL_WROTE_THIS.txt"
    assert model_file.read_text() == "layer 1 work"
    # Seeded, not complete, up to and including the check-point's phase.
    assert result.build_chunks is not None
    assert [row["state"] for row in result.build_chunks] == ["seeded"] * 2 + [
        "complete"
    ] * 12
    # The cell completed on the repaired phase's grade.
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"
    # (5) And it says what it is.
    marker = json.loads((run_dir / "resume.json").read_text())
    assert marker["measurement"] is False and marker["build_phase"] == 2


def test_a_resume_needs_the_operator_pause(tmp_path: Path) -> None:
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    with pytest.raises(ValueError, match="dev-mode"):
        ChallengeRunner(
            task_dir=TASK_DIR,
            work_root=tmp_path / "w",
            model="local-llm-proxy/qwen3.6-35b-a3b-bench",
            resume_checkpoint=cp,
        )


def test_a_resume_phase_that_contradicts_the_checkpoint_is_refused(
    tmp_path: Path,
) -> None:
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    with pytest.raises(ValueError, match="contradicts"):
        ChallengeRunner(
            task_dir=TASK_DIR,
            work_root=tmp_path / "w",
            model="local-llm-proxy/qwen3.6-35b-a3b-bench",
            pause_after_grade=True,
            resume_checkpoint=cp,
            resume_phase=5,
        )


def test_an_old_checkpoint_needs_its_phase_named(tmp_path: Path) -> None:
    cp = _checkpoint(tmp_path, {"a.txt": "a"})  # recorded before build_phase existed
    with pytest.raises(ValueError, match="records no build phase"):
        ChallengeRunner(
            task_dir=TASK_DIR,
            work_root=tmp_path / "w",
            model="local-llm-proxy/qwen3.6-35b-a3b-bench",
            pause_after_grade=True,
            resume_checkpoint=cp,
        )


# ── (e) THE OLD-OPENCODE RESUME BACKSTOP ─────────────────────────────────────


_OLD_RUN_SENTENCE = (
    "This run was made on an older opencode and cannot be resumed — start a new run."
)


def _resume_with_fingerprint(tmp_path: Path, cp: Path) -> ChallengeRunner:
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "w",
        model="local-llm-proxy/qwen3.6-35b-a3b-bench",
        pause_after_grade=True,
        resume_checkpoint=cp,
    )


def test_a_run_made_on_an_older_opencode_is_refused(tmp_path: Path) -> None:
    cp = _checkpoint(
        tmp_path, {"a.txt": "a"}, fingerprint="opencode@0.0.0", build_phase=4
    )
    with pytest.raises(ValueError) as exc:
        _resume_with_fingerprint(tmp_path, cp)
    assert str(exc.value) == _OLD_RUN_SENTENCE


def test_a_run_with_no_source_fingerprint_is_refused(tmp_path: Path) -> None:
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, fingerprint=None, build_phase=4)
    with pytest.raises(ValueError) as exc:
        _resume_with_fingerprint(tmp_path, cp)
    assert str(exc.value) == _OLD_RUN_SENTENCE


def test_a_resume_names_the_setup_not_the_harness(tmp_path: Path) -> None:
    """The version gate compares the harness; what_changed is told the setup's name."""
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    (tmp_path / "fingerprint.json").write_text(
        json.dumps(
            {
                "values": {
                    "harness": "opencode@2.7.0",
                    "setup": {
                        "digest": "d-old",
                        "server": None,
                        "agents": {},
                        "cards": [],
                    },
                },
                "noted": {"setup": "my-loop"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc:
        ChallengeRunner(
            task_dir=TASK_DIR,
            work_root=tmp_path / "w",
            model="local-llm-proxy/qwen3.6-35b-a3b-bench",
            pause_after_grade=True,
            resume_checkpoint=cp,
            setup=SetupInUse("my-loop", "d-new", "image", None),
        )
    message = str(exc.value)
    assert "the setup my-loop has changed since" in message
    assert "opencode" not in message


# ── (f) THE TOOLS SERVER RULE ON RESUME ──────────────────────────────────────

_MODEL = "local-llm-proxy/qwen3.6-35b-a3b-bench"


def _setup_identity_now(tmp_path: Path, setup: SetupInUse) -> dict[str, Any]:
    """The identity the resume gate computes for ``setup``, from the real code."""
    probe = ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "probe",
        model=_MODEL,
        setup=setup,
    )
    return probe._setup_identity()


def _write_resume_fingerprint(
    tmp_path: Path, setup_identity: dict[str, Any] | None
) -> None:
    values: dict[str, Any] = {"harness": "opencode@2.7.0"}
    if setup_identity is not None:
        values["setup"] = setup_identity
    (tmp_path / "fingerprint.json").write_text(
        json.dumps({"values": values, "noted": {"setup": "my-loop"}}),
        encoding="utf-8",
    )


def _resume_attempt(tmp_path: Path, cp: Path, setup: SetupInUse) -> ChallengeRunner:
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "w",
        model=_MODEL,
        pause_after_grade=True,
        resume_checkpoint=cp,
        setup=setup,
    )


def test_a_resume_refuses_another_tools_server(tmp_path: Path) -> None:
    setup = SetupInUse("my-loop", "d1", "image", upstream="https://b.example.com")
    recorded = {
        **_setup_identity_now(tmp_path, setup),
        "server": "https://a.example.com",
    }
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    _write_resume_fingerprint(tmp_path, recorded)
    with pytest.raises(ValueError) as exc:
        _resume_attempt(tmp_path, cp, setup)
    assert "another one since" in str(exc.value)


@pytest.mark.parametrize(
    "upstream",
    [None, "http://localhost:8000/mcp"],
    ids=["no-upstream", "own-computer"],
)
def test_a_resume_refuses_to_turn_outside_back_to_the_save(
    tmp_path: Path, upstream: str | None
) -> None:
    """A save made with a memory outside can't resume against none/own computer."""
    setup = SetupInUse("my-loop", "d1", "image", upstream=upstream)
    now = _setup_identity_now(tmp_path, setup)
    assert now["server"] in (None, "own computer")
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    _write_resume_fingerprint(tmp_path, {**now, "server": "https://a.example.com"})
    with pytest.raises(ValueError, match="another one since"):
        _resume_attempt(tmp_path, cp, setup)


@pytest.mark.parametrize(
    ("recorded", "said"),
    [
        ({"server": None}, "another one since"),
        (None, "the save was made without a setup"),
    ],
    ids=["server-none", "setup-absent"],
)
def test_a_resume_refuses_to_add_an_outside_server_to_a_save_that_had_none(
    tmp_path: Path, recorded: dict[str, Any] | None, said: str
) -> None:
    setup = SetupInUse("my-loop", "d1", "image", upstream="https://a.example.com")
    now = _setup_identity_now(tmp_path, setup)
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    identity = None if recorded is None else {**now, **recorded}
    _write_resume_fingerprint(tmp_path, identity)
    with pytest.raises(ValueError, match=said):
        _resume_attempt(tmp_path, cp, setup)


def test_a_resume_with_the_same_tools_server_goes_on(tmp_path: Path) -> None:
    setup = SetupInUse("my-loop", "d1", "image", upstream="https://a.example.com")
    recorded = _setup_identity_now(tmp_path, setup)
    assert recorded["server"] == "https://a.example.com"
    cp = _checkpoint(tmp_path, {"a.txt": "a"}, build_phase=4)
    _write_resume_fingerprint(tmp_path, recorded)
    runner = _resume_attempt(tmp_path, cp, setup)
    assert runner.resume_phase == 4


# ── (g) THE RUN NAME (OPENDYNO_RUN) ─────────────────────────────────────────


def test_the_run_name_is_unique_per_run_and_stable_across_a_resume() -> None:
    label = "cumulative-0000-a-model"
    one = opendyno_run_name(Path("/runs/1798748422/variantA/cell-0000"), label)
    two = opendyno_run_name(Path("/runs/1798748423/variantA/cell-0000"), label)
    again = opendyno_run_name(Path("/runs/1798748422/variantA/cell-0000"), label)
    assert one == "1798748422-cumulative-0000-a-model"
    assert one != two, "two campaign trees are two runs"
    assert one == again, "a resume of the same cell keeps the same run name"
    # No timestamp-named ancestor: the label alone.
    assert opendyno_run_name(Path("/runs/no-stamp/variantA/cell-0000"), label) == label

from __future__ import annotations

from pathlib import Path

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.docker_worker import DockerCellConfig, _build_run_argv
from tests._model_card import TEST_MODEL

TASK_DIR = (Path(__file__).resolve().parents[1] / "task" / "backgammon").resolve()


def _contains_pair(argv: list[str], left: str, right: str) -> bool:
    for idx, item in enumerate(argv[:-1]):
        if item == left and argv[idx + 1] == right:
            return True
    return False


def test_worker_run_argv_injects_output_token_env(tmp_path: Path) -> None:
    runner = ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model=TEST_MODEL,
        max_output_tokens=8192,
    )
    cfg = DockerCellConfig(
        worktree=tmp_path / "worktree",
        variant="a",
        container_name="bench-cell-output-cap-check",
        output_token_max=runner.max_output_tokens,
    )
    run_argv = _build_run_argv(
        config=cfg, worktree=cfg.worktree, uid=501, gid=20, variant="a"
    )

    assert _contains_pair(run_argv, "-e", "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=8192")


def test_worker_run_argv_omits_output_token_env_when_unclamped(tmp_path: Path) -> None:
    cfg = DockerCellConfig(
        worktree=tmp_path / "worktree",
        variant="a",
        container_name="bench-cell-unclamped-check",
        output_token_max=None,
    )
    run_argv = _build_run_argv(
        config=cfg, worktree=cfg.worktree, uid=501, gid=20, variant="a"
    )

    assert not any(
        item.startswith("OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=") for item in run_argv
    )

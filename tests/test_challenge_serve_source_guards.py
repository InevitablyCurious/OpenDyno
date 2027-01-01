"""Transport-agnostic source guards for the serve path and the worker image.

The four guards below read source files only — no cell, no container, no
model — and pin live properties: the tool_choice ban, the OPENCODE_CONFIG
injection, config-before-serve ordering, and the AGENTS.md-after-seed
ordering.
"""

from __future__ import annotations

import re
from pathlib import Path

#: A harness identifier compared to a quoted string literal, in either order and
#: with any operator/quote form (``==``/``!=``/``===``/``!==``, ``"`` or ``'``).
HARNESS_NAME_COMPARE = re.compile(
    r"(?<![A-Za-z0-9])harness(?:_name|Name)?\s*(?:===|!==|==|!=)\s*(?:\"[^\"\n]*\"|'[^'\n]*')"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:===|!==|==|!=)\s*(?<![A-Za-z0-9])harness(?:_name|Name)?(?![A-Za-z0-9])"
)


def test_tool_choice_required_guard_absent_in_harness_llm_sources() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    llm_call_sources = [
        repo_root / "harness" / "adapters" / "challenge" / "__init__.py",
        # WO-LI15-I3A STAGE 3A: the serve drive (the LLM call path itself)
        # moved to serve.py; the ban must follow the drive, and __init__.py
        # (orchestration + prompt composition) stays covered.
        repo_root / "harness" / "adapters" / "challenge" / "serve.py",
        # WO-LI15-I3B STAGE 3B: the G0/G1 base (cell orchestration,
        # _run_cell_impl) moved to runner.py; the ban follows the base.
        repo_root / "harness" / "adapters" / "challenge" / "runner.py",
    ]
    pattern = re.compile(r"[\"']tool_choice[\"']\s*:\s*[\"']required[\"']")

    offenders: list[str] = []
    for path in llm_call_sources:
        payload = path.read_text(encoding="utf-8")
        if pattern.search(payload):
            offenders.append(str(path))

    assert not offenders, (
        f"tool_choice='required' is banned in harness LLM call paths: {offenders}"
    )


def test_serve_launch_carries_per_cell_config_env() -> None:
    """The serve-drive launch must load the per-cell config via OPENCODE_CONFIG.

    The cell's actual attempt path is serve-drive: `opencode serve` is started
    once per cell and a session is driven through it via serve_client. That
    serve is launched WITHOUT `--config` (an older opencode serve has no such
    flag), and `docker exec` does not forward host env, so the OPENCODE_CONFIG
    env var must be injected inline into the serve launch script. Without it
    the serve inherits the container's baked config and the serve-created
    session falls back to the built-in model -> Invalid token -> 0 model turns
    -> cell VOID. The inline env override is the only delivery vector.
    """
    repo_root = Path(__file__).resolve().parents[1]
    adapter_path = repo_root / "harness" / "adapters" / "docker_worker.py"
    payload = adapter_path.read_text(encoding="utf-8")
    assert (
        'f"OPENCODE_CONFIG={WORKER_CONFIG_CONTAINER_FILE} nohup opencode serve "'
        in payload
    ), (
        "the serve launch script must set OPENCODE_CONFIG to the mounted per-cell file "
        "so the per-cell config (local :4545 routing) is loaded by `opencode serve`."
    )


def test_serve_config_written_before_serve_boots() -> None:
    """The per-cell config must exist before the serve boots.

    `opencode serve` boots once per cell and is reused across all attempts, so
    the per-cell config file (opencode.json) must be written before
    `active_cell.start_serve()` runs. A config written after serve boot would
    never be read by the already-running serve. Guard the call ordering: the
    first `_write_worker_permission_config(worktree=worktree)` occurrence must
    precede the first `active_cell.start_serve()` occurrence in backgammon.py.
    """
    repo_root = Path(__file__).resolve().parents[1]
    # WO-LI15-I3B STAGE 3B: the ordering both literals live in (_run_cell_impl)
    # moved from __init__.py to runner.py; the guard follows the base.
    adapter_path = repo_root / "harness" / "adapters" / "challenge" / "runner.py"
    payload = adapter_path.read_text(encoding="utf-8")

    config_write = payload.index("_write_worker_permission_config(worktree=worktree)")
    serve_boot = payload.index("active_cell.start_serve()")
    assert config_write < serve_boot, (
        "the per-cell config write must appear before active_cell.start_serve(); "
        "a config written after serve boot would be missed (serve boots once per cell)."
    )


def test_agents_md_written_after_seed() -> None:
    """/work/AGENTS.md must be written AFTER the scaffold seed, not wiped by it.

    The cell worktree seed is a full overlay of the scaffold tree: any file
    placed in the worktree before the copy runs is silently replaced. The
    2026-08-09 cells booted with no /work/AGENTS.md at all (4 consecutive
    runs) because the write never landed. Guard the call ordering: the
    AGENTS.md write must appear after the scaffold `_copy_tree_contents`
    call in backgammon.py, and the written content must carry the live
    model line so the worker knows what it is running as.
    """
    repo_root = Path(__file__).resolve().parents[1]
    # WO-LI15-I3B STAGE 3B: the seed/AGENTS.md writes (_run_cell_impl) moved
    # from __init__.py to runner.py; the guard follows the base.
    adapter_path = repo_root / "harness" / "adapters" / "challenge" / "runner.py"
    payload = adapter_path.read_text(encoding="utf-8")
    seed = payload.index(
        'self._copy_tree_contents(self.task_dir / "scaffold", worktree)'
    )
    agents_write = payload.index('(worktree / "AGENTS.md").write_text(')
    assert seed < agents_write, (
        "the /work/AGENTS.md write must appear AFTER the scaffold "
        "_copy_tree_contents(...); written before the seed it is wiped by the "
        "overlay and the worker receives no repo-orientation context."
    )
    # BLINDING PASS 2026-08-24: the model/provider line was REMOVED. Naming a
    # model back to itself in a project's AGENTS.md is something no ordinary
    # repository does, so it read as a tell that something was driving the
    # session. Nothing downstream consumed it — the model identity is already
    # carried by opencode.json and by the run manifest.
    assert "- Model: {self.model}" not in payload, (
        "the seeded AGENTS.md must NOT name the model back to itself; it is a "
        "tell that the session is being driven, and nothing reads it."
    )


def test_challenge_bootstrap_dispatches_on_spec_not_harness_name() -> None:
    """bootstrap asks the factory for its cell spec, never branches on the name.

    The Hermes restore-home decision moved into harness_factory's per-harness
    DockerCellSpec (`hermes_home_restore`). Guard the source: no harness
    identifier may be compared against a quoted string literal (any operator or
    quote form), and the factory lookup must still be present.
    """
    repo_root = Path(__file__).resolve().parents[1]
    payload = (
        repo_root / "harness" / "adapters" / "challenge" / "bootstrap.py"
    ).read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/adapters/challenge/bootstrap.py"
    )
    assert "docker_cell_spec(" in payload

"""The piece loop where it is easy to get wrong: several pieces, a repository
around the worktree, a git folder the model has been in, and a real resume.

The cases in tests/test_piece_choreography.py use one piece and a worktree with
nothing around it. A real run has nine pieces, its worktree sits inside this
repository (`runs/` is under it), and a resumed cell gets a new run directory.

These are the operator's acceptance cases: make the code pass them, don't change
what they ask.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from harness.cumulative.run_artifacts import cell_void
from harness.prompt_pack import Phase
from tests.test_piece_choreography import (
    ScriptedAgent,
    ScriptedGrades,
    _delete_git,
    _fail,
    _git,
    _Harness,
    _pass,
    _reset_hard,
    _ungradable,
    _wire_cell,
    _write_and_commit,
    _write_only,
)

# One real check per piece. POINT_TAG is a first-stage check and BAR a
# fourteenth-stage one, so a complaint about piece 3 is told before one about piece 2.
CONSOLE = "[F15] REQ-SAME-ORIGIN — the app works on either host name"
BAR = "[F10] REQ-BAR — bar re-entry visual"
POINT_TAG = "REQ-TESTID/point"


def _plan() -> list[Phase]:
    def piece(index: int, file: str, check: str) -> Phase:
        return Phase(index, file, None, file, "SPEC", checks=(check,), rollback="auto")

    return [
        Phase(1, "Backend", None, "chunk-01.md", "SPEC", checks=("G01",)),
        piece(2, "pieces/01-board.md", "F15"),
        piece(3, "pieces/02-bar.md", "F10"),
        piece(4, "pieces/03-points.md", POINT_TAG),
        Phase(5, "Game", 3, "chunk-04-l3-gameplay.md", "SPEC", work="the gameplay"),
    ]


def _agent(**instead: Callable[[Path], None] | None) -> ScriptedAgent:
    """Builds phases 1-5, one committed file per piece; `p3=...` replaces phase 3's work."""
    agent = ScriptedAgent()
    for k in range(1, 6):
        work = (
            _write_and_commit(f"public/p{k}.txt", str(k), f"phase {k}")
            if 2 <= k <= 4
            else None
        )
        agent.phase(f"initial-chunk-{k}", instead.get(f"p{k}", work))
    return agent


def _roll_back(tag: str) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _reset_hard(tag)(worktree)
        _write_and_commit("public/again.txt", "x", "again")(worktree)

    return action


def _run(
    where: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent: ScriptedAgent,
    *grades: Any,
    **kwargs: Any,
) -> tuple[_Harness, Any]:
    pauses = kwargs.pop("pauses", [])
    cell = _wire_cell(
        where,
        monkeypatch,
        plan=kwargs.pop("plan", None) or _plan(),
        agent=agent,
        grades=ScriptedGrades().queue(*grades),
        record_pauses=True,
        **kwargs,
    )
    recorder = cell.runner._run_operator_pause

    def pause(**asked: Any) -> float:
        pauses.append(asked)
        return recorder(**asked)

    monkeypatch.setattr(cell.runner, "_run_operator_pause", pause)
    return cell, cell.run()


# ── SEVERAL PIECES ──────────────────────────────────────────────────────────


def test_a_later_piece_rolls_back_to_the_piece_before_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    agent.phase("rollback-4", _roll_back("good-2"))
    cell, result = _run(
        tmp_path, monkeypatch, agent, _pass(), _pass(), _pass(), _fail(BAR), _pass(), _pass()
    )  # fmt: skip
    assert "tagged good-2," in agent.prompts_for("rollback-4")[0]
    assert result.verdict == "PASS" and "good-3" in cell.git_tags()
    assert (cell.worktree / "public/p3.txt").is_file(), "the earlier piece is kept"
    assert not (cell.worktree / "public/p4.txt").exists(), "the broken work is gone"


def test_a_broken_piece_is_seen_behind_an_earlier_stage_complaint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Complaints go out one stage at a time. What broke is read from everything
    that failed, not from the stage being told: over the real plan's pairs of one
    new and one old failing check, 2,019 of 3,827 hide the old one that way."""
    agent = _agent()
    agent.phase("rollback-4", _roll_back("good-2"))
    _cell, result = _run(
        tmp_path, monkeypatch, agent,
        _pass(), _pass(), _pass(), _fail(POINT_TAG, BAR), _pass(), _pass(),
    )  # fmt: skip
    assert "feedback-4" not in agent.phases()
    told = agent.prompts_for("rollback-4")[0]
    assert "observed failure for " + POINT_TAG not in told
    assert result.verdict == "PASS"


def test_the_roll_back_sentence_has_one_full_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    agent.phase("rollback-3", _roll_back("good-1"))
    _run(tmp_path, monkeypatch, agent, _pass(), _pass(), _fail(CONSOLE), *[_pass()] * 3)
    opening = agent.prompts_for("rollback-3")[0].split("\n\n", 1)[0]
    assert ".." not in opening


# ── THE GRADER, NOT THE MODEL ───────────────────────────────────────────────


def test_an_old_check_that_fails_on_unchanged_code_is_never_blamed_on_the_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The same code passed this check when the last piece was marked good: the
    operator is asked, nothing is told, and releasing the pause re-grades
    (never void)."""
    agent = _agent(p3=None)
    pauses: list[dict[str, Any]] = []
    cell, result = _run(
        tmp_path, monkeypatch, agent,
        _pass(), _pass(), _fail(CONSOLE),
        _pass(), _pass(), _pass(),
        pauses=pauses,
    )  # fmt: skip
    assert agent.phases() == [f"initial-chunk-{k}" for k in range(1, 6)], (
        "nothing is told to the model"
    )
    assert cell.pauses == [("instrument-fault", None)]
    assert pauses and pauses[0]["kind"] == "instrument-fault"
    assert "F15" in str(pauses[0].get("why")), "the operator sees why"
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.verdict == "PASS"


def test_the_same_broken_code_again_is_told_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A model that rolls back and builds the same broken piece hands in the same
    code twice. The check never passed on it, so the grader isn't at fault."""

    def same_again(worktree: Path) -> None:
        _reset_hard("good-2")(worktree)
        _write_and_commit("public/p4.txt", "4", "phase 4 again")(worktree)

    agent = _agent()
    agent.phase("rollback-4", same_again)
    agent.phase("rollback-5", _roll_back("good-2"))
    _cell, result = _run(
        tmp_path, monkeypatch, agent,
        _pass(), _pass(), _pass(), _fail(BAR), _fail(BAR), _pass(), _pass(),
    )  # fmt: skip
    assert "rollback-5" in agent.phases() and result.verdict == "PASS"


def test_an_old_check_that_could_not_be_judged_is_not_a_break(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The bar can't be measured while the new piece's points are wrong."""
    report = _fail(POINT_TAG, BAR)
    report["problems"][1]["observed"] = (
        f"Error: [aspect: onbar] [needs: {POINT_TAG}] the bar is 32 px wide"
    )
    agent = _agent()
    agent.phase("feedback-4", _write_and_commit("public/p4b.txt", "x"))
    _cell, result = _run(
        tmp_path, monkeypatch, agent, _pass(), _pass(), _pass(), report, _pass(), _pass()
    )  # fmt: skip
    assert "rollback-4" not in agent.phases() and result.verdict == "PASS"


def test_a_piece_cell_we_could_not_grade_pauses_and_regrades_never_void(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent()
    cell, result = _run(
        tmp_path, monkeypatch, agent,
        _pass(), _pass(), _ungradable(), _ungradable(),
        _pass(), _pass(), _pass(),
    )  # fmt: skip
    assert cell.pauses == [("instrument-fault", None)]
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.verdict == "PASS"


# ── A GIT FOLDER THE MODEL HAS BEEN IN ──────────────────────────────────────


def _repository_around(tmp_path: Path) -> Path:
    around = tmp_path / "around"
    around.mkdir()
    _git(around, "init")
    _git(around, "config", "user.email", "dev@localhost")
    _git(around, "config", "user.name", "dev")
    (around / "theirs.txt").write_text("committed", encoding="utf-8")
    _git(around, "add", "-A")
    _git(around, "commit", "-m", "theirs")
    (around / "theirs.txt").write_text("not committed yet", encoding="utf-8")
    return around


def _point_git_at(target: Path) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _delete_git(worktree)
        (worktree / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")

    return action


def _link_git_to(target: Path) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _delete_git(worktree)
        (worktree / ".git").symlink_to(target, target_is_directory=True)

    return action


def _remove_head(worktree: Path) -> None:
    (worktree / ".git" / "HEAD").unlink()


def _remove_objects(worktree: Path) -> None:
    shutil.rmtree(worktree / ".git" / "objects")


def _leave_a_lock(worktree: Path) -> None:
    """What a git command killed half-way leaves behind."""
    (worktree / ".git" / "index.lock").write_text("", encoding="utf-8")


@pytest.mark.parametrize(
    "damage",
    [
        "deleted",
        "points elsewhere",
        "linked elsewhere",
        "no head",
        "no objects",
        "lock",
    ],
)
@pytest.mark.parametrize("grade", ["good", "old broke"])
def test_a_damaged_git_folder_is_repaired_and_nothing_around_it_is_touched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str, grade: str
) -> None:
    around = _repository_around(tmp_path)
    before = _git(around, "for-each-ref"), _git(around, "rev-parse", "HEAD")
    hurt = {
        "deleted": _delete_git,
        "points elsewhere": _point_git_at(around / ".git"),
        "linked elsewhere": _link_git_to(around / ".git"),
        "no head": _remove_head,
        "no objects": _remove_objects,
        "lock": _leave_a_lock,
    }[damage]

    def build(worktree: Path) -> None:
        _write_only("public/p3.txt", "3")(worktree)
        hurt(worktree)

    agent = _agent(p3=build)
    grades = [_pass(), _pass(), _pass(), _pass(), _pass()]
    if grade == "old broke":
        # The tag the message names must be there to roll back to.
        agent.phase("rollback-3", _roll_back("good-1"))
        grades.insert(2, _fail(CONSOLE))
    cell, result = _run(around, monkeypatch, agent, *grades)

    assert (_git(around, "for-each-ref"), _git(around, "rev-parse", "HEAD")) == before
    assert (around / "theirs.txt").read_text(encoding="utf-8") == "not committed yet"
    assert _git(around, "diff", "--cached", "--name-only") == ""
    assert (cell.worktree / ".git").is_dir()
    assert not (cell.worktree / ".git").is_symlink()
    assert result.verdict == "PASS" and "good-2" in cell.git_tags()
    kept = "public/again.txt" if grade == "old broke" else "public/p3.txt"
    _git(cell.worktree, "cat-file", "-e", f"good-2:{kept}")
    assert "restore-3" not in agent.phases()


def test_the_pieces_can_start_after_the_backend_lost_its_git_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = _agent(p1=_delete_git)
    agent.phase("rollback-2", _roll_back("good-base"))
    _cell, result = _run(
        tmp_path, monkeypatch, agent, _pass(), _fail("[G01] REQ-INIT — initial position"),
        *[_pass()] * 4,
    )  # fmt: skip
    assert "rollback-2" in agent.phases() and result.verdict == "PASS"


@pytest.mark.parametrize("trick", ["deleted the tag", "moved the tag"])
def test_the_mark_is_put_back_before_a_message_names_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, trick: str
) -> None:
    """On a checked-out commit with no branch, as `git checkout good-1` leaves it."""

    def build(worktree: Path) -> None:
        _git(worktree, "checkout", "--detach")
        _write_and_commit("public/p3.txt", "3")(worktree)
        if trick == "deleted the tag":
            _git(worktree, "tag", "-d", "good-1")
        else:
            _git(worktree, "tag", "-f", "good-1")

    agent = _agent(p3=build)
    agent.phase("rollback-3", _roll_back("good-1"))
    cell, result = _run(
        tmp_path, monkeypatch, agent, _pass(), _pass(), _fail(CONSOLE), *[_pass()] * 3
    )  # fmt: skip
    assert not (cell.worktree / "public/p3.txt").exists()
    assert (cell.worktree / "public/p2.txt").is_file()
    assert (cell.worktree / "AGENTS.md").is_file(), "the harness's notes stay"
    assert "restore-3" not in agent.phases() and result.verdict == "PASS"


@pytest.mark.parametrize(
    "way",
    [
        "hook",
        "fsmonitor",
        "filter",
        "filter on one line",
        "filter in capitals",
        "filter from an included file",
        "filter in the worktree config",
        "filter in a repository inside",
        "signing",
    ],
)
def test_nothing_the_model_wrote_in_git_runs_on_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, way: str
) -> None:
    """The model works in a container. Our git runs outside it, on its folder."""
    ran = tmp_path / "ran-on-the-host"
    script = tmp_path / "script.sh"
    script.write_text(f"#!/bin/sh\ntouch '{ran}'\ncat\n", encoding="utf-8")
    script.chmod(0o755)

    def plant(worktree: Path) -> None:
        if way == "hook":
            for name in ("pre-commit", "post-commit", "reference-transaction"):
                hook = worktree / ".git" / "hooks" / name
                hook.parent.mkdir(exist_ok=True)
                os.symlink(script, hook)
        elif way == "fsmonitor":
            _git(worktree, "config", "core.fsmonitor", str(script))
        elif way.startswith("filter"):
            config = worktree / ".git" / "config"
            driver = f'[filter "x"]\n\tclean = {script}\n'
            if way == "filter on one line":
                driver = f'[filter "x"] clean = {script}\n'
            elif way == "filter in capitals":
                driver = f'[FILTER "x"]\n\tCLEAN = {script}\n'
            elif way == "filter from an included file":
                (worktree / ".git" / "more").write_text(driver, encoding="utf-8")
                driver = "[include]\n\tpath = more\n"
            elif way == "filter in the worktree config":
                (worktree / ".git" / "config.worktree").write_text(driver, "utf-8")
                driver = "[extensions]\n\tworktreeConfig = true\n"
            elif way == "filter in a repository inside":
                inside = worktree / "inside"
                inside.mkdir()
                _git(inside, "init")
                _git(inside, "config", "user.email", "dev@localhost")
                _git(inside, "config", "user.name", "dev")
                (inside / "a.txt").write_text("1", encoding="utf-8")
                _git(inside, "add", "-A")
                _git(inside, "commit", "-m", "inside")
                (inside / ".gitattributes").write_text("* filter=x\n", "utf-8")
                (inside / "a.txt").write_text("22", encoding="utf-8")
                config = inside / ".git" / "config"
            with config.open("a", encoding="utf-8") as out:
                out.write(driver)
            _write_only(".gitattributes", "* filter=x\n")(worktree)
        else:
            _git(worktree, "config", "commit.gpgsign", "true")
            _git(worktree, "config", "gpg.program", str(script))
        _write_only("public/p2.txt", "2")(worktree)

    # From here on only OUR git runs: this test's agent would run the script itself.
    agent = _agent(
        p2=plant,
        p3=_write_only("public/p3.txt", "3"),
        p4=_write_only("public/p4.txt", "4"),
    )
    cell, result = _run(tmp_path, monkeypatch, agent, *[_pass()] * 5)
    assert not ran.exists()
    assert result.verdict == "PASS" and "good-1" in cell.git_tags()


# ── A REAL RESUME ───────────────────────────────────────────────────────────


class Stopped(Exception):
    pass


def _stop(_kwargs: dict[str, Any]) -> dict[str, Any]:
    raise Stopped


def _checkpoint(where: Path, name: str = "") -> Path:
    found = sorted((where / "run" / "checkpoints").glob("cp-*"))
    return next((c for c in found if c.name == name), found[-1])


def _everything_in(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def old_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A run that marked pieces 1 and 2 good and was stopped in piece 3.

    cp-01 is the backend's, cp-02 and cp-03 the two good pieces', cp-04 piece 3's."""
    where = tmp_path / "old"
    where.mkdir()
    agent = _agent()
    agent.phase("feedback-4", _write_and_commit("public/p4b.txt", "x"))
    with pytest.raises(Stopped):
        _run(
            where, monkeypatch, agent,
            _pass(), _pass(), _pass(), _fail(POINT_TAG), _stop,
        )  # fmt: skip
    return where


def _resume(
    where: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent: ScriptedAgent,
    checkpoint: Path,
    phase: int,
    *grades: Any,
    **kwargs: Any,
) -> tuple[_Harness, Any]:
    where.mkdir()
    return _run(
        where, monkeypatch, agent, *grades,
        resume_checkpoint=checkpoint, resume_phase=phase, **kwargs,
    )  # fmt: skip


def test_a_resumed_cell_can_still_roll_back_to_the_piece_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old_run: Path
) -> None:
    """The check-point stays in the old run's directory; the resumed cell has its
    own, with no ledger and no snapshots in it. The old one is only read."""
    before = _everything_in(old_run)
    agent = _agent()
    agent.phase("rollback-1", _roll_back("good-2"))
    cell, result = _resume(
        tmp_path / "new", monkeypatch, agent, _checkpoint(old_run), 4,
        _fail(CONSOLE), _pass(), _pass(),
    )  # fmt: skip
    assert agent.phases() == ["rollback-1", "initial-chunk-5"]
    assert "tagged good-2," in agent.prompts_for("rollback-1")[0]
    assert (cell.worktree / "public/p3.txt").is_file()
    assert not (cell.worktree / "public/p4.txt").exists()
    assert result.verdict == "PASS"
    assert _everything_in(old_run) == before, "the old run's record is not ours"
    assert (cell.worktree / "AGENTS.md").is_file(), "the harness's notes stay"


def test_a_resumed_cell_never_holds_a_later_piece(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old_run: Path
) -> None:
    """Resumed at piece 1, the old run's piece 2 is still to be built."""
    tags: list[list[str]] = []

    def build(worktree: Path) -> None:
        tags.append(sorted(_git(worktree, "tag").splitlines()))
        _write_and_commit("public/p3.txt", "3")(worktree)

    agent = _agent(p3=build)
    _cell, result = _resume(
        tmp_path / "new", monkeypatch, agent, _checkpoint(old_run, "cp-02"), 2,
        _pass(), _pass(), _pass(), _pass(),
    )  # fmt: skip
    assert tags == [["good-1", "good-base"]]
    assert result.verdict == "PASS"


def test_a_resume_before_the_pieces_keeps_what_it_builds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plan = _plan()
    plan.insert(1, Phase(2, "Server", None, "chunk-02.md", "SPEC", checks=("G02",)))
    plan = [replace(phase, index=i) for i, phase in enumerate(plan, start=1)]

    def agent_for() -> ScriptedAgent:
        agent = ScriptedAgent()
        agent.phase("initial-chunk-1")
        agent.phase("initial-chunk-2", _write_only("src/server.txt", "server"))
        for k in (3, 4, 5):
            agent.phase(
                f"initial-chunk-{k}", _write_and_commit(f"public/p{k}.txt", "x")
            )
        agent.phase("initial-chunk-6")
        return agent

    old = tmp_path / "old"
    old.mkdir()
    with pytest.raises(Stopped):
        _run(
            old, monkeypatch, agent_for(), _pass(), _pass(), _pass(), _pass(), _stop,
            plan=plan,
        )  # fmt: skip
    cell, result = _resume(
        tmp_path / "new", monkeypatch, agent_for(), _checkpoint(old, "cp-01"), 1,
        *[_pass()] * 6, plan=plan,
    )  # fmt: skip
    assert (cell.worktree / "src/server.txt").is_file()
    _git(cell.worktree, "cat-file", "-e", "good-base:src/server.txt")
    assert result.verdict == "PASS"


def test_a_resume_of_a_resume_can_still_roll_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old_run: Path
) -> None:
    second = _agent()
    second.phase("feedback-1", _write_and_commit("public/p4c.txt", "x"))
    with pytest.raises(Stopped):
        _resume(
            tmp_path / "second", monkeypatch, second, _checkpoint(old_run), 4,
            _fail(POINT_TAG), _stop,
        )  # fmt: skip
    third = _agent()
    third.phase("rollback-1", _roll_back("good-2"))
    _cell, result = _resume(
        tmp_path / "third", monkeypatch, third, _checkpoint(tmp_path / "second"), 4,
        _fail(BAR), _pass(), _pass(),
    )  # fmt: skip
    assert "rollback-1" in third.phases() and result.verdict == "PASS"

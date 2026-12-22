"""The piece-phase choreography loop, driven end-to-end on real host git.

WHAT THESE TESTS STATE. The build's frontend pieces are built one piece at a
time on top of a baseline (`good-base`): every model turn is committed (by the
model, or by the harness when the model did not commit), a passing piece grade
tags `good-N`, snapshots the tree and records the ledger, an OLD-BROKE failure
sends the model back to the last good tag and verifies the rollback with real
git ancestry, a broken history is restored byte-faithfully from the good
snapshot, an instrument fault pauses the operator telling the model nothing, and an
`"ask"` piece pauses before a rollback message is sent.

NO MODEL, NO DOCKER. Docker is the shared fake (`_patch_fake_docker`), the
serve drive and gate oracle are scripted fakes, and every worktree is a REAL
git repository on the host: the scripted agent runs real `git` and the runner's
own `harness/adapters/challenge/piece_git.py` helpers run the same host git.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import harness.adapters.challenge as challenge_mod
import harness.adapters.challenge.piece_loop as piece_loop_mod
import harness.adapters.challenge.runner as runner_mod
from harness.adapters.challenge import ChallengeRunner, _OpencodeRunStats
from harness.cumulative.run_artifacts import cell_void
from harness.live_stream import LiveStream
from harness.prompt_pack import Phase
from tests._serve_drive_fakes import TASK_DIR
from tests.test_challenge_budget_stop import (
    _make_runner,
    _patch_fake_docker,
    _stats,
)
from tests.test_live_labels import _CellServeClient, _roster

REAL_PROMPTS = TASK_DIR / "prompts"

# REAL gate strings — the single-system feedback contract hard-fails on
# synthetic labels, so the loop must be driven with genuine gate ids.
G01_CHECK = "[G01] REQ-INIT — initial position"
G02_CHECK = "[G02] REQ-PIP — pip count"
F37_CHECK = "[F37] REQ-LAYOUT — the game fits the screen"
F69_CHECK = "[F69] REQ-PIPUI — the pip elements hold just the number"

PIECE_PLAN_TEXT = (
    (REAL_PROMPTS / "pieces" / "plan.md").read_text(encoding="utf-8").rstrip("\n")
)
COMMIT_TEXT = (
    (REAL_PROMPTS / "pieces" / "commit.md").read_text(encoding="utf-8").rstrip("\n")
)
ROLLBACK_TEXT = (
    (REAL_PROMPTS / "pieces" / "rollback.md").read_text(encoding="utf-8").rstrip("\n")
)
RESTORED_TEXT = (
    (REAL_PROMPTS / "pieces" / "restored.md").read_text(encoding="utf-8").rstrip("\n")
)


def _told(check: str, pass_kind: str = "first") -> str:
    """The told line as the roll-back sentence carries it: without its full stop."""
    label = ChallengeRunner._told_label({"check": check}, pass_kind=pass_kind)[0]
    return label.rstrip(".")


# ── SCRIPTED FAKES ───────────────────────────────────────────────────────────


class ScriptedAgent:
    """A stateful fake ``_run_opencode_serve`` that runs real git in the worktree.

    One rule per expected drive, consumed once: ``predicate(phase, prompt)``
    decides, ``action(worktree)`` runs the model's work (file writes, real git
    commits/resets, deleting `.git`, or ``None`` for doing nothing). An
    unexpected drive raises so a looping or mis-ordered loop fails loudly
    instead of hanging.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._rules: list[
            tuple[Callable[[str, str], bool], Callable[[Path], None] | None, bool]
        ] = []

    def on(
        self,
        predicate: Callable[[str, str], bool],
        action: Callable[[Path], None] | None = None,
    ) -> ScriptedAgent:
        self._rules.append((predicate, action, False))
        return self

    def phase(
        self, phase: str, action: Callable[[Path], None] | None = None
    ) -> ScriptedAgent:
        return self.on(lambda p, _prompt, _phase=phase: p == _phase, action)

    def __call__(self, **kwargs: Any) -> _OpencodeRunStats:
        phase = str(kwargs.get("phase") or "")
        prompt = str(kwargs.get("prompt") or "")
        worktree = Path(kwargs["active_cell"].config.worktree)
        self.calls.append({"phase": phase, "prompt": prompt, "worktree": worktree})
        for index, (predicate, action, consumed) in enumerate(self._rules):
            if consumed or not predicate(phase, prompt):
                continue
            self._rules[index] = (predicate, action, True)
            if action is not None:
                action(worktree)
            return _stats(session_id="sess-1", exit_code=0, cost_usd=0.0)
        raise AssertionError(
            f"unexpected serve drive phase={phase!r} prompt={prompt[:120]!r}"
        )

    # ── views over what was told ──
    def prompts_for(self, phase: str) -> list[str]:
        return [c["prompt"] for c in self.calls if c["phase"] == phase]

    def phases(self) -> list[str]:
        return [c["phase"] for c in self.calls]


class ScriptedGrades:
    """A scripted ``_run_gate_report``: one queued report per expected grade.

    Each queued item is a report dict or a callable taking the grade kwargs and
    returning one. A grade beyond the script raises — the loop may not grade
    more times than the test expected.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._queue: list[Any] = []

    def queue(self, *reports: Any) -> ScriptedGrades:
        self._queue.extend(reports)
        return self

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(dict(kwargs))
        if not self._queue:
            raise AssertionError(
                f"unexpected grade call #{len(self.calls)} checks={kwargs.get('checks')}"
            )
        nxt = self._queue.pop(0)
        return dict(nxt(kwargs)) if callable(nxt) else dict(nxt)


def _pass() -> dict[str, Any]:
    return {"verdict": "PASS", "conformed": True, "problems": [], "failed_gates": []}


def _fail(*checks: str) -> dict[str, Any]:
    return {
        "verdict": "FAIL",
        "conformed": True,
        "problems": [
            {"check": c, "observed": f"observed failure for {c}"} for c in checks
        ],
        "failed_gates": list(checks),
    }


def _ungradable() -> dict[str, Any]:
    return {
        "gradable": False,
        "ungradable_reason": "synthetic",
        "verdict": "FAIL",
        "conformed": True,
        "problems": [],
        "failed_gates": [],
    }


# ── REAL-GIT ACTIONS FOR THE SCRIPTED AGENT ─────────────────────────────────


def _git(worktree: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(worktree),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res.stdout.strip()


def _write(worktree: Path, rel: str, text: str) -> None:
    path = worktree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_only(rel: str, text: str) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _write(worktree, rel, text)

    return action


def _write_and_commit(
    rel: str, text: str, message: str = "model work"
) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _write(worktree, rel, text)
        _git(worktree, "add", "-A")
        _git(worktree, "commit", "-m", message)

    return action


def _commit_existing(message: str) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _git(worktree, "add", "-A")
        _git(worktree, "commit", "-m", message)

    return action


def _reset_hard(ref: str) -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _git(worktree, "reset", "--hard", ref)

    return action


def _delete_git(worktree: Path) -> None:
    shutil.rmtree(worktree / ".git")


def _orphan_rewrite(message: str = "rewritten history") -> Callable[[Path], None]:
    def action(worktree: Path) -> None:
        _git(worktree, "checkout", "--orphan", "rewritten")
        _git(worktree, "add", "-A")
        _git(worktree, "commit", "-m", message)

    return action


# ── THE PLAN AND THE CELL HARNESS ───────────────────────────────────────────


def _piece_plan(
    rollback: str | None = "auto",
    piece_check: str = "F37",
    backend_checks: tuple[str, ...] = ("G01",),
) -> list[Phase]:
    return [
        Phase(1, "Backend", None, "chunk-01.md", "SPEC 1", checks=backend_checks),
        Phase(
            2,
            "Piece 1",
            None,
            "pieces/01-board.md",
            "SPEC 2",
            checks=(piece_check,),
            rollback=rollback,
        ),
    ]


def _pack_factory(phases: list[Phase]) -> type:
    """A fake PromptPack carrying the test's plan while reading the real piece texts."""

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
            merged: dict[str, None] = {}
            for phase in phases:
                if phase.index <= up_to_index:
                    for check in phase.checks:
                        merged.setdefault(check, None)
            return tuple(merged)

        def whole_spec(self) -> str:
            return "\n\n".join(p.text for p in phases)

        def text(self, relative: str) -> str:
            body = (REAL_PROMPTS / relative).read_text(encoding="utf-8").rstrip("\n")
            if not body.strip():
                raise RuntimeError(f"empty prompt text: {relative}")
            return body

    return _FakePack


class _Harness:
    def __init__(
        self,
        *,
        runner: ChallengeRunner,
        agent: ScriptedAgent,
        grades: ScriptedGrades,
        client: _CellServeClient,
        run_dir: Path,
        pauses: list[tuple[str, str | None]],
    ) -> None:
        self.runner = runner
        self.agent = agent
        self.grades = grades
        self.client = client
        self.run_dir = run_dir
        self.pauses = pauses

    @property
    def worktree(self) -> Path:
        return self.run_dir / "worktree"

    def live_rows(self) -> list[dict[str, Any]]:
        path = self.run_dir / "live.jsonl"
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def live_kinds(self) -> list[str]:
        return [row["kind"] for row in self.live_rows()]

    def ledger(self) -> dict[str, Any]:
        """The good ledger, by tag."""
        good = json.loads(
            (self.run_dir / "good-ledger.json").read_text(encoding="utf-8")
        )["good"]
        return {entry["tag"]: entry for entry in good}

    def git_tags(self) -> list[str]:
        return sorted(_git(self.worktree, "tag").splitlines())

    def git_log(self) -> list[str]:
        return _git(self.worktree, "log", "--all", "--format=%s").splitlines()

    def head(self) -> str:
        return _git(self.worktree, "rev-parse", "HEAD")

    def resolve(self, ref: str) -> str | None:
        res = subprocess.run(
            ["git", "rev-parse", ref],
            cwd=str(self.worktree),
            capture_output=True,
            text=True,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else None

    def run(self, *, label: str = "piece-cell") -> Any:
        return self.runner._run_cell_impl(
            run_label=label,
            run_dir=self.run_dir,
            task_id="backgammon",
        )


def _wire_cell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: list[Phase] | None = None,
    agent: ScriptedAgent | None = None,
    grades: ScriptedGrades | None = None,
    compact: str = "off",
    pause_after_grade: bool = False,
    record_pauses: bool = False,
    resume_checkpoint: Path | None = None,
    resume_phase: int | None = None,
) -> _Harness:
    _patch_fake_docker(monkeypatch)
    fake_pack = _pack_factory(plan or _piece_plan())
    monkeypatch.setattr(runner_mod, "PromptPack", fake_pack)
    monkeypatch.setattr(piece_loop_mod, "PromptPack", fake_pack)
    if resume_checkpoint is not None:
        runner = ChallengeRunner(
            task_dir=TASK_DIR,
            work_root=tmp_path / "work-root",
            model="local-llm-proxy/okp-bench-worker",
            cost_limit_usd=None,
            pause_after_grade=True,
            resume_checkpoint=resume_checkpoint,
            resume_phase=resume_phase,
        )
    else:
        runner = _make_runner(tmp_path, cost_limit_usd=None)
        runner.pause_after_grade = pause_after_grade
    runner.gate_roster_path = _roster(tmp_path)
    if compact != "off":
        runner.compact = compact

    client = _CellServeClient()
    monkeypatch.setattr(challenge_mod, "ServeClient", lambda *a, **k: client)

    agent = agent or ScriptedAgent()
    grades = grades or ScriptedGrades()
    monkeypatch.setattr(runner, "_run_opencode_serve", agent)
    monkeypatch.setattr(runner, "_run_gate_report", grades)

    pauses: list[tuple[str, str | None]] = []
    if record_pauses:

        def _fake_pause(**kwargs: Any) -> float:
            pauses.append((str(kwargs.get("kind")), kwargs.get("told_text")))
            return 0.0

        monkeypatch.setattr(runner, "_run_operator_pause", _fake_pause)

    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    runner._live = LiveStream.for_run(run_dir, run_id="piece-test")
    return _Harness(
        runner=runner,
        agent=agent,
        grades=grades,
        client=client,
        run_dir=run_dir,
        pauses=pauses,
    )


# ── 1. EVERY PIECE PASSES ───────────────────────────────────────────────────


def test_every_piece_passes_creates_base_and_good_tags_ledger_and_compaction_on_good(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2", _write_and_commit("public/board.html", "<div>board</div>")
    )
    grades = ScriptedGrades().queue(_pass(), _pass())
    h = _wire_cell(
        tmp_path, monkeypatch, agent=agent, grades=grades, compact="after-build"
    )

    result = h.run()

    # (a) What was TOLD: the first piece carries plan.md, every piece commit.md.
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"]
    assert h.agent.prompts_for("initial-chunk-1") == ["BUILD STEP 1"]
    piece_prompt = h.agent.prompts_for("initial-chunk-2")[0]
    assert PIECE_PLAN_TEXT in piece_prompt, (
        "the first piece is told the whole piece list"
    )
    assert COMMIT_TEXT in piece_prompt, "every piece message carries the commit line"
    build_part = piece_prompt.split(COMMIT_TEXT)[0]
    assert build_part.startswith(PIECE_PLAN_TEXT) and "BUILD STEP 2" in build_part

    # (b) The TREE.
    assert (h.worktree / "public/board.html").is_file()

    # (c) COMMITS and TAGS and the good ledger.
    assert h.git_tags() == ["good-1", "good-base"]
    commit_events = [e for e in result.piece_events if e["type"] == "commit"]
    assert commit_events and commit_events[0]["who"] == "model"
    assert commit_events[0]["turn_kind"] == "build"
    ledger = h.ledger()
    assert list(ledger) == ["good-base", "good-1"]
    assert ledger["good-base"]["snapshot"] and ledger["good-1"]["snapshot"]

    # (e) The live/run record.
    goods = [e for e in result.piece_events if e["type"] == "good"]
    assert any(e["piece"] == 1 and e["tag"] == "good-1" for e in goods)
    assert any(e["piece"] is None and e["tag"] == "good-base" for e in goods)
    assert "piece.commit" in h.live_kinds()
    assert "piece.good" in h.live_kinds()
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"

    # (d) COMPACTION: a passing piece compacts once after GOOD when mode != off.
    # In after-build mode the backend phase also compacts once after its build
    # chunk, so there are two summarize calls; the piece's piece.good row
    # precedes the LAST compaction (the one fired on the piece's good grade).
    compaction_rows = [r for r in h.live_rows() if r["kind"] == "compaction"]
    assert len(h.client.summarize_calls) == 2, (
        f"expected one backend-build and one piece-good compaction, got "
        f"{len(h.client.summarize_calls)}: {h.client.summarize_calls}"
    )
    assert len(compaction_rows) == 2
    rows = h.live_rows()
    good_row = next(i for i, r in enumerate(rows) if r["kind"] == "piece.good")
    compaction_indices = [i for i, r in enumerate(rows) if r["kind"] == "compaction"]
    assert good_row < compaction_indices[-1], (
        "the piece's good compaction must run after piece.good"
    )


# ── 2. OLD BROKE, ROLLED BACK PROPERLY ─────────────────────────────────────


def test_old_broke_rollback_to_good_base_is_verified_and_wins_the_piece(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    agent.phase(
        "rollback-2",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit(
                "public/board.html", "<div>board</div>", "rebuild piece 1"
            )(wt),
        ),
    )
    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    # (a) The rollback message names the measured old-broke line, the tag and the commit line.
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "rollback-2"]
    rb_prompt = agent.prompts_for("rollback-2")[0]
    assert _told(G01_CHECK) in rb_prompt, "the old-broke finding is told"
    assert "Roll back to the commit tagged good-base" in rb_prompt
    assert COMMIT_TEXT in rb_prompt
    assert "{what was measured}" not in rb_prompt and "{last good}" not in rb_prompt
    assert "PHASE SPEC 2" in rb_prompt
    assert "You are working on phase 2: Piece 1." in rb_prompt

    # (b) The TREE: the broken file is gone, the rebuilt piece is in.
    assert not (h.worktree / "public/broken.txt").exists()
    assert (h.worktree / "public/board.html").is_file()

    # (c) COMMITS and TAGS: good-base is an ancestor of HEAD; the broken commit is not.
    rollbacks = [e for e in result.piece_events if e["type"] == "rollback"]
    assert len(rollbacks) == 1 and rollbacks[0]["who"] == "model"
    broken_commit = rollbacks[0]["from_commit"]
    head = h.head()
    assert h.resolve("good-base") is not None
    assert _is_ancestor(h.worktree, "good-base", head)
    assert not _is_ancestor(h.worktree, broken_commit, head), (
        "the broken commit must not be an ancestor of the rebuilt head"
    )
    assert "good-1" in h.git_tags()
    goods = [e for e in result.piece_events if e["type"] == "good"]
    assert any(e["piece"] == 1 for e in goods)
    assert "piece.rollback" in h.live_kinds() and "piece.good" in h.live_kinds()

    # (d) COMPACTION: no compaction at all in `off` mode — the rollback path compacts nothing.
    assert h.client.summarize_calls == []
    assert "compaction" not in h.live_kinds()

    # (e) The record.
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


def _is_ancestor(worktree: Path, ancestor: str, descendant: str) -> bool:
    res = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=str(worktree),
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


# ── 3. OLD BROKE, AGENT IGNORES IT ─────────────────────────────────────────


def test_old_broke_ignored_by_agent_restores_from_good_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    agent.phase(
        "rollback-2",
        _write_and_commit("public/ignored-fix.txt", "ignored", "ignored rollback"),
    )
    agent.phase(
        "restore-2",
        _write_and_commit(
            "public/board.html", "<div>board</div>", "rebuild after restore"
        ),
    )
    seen_at_last_grade: list[list[str]] = []

    def _last_grade(kwargs: Any) -> dict[str, Any]:
        wt = Path(kwargs["worktree"])
        seen_at_last_grade.append(
            sorted(
                str(p.relative_to(wt))
                for p in wt.rglob("*")
                if p.is_file()
                and ".git" not in p.parts
                and p.name not in {"AGENTS.md", "opencode.json"}
            )
        )
        return _pass()

    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK), _last_grade)
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    # The harness restores from the good snapshot and tells the restored line.
    assert h.agent.phases() == [
        "initial-chunk-1",
        "initial-chunk-2",
        "rollback-2",
        "restore-2",
    ]
    restore_prompt = agent.prompts_for("restore-2")[0]
    assert RESTORED_TEXT in restore_prompt
    assert COMMIT_TEXT in restore_prompt
    assert "PHASE SPEC 2" in restore_prompt
    assert "You are working on phase 2: Piece 1." in restore_prompt
    assert "Build this piece again." not in restore_prompt
    restores = [e for e in result.piece_events if e["type"] == "restore"]
    assert len(restores) == 1 and restores[0]["who"] == "harness"
    assert any(
        r["kind"] == "piece.rollback" and r.get("who") == "harness"
        for r in h.live_rows()
    )

    # The ignored tree was never the one graded: both broken files are gone.
    assert seen_at_last_grade, "the final grade ran"
    assert "public/broken.txt" not in seen_at_last_grade[0]
    assert "public/ignored-fix.txt" not in seen_at_last_grade[0]
    assert "public/board.html" in seen_at_last_grade[0]
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── 4. ROLLED BACK TO THE WRONG COMMIT ─────────────────────────────────────


def test_rollback_to_wrong_commit_is_detected_and_restored_from_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    # HEAD~2 is the empty root commit — good-base is NOT its ancestor.
    agent.phase("rollback-2", _reset_hard("HEAD~2"))
    agent.phase(
        "restore-2",
        _write_and_commit(
            "public/board.html", "<div>board</div>", "rebuild after restore"
        ),
    )
    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    restores = [e for e in result.piece_events if e["type"] == "restore"]
    assert len(restores) == 1 and restores[0]["who"] == "harness", (
        f"a wrong-ref reset must be detected and restored: {result.piece_events}"
    )
    restore_prompt = agent.prompts_for("restore-2")[0]
    assert RESTORED_TEXT in restore_prompt
    assert "PHASE SPEC 2" in restore_prompt
    assert "You are working on phase 2: Piece 1." in restore_prompt
    assert "Build this piece again." not in restore_prompt
    assert any(
        r["kind"] == "piece.rollback" and r.get("who") == "harness"
        for r in h.live_rows()
    )
    assert (h.worktree / "public/board.html").is_file()
    assert not (h.worktree / "public/broken.txt").exists()
    assert _is_ancestor(h.worktree, "good-base", h.head())
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── 5. AGENT DOESN'T COMMIT — THE HARNESS COMMITS ──────────────────────────


def test_turns_that_do_not_commit_are_committed_by_the_harness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    # Build turn writes a file and never commits.
    agent.phase("initial-chunk-2", _write_only("public/board.txt", "build work"))
    # Repair turn (new-wrong F37) writes a file and never commits either.
    agent.phase("feedback-2", _write_only("public/board.txt", "repair work"))
    grades = ScriptedGrades().queue(_pass(), _fail(F37_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    commits = [e for e in result.piece_events if e["type"] == "commit"]
    assert [(e["turn_kind"], e["who"]) for e in commits] == [
        ("build", "harness"),
        ("repair", "harness"),
    ], f"the harness must commit both uncommitted turns: {commits}"
    base_commit = h.ledger()["good-base"]["commit"]
    assert commits[0]["from_commit"] == base_commit
    assert commits[0]["to_commit"] != base_commit
    assert commits[1]["from_commit"] == commits[0]["to_commit"]
    assert h.head() == commits[1]["to_commit"]
    assert h.head() != base_commit
    assert "piece.commit" in h.live_kinds()
    assert h.resolve("good-1") == h.head()
    assert result.verdict == "PASS"


# ── 6. OLD BROKE AND NEW WRONG: ROLLBACK ONLY, NEW FINDING WITHHELD ─────────


def test_old_broke_and_new_wrong_rollback_message_names_only_the_old_broke_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # F69 is the new piece's check here, not F37: F37 is stage 3 and G01 is
    # stage 6, so with F37+G01 failing only F37 would be the visible stage
    # complaint. F69 and G01 share stage 6, so BOTH are visible and the test
    # proves the rollback names only the old-broke one.
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    agent.phase(
        "rollback-2",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit(
                "public/board.html", "<div>board</div>", "rebuild piece 1"
            )(wt),
        ),
    )
    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK, F69_CHECK), _pass())
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=_piece_plan("auto", piece_check="F69"),
        agent=agent,
        grades=grades,
    )

    result = h.run()

    assert h.grades.calls[1]["checks"] == ("G01", "F69")
    rb_prompt = agent.prompts_for("rollback-2")[0]
    assert _told(G01_CHECK) in rb_prompt, "the old-broke finding is told"
    assert _told(F69_CHECK) not in rb_prompt, (
        "the new piece's own complaint is not swept into the rollback message"
    )
    assert "PHASE SPEC 2" in rb_prompt
    assert "You are working on phase 2: Piece 1." in rb_prompt
    rollbacks = [e for e in result.piece_events if e["type"] == "rollback"]
    assert len(rollbacks) == 1
    assert _told(G01_CHECK) in rollbacks[0]["reason"]
    assert _told(F69_CHECK) not in rollbacks[0]["reason"]
    assert result.verdict == "PASS"
    assert "good-1" in h.git_tags()


# ── 7. ONLY THE NEW PIECE WRONG — ORDINARY REPAIR IN PLACE ─────────────────


def test_new_piece_wrong_only_repairs_in_place_with_no_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2", _write_and_commit("public/board.txt", "v1", "build piece 1")
    )
    agent.phase(
        "feedback-2", _write_and_commit("public/board.txt", "v2", "fix piece 1")
    )
    grades = ScriptedGrades().queue(_pass(), _fail(F37_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "feedback-2"]
    feedback_prompt = agent.prompts_for("feedback-2")[0]
    assert _told(F37_CHECK) in feedback_prompt, "the new-wrong finding is told"
    assert COMMIT_TEXT in feedback_prompt
    assert "Roll back to the commit tagged" not in feedback_prompt
    assert ROLLBACK_TEXT.split("{what was measured}")[0] not in feedback_prompt
    assert "You are working on phase 2:" in feedback_prompt
    assert not [e for e in result.piece_events if e["type"] == "rollback"]
    assert "piece.rollback" not in h.live_kinds()
    assert "good-base" in h.git_tags() and "good-1" in h.git_tags()
    assert h.ledger()["good-base"]["commit"] == h.resolve("good-base")
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── 8. INSTRUMENT FAULT: PAUSE, NOTHING TOLD ────────────────────────────────


def test_instrument_fault_pauses_operator_tells_nothing_and_regrades_on_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2", _write_and_commit("public/board.txt", "v1", "build piece 1")
    )
    # _grade_measured regrades once on an ungradable report before raising; after
    # the operator pause is released the piece grade runs again and passes.
    grades = ScriptedGrades().queue(_pass(), _ungradable(), _ungradable(), _pass())
    h = _wire_cell(
        tmp_path, monkeypatch, agent=agent, grades=grades, record_pauses=True
    )

    result = h.run()

    # No feedback, rollback, or restore drive was ever sent after the build.
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2"]
    assert h.pauses == [("instrument-fault", None)], (
        f"one instrument-fault pause with told_text None expected: {h.pauses}"
    )
    # The fault attempt is recorded as such; releasing the pause re-grades and
    # the cell finishes — never void, never instrument_fault.
    assert result.attempt_reports[1]["instrument_fault"] is True
    assert result.attempt_reports[-1]["verdict"] == "PASS"
    assert cell_void({"terminal_reason": result.termination_reason})["is_void"] is False
    assert result.termination_reason == "gates_green"
    assert result.verdict == "PASS"
    assert not [e for e in result.piece_events if e["type"] in {"rollback", "restore"}]


# ── 9. THIRD FAILURE AFTER TWO ROLL-BACKS TELLS EVERY FINDING ──────────────


def test_third_failure_after_two_rollbacks_tells_every_old_broke_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2", _write_and_commit("public/broken.txt", "b0", "break backend")
    )
    agent.phase(
        "rollback-2",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit("public/broken.txt", "b1", "still broken 1")(wt),
        ),
    )
    agent.phase(
        "rollback-3",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit("public/broken.txt", "b2", "still broken 2")(wt),
        ),
    )
    agent.phase(
        "rollback-4",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit("public/board.html", "good", "rebuild piece 1")(wt),
        ),
    )
    grades = ScriptedGrades().queue(
        _pass(),
        _fail(G01_CHECK, G02_CHECK),
        _fail(G01_CHECK, G02_CHECK),
        _fail(G01_CHECK, G02_CHECK),
        _pass(),
    )
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=_piece_plan("auto", backend_checks=("G01", "G02")),
        agent=agent,
        grades=grades,
    )

    result = h.run()

    assert agent.phases() == [
        "initial-chunk-1",
        "initial-chunk-2",
        "rollback-2",
        "rollback-3",
        "rollback-4",
    ]
    first = agent.prompts_for("rollback-2")[0]
    second = agent.prompts_for("rollback-3")[0]
    third = agent.prompts_for("rollback-4")[0]
    assert _told(G01_CHECK) in first and _told(G02_CHECK) not in first
    assert _told(G01_CHECK) in second and _told(G02_CHECK) not in second
    assert _told(G01_CHECK) in third and _told(G02_CHECK) in third, (
        "the third failure must name every measured old-broke finding"
    )
    for prompt in (first, second, third):
        assert "PHASE SPEC 2" in prompt
        assert "You are working on phase 2: Piece 1." in prompt
    rollbacks = [e for e in result.piece_events if e["type"] == "rollback"]
    assert len(rollbacks) == 3
    assert _told(G01_CHECK) in rollbacks[2]["reason"]
    assert _told(G02_CHECK) in rollbacks[2]["reason"]
    assert result.verdict == "PASS"
    assert "good-1" in h.git_tags()


# ── 10. REWRITTEN HISTORY OR DELETED .git ───────────────────────────────────


@pytest.mark.parametrize("damage", ["delete-git", "orphan-rewrite"])
def test_damaged_history_is_detected_and_restored_from_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str
) -> None:
    damage_action = _delete_git if damage == "delete-git" else _orphan_rewrite()
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    agent.phase("rollback-2", damage_action)
    agent.phase(
        "restore-2",
        _write_and_commit(
            "public/board.html", "<div>board</div>", "rebuild after restore"
        ),
    )
    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    assert h.agent.phases() == [
        "initial-chunk-1",
        "initial-chunk-2",
        "rollback-2",
        "restore-2",
    ]
    restores = [e for e in result.piece_events if e["type"] == "restore"]
    assert len(restores) == 1 and restores[0]["who"] == "harness", (
        f"{damage}: damaged history must be restored from the good snapshot: {result.piece_events}"
    )
    restore_prompt = agent.prompts_for("restore-2")[0]
    assert RESTORED_TEXT in restore_prompt
    assert "PHASE SPEC 2" in restore_prompt
    assert "You are working on phase 2: Piece 1." in restore_prompt
    assert "Build this piece again." not in restore_prompt
    assert any(
        r["kind"] == "piece.rollback" and r.get("who") == "harness"
        for r in h.live_rows()
    )
    assert (h.worktree / "public/board.html").is_file()
    assert not (h.worktree / "public/broken.txt").exists()
    assert "good-base" in h.git_tags() and "good-1" in h.git_tags()
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"


# ── 11. A TURN THAT CHANGES NOTHING ─────────────────────────────────────────


def test_turn_that_changes_nothing_makes_no_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase("initial-chunk-2", None)  # does nothing at all
    grades = ScriptedGrades().queue(_pass(), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    assert COMMIT_TEXT in agent.prompts_for("initial-chunk-2")[0]
    assert [e for e in result.piece_events if e["type"] == "commit"] == [], (
        "an unchanged tree must not be committed"
    )
    base_commit = h.ledger()["good-base"]["commit"]
    assert h.head() == base_commit
    assert h.resolve("good-1") == h.resolve("good-base")
    assert _git(h.worktree, "rev-list", "--count", "HEAD") == "2", (
        "only the initial empty commit and the baseline commit exist"
    )
    assert result.verdict == "PASS"


# ── 12. OLD CODE CHANGED, OLD CHECKS STILL PASS ─────────────────────────────


def test_old_code_changed_but_old_checks_pass_takes_the_new_wrong_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _backend_and_piece(worktree: Path) -> None:
        game = worktree / "src" / "game.ts"
        game.write_text(
            game.read_text(encoding="utf-8") + "\n// backend touched\n",
            encoding="utf-8",
        )
        _write(worktree, "public/board.txt", "piece")
        _git(worktree, "add", "-A")
        _git(worktree, "commit", "-m", "piece plus backend change")

    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase("initial-chunk-2", _backend_and_piece)
    agent.phase(
        "feedback-2", _write_and_commit("public/board.txt", "fixed", "fix piece")
    )
    grades = ScriptedGrades().queue(_pass(), _fail(F37_CHECK), _pass())
    h = _wire_cell(tmp_path, monkeypatch, agent=agent, grades=grades)

    result = h.run()

    assert h.grades.calls[1]["checks"] == ("G01", "F37")
    assert h.agent.phases() == ["initial-chunk-1", "initial-chunk-2", "feedback-2"]
    feedback_prompt = agent.prompts_for("feedback-2")[0]
    assert _told(F37_CHECK) in feedback_prompt
    assert COMMIT_TEXT in feedback_prompt
    assert "Roll back to the commit tagged" not in feedback_prompt
    assert "You are working on phase 2:" in feedback_prompt
    assert not [e for e in result.piece_events if e["type"] == "rollback"]
    assert "piece.rollback" not in h.live_kinds()
    changed = _git(h.worktree, "diff", "--name-only", "good-base", "HEAD").splitlines()
    assert "src/game.ts" in changed, "the backend edit is in the piece history"
    assert "good-1" in h.git_tags()
    assert result.verdict == "PASS"


# ── 13. RESUME: tests/test_piece_loop_hard_cases.py, "A REAL RESUME" ─────────


# ── 14. "ask" — PAUSE BEFORE THE ROLLBACK MESSAGE IS SENT ───────────────────


def test_ask_rollback_pauses_unconditionally_shows_the_message_and_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase(
        "initial-chunk-2",
        _write_and_commit("public/broken.txt", "broken", "break backend"),
    )
    agent.phase(
        "rollback-2",
        lambda wt: (
            _reset_hard("good-base")(wt),
            _write_and_commit(
                "public/board.html", "<div>board</div>", "rebuild piece 1"
            )(wt),
        ),
    )
    grades = ScriptedGrades().queue(_pass(), _fail(G01_CHECK), _pass())
    h = _wire_cell(
        tmp_path,
        monkeypatch,
        plan=_piece_plan("ask"),
        agent=agent,
        grades=grades,
        record_pauses=True,
    )
    assert h.runner.pause_after_grade is False

    result = h.run()

    assert len(h.pauses) == 1, f"exactly one ask pause expected: {h.pauses}"
    kind, told = h.pauses[0]
    assert kind == "rollback"
    assert told is not None
    sent = agent.prompts_for("rollback-2")[0]
    assert told == sent, "release sends the exact message the operator was shown"
    assert _told(G01_CHECK) in told
    assert "Roll back to the commit tagged good-base" in told
    assert COMMIT_TEXT in told
    assert "{what was measured}" not in told and "{last good}" not in told
    assert "PHASE SPEC 2" in told
    assert "You are working on phase 2: Piece 1." in told
    assert agent.phases() == ["initial-chunk-1", "initial-chunk-2", "rollback-2"]
    assert result.verdict == "PASS"
    assert "good-1" in h.git_tags()


# ── GUARDS: NON-PIECE PHASES ARE UNCHANGED ──────────────────────────────────


@pytest.mark.parametrize("compact", ["after-build", "every-idle"])
def test_non_piece_phases_send_no_piece_text_make_no_piece_events_and_still_compact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, compact: str
) -> None:
    plan = [
        Phase(1, "Layer 3 — one", 3, "chunk-01.md", "SPEC 1"),
        Phase(2, "Layer 3 — two", 3, "chunk-02.md", "SPEC 2"),
    ]
    agent = ScriptedAgent()
    agent.phase("initial-chunk-1")
    agent.phase("initial-chunk-2")
    grades = ScriptedGrades().queue(_pass(), _pass())
    h = _wire_cell(
        tmp_path, monkeypatch, plan=plan, agent=agent, grades=grades, compact=compact
    )

    result = h.run()

    # No piece prompt text anywhere in a non-piece build.
    assert agent.prompts_for("initial-chunk-1") == ["BUILD STEP 1"]
    assert agent.prompts_for("initial-chunk-2") == ["BUILD STEP 2"]
    for prompt in (c["prompt"] for c in agent.calls):
        assert PIECE_PLAN_TEXT not in prompt
        assert COMMIT_TEXT not in prompt

    # No piece events, ledger, or tags.
    assert result.piece_events == []
    assert not any(kind.startswith("piece.") for kind in h.live_kinds()), (
        f"non-piece cell emitted piece rows: {h.live_kinds()}"
    )
    assert not (h.run_dir / "good-ledger.json").exists()
    assert h.git_tags() == []
    assert _git(h.worktree, "rev-list", "--count", "HEAD") == "1"

    # The old build-path compaction still fires, once per non-piece build chunk.
    assert h.grades.calls[0]["layer"] == 3
    assert h.grades.calls[1]["layer"] == 3
    assert len(h.client.summarize_calls) == 2, (
        f"{compact}: each non-piece build chunk compacts: {h.client.summarize_calls}"
    )
    assert len([r for r in h.live_rows() if r["kind"] == "compaction"]) == 2
    assert result.verdict == "PASS"
    assert result.termination_reason == "gates_green"

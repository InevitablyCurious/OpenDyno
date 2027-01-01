"""A build step that ends with no code changed is handed over again, with its brief.

Run 1798273951 thought the engine through three times, was cut off each time, and wrote
none of it. The step was graded as built and the model heard about a stub's problems.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.adapters.challenge.constants import _MAX_UNBUILT_HANDOVERS
from harness.adapters.challenge.telemetry import _code_state
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)

SAYS = "You returned early without changing any code. Please complete the following build requirements:"
BRIEF = "PHASE 1: the engine"


def _drive(tmp_path: Path, states: list[str | None], drives: int, **kw):
    """One step whose code reads as `states` before it and after each drive."""
    runner = _make_runner(tmp_path, **kw)
    client = _FakeServeClient()
    client.metrics_script = [dict(_ZERO_METRICS)] + [
        _metrics(n, 10 * n, 5 * n)
        for d in range(1, drives + 1)
        for n in ((d, d) if d < drives else (d,))
    ]
    left = list(states)
    stats = runner._run_serve_chunked(
        active_cell=_FakeCell(),
        client=client,
        session_id="ses",
        prompts=[BRIEF],
        phase_index=1,
        run_label="cell",
        code_state=lambda: left.pop(0),
    )
    return stats, [text for _, text in client.sent_prompts], client


def test_a_step_that_wrote_code_is_driven_once(tmp_path: Path) -> None:
    stats, sent, _ = _drive(tmp_path, ["a", "b"], 1)
    assert sent == [BRIEF]
    assert "handed_over_again" not in stats.chunk_reports[0]


def test_a_step_that_wrote_none_hears_so_with_its_whole_brief(tmp_path: Path) -> None:
    stats, sent, _ = _drive(tmp_path, ["a", "a", "b"], 2)
    assert sent == [BRIEF, f"{SAYS}\n\n{BRIEF}"]
    assert stats.exit_code == 0
    assert stats.turns == 2
    report = stats.chunk_reports[0]
    assert report["handed_over_again"] == 1
    assert len(stats.chunk_reports) == 1  # one step, however often it was handed over


def test_it_stops_after_two_and_the_step_goes_to_its_grade(tmp_path: Path) -> None:
    assert _MAX_UNBUILT_HANDOVERS == 2
    stats, sent, _ = _drive(tmp_path, ["a"] * 9, 3)
    assert len(sent) == 3
    assert stats.exit_code == 0
    assert stats.chunk_reports[0]["handed_over_again"] == 2


def test_code_that_cannot_be_read_never_says_it_was_left_alone(tmp_path: Path) -> None:
    _, sent, _ = _drive(tmp_path, [None, None], 1)
    assert sent == [BRIEF]


def test_without_a_reader_a_step_is_driven_once_as_before(tmp_path: Path) -> None:
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.metrics_script = [dict(_ZERO_METRICS), _metrics(1, 10, 5)]
    runner._run_serve_chunked(
        active_cell=_FakeCell(),
        client=client,
        session_id="ses",
        prompts=[BRIEF],
        run_label="cell",
    )
    assert len(client.sent_prompts) == 1


@pytest.mark.parametrize(
    ("change", "counts"),
    [
        (lambda w: (w / "src/game.ts").write_text("new"), True),
        (lambda w: (w / "public/new.css").write_text("x"), True),
        (lambda w: (w / "src/game.ts").unlink(), True),
        (lambda w: (w / "notes.md").write_text("a plan"), False),
        (lambda w: (w / "test-game.js").write_text("a script"), False),
        (lambda w: (w / "src/game.ts").touch(), False),
    ],
)
def test_only_the_code_the_step_is_asked_for_counts(tmp_path, change, counts) -> None:
    for name in ("src/game.ts", "src/ai.ts", "public/app.js"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("stub")
    before = _code_state(tmp_path)
    change(tmp_path)
    assert (_code_state(tmp_path) != before) is counts


def test_a_folder_with_no_code_reads_as_nothing(tmp_path: Path) -> None:
    assert _code_state(tmp_path) is None


def test_the_runner_reads_the_cells_own_code_for_every_build_step() -> None:
    import inspect

    from harness.adapters.challenge.runner import ChallengeRunner

    source = inspect.getsource(ChallengeRunner)
    build = source[source.index("step=build-phase-start") :]
    call = build[build.index("self._run_serve_chunked(") :][:1200]
    assert "else lambda: _code_state(worktree)" in call
    assert "None\n" in call and "if phase.only_checks" in call


def test_a_step_that_only_checks_may_change_nothing() -> None:
    """Run 1798601854 tested the finished game, rightly changed nothing, and was told it
    had returned early. Only the last step asks for a test and not for a build."""
    from harness.prompt_pack import PromptPack

    prompts = Path(__file__).resolve().parents[1] / "task" / "backgammon" / "prompts"
    assert [p.name for p in PromptPack(prompts).phases() if p.only_checks] == [
        "Wire and verify"
    ]

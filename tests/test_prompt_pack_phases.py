"""The build phases are data: one declaration, one loader, one composed spec.

WHY. The owner's layered build is fourteen phases whose order, names and grader
layers live in the prompt pack (phase-plan.json), never in Python. Every
build-step message is the approved header plus the spec so far (phases 1..K),
so a fresh context always sees phases 1..K under their labels.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.prompt_pack import MissingPromptError, PromptPack, default_pack

REPO = Path(__file__).resolve().parents[1]
PACK = default_pack()

HEADER = (
    "This build has {N} phases. You are in phase {K}: {name}. The build spec so "
    "far follows, ending with this phase. Build only what phase {K} asks for, "
    "nothing more — not even a part you know the finished game will need; each "
    "part comes in its own phase. Earlier phases are done and must keep working."
)

EXPECTED = [
    (1, "Backend 1 — engine", None, "chunk-01.md"),
    (2, "Backend 2 — AI", None, "chunk-02.md"),
    (3, "Backend 3 — server", None, "chunk-03.md"),
    (4, "Board and side panel", None, "pieces/01-board-and-side-panel.md"),
    (5, "Bar and off tray", None, "pieces/02-bar-and-off-tray.md"),
    (6, "The 24 points", None, "pieces/03-the-24-points.md"),
    (7, "The points' colours", None, "pieces/04-the-points-colours.md"),
    (8, "The buttons", None, "pieces/05-the-buttons.md"),
    (9, "The game info", None, "pieces/06-the-game-info.md"),
    (10, "Checkers in place", None, "pieces/07-checkers-in-place.md"),
    (11, "Tall stacks", None, "pieces/08-tall-stacks.md"),
    (
        12,
        "Checkers on the bar and off",
        None,
        "pieces/09-checkers-on-the-bar-and-off.md",
    ),
    (13, "Layer 3 — gameplay", 3, "chunk-04-l3-gameplay.md"),
    (14, "Wire and verify", 3, "chunk-05.md"),
]

REMOVED_FRAMING = [
    "This is chunk 1 of 7",
    "This is chunk 2 of 7",
    "This is chunk 3 of 7",
    "This is the frontend build",
    "This is the final chunk",
    "chunk 4 of 7",
    "layer 1 of 3",
    "layer 2 of 3",
    "layer 3 of 3",
    "No pieces are drawn yet",
    "No pieces are drawn in this layer",
    "built in layer 1",
    "on top of the board (layer 1)",
]


def test_phase_plan_is_the_fourteen_declared_phases_in_order() -> None:
    plan = PACK.phases()
    assert [(p.index, p.name, p.layer, p.file) for p in plan] == EXPECTED


def test_every_build_step_message_has_the_header_and_the_spec_so_far() -> None:
    # Never a later phase: with all fourteen in every message, fresh runs built
    # the whole product during phase 1 (the operator, 2026-11-13).
    for k in range(1, 15):
        phase = PACK.phase(k)
        message = PACK.build_step_message(k)
        assert message.startswith(
            HEADER.format(N=len(PACK.phases()), K=k, name=phase.name)
        )
        positions = []
        for p in PACK.phases():
            label = f"## Phase {p.index}: {p.name}"
            if p.index > k:
                assert label not in message, f"phase {k} shows later phase {p.index}"
                assert p.text not in message, (
                    f"phase {k} carries phase {p.index}'s text"
                )
                continue
            assert label in message, f"phase {k} is missing the label for {p.index}"
            assert p.text in message, f"phase {k} is missing the text for {p.index}"
            positions.append(message.index(label))
        assert positions == sorted(positions), "phase labels out of order"


def test_no_note_to_ourselves_is_in_a_file_the_model_reads() -> None:
    # A prompt file is sent whole, so a "draft, not approved yet" comment in one
    # is read by the model (2026-12-16, the nine piece files).
    prompts = REPO / "task" / "backgammon" / "prompts"
    noted = [
        str(path.relative_to(prompts))
        for path in sorted(prompts.rglob("*.md"))
        if "<!--" in path.read_text(encoding="utf-8")
    ]
    assert noted == []


def test_no_removed_framing_appears_anywhere() -> None:
    spec = PACK.whole_spec()
    for fragment in REMOVED_FRAMING:
        assert fragment not in spec, f"removed framing leaked: {fragment!r}"


def test_shared_boilerplate_appears_exactly_once() -> None:
    spec = PACK.whole_spec()
    assert spec.count("REQUIREMENT — the game state MUST survive page reloads.") == 1
    assert spec.count("GOAL: We are building a fully functional backgammon game") == 1
    assert spec.count("~150 lines") == 1


def test_a_missing_declaration_is_loud(tmp_path: Path) -> None:
    (tmp_path / "chunk-01.md").write_text("hello", encoding="utf-8")
    with pytest.raises(MissingPromptError):
        PromptPack(tmp_path).phases()


def _copy_declared_specs(src: Path, dst: Path) -> None:
    """Copy every file the plan declares (chunks + numbered piece files)."""
    for chunk in src.glob("chunk-*.md"):
        (dst / chunk.name).write_text(
            chunk.read_text(encoding="utf-8"), encoding="utf-8"
        )
    (dst / "pieces").mkdir(exist_ok=True)
    for piece in (src / "pieces").glob("[0-9][0-9]-*.md"):
        (dst / "pieces" / piece.name).write_text(
            piece.read_text(encoding="utf-8"), encoding="utf-8"
        )


def test_a_declared_file_missing_from_disk_is_loud(tmp_path: Path) -> None:
    src = REPO / "task" / "backgammon" / "prompts"
    _copy_declared_specs(src, tmp_path)
    data = json.loads((src / "phase-plan.json").read_text(encoding="utf-8"))
    data["phases"][0]["file"] = "chunk-99.md"
    (tmp_path / "phase-plan.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(MissingPromptError):
        PromptPack(tmp_path).phases()


def test_an_undeclared_chunk_file_on_disk_is_loud(tmp_path: Path) -> None:
    src = REPO / "task" / "backgammon" / "prompts"
    _copy_declared_specs(src, tmp_path)
    (tmp_path / "chunk-99.md").write_text("extra", encoding="utf-8")
    (tmp_path / "phase-plan.json").write_text(
        (src / "phase-plan.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(MissingPromptError):
        PromptPack(tmp_path).phases()


def test_the_repair_tag_list_never_names_a_later_phases_tag() -> None:
    # the operator, 2026-11-13: the spec so far, never ahead. The "keep these tags"
    # block closing every repair message named fastForwardBtn in a phase that had
    # not asked for it yet, and the run's model built a Fast Forward button while
    # drawing the board.
    from harness.adapters.challenge import ChallengeRunner
    from harness.adapters.challenge.constants import _CONSTRAINTS

    def tags(block: str) -> list[str]:
        line = next(
            l for l in block.splitlines() if l.startswith("- the data-testid tags: ")
        )
        rest = line.split(": ", 1)[1].replace("; and on the dynamic elements ", ", ")
        return rest.split(", ")

    # Phase 4 (piece 1: board and side panel) names the static board tags and
    # nothing got only by a later piece. (`bar` is already named by the backend
    # chunks' spec text; `checker` and `die` are named up front from piece 1.)
    four = tags(ChallengeRunner._constraints_for(4))
    assert "board" in four and "checkerLayer" in four
    for later in (
        "point",
        "off-tray",
        "checkerCount",
        "hint",
        "fastForwardBtn",
    ):
        assert later not in four, later
    # Phase 5 (piece 2: bar and off tray) adds bar and off-tray.
    five = tags(ChallengeRunner._constraints_for(5))
    assert "bar" in five and "off-tray" in five
    for later in ("point", "checkerCount", "hint", "fastForwardBtn"):
        assert later not in five, later
    # Phase 6 (piece 3: the 24 points) adds point; checker was named from piece 1.
    six = tags(ChallengeRunner._constraints_for(6))
    assert "point" in six and "checker" in six
    assert ChallengeRunner._constraints_for(14) == _CONSTRAINTS
    assert ChallengeRunner._constraints_for(None) == _CONSTRAINTS


def test_checker_and_die_named_from_piece_one() -> None:
    from harness.adapters.challenge import ChallengeRunner

    def tags(block: str) -> list[str]:
        line = next(
            l for l in block.splitlines() if l.startswith("- the data-testid tags: ")
        )
        rest = line.split(": ", 1)[1].replace("; and on the dynamic elements ", ", ")
        return rest.split(", ")

    # Phase 3 is before piece 1. `die` was ALREADY named from phase 1
    # (chunk-01.md:46 has a backticked `die` parameter in a JSDoc signature), so
    # `die` is in the keep-list from phase 3 too — do NOT assert "die not in
    # phase 3"; the piece-1 line re-names `die` and newly names `checker`.
    assert "checker" not in tags(ChallengeRunner._constraints_for(3))
    four = tags(ChallengeRunner._constraints_for(4))
    assert "checker" in four and "die" in four
    for later in ("point", "off-tray", "checkerCount", "hint", "fastForwardBtn"):
        assert later not in four, later

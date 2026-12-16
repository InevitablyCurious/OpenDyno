"""A build piece's `rollback` policy is data in phase-plan.json, validated at load.

Piece phases 4..12 declare `"rollback": "ask"`; the loader carries it onto each
`Phase` and exposes whether a phase is a piece (`is_piece`) and which piece it is
(`piece_ordinal`, 1..9). Anything else — an unknown value, or `rollback` on a
non-piece phase — is a load failure, never silently ignored.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.prompt_pack import MissingPromptError, PromptPack, default_pack

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "task" / "backgammon" / "prompts"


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


def _plan() -> dict:
    return json.loads((SRC / "phase-plan.json").read_text(encoding="utf-8"))


def _write_temp_plan(tmp_path: Path, data: dict) -> None:
    _copy_declared_specs(SRC, tmp_path)
    (tmp_path / "phase-plan.json").write_text(json.dumps(data), encoding="utf-8")


def test_real_pack_exposes_piece_rollback_and_ordinal() -> None:
    plan = default_pack().phases()
    pieces = [p for p in plan if p.index in range(4, 13)]
    assert [p.index for p in pieces] == list(range(4, 13))
    for ordinal, phase in enumerate(pieces, start=1):
        assert phase.rollback == "ask", phase.index
        assert phase.is_piece is True, phase.index
        assert phase.piece_ordinal == ordinal, phase.index
    assert pieces[0].piece_ordinal == 1
    assert pieces[-1].piece_ordinal == 9
    for phase in plan:
        if phase.index in (1, 2, 3, 13, 14):
            assert phase.rollback is None, phase.index
            assert phase.is_piece is False, phase.index
            assert phase.piece_ordinal is None, phase.index


def test_unknown_rollback_value_is_refused(tmp_path: Path) -> None:
    data = _plan()
    data["phases"][3]["rollback"] = "bogus"
    _write_temp_plan(tmp_path, data)
    with pytest.raises(MissingPromptError):
        PromptPack(tmp_path).phases()


def test_rollback_on_a_non_piece_phase_is_refused(tmp_path: Path) -> None:
    for position in (0, 12):  # phase 1 (backend chunk) and phase 13 (layered chunk)
        data = _plan()
        data["phases"][position]["rollback"] = "ask"
        sub = tmp_path / f"phase-{position + 1}"
        sub.mkdir()
        _write_temp_plan(sub, data)
        with pytest.raises(MissingPromptError):
            PromptPack(sub).phases()


def test_auto_rollback_on_a_piece_is_accepted(tmp_path: Path) -> None:
    data = _plan()
    data["phases"][3]["rollback"] = "auto"
    _write_temp_plan(tmp_path, data)
    phase = PromptPack(tmp_path).phases()[3]
    assert phase.rollback == "auto"
    assert phase.is_piece is True
    assert phase.piece_ordinal == 1

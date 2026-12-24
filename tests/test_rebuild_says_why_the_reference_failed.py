"""A refused grader rebuild says what our own board failed on, not only the check's name."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "rebuild_grader_image.py"


def test_each_failure_carries_what_was_seen() -> None:
    spec = importlib.util.spec_from_file_location("rebuild_grader_image", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    seen = "Error: [aspect: stopped] on my turn, with the dice 6, 2, the game stopped"
    report = {
        "problems": [{"check": "[F98] whole game", "observed": seen + "\n  at x"}]
    }
    assert module.failures(report) == [("[F98] whole game", seen + " |   at x")]
    assert module.failures({"problems": None}) == []

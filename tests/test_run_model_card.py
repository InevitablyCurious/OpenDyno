"""A run's one subject comes from its model card, and nowhere else."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from harness import config
from harness.model_card import current_card
from tests._model_card import make_card

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_cumulative.py"


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("run_cumulative_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_roster_is_the_cards_model() -> None:
    rung = config.BACKGAMMON_SCORED_LADDER_ROSTER[0]
    [entry], roster_hash = _script()._build_roster(make_card())
    assert entry.model == "local-llm-proxy/qwen3.6-35b-a3b-bench"
    assert entry.role == rung.role
    assert roster_hash
    [other], _ = _script()._build_roster(make_card("openrouter/anthropic/claude-x"))
    assert (other.model, other.provider_pin) == (
        "openrouter/anthropic/claude-x",
        "openrouter",
    )


def test_ladder_fingerprint_is_stable_against_the_live_manifest() -> None:
    """The roster fingerprint is frozen into every run's manifest, and a run refuses to
    start or go on when it drifts. This pins the value, so a change to the ladder is a
    failing test with an explanation rather than a run that dies at launch.
    """
    assert (
        config.ladder_roster_fingerprint()
        == "2fa0c173ee96a945e6a508fc454a847e1710fc37d86f98f12142bd69a5cadb69"
    )


def _refusal(monkeypatch, capsys, *argv: str) -> str:
    monkeypatch.setattr(sys, "argv", ["run_cumulative.py", *argv])
    with pytest.raises(SystemExit) as excinfo:
        _script().main()
    assert excinfo.value.code == 2
    return capsys.readouterr().err


def test_a_run_without_a_card_is_refused(monkeypatch, capsys, tmp_path) -> None:
    assert "--model-card" in _refusal(monkeypatch, capsys, "state")
    missing = str(tmp_path / "none.json")
    said = _refusal(monkeypatch, capsys, "--model-card", missing, "state")
    assert "cannot read the model card" in said


def test_a_spend_limit_needs_a_price(monkeypatch, capsys, tmp_path) -> None:
    path = tmp_path / "card.json"
    path.write_text(json.dumps(make_card().to_dict()), encoding="utf-8")
    args = ("--model-card", str(path), "--spend-limit")
    assert "needs the prices of local-llm-proxy/qwen3.6-35b-a3b-bench" in _refusal(
        monkeypatch, capsys, *args, "20", "state"
    )
    assert "above 0" in _refusal(monkeypatch, capsys, *args, "0", "state")
    assert "above 0" in _refusal(monkeypatch, capsys, *args, "nan", "state")
    assert current_card().model == "qwen3.6-35b-a3b-bench", "a refusal changes nothing"

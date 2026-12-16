"""The harness compaction MODE: one vocabulary, one normaliser, one record.

``ChallengeRunner.compact`` is a MODE STRING now — ``"off"`` /
``"after-build"`` / ``"every-idle"`` — not a boolean, and the cell fingerprint
stores that mode name rather than a truthy flag. Three things are pinned here:

  (a) the normaliser: the legacy booleans map to their historical meanings
      (True = compact after each build chunk, False = never), the three mode
      strings pass through, and anything else RAISES naming the allowed values;
  (b) the fingerprint: the mode string is what a cell records, so two cells
      run under different modes are distinguishable in the record;
  (c) the TRAP: ``"off"`` is a TRUTHY string. Every gate on the mode must
      compare against ``"off"`` (serve.py does), never test truthiness — a
      ``if self.compact:`` anywhere would silently compact an OFF cell.

Shared fakes: tests/_serve_drive_fakes.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.compaction_mode import COMPACTION_MODES, normalize_compaction_mode
from harness.fingerprint import cell_fingerprint
from tests._serve_drive_fakes import (
    _ZERO_METRICS,
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _metrics,
)

# ── THE NORMALISER ──────────────────────────────────────────────────────────


def test_the_legacy_booleans_keep_their_historical_meaning() -> None:
    """True = compact after each build chunk, False = never. Every pre-mode
    caller passed a bool, so the mapping is the compatibility contract."""
    assert normalize_compaction_mode(True) == "after-build"
    assert normalize_compaction_mode(False) == "off"


@pytest.mark.parametrize("mode", COMPACTION_MODES)
def test_every_mode_string_round_trips(mode: str) -> None:
    assert normalize_compaction_mode(mode) == mode


def test_the_vocabulary_is_exactly_three_named_modes() -> None:
    assert COMPACTION_MODES == ("off", "after-build", "every-idle")


@pytest.mark.parametrize("bad", ["bogus", "", 1, 0, None, ["every-idle"]])
def test_an_unknown_mode_raises_naming_the_allowed_values(bad: object) -> None:
    with pytest.raises(ValueError) as excinfo:
        normalize_compaction_mode(bad)
    message = str(excinfo.value)
    for mode in COMPACTION_MODES:
        assert repr(mode) in message, f"the error must name {mode!r}: {message}"


# ── THE FINGERPRINT RECORDS THE MODE ────────────────────────────────────────


def _fingerprint(tmp_path: Path, compaction: object) -> dict:
    """The minimal construction ``cell_fingerprint`` needs: the three task
    trees it hashes and a grader directory (tests/test_fingerprint.py's own
    shape)."""
    for d in ("prompts", "scaffold", "golden"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
        (tmp_path / d / "f").write_bytes(d.encode())
    grader = tmp_path / "grader"
    grader.mkdir(exist_ok=True)
    (grader / "g").write_bytes(b"g")
    return cell_fingerprint(
        task_dir=tmp_path,
        grader_dir=grader,
        model="m",
        challenge="backgammon",
        compaction=compaction,  # type: ignore[arg-type]
        worker_image={"image_id": "sha256:x", "created": "t"},
    )


@pytest.mark.parametrize("mode", COMPACTION_MODES)
def test_the_fingerprint_stores_the_mode_name(tmp_path: Path, mode: str) -> None:
    assert _fingerprint(tmp_path, mode)["compaction"] == mode


def test_the_legacy_bool_is_fingerprinted_as_its_mode(tmp_path: Path) -> None:
    assert _fingerprint(tmp_path, True)["compaction"] == "after-build"


def test_the_named_modes_are_distinct_fingerprint_values(tmp_path: Path) -> None:
    """The point of naming the mode: results run under different modes must be
    distinguishable in the record, not collapsed into one truthy value."""
    recorded = {
        mode: _fingerprint(tmp_path, mode)["compaction"] for mode in COMPACTION_MODES
    }
    assert len(set(recorded.values())) == len(COMPACTION_MODES), recorded


# ── "off" IS A TRUTHY STRING: NOTHING MAY COMPACT ON TRUTHINESS ─────────────


def test_off_compacts_nowhere_even_though_the_string_is_truthy(tmp_path: Path) -> None:
    """TRAP-1 regression pin. ``"off"`` is truthy in Python, so an ``if
    self.compact:`` gate anywhere would compact an OFF cell. The OFF path is
    what every cell that declined compaction runs, so it must make no
    summarize call and leave no finished compaction on the transcript."""
    runner = _make_runner(tmp_path)  # defaults to "off"
    assert runner.compact == "off"
    assert bool(runner.compact) is True, (
        "the whole point: the OFF mode is a truthy string"
    )
    client = _FakeServeClient()
    client.metrics_script = [
        dict(_ZERO_METRICS),  # chunk-1 baseline
        _metrics(2, 10, 5),  # chunk-1 end
        _metrics(2, 10, 5),  # chunk-2 baseline
        _metrics(4, 20, 10),  # chunk-2 end
    ]

    stats = runner._run_opencode_serve_chunked(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id="ses_off_mode",
        prompts=["CHUNK ONE", "CHUNK TWO"],
        run_label="cell-off-mode",
    )

    assert stats.exit_code == 0
    assert client.summarize_calls == [], (
        'an "off" cell never summarizes, however truthy the string is'
    )
    assert client.completed_compactions_since("ses_off_mode", 0) == 0

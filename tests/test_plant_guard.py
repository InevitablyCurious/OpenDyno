"""Pure unit tests for the no-op plant guard (`tools.faults.plant_guard`).

No browser, no node, no grader: the snapshot comparison helpers are pure.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.faults.plant_guard import guard_applies, snapshots_identical


def test_guard_applies_only_to_pure_css_plant():
    assert guard_applies({"plant": {"css": "body { color: red }"}}) is True
    assert (
        guard_applies({"plant": {"css": "[data-testid='off-tray']{width:7%}"}}) is True
    )


def test_guard_applies_exempts_empty_css():
    assert guard_applies({"plant": {"css": ""}}) is False
    assert guard_applies({"plant": {"css": "  \n\t "}}) is False


def test_guard_applies_skips_replace_plants():
    replace_only = {"plant": {"replace": [{"file": "a", "old": "x", "new": "y"}]}}
    assert guard_applies(replace_only) is False
    css_and_replace = {
        "plant": {
            "css": "body { color: red }",
            "replace": [{"file": "a", "old": "x", "new": "y"}],
        }
    }
    assert guard_applies(css_and_replace) is False


def test_guard_applies_exempts_missing_plant():
    assert guard_applies({"id": "P2-GOOD"}) is False
    assert guard_applies({"plant": None}) is False
    assert guard_applies({"plant": {"replace": []}}) is False
    assert guard_applies({"plant": {"css": "", "replace": []}}) is False


def _snap(png="abc", testids=("bar", "board")):
    return {
        "1280x800": {"png_sha256": png, "testids": list(testids)},
        "1000x900": {"png_sha256": "def", "testids": ["checker"]},
    }


def test_snapshots_identical_when_png_and_testids_match():
    assert snapshots_identical(_snap(), _snap()) is True
    # order and duplicates in testids do not matter (set comparison)
    reordered = _snap(testids=("board", "bar", "board"))
    assert snapshots_identical(_snap(), reordered) is True


def test_snapshots_differ_when_png_differs():
    assert snapshots_identical(_snap(png="abc"), _snap(png="other")) is False


def test_snapshots_differ_when_testids_differ():
    assert (
        snapshots_identical(_snap(testids=("bar", "board")), _snap(testids=("bar",)))
        is False
    )


def test_snapshots_differ_when_viewport_keys_differ():
    one = _snap()
    shorter = {"1280x800": one["1280x800"]}
    assert snapshots_identical(one, shorter) is False
    assert snapshots_identical(shorter, one) is False

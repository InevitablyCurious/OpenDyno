"""Tests for tools.docs.map using self-contained temp fixtures."""

from __future__ import annotations

import json
from pathlib import Path

from tools.docs import map as docs_map

_MINIMAL_LIMITS = (
    "export const EXACT_PX = 5;\n"
    "export const RANGE_PX = 2;\n"
    "export const FRAME_PX = 1;\n"
    "export const LIMITS: Record<string, Limit> = {};\n"
)

_UNSTATED_LIMITS = (
    "export const EXACT_PX = 5;\n"
    "export const LIMITS: Record<string, Limit> = {\n"
    '  "P999.foo": { n: 5, spec: "01-board-and-side-panel.md", '
    'sentence: "The board has a magic number." },\n'
    "};\n"
)

_WRONG_BOARD_PIECE = "TASK: build the board.\n- A totally different sentence.\n"


def _write(
    root: Path,
    *,
    checks=None,
    gates=None,
    limits=None,
    owned=None,
    known_gaps=None,
    non_rules=None,
    catalogue=None,
    pieces=None,
) -> None:
    def put(rel: str, text: str) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    put(
        "grader/checks.json",
        json.dumps({"checks": checks or {}, "setup": [], "stages": []}),
    )
    put("grader/feedback.json", json.dumps({"gates": gates or {}}))
    put("grader/voices.json", json.dumps({"team": []}))
    put("grader/pieces/limits.ts", limits or _MINIMAL_LIMITS)
    put(
        "tests/test_spec_rules_are_owned.py",
        f"OWNED = {owned or '{}'}\n"
        f"KNOWN_GAPS = {known_gaps or '{}'}\n"
        f"NON_RULES = frozenset({non_rules or '()'})\n",
    )
    put("task/backgammon/prompts/phase-plan.json", json.dumps({"phases": []}))
    for name, rows in (catalogue or {}).items():
        put(f"tools/faults/catalogue/{name}", json.dumps(rows))
    for name, text in (pieces or {}).items():
        put(f"task/backgammon/prompts/pieces/{name}", text)


def test_missing_spec_sentence_lands_in_gap_report(tmp_path: Path) -> None:
    _write(
        tmp_path,
        checks={
            "G99": {
                "name": "made up",
                "what": "does a thing",
                "how": "some way",
                "looks": "code",
            }
        },
    )
    report = docs_map.gap_report(tmp_path)
    assert "G99" in [gap["check"] for gap in report["no_spec_sentence"]]


def test_missing_planted_case_lands_in_gap_report(tmp_path: Path) -> None:
    _write(tmp_path, gates={"G99": {"first": "a line", "repeat": "still a line"}})
    report = docs_map.gap_report(tmp_path)
    assert "G99" in [gap["key"] for gap in report["untold_planted"]]


def test_unstated_limit_lands_in_gap_report(tmp_path: Path) -> None:
    _write(
        tmp_path,
        limits=_UNSTATED_LIMITS,
        pieces={"01-board-and-side-panel.md": _WRONG_BOARD_PIECE},
    )
    report = docs_map.gap_report(tmp_path)
    assert "P999.foo" in [gap["key"] for gap in report["unstated_limits"]]


def test_same_input_gives_same_output(tmp_path: Path) -> None:
    _write(
        tmp_path,
        checks={
            "G99": {
                "name": "made up",
                "what": "does a thing",
                "how": "some way",
                "looks": "code",
            }
        },
        gates={"G99": {"first": "a line", "repeat": "still a line"}},
        owned='{"A rule sentence.": "F06"}',
        limits=_UNSTATED_LIMITS,
        pieces={"01-board-and-side-panel.md": _WRONG_BOARD_PIECE},
        catalogue={"empty.json": []},
    )
    first_report = docs_map.gap_report(tmp_path)
    second_report = docs_map.gap_report(tmp_path)
    first_report_json = docs_map.render_gap_report_json(first_report)
    second_report_json = docs_map.render_gap_report_json(second_report)
    assert first_report_json == second_report_json

    first_entries = docs_map.check_entries(tmp_path)
    second_entries = docs_map.check_entries(tmp_path)
    first_entries_json = docs_map.render_check_map_json(first_entries)
    second_entries_json = docs_map.render_check_map_json(second_entries)
    assert first_entries_json == second_entries_json

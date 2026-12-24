"""Structural tests for the piece-1/piece-2 fault catalogue rows.

No grader, no node, no subprocess: these read the validated `piece-*.json`
catalogue and assert the piece check scopes, the `text.must` row convention,
the colour rows, the covered rows, and the numeric-band boundary pairs.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.faults import catalogue as cat

PIECE1_CHECKS = [
    "P101",
    "P102",
    "P103",
    "P104",
    "P105",
    "P106",
    "P107",
    "P108",
    "P109",
    "P110",
    "P111",
    "P112",
]
PIECE2_CHECKS = PIECE1_CHECKS + [
    "P201",
    "P202",
    "P203",
    "P204",
    "P205",
    "P206",
    "P207",
    "P208",
    "P209",
    "P210",
    "P211",
]
NUMERIC_BAND_CHECKS = ("P204", "P206", "P207", "P208", "P209")
COLOUR_CHECKS = {"P109": PIECE1_CHECKS, "P210": PIECE2_CHECKS}
OLD_COVERED_IDS = (
    "P2-P202-COVERED-01light",
    "P2-P202-COVERED-comeslate",
    "P2-P203-COVERED-01light",
    "P2-P203-COVERED-comeslate",
)
NEW_COVERED_IDS = (
    "P2-P202-COVERED-BAR-comeslate",
    "P2-P203-COVERED-TRAY-svgbox",
)


def _piece_rows():
    return cat.load_catalogue("piece")


def _piece2_rows():
    return [row for row in _piece_rows() if row["id"].startswith("P2-")]


def test_piece2_board_folders_exist():
    rows = _piece2_rows()
    assert rows, "no piece-2 rows found"
    missing = [
        board
        for row in rows
        if (board := row.get("board"))
        and not (ROOT / "tools" / "boards" / board).is_dir()
    ]
    assert not missing, f"missing board folders: {missing}"


def test_piece2_ids_unique():
    piece2_ids = [row["id"] for row in _piece2_rows()]
    assert len(piece2_ids) == len(set(piece2_ids))
    all_ids = [row["id"] for row in _piece_rows()]
    assert len(all_ids) == len(set(all_ids))


def test_piece2_told_rows_carry_must():
    """Every told piece-2 row carries a non-empty `text.must`; `measured` is optional."""
    told = [
        row for row in _piece2_rows() if isinstance(row["expect"].get("told"), dict)
    ]
    assert told, "no piece-2 told rows found"
    for row in told:
        text = row["expect"].get("text")
        assert isinstance(text, dict), f"{row['id']}: expect has no `text` block"
        must = text.get("must")
        assert isinstance(must, list) and must, (
            f"{row['id']}: text has no non-empty `must` list"
        )


def test_piece2_checks_are_p101_to_p210():
    rows = _piece2_rows()
    assert rows, "no piece-2 rows found"
    for row in rows:
        assert row["checks"] == PIECE2_CHECKS, row["id"]


def test_piece_colour_rows():
    path = cat.CATALOGUE_DIR / "piece-colour.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows, "piece-colour.json is empty"
    for row in rows:
        told = row["expect"].get("told")
        assert isinstance(told, dict), f"{row['id']}: no expected told line"
        assert told.get("check") in COLOUR_CHECKS, f"{row['id']}: {told.get('check')!r}"
        assert told.get("aspect") == "colour", row["id"]
        assert told.get("stage") == 1, row["id"]
        must = row["expect"].get("text", {}).get("must", [])
        assert "flat all over" in must, row["id"]
        expected = COLOUR_CHECKS[told["check"]]
        assert row["checks"] == expected, (
            f"{row['id']}: expected {len(expected)} checks "
            f"for {told['check']}, got {len(row['checks'])}"
        )


def test_piece2_covered_rows_aspects():
    rows = _piece2_rows()
    by_id = {row["id"]: row for row in rows}
    covered_ids = {row["id"] for row in rows if "-COVERED-" in row["id"]}
    assert covered_ids == set(OLD_COVERED_IDS) | set(NEW_COVERED_IDS)
    for row_id in NEW_COVERED_IDS:
        assert row_id in by_id, f"missing covered row {row_id}"
        told = by_id[row_id]["expect"]["told"]
        assert told.get("aspect") == "covered", row_id
    for row_id in OLD_COVERED_IDS:
        assert row_id in by_id, f"missing covered row {row_id}"
        told = by_id[row_id]["expect"]["told"]
        assert told.get("aspect") == "none", row_id


def test_piece2_boundary_pairs_cover_every_line():
    path = cat.CATALOGUE_DIR / "piece-2-boundary.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert rows, "piece-2-boundary.json is empty"
    for check in NUMERIC_BAND_CHECKS:
        told = [
            row
            for row in rows
            if (row["expect"].get("told") or {}).get("check") == check
        ]
        quiet = [
            row
            for row in rows
            if (row["expect"].get("unmeasured") or {}).get("check") == check
            or (row["expect"].get("pass") is True and check in row["id"].split("-"))
        ]
        assert told, f"{check}: no told/fail boundary row"
        assert quiet, f"{check}: no pass/unmeasured boundary row"

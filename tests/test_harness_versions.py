"""harness/harness_versions.py — one proven-versions registry, one docs page.

The docs page is the plain-words twin of the registry; these tests pin them
equal so the list and the page cannot drift, and pin the refusal naming an
unproven version.
"""

from __future__ import annotations

import json
from pathlib import Path

from harness.harness_versions import (
    VERSIONS,
    proven_version,
    refusal_text,
    registry_docs,
    registry_json,
)

REPO = Path(__file__).resolve().parents[1]
DOCS = REPO / "docs" / "harness-versions.md"
PI_SENTENCE = (
    "Pi has no helpers of its own; OpenDyno uses the example its makers "
    "ship with it, and no add-ons by others."
)


def test_registry_docs_equals_the_docs_page() -> None:
    assert DOCS.is_file()
    assert registry_docs() == DOCS.read_text(encoding="utf-8")


def test_the_two_known_versions_are_proven() -> None:
    assert proven_version("opencode", "1.18.20") is not None
    assert proven_version("pi", "1.12.0") is not None


def test_an_unproven_version_is_refused_by_name() -> None:
    refusal = refusal_text("opencode", "2.0.0")
    assert refusal is not None
    assert "2.0.0" in refusal


def test_a_proven_version_has_no_refusal() -> None:
    assert refusal_text("opencode", "1.18.20") is None


def test_the_pi_sentence_is_in_the_docs_and_the_generated_page() -> None:
    assert PI_SENTENCE in DOCS.read_text(encoding="utf-8")
    assert PI_SENTENCE in registry_docs()


def test_the_proven_entries_carry_row_results() -> None:
    for entry in VERSIONS.values():
        assert entry.rows_result is not None
        assert not entry.rows_result.startswith("pending")
        assert entry.rows_date is not None
        # A proven version must not have FAILED the disqualifying rows.
        assert "FAIL row 17" not in entry.rows_result
        assert "FAIL row 19" not in entry.rows_result


def test_registry_json_is_json_safe_and_covers_every_entry() -> None:
    data = registry_json()
    assert set(data) == set(VERSIONS)
    json.dumps(data)
    assert data["opencode 1.18.20"]["helper_kind"] == "lead-waits"
    assert data["opencode 1.18.20"]["helper_levels"] == 1
    assert data["pi 1.12.0"]["cant_do"] == [
        "no stop-one-helper",
        "no helper reuse",
        "no self-compaction report",
        "no event-connection cut",
        "no external permission hold",
        "does not report a leftover background helper process",
    ]

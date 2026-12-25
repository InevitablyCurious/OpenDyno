"""A page whose script never ran is told as that, not as everything it didn't draw.

Run 1798154219 left five stray lines in app.js. Nothing drew, 53 checks failed, and
the model was told nine things, the cause third.
"""

from __future__ import annotations

from harness.adapters.challenge.constants import _GRADER_DIR
from harness.adapters.challenge.stages import load_stages, player_view

STAGES = load_stages(_GRADER_DIR / "checks.json")
THREW = {
    "check": "[P101] REQ-OPENS — the page opens without an error",
    "observed": "Error: [aspect: page] Unexpected token '}'",
}
BLANK = {
    "check": "conformance:REQ-RENDER/blank-board — the board cannot be rendered",
    "observed": "no-positions",
}
REST = [
    {
        "check": "[P302] REQ-SHOWS — every point shows",
        "observed": "Error: [aspect: none] nothing on the page changed",
    },
    {
        "check": "[P701] REQ-NAMES — each checker has its tag",
        "observed": "Error: [aspect: count] it found 0 elements",
    },
]
SERVER = {
    "check": "[G29] REQ-SPA-FALLBACK — any non-/api path serves the game page",
    "observed": "AssertionError: your app at the /game address answered status 404",
}


def _told(problems: list[dict[str, str]]) -> list[str]:
    view = player_view(problems, STAGES, is_infra=lambda _check: False)
    return [str(p["check"]).split(" ")[0] for p in view.visible]


def test_a_dead_page_is_told_by_its_error_and_its_blank_board_only() -> None:
    assert sorted(_told([*REST, THREW, BLANK])) == [
        "[P101]",
        "conformance:REQ-RENDER/blank-board",
    ]


def test_a_page_that_throws_and_still_draws_hides_nothing() -> None:
    assert {"[P101]", "[P302]", "[P701]"} <= set(_told([*REST, THREW]))


def test_a_blank_board_without_an_error_is_told_with_the_rest() -> None:
    # Nothing on the page names the cause then, so every finding is a clue.
    assert "[P302]" in _told([*REST, BLANK])


def test_the_server_is_still_told_beside_a_dead_page() -> None:
    assert "[G29]" in _told([*REST, THREW, BLANK, SERVER])

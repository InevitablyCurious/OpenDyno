"""No window of the grader's own plays a game another check is looking at.

The spec has the page render from the serialized state and is silent on when it reads it. Run
1798364976's page reads it every half second and plays the computer's turn whenever it finds one, as
it may. Three windows from an earlier look were still open when the piece checks set up a game on the
computer's turn: one of them played it, the window being judged showed the game as it then was, and
three things that were right were told as broken.

Held here: pages that keep up in every allowed way are planted as correct, in the piece and the
gameplay phases; the windows are closed before a game of ours is set up; and wherever a check plays
the computer's turn itself, the page can only read.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GRADER = ROOT / "grader"
WAYS = ("HALF-SECOND", "TENTH", "TWO-SECONDS", "ON-FOCUS")

#: Every place that opens a window, and why no second one is on the game while it is judged.
WINDOWS = {
    "driver/lib/runtime.mjs": "one page for the whole game",
    "conformance/pregate.ts": "one page, opened once the checks of the server are done",
    "pieces/sight.ts": "all closed before a game is set up (lookAtGames), then one at a time",
    "frontend/core.spec.ts": "F101 plays each moment in a window of its own; the test's own page never opens the game",
}


def _sources() -> list[Path]:
    found = [*GRADER.glob("**/*.ts"), *GRADER.glob("**/*.mjs")]
    return [p for p in found if not {"node_modules", "meta"} & set(p.parts)]


def test_a_page_may_keep_up_with_the_game_in_any_way() -> None:
    for name, prefix in (("piece-9", "P9"), ("board-l3", "BOARD-L3")):
        rows = {
            row["id"]: row
            for row in json.loads(
                (ROOT / f"tools/faults/catalogue/{name}.json").read_text("utf-8")
            )
        }
        for way in WAYS:
            row = rows.get(f"{prefix}-KEEPS-UP-{way}-PASS")
            assert row is not None, f"{name}: no correct page that keeps up {way}"
            assert row["expect"] == {"pass": True}
            assert "keepUp" in json.dumps(row["plant"])


def test_every_window_is_accounted_for() -> None:
    opens = {
        str(path.relative_to(GRADER))
        for path in _sources()
        if re.search(r"\.new(?:Page|Context)\(", path.read_text("utf-8"))
    }
    assert opens == set(WINDOWS), (
        "a window left open plays on in the next game: say in WINDOWS why this one doesn't"
    )


def test_the_windows_are_closed_before_a_game_is_set_up() -> None:
    sight = (GRADER / "pieces/sight.ts").read_text("utf-8")
    closed = sight.index("windows.splice(0).map((context) => context.close())")
    assert sight.count("newContext(") == 1 and "windows.push(context)" in sight
    assert closed < sight.index("await lookAtGames(")
    games = (GRADER / "pieces/games.ts").read_text("utf-8")
    assert 'one.doubt = "the game moved on while we looked at it"' in games
    assert "the game moved on" in games[games.index("export const timedOut") :][:200]


def test_the_page_can_only_read_while_we_play_the_computers_turn() -> None:
    for path in (GRADER / "frontend").glob("*.ts"):
        text = path.read_text("utf-8")
        for call in re.finditer(r'postJson[^;]*"/api/(?:ai|endturn)"', text):
            start = [
                m
                for m in re.finditer(
                    r"(?m)^(?:test\(|(?:export )?async function )", text
                )
                if m.start() < call.start()
            ][-1].start()
            before = text[start : call.start()]
            assert 'page.route("**/api/**", onlyRead)' in before, (
                f"{path.name}: {call[0][:60]} with a page that can play it too"
            )

"""F98: a failed whole game is played again before the build hears of it.

Our own board failed "playing a whole game to a winner" in two grader rebuilds
(2026-12-24 02:14, 2026-12-25 06:00) and wins every other time, ten of ten on the
same seed. The player had stopped before its first move; the reason was thrown away,
and it was mapped to "the game stopped" — a complaint about the build. A correct
build would have been told its game stopped partway.

Now the same scripted game is played until it is won or has stopped twice: a fault of the
build comes back, a hiccup doesn't, and a play that never started counts as neither. A failure with no words of its own is said as it came, and one before
the page is open is never the build's (grader/driver/game.mjs `opened`).

Each case runs the real spec with a stand-in driver (BENCH_DRIVER) that answers from a
script, so it takes seconds, not two games.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GRADER = REPO / "grader"
WIN = {"outcome": "win", "kind": "game", "winner": "white", "wallMs": 1, "stepLog": []}
ODD = {
    "outcome": "fail",
    "kind": "build",
    "wallMs": 1,
    "failureText": "page.goto: net::ERR_SOMETHING_NEW",
    "stepLog": [],
}
SETUP = {**ODD, "kind": "setup"}
STILL_PLAYING = {
    **ODD,
    "kind": "clock",
    "failureText": "still being played after 300000ms (turn=white, phase=roll)",
}

pytestmark = pytest.mark.skipif(
    not (GRADER / "node_modules/@playwright/test").exists()
    or shutil.which("npx") is None,
    reason="the grader's node packages are not installed",
)


def _run(tmp_path: Path, plays: list[dict]) -> tuple[str, str]:
    driver = tmp_path / "driver.mjs"
    count = tmp_path / "count"
    driver.write_text(
        "import fs from 'node:fs';\n"
        f"const plays = {json.dumps(plays)}, at = {json.dumps(str(count))};\n"
        "const n = fs.existsSync(at) ? Number(fs.readFileSync(at, 'utf8')) : 0;\n"
        "fs.writeFileSync(at, String(n + 1));\n"
        "console.log(JSON.stringify(plays[Math.min(n, plays.length - 1)]));\n"
    )
    out = subprocess.run(
        ["npx", "playwright", "test", "-g", r"\[F98\]", "--reporter=line"]
        + [f"--output={tmp_path / 'out'}", "--workers=1"],
        cwd=GRADER,
        env={
            **os.environ,
            "BENCH_DRIVER": str(driver),
            "BENCH_TARGET": str(REPO / "task/backgammon/golden"),
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    return out.stdout + out.stderr, count.read_text()


def test_a_hiccup_is_played_again_and_never_told(tmp_path: Path) -> None:
    text, plays = _run(tmp_path, [ODD, WIN])
    assert plays == "2" and re.search(r"\b1 passed\b", text), text[-1500:]
    # The reason is kept where the operator can read it.
    assert "play 1: build page.goto: net::ERR_SOMETHING_NEW (0 steps)" in text


def test_a_fault_that_comes_back_is_told_as_it_came(tmp_path: Path) -> None:
    text, plays = _run(tmp_path, [ODD])
    assert plays == "2" and re.search(r"\b1 failed\b", text), text[-1500:]
    assert '[aspect: stopped] it broke with "page.goto: net::ERR_SOMETHING_NEW"' in text
    assert "the game stopped" not in text


def test_a_game_that_never_started_is_not_the_builds(tmp_path: Path) -> None:
    text, plays = _run(tmp_path, [SETUP])
    assert plays == "5" and re.search(r"\b1 skipped\b", text), text[-1500:]


def test_a_play_that_never_started_never_stands_for_one(tmp_path: Path) -> None:
    # Run 1798235249: the first play stopped at the bar, the second's server found its port
    # still held, and the check was skipped with the fault told to nobody.
    text, plays = _run(tmp_path, [ODD, SETUP, ODD])
    assert plays == "3" and re.search(r"\b1 failed\b", text), text[-1500:]
    (tmp_path / "again").mkdir()
    text, plays = _run(tmp_path / "again", [SETUP, WIN])
    assert plays == "2" and re.search(r"\b1 passed\b", text), text[-1500:]


def test_a_long_game_is_the_graders_to_look_into(tmp_path: Path) -> None:
    # The spec leaves the computer's style open, and one that goes by the race alone made our
    # seed's game 168 turns each: "the game went on without ever ending" was false of it.
    text, plays = _run(tmp_path, [STILL_PLAYING])
    assert plays == "1" and re.search(r"\b1 failed\b", text), text[-1500:]
    assert "[setup] [needs: F62 F77] the whole game was still being played" in text
    assert "Error: [aspect:" not in text and "without ever ending" not in text


def test_the_clock_blames_the_build_only_for_a_board_that_stays_as_it_is() -> None:
    game = (GRADER / "driver/game.mjs").read_text(encoding="utf-8")
    still = game.index("still being played after")
    assert "new Set(stepLog.map((step) => step.points)).size > 1" in game[:still]
    assert still < game.index("global clock exceeded")


def test_the_player_blames_the_build_only_once_the_page_is_open() -> None:
    game = (GRADER / "driver/game.mjs").read_text(encoding="utf-8")
    opened = game.index("opened = true;")
    assert game.index("await rt.openPage(browser, baseUrl)") < opened
    assert re.search(r'!opened \|\| e\?\.kind === "setup"', game)

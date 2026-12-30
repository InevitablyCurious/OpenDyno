"""Class C17 — Coverage gap — a spec rule with no grading check owns it.

The phase specs (``task/backgammon/prompts/chunk-*.md``) state the product's
rules in prose. A rule sentence that no grader check owns is a hole: a build
that breaks that rule still passes grading, because nothing measures it. The
rule this guard pins: EVERY rule sentence in the phase specs is PLACED —
either owned by the id of the grader check that grades it, or declared a known
gap with its own one-line reason. A sentence that is new, reworded or removed
fails the guard until a human places it, so the hole cannot open silently.

The table's own drift is class C12 (proof goes stale). This table is a claim
about the specs: it must not drift from them, or it becomes evidence for a
coverage statement nobody checked. Whitespace runs collapse to one space, so a
pure line re-flow does not false-fail; any word change changes the normalized
sentence string and fails the guard, forcing the table to be updated in the
same change as the spec.

The real example (``dev/reports/register-for-part-c/fixes.jsonl``, R-0356,
2026-12-05, ``checks: ["F98"]``, ``kind: "coverage-gap"``): "The proven
whole-game driver was still ungraded: nothing wired it into checks.json /
layers.json / the roster". The spec's rule — "A full human-vs-AI game is
playable to completion …" — sat in chunk-05 with no owning check; the driver
that proves it existed, but nothing wired it in, so the rule stayed ungraded
until F98 became the last check at stage 20. That is the shape of every entry
below: a proven behaviour with nobody grading it protects nothing.

Three sets partition today's 247 derived sentences exactly (172 + 9 + 66):

  * ``OWNED`` (172) — sentence -> the id of the check that grades it. A
    sentence is owned by the check whose ``name`` / ``what`` / ``how`` in
    ``grader/checks.json`` describes that rule; the mapping is read from the
    check's own description, never guessed from the sentence's wording.
  * ``KNOWN_GAPS`` (9) — sentence -> why no check grades it yet. Each is a
    rule the product must obey that today's catalogue does not measure (an
    ungraded latency budget, a non-mutation promise, a 404 body, a sentinel
    only ever used in two positions, …). The one line is that gap's own
    reason, so a reader can see what closing it would mean.
  * ``NON_RULES`` (66) — process, preamble, headings and directives
    ("Before you hand it over, run it.", "Dice.", "TASK: Implement …"). These
    are not rules about the product, so no check can own them.

How a sentence is split, and why it never cuts mid-sentence. Code fences and
``|`` table lines are dropped; inline markdown (backticks, ``**``/``*``, bullet
and ``#``/``>`` prefixes) is stripped; whitespace runs collapse to one space;
a bullet starts a fresh buffer. Sentences split only at ``[.!?]`` followed by
whitespace followed by an uppercase letter, digit, quote or bracket. Three
things keep that honest: (1) abbreviations (``e.g.``, ``i.e.``, ``etc.``,
``vs.``, ``cf.``, ``approx.``, ``fig.``, ``al.``) have their period masked
before the split, so "e.g. 167" and "vs. 24" stay whole; (2) a decimal point
has no whitespace after it and the split requires whitespace, so "3.5" and
"0.90" never break; (3) the uppercase/digit lookahead means a period followed
by a lowercase continuation (an ellipsis tail, a stray decimal) does not split
either. A split that went wrong would turn one rule into two half-sentences —
each unowned — and the guard would fail on prose the spec never changed.

The guard is static: it reads the fourteen spec files and the literals below,
nothing else — no grader run, no browser, no network. The bite proofs build
their broken populations in memory; no test in this file edits a real spec.

Bite proofs: an untested guard is not a guard, so `assert_bites` is shown to
fire on a NEW sentence, a REWORDED sentence and a REMOVED sentence.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from tests.guard_registry import GuardError, assert_bites

REPO = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO / "task/backgammon/prompts"

SPEC_FILES = [
    "chunk-01.md",
    "chunk-02.md",
    "chunk-03.md",
    "pieces/01-board-and-side-panel.md",
    "pieces/02-bar-and-off-tray.md",
    "pieces/03-the-24-points.md",
    "pieces/04-the-points-colours.md",
    "pieces/05-the-buttons.md",
    "pieces/06-the-game-info.md",
    "pieces/07-checkers-in-place.md",
    "pieces/08-tall-stacks.md",
    "pieces/09-checkers-on-the-bar-and-off.md",
    "chunk-04-l3-gameplay.md",
    "chunk-05.md",
]
_FENCE = re.compile(r"^\s*```")
_TABLE = re.compile(r"^\s*\|")


def _strip_markers(s):
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", s)
    s = re.sub(r"^#{1,6}\s*", "", s)
    s = re.sub(r"^\s*>\s?", "", s)
    s = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", s)
    return s


def _sentences(text):
    t = re.sub(
        r"\b(e\.g|i\.e|etc|vs|cf|approx|fig|al)\.",
        lambda m: m.group(0).replace(".", "\x01"),
        text,
    )
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", t)
    return [
        p.replace("\x01", ".").strip() for p in parts if p.replace("\x01", ".").strip()
    ]


def _flush(buf, out):
    """Append a buffered paragraph's lines to ``out``; hand back an empty buffer."""
    if buf:
        out.append(" ".join(buf))
    return []


def derive_sentences(spec_dir, names=None):
    out = []
    for name in names or SPEC_FILES:
        lines = (spec_dir / name).read_text(encoding="utf-8").splitlines()
        buf = []
        in_fence = False
        for raw in lines:
            if _FENCE.match(raw):
                in_fence = not in_fence
                buf = _flush(buf, out)
                continue
            if in_fence or _TABLE.match(raw):
                buf = _flush(buf, out)
                continue
            s = _strip_markers(raw).strip()
            if not s:
                buf = _flush(buf, out)
                continue
            is_bullet = bool(re.match(r"^\s*(?:[-*\u2022]|\d+[.)])\s", raw))
            if is_bullet and buf:
                buf = _flush(buf, out)
            buf.append(s)
        buf = _flush(buf, out)
    sentences = set()
    for text in out:
        for sent in _sentences(text):
            sentences.add(sent)
    return sentences


#: sentence -> the id of the check that grades it. The id is the check's own
#: name in ``grader/checks.json`` (bare, or ``<gate>/<aspect>`` for a
#: conformance key); a sentence whose rule no check describes goes in
#: ``KNOWN_GAPS`` instead, never here on a guess.
OWNED = {
    "It never offers a double of your own.": "F65",
    "No mutation. chooseMoves must NOT mutate the input board b — the board passed in is unchanged afterward (clone it to explore).": "G14",
    "The opening dice are never dimmed — not on a tie, not after the throw resolves.": "F61",
    "A checker bearing off has to: OFF (25).": "G08",
    "A checker entering from the bar has from: BAR (0).": "G06",
    "A die that has been played stays on screen, greyed out — visibly fainter than a die not yet played.": "F78",
    "A finished game reports winner, winType, pointsWon and a clear message. /api/new starts a fresh game without any page reload and carries score and gamesPlayed forward; gamesPlayed counts finished games — it goes up by one when a game ends.": "G15",
    "A full human-vs-AI game is playable to completion, reaching a winner with a valid winType, with no server exceptions.": "G15",
    "A hint appears for each playable die only after a piece is selected, and updates immediately when a different piece is selected; a piece on the bar is included — its entry hints appear only once it is clicked, one hint per playable entry die.": "F84",
    "A move always takes the piece at the top of its stack, and the piece that arrives goes on top of the stack it joins.": "F58",
    "A move hint is a dimmed, light-green marker the size of a piece.": "F86",
    "The number stands in the middle of its hint, large and clear enough to read.": "F103",
    "It is at least 12 px tall, its middle is no more than 4 px from the middle of the hint, and its contrast with what is behind it is at least 3 to 1.": "F103",
    'The word "off" stands the same way.': "F103",
    'The end-of-game pop-up is one box in the middle of the page, with its title, its words and a New Game button one under another, like "You win 1 point".': "F102",
    "Its middle is no more than 40 px from the middle of the page.": "F102",
    "Every name stands on the same side of its number, above it or to its left.": "P612",
    "A new game starts with 2 of white's checkers on point 24, 5 on 13, 3 on 8 and 5 on 6, and black's the mirror: 2 on point 1, 5 on 12, 3 on 17 and 5 on 19.": "G01",
    "A new game waits for the player to press Roll for the opening roll; nothing rolls by itself when the page opens.": "F89",
    "A point draws at most six checkers — from seven up it draws six, and the piece at the top of the stack (the sixth, farthest from the edge) shows the total number on the point.": "P801",
    "A point is one sixth of a half's width, and a piece is 80% of a point.": "P207",
    "A point's checkers stand in a straight line down the middle of the point, from the board's edge toward the middle.": "P703",
    "Each half is split into six columns of the same width, side by side, from one side of the half to the other.": "P307",
    "Each point has its own column.": "P307",
    "Put the window back and the board looks the same as before.": "P108",
    "Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width.": "P803",
    "Size the bar and the off tray to leave room for that.": "P207",
    "The bar runs from the frame at the top to the frame at the bottom.": "P206",
    "The first stands against the board's edge, touching it or no more than 3 px in from it, and never over it.": "P703",
    "Up to five on a point, each piece is right against the last: the steps are even, between 85% and 105% of a checker's width.": "P706",
    "A position supplied to /api/debug/state is a real backgammon position — exactly 15 checkers per side across points, bar and off.": "REQ-DEBUG/debug.setState",
    "A reload must carry over every piece of information from before the reload: the board, the dice, the score, whose turn it is, the difficulty, the doubling cube, and the remaining dice.": "F16",
    "A roll is the dice for that turn; doubles are carried as four entries, not two.": "G03",
    "A weaker setting may still play worse moves, as long as it picks them the same way each time.": "G42",
    "Above 0.90 it is too good to double — hold and play on.": "G12",
    'Accepting. shouldAiAccept takes the cube (returns "double") when winProbability is at or above the take point, and passes ("no-double") below it.': "G12",
    "After a roll, exactly two dice are visible, a double too — a double still gives four moves.": "F39",
    "After every roll, the dice land and stay still and readable for at least one second before the game does anything else on its own — no move, no turn change, no new roll.": "F93",
    "After you've played every die you can, the game waits for you to click End Turn to hand the turn over.": "F47",
    "All 24 points are the same size.": "F79",
    "All game routes accept POST with a JSON body (empty {} allowed) and respond 200 application/json with the full serialized state (below).": "G16",
    "At the opening position (max five per point) there are exactly 30 checkers (15 per colour); fewer tags exist only when a point is capped.": "REQ-RENDER/checker",
    "Before anyone has moved, the first /api/roll rolls ONE die per side and dice is [playerDie, computerDie] — the player's die first, the computer's die second — and the higher side goes first; a tie rolls again.": "G31",
    "Binding: listen on PORT, or 8002 when it is unset; print a startup line with the URL; if the port is taken, exit non-zero after a clear single-line message that names the port and says it is already in use.": "REQ-BIND/boot",
    "Black's travel the opposite way round, from point 1 up to point 24, bearing off past 24.": "G45",
    'Both cube functions return a short, plain reasoning string in the words a player would read — like "AI offers a double.", "AI accepts the double.", or "AI declines the double." — with no win percentages, no pip counts, and no internal thresholds.': "G40",
    "Call the API with root-relative paths (fetch('/api/state', …)) so the page works whichever host name it was loaded from.": "F15",
    "Checkers that are off the board live in bar and off, each with a white and a black count.": "REQ-STATE/state.bar",
    'Clicking "Pause" stops it and the button reads "Fast Forward" again; clicking that carries on.': "F66",
    "Clicking a hint executes that move, consuming the hint's die.": "F75",
    "Clicking anywhere in the column of a point holding one of your movable pieces picks up that point's top piece and shows its hints; with a piece picked up, clicking anywhere in the column of a point it can move to plays that move — the point itself (the rectangle that encompasses its triangle), a stack of pieces on it, or its hint.": "F60",
    "Clicking it, at any point in your turn, plays out the rest of the game automatically from there for both you and the computer, rolling the dice and moving the pieces for each side in turn, at the computer's own pace — the dice stay readable about a second, then each move follows about half a second after the last, a double's four moves the same — until someone wins.": "F65",
    "Clicks work anywhere in a point's column — the upright rectangle the point's triangle stands in, from the board's edge to the middle.": "REQ-TESTID/point-column",
    "Debug seam — gated by env DEBUG_API=1; when DEBUG_API is not 1 these routes behave as unknown endpoints (404).": "G16",
    "Difficulty and New Game: the difficulty control is a native <select> element; clicking New Game starts a new game at the selected difficulty (POST /api/new with {difficulty}).": "F08",
    "Difficulty is real. difficulty selects genuine strength: over repeated play, hard wins more games than easy, medium wins at least 55 games in 100 against easy, and hard wins at least 55 in 100 against medium.": "G14",
    "Doubling cube state: the cube is {value, owner}, and owner: null is how we represent a centered cube — a new game starts {value: 1, owner: null}. canDouble reports whether the human may offer a double at this exact moment.": "G26",
    "Doubling-cube policy — these are our house numbers, use them exactly.": "G12",
    "During the opening roll the page shows BOTH dice — the player's die and the computer's die — each marked with a data-owner of you (the player's) or ai (the computer's) so the player can tell whose is whose, and drawn in that side's colour — the player's die as pale as the player's checkers, the computer's as dark as its own.": "F63",
    'Each board point: data-testid="point" and data-point="<1..24>" on the element that is the point\'s column — exactly 24 points, no two overlapping.': "REQ-TESTID/point",
    "Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size.": "P705",
    "An edge or a ring in another colour is fine, as long as more than half of the checker is its own colour.": "P707",
    'Each checker: data-testid="checker", data-color="white|black", data-loc="<1..24>|bar|off" — the tag appears only on drawn pieces (at most six per point, plus bar and off), positioned at their board/bar/off location.': "REQ-TESTID/checker",
    'Each die: data-testid="die", nested inside the dice container.': "REQ-TESTID/die",
    'Each move hint: data-testid="hint".': "REQ-TESTID/testid.{x}",
    "Each point is a triangle with straight sides, standing in the middle of its column.": "P307",
    "Its wide end is on the board's edge, against the frame, and takes between 75% and 100% of the column's width.": "P307",
    "Its tip points to the middle of the board.": "P304",
    "The gap between a top point's tip and the tip of the point directly across the middle is between 18% and 30% of half the board's height.": "P306",
    "Draw all 24 in #D9A066 for now.": "P311",
    "The next piece gives them their two colours.": "P311",
    "Easy never offers.": "G12",
    "Every move the AI makes is legal.": "G14",
    'Fast Forward: a button data-testid="fastForwardBtn", with the other buttons and the same size as them, appears for the whole of your turn in a race — before you roll, after you roll and after your moves — when neither side has a checker on the bar and every one of your checkers has passed every one of the computer\'s, so neither side can hit the other anymore; at any other time it is hidden.': "F64",
    'From seven up, the top (6th) drawn piece carries a data-testid="checkerCount" element whose text is the integer total for that point.': "F57",
    "Hitting sends the opponent's checker to the bar, and you can see it land there; a checker re-entering from the bar travels back onto the board; a checker borne off appears in the off tray.": "F09",
    "How that is stored. points is an array of 26 slots.": "REQ-STATE/state.points.length",
    'If the computer offers a double while it is running, the automatic play stops and the offer shows; once you answer, the computer finishes its turn and play stays stopped until you click "Fast Forward" again — whether or not you have rolled.': "F67",
    "If you reload during the computer's turn, the computer finishes its turn.": "F55",
    "If you reload while the computer's double offer is on screen, the offer shows again so you can accept or decline it.": "F56",
    "It is null before a game's first roll and after /api/debug/state sets a position.": "REQ-STATE/state.lastRoll",
    "It is worked out from the game's current fields alone, so a position set through /api/debug/state answers the same as one reached by play.": "G35",
    "It runs from the frame at the top to the frame at the bottom and is at least as wide as a piece but no wider than one and a half points, so a borne-off piece fits in it lying on its side, its long edge parallel to the top and bottom of the board.": "P208",
    "Load the current state from the server when the page opens — do not start a new game on load.": "F23",
    "Never use an absolute base such as http://127.0.0.1:8002/api/state — a browser treats localhost and 127.0.0.1 as distinct origins.": "F15",
    "Nothing is written on a point — if you number the points, the numbers sit outside them.": "REQ-TESTID/point-text",
    'Offering. shouldAiDouble offers (returns "double") when winProbability is inside the offer window, else holds.': "G12",
    "On load, the difficulty control shows the difficulty the game is actually running at.": "F68",
    "Once the opening roll is settled, every later roll shows the rolling player's own two dice, both in that player's piece colour — the player's two dice as pale as the player's checkers, the computer's two dice as dark as its own — and a die that has been played greys out but keeps its colour.": "F97",
    "One slot holds one point's whole stack as a single signed number: positive means that many white checkers, negative means that many black checkers.": "G01",
    "Only 1..24 are real points; slots 0 and 25 are always 0 and exist so the point numbers line up with the indexes.": "REQ-STATE/state.points.length",
    "Pip counts, cube value, cube owner, score and whose turn it is are all on screen and match the API.": "F06",
    "REQUIREMENT — the game state MUST survive page reloads.": "F16",
    "Render everything from the serialized state: checkers on points, bar and off.": "REQ-RENDER/checker",
    "Render everything from the serialized state: dice, cube.": "REQ-RENDER/die",
    "Render everything from the serialized state: pip counts, score, turn indicator, messages.": "F06",
    "Required data-testid hooks (EXACT — the team's software selects on these; static elements keep their existing id and ALSO carry a data-testid with the same string):": "REQ-TESTID/id.{x}",
    "Serialized state — every game-route response carries exactly these top-level keys (plus any route-specific extra fields spread in):": "REQ-STATE/state.{x}",
    "Size it in proportion to the window, never in fixed pixels, so a shorter, narrower or bigger window makes the board smaller or bigger without stretching it, and everything on it keeps its place and its share of the board.": "P108",
    "So points[3] === 2 is two white checkers on point 3, and points[20] === -4 is four black ones on point 20.": "G01",
    "Static files are served from public/ for all other paths.": "G29",
    "Static: scoreWhite, scoreBlack, difficulty, newGameBtn, board, playfield, checkerLayer, pointHints, turnIndicator, pipWhite, pipBlack, cube, cubeVal, cubeOwner, dice, rollBtn, doubleBtn, undoBtn, endTurnBtn, message, modalOverlay, modalTitle, modalBody, modalBtns.": "REQ-TESTID/testid.{x}",
    "Take points: easy 0.32, medium 0.27, hard 0.24.": "G12",
    "That's on an ordinary laptop screen, 1280×800 or 1440×900, with nothing to scroll.": "F37",
    "The acceptance bar is a complete product with 0 errors.": "F98",
    "The bar is at least as wide as a piece but no wider than one and a quarter points, so a piece that has been hit fits on it.": "P207",
    'The bar: data-testid="bar" on the one element that draws the whole bar, in #4A2C17, top to bottom.': "P210",
    "The board is drawn as separate elements — each point, the bar and the off tray draws itself — never as one picture, so that the team's software can find and measure each part.": "REQ-TESTID/point-element",
    "The board is drawn as you'd see it sitting at a real board as white: point 24 at the top right, the top row running 13 to 24 left to right and the bottom row 12 down to 1 left to right, each row split into two halves of six by the bar.": "P303",
    "The left half runs from the frame to the bar and the right half from the bar to the off tray, and the two are the same width.": "P204",
    "The points are #D9A066 and #8A4B2A.": "F42",
    "The two alternate side by side, and each point is the other colour from the point straight across the middle from it.": "F42",
    "The board is #1E6B4A.": "P109",
    "The page is #0F1720, the board's frame #6B4423 and the panel #1B2735, with its text in #E8EEF5.": "P110",
    "The buttons are #4AA3FF with their words in #05233F.": "P509",
    "A button the player can't use is #2C3E52 with its words in #5F7286.": "P509",
    'The turn reads "Your turn" or "Computer\'s turn".': "P607",
    "Every colour in this spec is flat: that one colour all over the part, with no shading, no texture and nothing see-through.": "P109",
    "The board keeps one shape at any window size: the whole board — its frame, its points, the bar and the bear-off tray — is 1.4 times as wide as it is tall.": "P106",
    "The board has a frame all the way round, the same thickness on every side: between 1% and 2.5% of the board's width.": "P111",
    "The board takes between 70% and 90% of the window's width.": "P105",
    "It starts within the first 10% of the window and ends before the last 10%, which belongs to the panel.": "P104",
    "At any window from 1000×640 up to 2304×1440 the board fills at least 65% of the window's width or of its height, everything stays on screen and there's nothing to scroll.": "P108",
    "Apart from a pop-up, no part of the page covers another.": "P103",
    "Checkers and dice may lie on the board, and a checker may lie on the next one in its stack.": "P103",
    "The page opens without an error in the browser's console.": "P112",
    "Within 5 seconds of opening, or of a window change, the board holds still, and nothing on it moves until somebody plays.": "P112",
    "The board should be on the left and fill the screen, with all the roll, double and other buttons and game info on the right — about 80% of the width for the board and 20% for the buttons.": "F36",
    'The button reads "Fast Forward" normally and "Pause" while it is running.': "F66",
    'The checker count: data-testid="checkerCount" — the count element shown on the top piece of a point holding seven or more checkers.': "REQ-TESTID/testid.{x}",
    "The computer answers the same way every time: for the same position, the same dice and the same difficulty it chooses the same moves and makes the same take, pass and double decisions — it carries no randomness of its own.": "G42",
    "The computer's double and take messages are short and plain — they say the computer is offering, taking, or passing a double, and never show its win percentage, its pip counts, or its reasoning.": "F49",
    'Each score and pip count has its name beside it, no more than 40 px away, saying what it is and whose it is, like "Your score" or "Computer\'s pips".': "P612",
    "Each die is drawn as a filled square in its side's colour, with its number or dots on it.": "F61",
    "An offered double changes nothing on the cube until it's taken.": "G24",
    "A request at the wrong moment changes nothing: a second roll in a turn, a roll or a move out of turn, or a step for the computer on the player's turn.": "G13",
    "The computer's double messages are plain words: when it offers a double the message says it is offering; when it answers a double the message says it accepts or declines — never a win percentage, a pip count, or its reasoning.": "F49",
    "The computer's turn is paced so a player can follow it: about a second after you click End Turn its dice roll, they stay readable for about a second before the first move, then each further move follows about half a second after the last.": "F62",
    'The cube\'s owner reads "Center", "Yours" or "Computer\'s".': "P606",
    'The end-of-game modal also shows who won and the points the game was worth, as a number with the word "point" or "points", and it does not show a "Match score" line.': "F51",
    "The greyed-out look that marks a die as played belongs to later rolls only.": "F78",
    "The human is white and the computer is black.": "G45",
    "The off tray sits at the right-hand end of the board, against the frame, beside points 1 and 24, where the checkers are borne off.": "P205",
    'The off tray: data-testid="off-tray" on the one element that draws the whole tray, in #9C7A54, where borne-off checkers go.': "P210",
    "The page shows no errors in the browser console — on both localhost and 127.0.0.1.": "F27",
    "The root URL / and every other non-/api path serves the HTML page from public/ with Content-Type: text/html, so a browser renders it as a page — never as a file download.": "G29",
    "The server MUST hold a complete, initialized game state from startup, so /api/state and /api/debug/state return a valid serialized game even before any /api/new is called.": "G16",
    "The tie message contains the words Tie — roll again; the tied dice stay up and the page waits for the player to press Roll, which rolls both dice again — as many times as it takes until they differ.": "F85",
    "The two opening dice stay on screen, still marked, after the throw resolves.": "F61",
    'The win banner says "You win" when the human wins; the game has an end-of-game modal (modalOverlay), shown by toggling the hidden class off modalOverlay, and its title contains the word "win" (any capitals).': "F12",
    "The winner of the opening plays those two numbers: the player's hints use them, and the computer's first move uses them.": "F61",
    "Turn flow the server drives: /api/ai advances the computer's turn using chooseMoves.": "G25",
    "Two sentinel values, because a move off the bar or off the board has no point number.": "G49",
    "Until you click End Turn, Undo keeps working and steps your moves back one at a time.": "F47",
    'When a piece you\'ve picked up can bear off, clicking anywhere in the off tray bears it off, the same as its "off" hint.': "F95",
    'When either side has no legal move, the message contains the words "No moves available" (the computer\'s, for example, is "AI rolled 6 and 5 — No moves available.").': "G32",
    'When the computer has no legal move, its dice stay up for about a second, the message says "No moves available", and the turn comes back to you to roll.': "F94",
    "When the computer offers a double, the two buttons that answer it read Accept (or Take) and Decline (or Pass).": "F49",
    "When the human has no move available, the response carries turnOver === true and legalMoves === [].": "G13",
    "When you have no legal move, your dice stay up dimmed for about a second — that is how you see why you can't move — then play passes to the other side by itself.": "F48",
    'While it runs, the button stays on screen reading "Pause", through the computer\'s turns too.': "F66",
    "White's checkers travel anticlockwise — from our point 24 around to our point 1 — and bear off past point 1.": "G45",
    "Win probability. winProbability(b, player) returns a number in [0, 1] that is ≈ 0.5 (within ±0.01) when both players have equal pip counts, never decreases as the player's pip lead grows, sits below 0.24 for a hopelessly lost position (say, opponent ~2 pips to the player's ~350), and above 0.90 for a nearly certain win.": "G22",
    "Window: medium 0.72 to 0.90, hard 0.68 to 0.90.": "G12",
    "Winning ends the game with a banner, and you can start a new game without reloading the page.": "F12",
    'Wording the page uses: the buttons read Roll, Double, Undo, End Turn and New Game — a longer label such as "Roll Dice" is fine as long as it contains the name — and all five are on screen from the start, the same size as each other, each at least 60 px wide and 24 px tall.': "P501",
    "Your turn never ends by itself.": "F47",
    "The words fit inside their button.": "P505",
    "At the start of a game the player can't use Double, Undo or End Turn.": "P509",
    'The cube has its name beside it, no more than 40 px away, like "Cube".': "P612",
    "The message on screen is the API's message, word for word.": "P608",
    "A checker that was hit shows on the bar, the same size as the ones on the points.": "P902",
    "Each has its own spot, at least a third of a checker away from the next, so every one can be counted.": "P902",
    "The checkers on the bar stand in a straight line down the middle of the bar, fully inside it.": "P901",
    "A checker that was borne off shows inside the off tray, lying on its side or flat as a circle, never standing on its edge.": "P904",
    "Each has its own spot, at least 3 px from the next.": "P906",
    "White's borne-off checkers start at the bottom end of the tray and stack toward the middle.": "P905",
    "Black's start at the top end and stack toward the middle.": "P905",
    "canDouble: boolean — whether the human may offer a double at this moment: only on the human's own turn before they roll (phase roll), while the cube is in the middle or theirs and nobody has won — never before the opening move has been played.": "G11",
    "gamesPlayed: number — how many games have finished: it goes up by one when a game ends, and /api/new carries it over to the new game, as it does the score.": "G27",
    'lastRoll: { owner, dice } or null — the most recent roll and whose it was: owner is "white" or "black" for a player\'s roll and "both" for the opening roll, where each side throws one die; dice are the numbers rolled.': "REQ-STATE/state.lastRoll",
    "legalMoves: Move[] — the human's legal moves right now ([] unless it is the human's move phase).": "G41",
    "pip: { white: number, black: number } — both players' pip counts from the engine.": "F06",
    'pipWhite and pipBlack contain just the number (e.g. 167), with any label outside those elements; a hint\'s visible text is the die value it would use, or "off" for bearing off.': "F69",
}


#: sentence -> why no check grades it yet, in that gap's own words. One reason
#: per sentence (no shared block): the reason says what closing the gap means.
KNOWN_GAPS = {
    "Drawn parts: whenever the page draws a checker or a die, each carries its own tag: checker or die.": "the up-front checker/die tag sentence restates two rules already owned separately — REQ-TESTID/checker (piece 7) and REQ-TESTID/die (gameplay); piece 1 names them so the grader hides them while measuring the board, and no single check owns the combined sentence",
    "TASK: Implement the complete backgammon engine in src/game.ts — pure logic, no I/O.": "engine is pure logic with no I/O — no check grades that the engine imports nothing",
    "The AI answers promptly — choosing a move must never leave a player waiting, however many ways there are to play the dice.": "AI move-choice latency has no budget check",
    "The page responds promptly — no action hangs or leaves a player waiting.": "page action latency has no budget check",
    "The shared types and constants (Player, BAR, OFF, Move, AppliedMove, Board, GameState) are already written at the top of that file — read them, implement against them, and do not change them; every later chunk imports those names as written.": "the shared types/constants are frozen as written — G40 grades function arity/words, not the type set",
    "They are only ever used in those two positions.": "the BAR/OFF sentinels are only ever bar-entry/off targets — no check asserts no other use",
    'Unknown /api/* → 404 {"error":"unknown endpoint"}.': "unknown /api/* 404 JSON body — told via the http_error infra template, not a dedicated check",
    "White's checkers are #F4EBD9 and black's are #1C1C1E.": "the checkers' exact colours — piece 7's own checks aren't built yet",
    "history is NOT serialized.": "history is deliberately not in the serialized state — no check asserts its absence",
}


#: Process, preamble, headings and directives: sentences the spec states that
#: are NOT rules about the product, so no check can own them.
NON_RULES = frozenset(
    {
        "A few of the functions below are ours rather than the game's, and their descriptions say exactly what they must return.",
        "Always the same answer.",
        "Any function with those properties is fine.",
        "Ask it for a cube decision in a winning position and a losing one.",
        "Before you hand it over, look at it.",
        "Before you hand it over, run it.",
        "Code that throws, or that never comes back, only shows itself when something executes it.",
        "DEBUG_API=1 with /api/debug/roll and /api/debug/state lets you script dice and positions where that is faster than playing to them.",
        "Dice.",
        "Dynamic:",
        "Fix every defect you find.",
        "GOAL: We are building a fully functional backgammon game in Node + TypeScript that runs on localhost.",
        "How the board is laid out.",
        "Import the engine and put it through a real sequence — a fresh game, several rolls, moves played out for both white and black, a position carried far enough to bear off.",
        "Import the engine and the AI together and let them play — have the AI choose moves from real positions at each difficulty, and check every move it returns is one the engine considers legal.",
        "It exists so a game can be driven into a known position with known dice:",
        "Load the page in a browser and look at the piece you just built, and at everything that was there before it.",
        "Load the page in a browser and play it — click a checker, take a move, roll again, watch the computer reply.",
        "Node ≥ 22.12 runs the .ts files with the --experimental-strip-types flag (already wired into npm start); engine imports use explicit ./x.ts specifiers.",
        "Picture the board from the human player's seat.",
        "Play a turn through: roll, move, end the turn, let the AI answer.",
        "Play it for real, with tools — drive the API, load the page in a browser, and put the game through the situations a player will hit.",
        "Read the responses rather than assuming them.",
        "Replace the stubs with real implementations.",
        "Requirements:",
        "Runtime: Node + TypeScript, zero external runtime dependencies.",
        "So the game is yours; the representation below is ours, and everything else imports it exactly as written.",
        "Speed.",
        "Start command: node --experimental-strip-types src/server.ts (also npm start).",
        "Start the server and drive it — every route, with real bodies, including the ones that should fail.",
        "TASK: Add the bar and the off tray to the board.",
        "TASK: Add the buttons and the difficulty box to the panel on the right.",
        "TASK: Add the game info to the panel on the right.",
        "TASK: Add the gameplay in public/index.html, public/style.css, and public/app.js — rolling, opening, hints, moves, the computer's turn, the cube, bearing off and game over.",
        "TASK: Add the 24 points to the board.",
        "TASK: Build the board and leave room for the panel on its right, in public/index.html, public/style.css and public/app.js.",
        "TASK: Colour the points.",
        "TASK: Implement the AI in src/ai.ts — evaluation, move choice, win probability, and the doubling-cube policy with accept/decline reasoning.",
        "TASK: Implement the HTTP server and the full game API in src/server.ts, wiring the engine and AI into a playable backend.",
        "TASK: Make the tall stacks right: six, and seven or more.",
        "TASK: Put the checkers on their points.",
        "TASK: Show the checkers that are on the bar and the ones that are borne off.",
        "TASK: Wire everything together and verify the product end to end.",
        "The API surface (EXACT):",
        "The complete product (all inside the current working directory), already present as stubs:",
        "The exact function surface (EXACT signatures — other modules import these names as written):",
        "The game has all of the makings of a complete product: zero errors and a fully functioning backend.",
        "The notes in this folder show how to drive a browser from a script.",
        "The notes in this folder show how to open the page in a browser.",
        "The notes in this folder show how to start a server, test it, and stop it in one command.",
        "Their other details come with the phase that builds them.",
        "What the game should feel like to play:",
        "What the server returns is not what a player sees, so a page that looks right in the API can still be broken on screen.",
        "What you cannot know is how THIS codebase lays the board out in memory, and the rest of the product is written against that layout.",
        "When the server is started, a user navigates to the URL, starts a game, and plays against an AI.",
        "When you are done: stop any server processes you started, and leave the repo in a state where npm start alone runs the product.",
        "Where this spec gives an exact size or place, 4 px off either way is fine.",
        "Write in chunks: never emit more than ~150 lines in a single write/edit tool call — build large files up in ~150-line chunks across several calls, never one giant call.",
        "You are checking that it runs and answers promptly, not that any single choice is the best one.",
        "You are not checking that any particular answer is right; you are checking that it runs at all.",
        "You know how backgammon is played.",
        "package.json — leave as is unless a script is missing.",
        "public/index.html, public/style.css, public/app.js — the page, its styling, its logic.",
        "src/ai.ts — AI: evaluation, move choice, win probability, doubling-cube policy.",
        "src/game.ts — backgammon core engine, pure logic, no I/O.",
        "src/server.ts — HTTP server + API, serves public/.",
    }
)


def _validate() -> None:
    """Fail at import unless the table is well formed and its sets are disjoint.

    Mirrors ``tests/guard_registry.ExceptionList``: a careless entry fails the
    whole suite at collection, never the one run that happens to reach it.
    """
    for sentence in (*OWNED, *KNOWN_GAPS, *NON_RULES):
        if not isinstance(sentence, str) or not sentence.strip():
            raise GuardError(
                "C17: every table key must be a non-blank rule sentence; got "
                f"{sentence!r}"
            )
    for table, name, what in (
        (OWNED, "OWNED", "a grader check id"),
        (KNOWN_GAPS, "KNOWN_GAPS", "the gap's own reason"),
    ):
        for sentence, value in table.items():
            if not isinstance(value, str) or not value.strip():
                raise GuardError(
                    f"C17: {name}[{sentence!r}] must be {what} — a non-blank "
                    f"string; got {value!r}"
                )
    for first, second, first_name, second_name in (
        (OWNED, KNOWN_GAPS, "OWNED", "KNOWN_GAPS"),
        (OWNED, NON_RULES, "OWNED", "NON_RULES"),
        (KNOWN_GAPS, NON_RULES, "KNOWN_GAPS", "NON_RULES"),
    ):
        overlap = sorted(set(first) & set(second))
        if overlap:
            raise GuardError(
                f"C17: {first_name} and {second_name} must be disjoint, but "
                f"{len(overlap)} sentence(s) are in both: " + " | ".join(overlap)
            )


_validate()


def _check(derived: set[str]) -> None:
    """Fail unless every derived sentence is placed and every placed one derived.

    ``placed`` is the union of the three tables. A sentence in ``derived`` but
    not ``placed`` is NEW (the spec states a rule nobody owns); a sentence in
    ``placed`` but not ``derived`` is STALE (it was removed or reworded, so the
    table now describes a spec that no longer exists). Both halves are reported
    in ONE exception, so a run never hides the second behind the first.
    """
    placed = set(OWNED) | set(KNOWN_GAPS) | NON_RULES
    new = sorted(derived - placed)
    stale = sorted(placed - derived)
    if not new and not stale:
        return
    lines: list[str] = []
    if new:
        lines.append(
            f"C17: {len(new)} NEW rule sentence(s) appear in the phase specs "
            "with no owner -- place each one: give it an owning check id in "
            "OWNED, its own reason in KNOWN_GAPS when no check grades it, or "
            "NON_RULES when it states no rule: " + " | ".join(new)
        )
    if stale:
        lines.append(
            f"C17: {len(stale)} STALE table entr{'y' if len(stale) == 1 else 'ies'} "
            "-- the sentence was removed or reworded in the spec, so update the "
            "table to match: " + " | ".join(stale)
        )
    raise GuardError("\n".join(lines))


def test_every_rule_sentence_is_placed() -> None:
    """Every sentence the fourteen phase specs state has an owner or a gap."""
    _check(derive_sentences(SPEC_DIR))


def _rules_by_piece(prompts: Path) -> dict[str, list[str]]:
    """Every rule sentence of the piece files -> the piece files it sits in."""
    found: dict[str, list[str]] = {}
    for path in sorted((prompts / "pieces").glob("[0-9][0-9]-*.md")):
        for sentence in derive_sentences(prompts, [f"pieces/{path.name}"]):
            # A line ending in ":" only introduces the list under it.
            if sentence not in NON_RULES and not sentence.endswith(":"):
                found.setdefault(sentence, []).append(path.name)
    return found


def test_a_rule_is_asked_for_in_one_piece_only(tmp_path: Path) -> None:
    """A piece is told its own rules; the earlier pieces' text already rides along."""
    rules = _rules_by_piece(SPEC_DIR)
    assert len({name for names in rules.values() for name in names}) == 9, (
        "every piece but the last (its rules came with earlier pieces) has a rule"
    )
    assert {s: names for s, names in rules.items() if len(names) > 1} == {}
    # Bite: the same rule in a second piece is found.
    shutil.copytree(SPEC_DIR / "pieces", tmp_path / "pieces")
    with (tmp_path / "pieces" / "09-checkers-on-the-bar-and-off.md").open("a") as f:
        f.write("\n- All 24 points are the same size.\n")
    assert [n for n in _rules_by_piece(tmp_path).values() if len(n) > 1] == [
        ["03-the-24-points.md", "09-checkers-on-the-bar-and-off.md"]
    ]


def test_guard_rejects_a_new_sentence() -> None:
    """Bite (a): a sentence nobody owns and nobody declared is NEW."""
    base = derive_sentences(SPEC_DIR)
    broken = base | {"A brand-new rule nobody owns and nobody declared."}
    assert_bites(_check, broken, match="NEW")


def test_guard_rejects_a_reworded_sentence() -> None:
    """Bite (b): a reworded sentence is STALE *and* NEW until the table moves."""
    base = derive_sentences(SPEC_DIR)
    original = "The human is white and the computer is black."
    reworded = "The human is black and the computer is white."
    broken = (base - {original}) | {reworded}
    assert_bites(_check, broken, match="reworded")


def test_guard_rejects_a_removed_sentence() -> None:
    """Bite (c): a table entry whose sentence left the spec is STALE."""
    base = derive_sentences(SPEC_DIR)
    original = "The human is white and the computer is black."
    broken = base - {original}
    assert_bites(_check, broken, match="STALE")

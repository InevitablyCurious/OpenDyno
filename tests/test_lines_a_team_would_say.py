"""A told line is one a player, or the team putting the app into service, would say.

The operator, 2026-12-12, on the whole list of told lines: does a line cover a class or one
spot; if one spot, does the grader's own measurement write it; and what would a team that
integrates a delivered app never say. The review found hand-typed spots ("with a 3 and a 4
it let me play the 3"), repeats that kept a measurement to themselves ("some of the buttons
still overlap"), claims offering two faults at once ("reads another number, or already looks
owned"), and the grader's own talk ("the page checks were not measured"). Each test here
holds one of those kinds shut.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.adapters.challenge.constants import _GRADER_DIR
from harness.prompt_pack import default_pack
from tests.test_needs_only_steps import (
    _ASPECT_RE,
    _NEEDS_RE,
    _literals,
    _strip_comments,
    _quoted_end,
)

LINES: dict[str, dict[str, str]] = json.loads(
    (_GRADER_DIR / "feedback.json").read_text(encoding="utf-8")
)["gates"]
FORMS = ("first", "repeat")
_SLOT = re.compile(r"\{(?:measured|seen|parts|position|seconds)")
_TITLE = re.compile(r"""\b(?:test|it)\(\s*["'`]\[([A-Z]+[0-9]+)\]""")

# ── A spot comes from the measurement, never from the keyboard ───────────────

_SPOT = re.compile(
    r"\b(?:points?|from|to|on)\s+(?:the\s+)?\d{1,2}\b|\b\d{1,2}-point\b|\b[1-6]-[1-6]\b"
    r"|\ba \d and a \d\b|\b\d{1,2}\s*(?:->|→)\s*\d{1,2}\b"
)
#: Numbers that are the rule itself, the same on every board, not one test's spot.
_RULE = re.compile(
    r"13 to 24|12 down to 1|past point 1\b|points? 1 and 24|24 for a 1 down to 19 for a 6"
    r"|1 for a 1 up to 6 for a 6|checkers on 24, 13 and 8"
    # The starting position, and which way each side travels.
    r"|white's 2 on point 24, 5 on 13, 3 on 8 and 5 on 6|2 on point 1, 5 on 12, 3 on 17 and 5 on 19"
    r"|from our point 24 around to our point 1|from point 1 up to point 24, bearing off past 24"
)


def _hand_typed_spot(text: str) -> bool:
    return bool(_SPOT.search(_RULE.sub("", text))) and not _SLOT.search(text)


def test_no_line_names_a_spot_by_hand() -> None:
    #: The spot IS the subject: the list of the app's own state, with its format.
    ruled = {"REQ-STATE/state.points"}
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if key not in ruled and _hand_typed_spot(LINES[key][form])
    ]
    assert not found, "a spot typed by hand is true of one test only:\n" + "\n".join(
        found
    )


def test_the_spot_scan_bites() -> None:
    assert _hand_typed_spot("I had a 3 and a 4 to play, and it let me play the 3.")
    assert _hand_typed_spot("The piece on point 6 won't move.")
    assert not _hand_typed_spot("{measured}. White comes off point 6 last.")
    assert not _hand_typed_spot(
        "I expect 13 to 24 running left to right along the top."
    )


# ── A repeat says what the check measured ────────────────────────────────────

#: Checks whose message builds a value the lines leave out, and why that is right.
VAGUE_ON_PURPOSE = {
    "F17.zero": "the line already says the score it read, zero-zero",
    "F20": "the line already says where the cube went, back to the middle",
    "F33.nomove": "the check reports the server's own refusal text, not a position the player would describe",
    "F33.one": "the check reports the server's own refusal text, not a position the player would describe",
    "F33.two": "the check reports the server's own refusal text, not a position the player would describe",
    "F33.three": "the check reports the server's own refusal text, not a position the player would describe",
    "F51": "the line names the 'Match score' line it saw",
    "F59": "the value belongs to a step before the one judged",
    "F61.match": "how bright each die reads is a measure, not what a player sees",
    "F65.doubled": "how many times it asked adds nothing to 'it asked'",
    "F67": "the line is the whole rule of the behaviour",
    "F67.carry": "the value only says whether the player had rolled",
    "F78.grey": "how far two dice stand out is a measure, not what a player sees",
    "F39.frozen": "the value is the browser's own error",
    "F39.moves": "the check reports the server's own refusal text, not a position the player would describe",
    "F88.tie": "how many ties it took adds nothing to the freeze",
    "F89.rollbutton": "the value only says at which moment of the opening",
    "F92": "the new dice add nothing to 'it let me roll again'",
    "F93.moved": "the milliseconds add nothing to 'before I'd touched them'",
    "F93.readable": "how far the numbers stand out is a measure, not what a player sees",
    "F47.oneatatime": "the line already says all the moves came back at once",
    "G20": "the value belongs to its own aspect, told by that line",
}


# A repeat never says less than the first telling. Each entry maps a key to a
# short fragment the FIRST line gives and the REPEAT must keep — the rule the
# repeat used to drop. Later chunks append their keys to this same mapping.
REPEAT_KEEPS: dict[str, str] = {
    "F04.switch": "update immediately",
    "F12.banner": "when the player wins",
    "F22.hiddenclass": "reads that class",
    "F47.turnover": "every die is used",
    "F48.dim": "passes the turn after about a second",
    "F48.nopass": "and then the turn to pass to the computer by itself",
    "F48.pause": "and then the turn to pass to the computer by itself",
    "F49": "be told it's doubling",
    "F50": "whether it took the double",
    "F58": "the rest to stay put",
    "F59": "join at the far end",
    "F61.match": "my die white like my pieces",
    "F62.first": "readable about a second",
    "F62.wait": "about a second after End Turn",
    "F65.between": "about half a second apart",
    "F65.first": "about a second before Fast Forward",
    "F73": "play them in either order",
    "F78": "grey out slightly",
    "F78.gone": "grey out slightly",
    "F78.grey": "greyed out slightly",
    "F84": "see them as soon as I select",
    "F86.dim": "the board shows through",
    "F86.green": "light-green marker",
    "F88": "the game just sat there",
    "F88.nomove": "I never got the turn back",
    "F88.pace": "about a second before its first move",
    "F89.seeded": "as if it had been reached by play",
    "F93": "stay still for about a second",
    "F93.moved": "stay where they are until I move them",
    "F93.readable": "numbers clear enough to read",
    "F95": "the rectangle that holds the borne-off pieces",
    "F96.firstroll": "once no piece can hit another",
    "F96.start": "once no piece can hit another",
    "F97": "my two dice white like my pieces",
    "F97.colour": "my two dice white like my pieces",
    "G01.pieces": "2 on point 1, 5 on 12, 3 on 17 and 5 on 19",
    "G05.listed": "as many of the four as can be played",
    "G05.pagehint": "the page works out no move of its own",
    "G06.blocked": "with two or more checkers",
    "G06.noentry": "its number reaches",
    "G07": "the point white left empty",
    "G08": "only allowed when no checker sits further back",
    "G08.overshoot": "carries the furthest-back checker off",
    "G09": "none come off until all fifteen are in white's home board",
    "G10.backgammon": "borne off none and still has a checker in white's home board or on the bar",
    "G10.dropped": "wins the game for the player",
    "G10.gameover": "a won game is over",
    "G10.gammon": "borne off none, has none on the bar and none in white's home board",
    "G10.single": "already borne off a checker",
    "G12": "under 0.24 when it is hopelessly behind",
    "G12.pips": "the distance all its checkers still have to travel to bear off",
    "G13.wrongmoment": "the game stays exactly as it was",
    "G13.turnover": "false while a move is left to play",
    "G14.strength": "doesn't win more games than easy",
    "G18": "only checkers on 24, 13 and 8 can move six",
    "G19": "a checker on the bar isn't home",
    "G23": "the points, the bar and the borne-off counts",
    "G23.remainingdice": "Undo gives the number back",
    "G24.before": "the turn waits on the offer with no dice rolled",
    "G24.cubeheld": "only when the cube is in the middle or its own",
    "G24.dropped": "wins the game for the computer",
    "G24.ignored": "passes, which ends the game",
    "G24.lost": "the turn stops on the offer",
    "G24.plays": "takes your computer's double",
    "G14.given": "the board they handed it",
    "G16.debug": "unknown endpoints",
    "G25": "the turn doesn't come back to white",
    "G25.offered": "never partway through a turn",
    "G27.score": "keeps the score",
    "G30.cubeheld": "only when the cube is in the middle or its own",
    "G30.easy": "the easy setting",
    "G30.medium": "the medium setting",
    "G30.hard": "the hard setting",
    "G30.easylist": "the easy setting",
    "G30.mediumlist": "the medium setting",
    "G30.hardlist": "the hard setting",
    "G30.turn": "cube already in the player's hands",
    "G31.queue": "belongs to the next roll that is thrown",
    "G35.computer": "exactly as if it had been reached by play",
    "G36.dice": "so the turn never finishes",
    "G37.hit": "the hit checker goes back",
    "G37.hitmine": "the hit checker goes back",
    "G39": "never a random one",
    "G39.cubeheld": "only when the cube is in the middle or its own",
    "G39.turn": "cube already in the player's hands",
    "G40": "Each function the spec declares is called",
    "G40.allinhome": "in its home board or already borne off",
    "G41.bothdice": "the smaller one only when the bigger one has nowhere to go",
    "G41.extra": "only moves the player can make",
    "G41.missing": "in either order",
    "E02": "bigger than the furthest-back checker",
    "E02.behind": "only when none sits further back",
    "E02.black": "never from one nearer the edge",
    "E02.short": "too small to carry a checker off",
    "E03": "exactly matches a checker's point",
    "E03.black": "exactly matches a checker's point",
    "E05.noentry": "on the open point its number reaches",
    "E06": "25 pips",
    "E08": "two different plays",
    "E08.missing": "every different way a roll can be played",
    "E09": "stand apart from the board",
    "E10": "as many of the numbers as can be played",
    "E10.disagree": "every such move is offered",
    "REQ-STATE/state.bar": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.canDouble": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.cube": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.dice": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.difficulty": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.doubleOfferedBy": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.gamesPlayed": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.legalMoves": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.message": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.off": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.phase": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.pip": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.points": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.points.length": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.pointsWon": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.remainingDice": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.score": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.turn": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.turnOver": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.winType": "Without it they can't wire that part of their side up",
    "REQ-STATE/state.winner": "Without it they can't wire that part of their side up",
    "REQ-API/health.body.status": "decide the app is healthy",
    "REQ-API/health.status": "treats the app as down",
    "REQ-BIND/health": "before they do anything else",
    "REQ-DEBUG/debug.roll.error": "they get the same dice every time",
    "REQ-DEBUG/debug.setState": "to try their own side against",
    "REQ-TESTID/bar.picture": "found 0 elements tagged",
    "REQ-TESTID/off-tray.picture": "found 0 elements tagged",
    "REQ-TESTID/point.picture": "found 0 elements tagged",
    "REQ-TESTID/point-text": "sits outside the point",
    "REQ-TESTID/testid.scoreWhite": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.scoreBlack": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.difficulty": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.newGameBtn": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.board": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.playfield": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.checkerLayer": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pointHints": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.turnIndicator": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pipWhite": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pipBlack": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cube": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cubeVal": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cubeOwner": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.dice": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.rollBtn": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.doubleBtn": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.undoBtn": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.endTurnBtn": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.message": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalOverlay": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalTitle": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalBody": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalBtns": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.scoreWhite.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.scoreBlack.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.difficulty.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.newGameBtn.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.board.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.playfield.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.checkerLayer.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pointHints.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.turnIndicator.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pipWhite.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.pipBlack.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cube.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cubeVal.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.cubeOwner.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.dice.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.rollBtn.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.doubleBtn.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.undoBtn.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.endTurnBtn.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.message.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalOverlay.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalTitle.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalBody.dup": "Their software drives your app by looking for elements",
    "REQ-TESTID/testid.modalBtns.dup": "Their software drives your app by looking for elements",
}


def _normalise(text: str) -> str:
    """Lowercase and collapse whitespace, so a fragment matches across wrapping."""
    return " ".join(text.lower().split())


def _keeps(text: str, fragment: str) -> bool:
    """True when the fragment appears in the text, case-insensitive, word-bounded."""
    needle = re.escape(fragment.strip().lower())
    return re.search(rf"\b{needle}\b", _normalise(text)) is not None


_BINDING = re.compile(r"\b(?:const|let)\s+(\w+)\b[^=\n;]*=|\bfunction\s+(\w+)\s*\(")


def _raw_literals(code: str):
    """(start, end, raw source) of every quoted literal, `${…}` left in.

    `_literals` hands back a template's static text only, with its interpolations
    removed, so a scan for `${` in what it yields never matched: until 2026-12-14
    this guard passed every line without reading one measurement."""
    i, n = 0, len(code)
    while i < n:
        if code[i] in "\"'`":
            end = _quoted_end(code, i)
            yield i, end, code[i:end]
            i = end
        else:
            i += 1


def _held_aspects(src: str) -> dict[str, dict[str, set[str]]]:
    """Per gate -> names whose value carries an aspect: `const where = … "[aspect: place] "`.

    Run 2026-12-14 (board, F30): the triangle check keeps its aspect in `spread`
    and writes `${spread} no triangle drawn on points: …`. The aspect never sits in
    the message itself, so a repeat that named no point passed while the check
    listed them, and the model spent its turn thinking. A binding's statement runs
    to the first `;` outside brackets and strings. Names are scoped to the gate that
    declares them, so a name reused by a later gate does not inherit an earlier one's
    aspects (F29's `where` must not be credited to F70's `${where}`)."""
    spans = list(_raw_literals(src))
    bare = list(src)
    for start, end, _ in spans:
        for k in range(start + 1, end - 1):
            bare[k] = " "
    code = "".join(bare)
    marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
    held: dict[str, dict[str, set[str]]] = {}
    for m in _BINDING.finditer(code):
        name = m.group(1) or m.group(2)
        gate = next((g for p, g in reversed(marks) if p < m.start()), None)
        # A binding before the first test is a module-level router (layout.spec.ts
        # ASPECT_OF): shared by every test in the file, keyed under "" (file-wide).
        scope = gate if gate is not None else ""
        depth, stop = 0, len(code)
        for k in range(m.end(), len(code)):
            c = code[k]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth < 0:
                    stop = k
                    break
            elif c == ";" and depth == 0:
                stop = k
                break
        aspects: set[str] = set()
        for start, _, raw in spans:
            if m.end() <= start < stop:
                aspects.update(_ASPECT_RE.findall(raw))
        if aspects:
            held.setdefault(scope, {}).setdefault(name, set()).update(aspects)
    return held


def _measuring_messages_in(src: str) -> dict[str, list[str]]:
    """Line key -> the messages one source builds with a value in them.

    An aspect counts where the message names it, or interpolates a name that
    holds it (`${spread} …`, `${ASPECT_OF[id]} …`, `${rowAspect(…)} …`)."""
    found: dict[str, list[str]] = {}
    marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
    held_by_gate = _held_aspects(src)
    for start, _, raw in _raw_literals(src):
        if not raw.startswith("`") or "${" not in raw or "[setup]" in raw:
            continue
        gate = next((g for p, g in reversed(marks) if p < start), None)
        if gate is None:
            continue
        held = {**held_by_gate.get("", {}), **held_by_gate.get(gate, {})}
        names = re.findall(r"\$\{\s*(\w+)", raw)
        aspects = set(_ASPECT_RE.findall(raw))
        for name in names:
            aspects |= held.get(name, set())
        # A value besides the aspect: a name that holds no aspect and is no marker helper.
        values = [
            n
            for n in names
            if n not in held
            and n not in ("needsRows", "needsBar", "needs", "where")
            or n == "where"
            and "where" not in held
        ]
        if aspects and values:
            for aspect in aspects:
                found.setdefault(f"{gate}.{aspect}", []).append(raw)
    return found


def _measuring_messages() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for directory in ("frontend", "backend"):
        for path in sorted((_GRADER_DIR / directory).rglob("*.ts")):
            src = _strip_comments(path.read_text(encoding="utf-8"))
            for key, messages in _measuring_messages_in(src).items():
                found.setdefault(key, []).extend(messages)
    return found


def test_the_measurement_scan_bites() -> None:
    planted = """
test("[F99] x", async () => {
  const spread = big ? "[aspect: few]" : "[aspect: some]";
  expect(a, `${spread} no triangle on points: ${missing.join(", ")}`).toEqual([]);
  expect(b, `[aspect: inline] it is ${width} px`).toBe(1);
  expect(c, "[aspect: plain] no value at all").toBe(1);
});
"""
    found = _measuring_messages_in(planted)
    assert set(found) == {"F99.few", "F99.some", "F99.inline"}, found
    assert _measuring_messages(), (
        "the scan read no message in the grader — it is broken again"
    )


def test_a_repeat_says_what_the_check_measured() -> None:
    silent = [
        key
        for key in _measuring_messages()
        if key in LINES
        and key not in VAGUE_ON_PURPOSE
        and not any(_SLOT.search(LINES[key][form]) for form in FORMS)
    ]
    assert not silent, (
        "the check measured it and the repeat keeps it to itself — say it through "
        "{measured} (team) or {seen|…} (player): " + ", ".join(sorted(silent))
    )


def test_the_vague_list_only_names_lines_that_exist_and_stay_vague() -> None:
    stale = [
        key
        for key in VAGUE_ON_PURPOSE
        if key not in LINES or any(_SLOT.search(LINES[key][form]) for form in FORMS)
    ]
    assert not stale, f"no longer vague, or gone: {stale}"


# ── What a team would never say ──────────────────────────────────────────────

#: Two faults offered as one claim: the reader can't tell which was seen.
_EITHER_OR = re.compile(r",? or (?:it|they|it's|they're|already|else)\b", re.IGNORECASE)
#: Our own words for the paper the model was given, and for the grader's workings.
_OUR_TALK = re.compile(
    r"\bbrief\b|\bbuild spec\b|\bbuild prompt\b|\bpre-?gate\b|\bgrader\b|\bharness\b"
    r"|\bnot measured\b|\bmeasured above\b|\bbudget\b|\btestids?\b|\baspect\b",
    re.IGNORECASE,
)


def _claim(text: str) -> str:
    """The part of a line that says what was seen, before what is expected."""
    return re.split(r"I expect|The rule|\{measured\}\. ", text)[0]


def test_no_line_claims_one_fault_or_another() -> None:
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if _EITHER_OR.search(_claim(LINES[key][form]))
    ]
    assert not found, "say the one fault that was seen:\n" + "\n".join(found)


def test_no_line_speaks_the_graders_own_words() -> None:
    found = [
        f"{key} {form}: {LINES[key][form]}"
        for key in LINES
        for form in FORMS
        if _OUR_TALK.search(LINES[key][form])
    ]
    assert not found, "\n".join(found)


def test_no_measurement_speaks_the_graders_own_words() -> None:
    """The words an assertion hands to {measured} are told as they stand."""
    found = []
    for key, messages in _measuring_messages().items():
        if key not in LINES or not any("{measured}" in LINES[key][f] for f in FORMS):
            continue
        for message in messages:
            spoken = re.sub(r"\[(?:aspect|needs|seen|setup|brief)[^\]]*\]", "", message)
            spoken = re.sub(r"\$\{[^}]*\}", "", spoken)
            if hit := _OUR_TALK.search(spoken):
                found.append(f"{key}: {hit.group(0)!r} in {spoken.strip()[:160]}")
    assert not found, "\n".join(found)


def test_respec_headers_do_not_speak_the_graders_own_words() -> None:
    respec = (
        Path(__file__).resolve().parents[1]
        / "task"
        / "backgammon"
        / "prompts"
        / "respec"
    )
    paths = sorted(respec.rglob("*.md"))
    # 29 retired 12-17 removed respec/F30.md and respec/F35.md
    assert len(paths) == 16
    found = []
    for p in paths:
        lines = p.read_text(encoding="utf-8").splitlines()
        if lines and _OUR_TALK.search(lines[0]):
            found.append(f"{p.name}: {lines[0]}")
    assert not found, "\n".join(found)


# ── A step waits only on a check its own phase grades ────────────────────────


def _phase_of(token: str) -> tuple[int, int] | None:
    """First and last backend phase that grades `token`; None for the board's checks."""
    at = [
        phase.index
        for phase in default_pack().phases()
        for check in phase.checks
        if check == token or f"[{token}]" in check
    ]
    return (min(at), max(at)) if at else None


def _late_waits(src: str) -> list[tuple[str, str, str]]:
    src = _strip_comments(src)
    marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
    out = []
    for start, literal in _literals(src):
        gate = next((g for p, g in reversed(marks) if p < start), None)
        own = _phase_of(gate) if gate else None
        if own is None or _ASPECT_RE.search(literal) or "[setup]" in literal:
            continue
        for match in _NEEDS_RE.finditer(literal):
            for token in match.group(1).split():
                if token == "G40":
                    continue  # G40 is the stage-1 contract check; any check may wait on it regardless of phase
                graded = _phase_of(token)
                if graded is None or graded[0] > own[1]:
                    out.append((gate, token, literal[:100]))
    return out


def test_no_server_step_waits_on_a_check_graded_later() -> None:
    """Run 1797136252, 2026-12-12: the computer taking the player's double and leaving the
    game held waited on F50, a page check the server phase never grades. Nothing took the
    blame, so the check's general line was told, and it was false."""
    found = [
        f"{path.name}: [{gate}] waits on {token} — {text}"
        for path in sorted((_GRADER_DIR / "backend").rglob("*.ts"))
        for gate, token, text in _late_waits(path.read_text(encoding="utf-8"))
    ]
    assert not found, "give the step its own [aspect:]:\n" + "\n".join(found)


def _unowned_setups(src: str) -> list[tuple[str, str]]:
    """``[setup]`` steps none of whose needs is graded by the gate's own first phase.

    A failed ``[setup]`` is never told: it waits on the checks it names, and when
    every one of them passed the run stops with a GRADER ALARM (stages.py). A
    need the phase doesn't grade can't fail there, so a step that names only
    such needs can't be blocked by anything — it alarms on a build the phase's
    own checks already fault (two-round pairs test, 12-23: G25's "the game
    refused every move it listed" waited on F92 alone at the server phase)."""
    src = _strip_comments(src)
    marks = [(m.start(), m.group(1)) for m in _TITLE.finditer(src)]
    out = []
    for start, literal in _literals(src):
        if "[setup]" not in literal:
            continue
        gate = next((g for p, g in reversed(marks) if p < start), None)
        own = _phase_of(gate) if gate else None
        if own is None:
            continue
        tokens = [t for m in _NEEDS_RE.finditer(literal) for t in m.group(1).split()]
        if not any(
            t == "G40" or ((graded := _phase_of(t)) is not None and graded[0] <= own[0])
            for t in tokens
        ):
            out.append((gate, literal[:100]))
    return out


def test_every_setup_step_waits_on_a_check_its_phase_grades() -> None:
    found = [
        f"{path.name}: [{gate}] {text}"
        for path in sorted((_GRADER_DIR / "backend").rglob("*.ts"))
        for gate, text in _unowned_setups(path.read_text(encoding="utf-8"))
    ]
    assert not found, (
        "name a check graded at the step's own phase in its [needs:]:\n"
        + "\n".join(found)
    )


def test_the_unowned_setup_scan_bites() -> None:
    planted = 'it("[G25] x", () => { expect(a, "[setup] [needs: F92] the game refused every move").toBe(1); });'
    assert [g for g, _ in _unowned_setups(planted)] == ["G25"]
    owned = planted.replace("[needs: F92]", "[needs: F92 G23]")
    assert _unowned_setups(owned) == []


def test_the_late_wait_scan_bites() -> None:
    planted = 'it("[G20] x", () => { expect(a, "[needs: F50] the computer never answered").toBe(1); });'
    assert [(g, t) for g, t, _ in _late_waits(planted)] == [("G20", "F50")]
    own = planted.replace("[needs: F50]", "[aspect: waiting] [needs: F50]")
    assert _late_waits(own) == []


def test_a_repeat_keeps_the_rule_the_first_telling_gives() -> None:
    """The operator's class rule: a repeat never says less than the first telling."""
    for key, fragment in REPEAT_KEEPS.items():
        assert _keeps(LINES[key]["repeat"], fragment), (
            f"{key}: the repeat dropped the rule fragment {fragment!r}"
        )


def test_repeat_keeps_fragments_name_live_keys_and_sit_in_the_first_line() -> None:
    """Every entry names a live key and the fragment is in the FIRST line too —
    kills stale or invented entries."""
    for key, fragment in REPEAT_KEEPS.items():
        assert key in LINES, f"{key}: REPEAT_KEEPS names a key with no told line"
        assert _keeps(LINES[key]["first"], fragment), (
            f"{key}: the fragment {fragment!r} is not in the first telling"
        )


def test_the_repeat_keeps_guard_bites() -> None:
    """The guard has teeth: a repeat that drops the rule must fail the same check."""
    first = "The triangles facing each other across the board are the same colour — I expect light to face dark."
    repeat = (
        "The triangles facing each other across the board are still the same colour."
    )
    assert _keeps(first, "I expect light to face dark")
    assert not _keeps(repeat, "I expect light to face dark")

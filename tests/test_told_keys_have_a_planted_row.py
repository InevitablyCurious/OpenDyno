"""Class C17 & C19 — a told key with no planted row is a line nobody watched.

Two register classes meet in this file:

* **C17 — coverage gap.** A player-visible property has no check looking at it
  at all, so it can be wrong forever and nobody is ever told.
* **C19 — uninstrumented proof.** A told line claims something was seen or
  measured, but nothing in the run produced that measurement: the sentence reads
  like evidence and no one can check it.

A told KEY is a ``grader/feedback.json`` gate key — a bare check (``F98``) or a
``check.aspect`` (``G44.bigger``). It has a planted row when some
``tools/faults/catalogue`` row names it in ``expect.told``; that row is the only
thing that ever makes the key SPEAK, because it plants a fault and watches the
grader tell that key. A told key with no row has never been watched, so its
sentence is unproven in exactly the C19 sense — and if it grades a
player-visible property not at all, it is the C17 gap. The rule this guard pins:
**a new check or aspect must arrive with a planted row, and the list of keys
still without one may only ever shrink.**

The real example: fix ``R-0355`` (2026-12-05, ``checks: ["F98"]``,
``kind: "coverage-gap"``) — *"The suite could click one move, one turn, one
bear-off or one fast-forward race, but nothing played a game from the opening to
a win …"*. ``F98`` is a told check (the keys ``F98``, ``F98.stopped`` and
``F98.unfinished`` all exist) and no catalogue row names any of them: the whole-
game driver exists, but the fault it catches was never planted, so nobody has
watched F98 speak.

The pinned set below holds **today's 611 told keys with no planted row** — the
whole unproven remainder, under one shared reason ("older than the suite"). It is
a LITERAL, not a computed set: a computed set would follow the data and forgive
every new key. Of 720 told keys, row plants speak 109 today; the other 611 do
not.

Derivation is runtime and read-only. The population is ``feedback.json``'s
``gates`` unioned with ``voices.json``'s ``team`` — ``team`` is a subset of
``gates`` and there is NO ``player`` key, because a voice can only promote a key
to the team, never demote one. The spoken keys are the catalogue rows'
``expect.told`` checks, aspect-suffixed exactly as ``_row_key`` in
``tests/test_suite_rows_quote_their_own_line.py`` builds them, so the two guards
cannot disagree about what a row names.

Bite proofs for both halves: a brand-new key with no row is rejected (give it a
row, never pin it), and a pinned key that gains a row is rejected until it is
deleted (the list only shrinks).
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.guard_registry import GuardError, ShrinkOnlyList, assert_bites

REPO = Path(__file__).resolve().parents[1]
FEEDBACK = REPO / "grader/feedback.json"
VOICES = REPO / "grader/voices.json"

#: The one reason the whole pinned block shares: these keys predate the suite.
SHARED_REASON = "older than the suite"


def _row_key(row: dict) -> str | None:
    """The told-line key a catalogue row names, or None when it names no check.

    ``expect.told.check`` is a bare token (``G44``) or a conformance key
    (``REQ-TESTID/checker``); an optional ``expect.told.aspect`` appends
    (``G44.bigger``). A row whose ``expect.told`` is null, and a row that only
    asserts ``expect.pass``, names nothing and speaks nothing.
    """
    told = (row.get("expect") or {}).get("told")
    if not isinstance(told, dict):
        return None
    check = told.get("check")
    if not isinstance(check, str) or not check:
        return None
    aspect = told.get("aspect")
    return f"{check}.{aspect}" if aspect else check


def population() -> set[str]:
    """Every told key: ``feedback.json``'s gates plus ``voices.json``'s team.

    ``voices.json`` holds no ``player`` key at all — a voice entry only promotes
    a page key to the team — so the union is not widened by a second table.
    """
    gates = json.loads(FEEDBACK.read_text(encoding="utf-8"))["gates"]
    team = json.loads(VOICES.read_text(encoding="utf-8"))["team"]
    return set(gates) | set(team)


def spoken_keys() -> set[str]:
    """Every told key a catalogue row actually plants a fault for."""
    from tools.faults.catalogue import load_all

    spoken: set[str] = set()
    for row in load_all():
        key = _row_key(row)
        if key is not None:
            spoken.add(key)
    return spoken


def currently_missing() -> set[str]:
    """Told keys no catalogue row has ever made speak."""
    return population() - spoken_keys()


#: The pinned gap is the generated literal, so it stays verbatim: the formatter
#: must not reflow it (611 keys are copied straight out of the gap census).
# fmt: off
PINNED_GAPS = frozenset({
    "E01",
    "E01.doubles",
    "E01.nondouble",
    "E02",
    "E02.behind",
    "E02.black",
    "E02.short",
    "E03.black",
    "E04",
    "E04.black",
    "E04.shutout",
    "E05.black",
    "E05.noentry",
    "E06",
    "E06.barpips",
    "E08",
    "E08.missing",
    "E09",
    "E10",
    "F01",
    "F03",
    "F03.nochange",
    "F03.stale",
    "F04",
    "F04.extra",
    "F04.label",
    "F04.others",
    "F04.switch",
    "F05",
    "F05.late",
    "F05.notice",
    "F06",
    "F06.format",
    "F06.sync",
    "F06.value",
    "F07",
    "F07.owner",
    "F07.passed",
    "F07.value",
    "F08",
    "F09",
    "F09.extra",
    "F09.offbar",
    "F10",
    "F10.barheld",
    "F10.entryhint",
    "F10.hints",
    "F10.offbar",
    "F10.onbar",
    "F10.reentry",
    "F10.rollbutton",
    "F11",
    "F11.outside",
    "F12",
    "F12.banner",
    "F12.popup",
    "F15",
    "F16",
    "F16.pieces",
    "F17",
    "F17.pieces",
    "F17.zero",
    "F18",
    "F18.pieces",
    "F19",
    "F19.pieces",
    "F20",
    "F20.passed",
    "F20.pieces",
    "F21",
    "F21.pieces",
    "F22",
    "F22.hiddenclass",
    "F22.pieces",
    "F22.popup",
    "F23",
    "F24",
    "F24.hints",
    "F24.stuckstate",
    "F28",
    "F28.rows",
    "F29",
    "F29.blend",
    "F29.faint",
    "F29.overlap",
    "F29.place",
    "F29.short",
    "F29.thin",
    "F29.undrawn",
    "F29.wide",
    "F30",
    "F30.faint",
    "F30.float",
    "F30.offscreen",
    "F30.outwardbottom",
    "F30.outwardtop",
    "F30.short",
    "F30.someshort",
    "F30.someundrawn",
    "F30.someundrawnleft",
    "F30.someundrawnright",
    "F30.undrawn",
    "F31",
    "F31.down",
    "F31.offboard",
    "F31.past",
    "F31.rim",
    "F31.up",
    "F32",
    "F32.blend",
    "F32.faint",
    "F32.narrow",
    "F32.offboard",
    "F32.overlap",
    "F32.side",
    "F32.wide",
    "F33",
    "F33.nomove",
    "F33.one",
    "F33.three",
    "F33.twice",
    "F33.twicewhere",
    "F33.two",
    "F34",
    "F34.owner",
    "F34.value",
    "F35.leftedge",
    "F36",
    "F36.narrow",
    "F36.wide",
    "F37",
    "F37.offbottom",
    "F37.offleft",
    "F37.offright",
    "F37.offtop",
    "F37.scroll",
    "F37.shape",
    "F37.space",
    "F37.unseen",
    "F37.unseenwhere",
    "F38",
    "F38.cube",
    "F38.cutoff",
    "F38.difficulty",
    "F38.double",
    "F38.endturn",
    "F38.message",
    "F38.newgame",
    "F38.onboard",
    "F38.overlap",
    "F38.pipblack",
    "F38.pipwhite",
    "F38.roll",
    "F38.small",
    "F38.squished",
    "F38.turn",
    "F38.undo",
    "F39",
    "F39.double",
    "F39.extra",
    "F39.frozen",
    "F39.moves",
    "F40",
    "F42",
    "F42.morecolours",
    "F42.onecolour",
    "F43",
    "F43.clipped",
    "F44",
    "F45",
    "F45.arrived",
    "F45.missingmove",
    "F46.playedon",
    "F46.winner",
    "F47",
    "F47.endsitself",
    "F47.endturn",
    "F47.nomove",
    "F48",
    "F48.nopass",
    "F48.stuck",
    "F49",
    "F49.answer",
    "F49.never",
    "F49.noend",
    "F49.shown",
    "F50",
    "F50.frozen",
    "F50.playedon",
    "F50.winner",
    "F51",
    "F51.points",
    "F52",
    "F53",
    "F54",
    "F54.control",
    "F54.newgame",
    "F55",
    "F55.noend",
    "F55.reload",
    "F56",
    "F56.noend",
    "F57",
    "F58",
    "F58.arrived",
    "F58.missingmove",
    "F58.missingpiece",
    "F58.pickup",
    "F59",
    "F59.arrived",
    "F59.missingmove",
    "F59.missingpiece",
    "F59.pickup",
    "F60",
    "F60.missingmove",
    "F61",
    "F61.autoroll",
    "F61.dice",
    "F61.match",
    "F61.roll",
    "F61.self",
    "F61.tie",
    "F62",
    "F62.dice",
    "F62.drawn",
    "F62.first",
    "F62.turn",
    "F62.wait",
    "F63",
    "F63.order",
    "F63.owner",
    "F64",
    "F64.size",
    "F65",
    "F65.between",
    "F65.dice",
    "F65.first",
    "F65.played",
    "F65.popup",
    "F65.unseen",
    "F66",
    "F66.again",
    "F66.gone",
    "F66.hang",
    "F66.label",
    "F66.paused",
    "F66.resume",
    "F66.running",
    "F66.turnend",
    "F67",
    "F67.answer",
    "F67.back",
    "F67.carry",
    "F67.frozen",
    "F67.label",
    "F67.offer",
    "F67.stays",
    "F67.stopped",
    "F68",
    "F68.servedlevel",
    "F69",
    "F70",
    "F70.tooclose",
    "F70.touching",
    "F71",
    "F71.cascade",
    "F71.crowdedboth",
    "F71.crowdedbottom",
    "F71.crowdedtop",
    "F71.spreadboth",
    "F71.spreadbottom",
    "F71.spreadtop",
    "F71.uneven",
    "F72",
    "F72.endturn",
    "F72.noend",
    "F73",
    "F73.arrived",
    "F73.missingpiece",
    "F75",
    "F75.astray",
    "F75.backwards",
    "F75.fixed",
    "F75.size",
    "F77",
    "F77.between",
    "F78",
    "F78.gone",
    "F78.grey",
    "F78.missingpiece",
    "F78.slight",
    "F79",
    "F79.length",
    "F79.width",
    "F80",
    "F80.bargap",
    "F81",
    "F82",
    "F83",
    "F84",
    "F84.early",
    "F85",
    "F86",
    "F86.dim",
    "F86.green",
    "F86.size",
    "F87",
    "F87.buttons",
    "F87.changed",
    "F87.fit",
    "F87.gonebuttons",
    "F87.info",
    "F87.missing",
    "F87.offbuttons",
    "F87.overlap",
    "F87.place",
    "F87.ratio",
    "F87.shape",
    "F87.size",
    "F87.small",
    "F87.stale",
    "F87.uneven",
    "F88",
    "F88.between",
    "F88.drawn",
    "F88.nomove",
    "F88.numbers",
    "F88.pace",
    "F88.passed",
    "F88.stuck",
    "F88.tie",
    "F88.tiemoved",
    "F88.twice",
    "F89",
    "F89.rollbutton",
    "F89.seeded",
    "F90",
    "F90.noend",
    "F90.stays",
    "F91",
    "F92",
    "F92.hintmove",
    "F92.playout",
    "F93",
    "F93.moved",
    "F93.still",
    "F94",
    "F94.noend",
    "F94.rollback",
    "F95",
    "F95.offhint",
    "F95.optional",
    "F95.played",
    "F96",
    "F97",
    "F97.dice",
    "F97.faded",
    "F98",
    "F98.stopped",
    "F98.unfinished",
    "G01",
    "G01.opponent",
    "G01.pieces",
    "G01.setup",
    "G03",
    "G03.doubles",
    "G03.nomove",
    "G04.black",
    "G05.listed",
    "G05.offered",
    "G05.pagehint",
    "G06",
    "G06.black",
    "G06.blocked",
    "G06.hit",
    "G06.noentry",
    "G06.ownpoint",
    "G06.white",
    "G06.wrongpoint",
    "G07",
    "G08.black",
    "G08.exact",
    "G08.overshoot",
    "G09.black",
    "G10",
    "G10.backgammon",
    "G10.early",
    "G10.gammon",
    "G10.nomove",
    "G12.pips",
    "G13",
    "G13.missingmove",
    "G13.stuckstate",
    "G14.board",
    "G14.indeterminate",
    "G14.throws",
    "G15",
    "G15.wintype",
    "G16.port",
    "G17",
    "G17.black",
    "G19",
    "G20",
    "G20.aidown",
    "G20.value",
    "G21",
    "G23.moved",
    "G23.nomove",
    "G24",
    "G24.again",
    "G24.before",
    "G24.cubeheld",
    "G24.ignored",
    "G24.lost",
    "G24.never",
    "G24.plays",
    "G24.value",
    "G25.afterroll",
    "G25.nomove",
    "G25.offered",
    "G25.skipped",
    "G25.stuckroll",
    "G26",
    "G27",
    "G27.counted",
    "G27.extra",
    "G27.nomove",
    "G28",
    "G28.games",
    "G28.turnover",
    "G30",
    "G30.cubeheld",
    "G30.easy",
    "G30.easylist",
    "G30.hard",
    "G30.hardlist",
    "G30.medium",
    "G30.mediumlist",
    "G30.passed",
    "G30.turn",
    "G31.cubemoved",
    "G31.dice",
    "G31.first",
    "G31.handback",
    "G31.won",
    "G32",
    "G32.pass",
    "G33",
    "G33.early",
    "G35",
    "G35.computer",
    "G36.dice",
    "G36.won",
    "G37",
    "G37.hit",
    "G37.hitmine",
    "G37.missinghit",
    "G38",
    "G38.board",
    "G38.moves",
    "G38.throws",
    "G39",
    "G39.cubeheld",
    "G39.turn",
    "G40",
    "G40.allinhome",
    "G40.arity",
    "G40.words",
    "G41",
    "G41.bothdice",
    "G43",
    "G44",
    "G44.smaller",
    "G45",
    "G45.white",
    "G46",
    "G46.black",
    "G47",
    "G47.bothdice",
    "G48",
    "G48.bar",
    "G48.bearoff",
    "G49",
    "G49.plies",
    "G50",
    "REQ-API/health.body",
    "REQ-API/health.status",
    "REQ-BIND/boot",
    "REQ-BIND/health",
    "REQ-DEBUG/debug.setState",
    "REQ-HINT/hint",
    "REQ-RENDER/bar",
    "REQ-RENDER/blank-board",
    "REQ-RENDER/die",
    "REQ-RENDER/die-reload",
    "REQ-RENDER/geometry-not-drawn",
    "REQ-RENDER/off-tray",
    "REQ-RENDER/point",
    "REQ-RESPONSIVE/aiturn",
    "REQ-RESPONSIVE/awkwardroll",
    "REQ-RESPONSIVE/bearingoff",
    "REQ-RESPONSIVE/moving",
    "REQ-RESPONSIVE/playing",
    "REQ-RESPONSIVE/startup",
    "REQ-STATE/state-empty",
    "REQ-STATE/state.bar",
    "REQ-STATE/state.canDouble",
    "REQ-STATE/state.cube",
    "REQ-STATE/state.dice",
    "REQ-STATE/state.difficulty",
    "REQ-STATE/state.doubleOfferedBy",
    "REQ-STATE/state.gamesPlayed",
    "REQ-STATE/state.legalMoves",
    "REQ-STATE/state.message",
    "REQ-STATE/state.off",
    "REQ-STATE/state.off.white",
    "REQ-STATE/state.phase",
    "REQ-STATE/state.points",
    "REQ-STATE/state.points.length",
    "REQ-STATE/state.pointsWon",
    "REQ-STATE/state.remainingDice",
    "REQ-STATE/state.score",
    "REQ-STATE/state.turn",
    "REQ-STATE/state.winType",
    "REQ-STATE/state.winner",
    "REQ-TESTID/bar",
    "REQ-TESTID/bar-element",
    "REQ-TESTID/bar.picture",
    "REQ-TESTID/die",
    "REQ-TESTID/dom",
    "REQ-TESTID/id.board",
    "REQ-TESTID/id.checkerLayer",
    "REQ-TESTID/id.cube",
    "REQ-TESTID/id.cubeOwner",
    "REQ-TESTID/id.cubeVal",
    "REQ-TESTID/id.dice",
    "REQ-TESTID/id.difficulty",
    "REQ-TESTID/id.doubleBtn",
    "REQ-TESTID/id.endTurnBtn",
    "REQ-TESTID/id.message",
    "REQ-TESTID/id.modalBody",
    "REQ-TESTID/id.modalBtns",
    "REQ-TESTID/id.modalOverlay",
    "REQ-TESTID/id.modalTitle",
    "REQ-TESTID/id.newGameBtn",
    "REQ-TESTID/id.pipBlack",
    "REQ-TESTID/id.pipWhite",
    "REQ-TESTID/id.playfield",
    "REQ-TESTID/id.pointHints",
    "REQ-TESTID/id.rollBtn",
    "REQ-TESTID/id.scoreBlack",
    "REQ-TESTID/id.scoreWhite",
    "REQ-TESTID/id.turnIndicator",
    "REQ-TESTID/id.undoBtn",
    "REQ-TESTID/off-tray",
    "REQ-TESTID/off-tray-element",
    "REQ-TESTID/off-tray.picture",
    "REQ-TESTID/point",
    "REQ-TESTID/point-column",
    "REQ-TESTID/point-element",
    "REQ-TESTID/point-text",
    "REQ-TESTID/point.picture",
    "REQ-TESTID/pregate",
    "REQ-TESTID/testid.board",
    "REQ-TESTID/testid.board.dup",
    "REQ-TESTID/testid.checkerLayer",
    "REQ-TESTID/testid.checkerLayer.dup",
    "REQ-TESTID/testid.cube",
    "REQ-TESTID/testid.cube.dup",
    "REQ-TESTID/testid.cubeOwner",
    "REQ-TESTID/testid.cubeOwner.dup",
    "REQ-TESTID/testid.cubeVal",
    "REQ-TESTID/testid.cubeVal.dup",
    "REQ-TESTID/testid.dice",
    "REQ-TESTID/testid.dice.dup",
    "REQ-TESTID/testid.difficulty",
    "REQ-TESTID/testid.difficulty.dup",
    "REQ-TESTID/testid.doubleBtn",
    "REQ-TESTID/testid.doubleBtn.dup",
    "REQ-TESTID/testid.endTurnBtn",
    "REQ-TESTID/testid.endTurnBtn.dup",
    "REQ-TESTID/testid.message",
    "REQ-TESTID/testid.message.dup",
    "REQ-TESTID/testid.modalBody",
    "REQ-TESTID/testid.modalBody.dup",
    "REQ-TESTID/testid.modalBtns",
    "REQ-TESTID/testid.modalBtns.dup",
    "REQ-TESTID/testid.modalOverlay",
    "REQ-TESTID/testid.modalOverlay.dup",
    "REQ-TESTID/testid.modalTitle",
    "REQ-TESTID/testid.modalTitle.dup",
    "REQ-TESTID/testid.newGameBtn",
    "REQ-TESTID/testid.newGameBtn.dup",
    "REQ-TESTID/testid.pipBlack",
    "REQ-TESTID/testid.pipBlack.dup",
    "REQ-TESTID/testid.pipWhite",
    "REQ-TESTID/testid.pipWhite.dup",
    "REQ-TESTID/testid.playfield",
    "REQ-TESTID/testid.playfield.dup",
    "REQ-TESTID/testid.pointHints",
    "REQ-TESTID/testid.pointHints.dup",
    "REQ-TESTID/testid.rollBtn",
    "REQ-TESTID/testid.rollBtn.dup",
    "REQ-TESTID/testid.scoreBlack",
    "REQ-TESTID/testid.scoreBlack.dup",
    "REQ-TESTID/testid.scoreWhite",
    "REQ-TESTID/testid.scoreWhite.dup",
    "REQ-TESTID/testid.turnIndicator",
    "REQ-TESTID/testid.turnIndicator.dup",
    "REQ-TESTID/testid.undoBtn",
    "REQ-TESTID/testid.undoBtn.dup",
})
# fmt: on


#: The generated gap list: keys with no planted row yet, one shared reason, and
#: a list that may only ever shrink.
GUARD = ShrinkOnlyList("told keys have a planted row", PINNED_GAPS, SHARED_REASON)


def verify(missing: set[str]) -> None:
    """Fail unless the still-missing told keys are exactly the pinned ones.

    Two vacuity alarms come first, because either makes the comparison
    meaningless: an empty population checks nothing, and a row speaking a key
    the feedback table does not carry means the two readers have drifted apart.
    Then ``ShrinkOnlyList`` reports every half in one exception: a still-missing
    key that is not pinned is a new check or aspect without a row (give it a
    row, never pin it), and a pinned key no longer missing gained its row or
    disappeared (delete exactly that key).
    """
    table = population()
    if not table:
        raise GuardError(
            "told keys have a planted row: the told-key population is empty, so "
            "this guard would pass vacuously — check grader/feedback.json"
        )
    outside = sorted(spoken_keys() - table)
    if outside:
        raise GuardError(
            "told keys have a planted row: catalogue row(s) speak key(s) the "
            "feedback table does not carry: " + ", ".join(outside)
        )
    GUARD.verify(missing)


def test_every_told_key_has_a_planted_row() -> None:
    """The told keys with no row must be exactly the pinned 611, and nothing new."""
    verify(currently_missing())


def test_guard_rejects_a_new_told_key_with_no_row() -> None:
    """Bite (a): a key that is still missing and not pinned must be given a row."""
    assert_bites(verify, set(PINNED_GAPS) | {"ZZZ-NEW-KEY"}, match="give each a row")


def test_guard_rejects_a_pinned_key_that_gained_a_row() -> None:
    """Bite (b): a pinned key that no longer misses must be deleted, not kept."""
    assert_bites(verify, set(PINNED_GAPS) - {"G44"}, match="gained a row")

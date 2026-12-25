"""C21 GUARD: every `[needs:]-only` step must be a pinned same-measure idiom.

A step that names the checks it waits on (`[needs: X]`) but carries no
`[aspect:]` of its own and is not a `[setup]` alarm falls to its check's
GENERAL line when it fails. That is only honest when the step measures the
same thing the named check measures. The C21 census gave every other
`[needs:]-only` step an `[aspect:]`; this guard locks that state.

The exemption key is (needs-set + message text), not the needs-set alone: a
message is normalised by stripping every `[needs: …]` marker and collapsing
whitespace, so a genuine duplicate of a pinned assertion lands on the same key
while a brand-new sentence on an already-pinned set does NOT. A step that adds
a new measurement to a known set therefore still fails, until someone gives it
its own `[aspect:]` or pins that exact set + message. Today 58 needs-sets, 108
(set, message) keys and 213 sites are pinned.

The scan is static, and honest about it: a marker built inside a `${…}`
interpolation is invisible here (only the literal text around it is read); the
removed interpolation leaves its static remnant in the message text, so such a
step stays `[needs:]-only` and is pinned by set + message below with the helper
that assembles it.
"""

from __future__ import annotations

import re
from pathlib import Path

from harness.adapters.challenge.constants import _GRADER_DIR

_NEEDS_RE = re.compile(r"\[needs: ([^\]]+)\]")
_ASPECT_RE = re.compile(r"\[aspect: ([a-z]+)\]")

# Where the graded suite keeps its messages: the same two trees test_player_stages
# reads for markers.
_SOURCE_DIRS = ("frontend", "backend")


def _interp_end(src: str, i: int) -> int:
    """Index just past the balanced `${ … }` that opens at src[i:i+2]."""
    depth, j, n = 1, i + 2, len(src)
    while j < n and depth:
        c = src[j]
        if c in "\"'`":
            j = _quoted_end(src, j)
            continue
        if c == "\\":
            j += 2
            continue
        depth += {"{": 1, "}": -1}.get(c, 0)
        j += 1
    return j


def _quoted_end(src: str, i: int) -> int:
    """Index just past the string literal that opens at src[i], escapes honoured."""
    quote, j, n = src[i], i + 1, len(src)
    while j < n and src[j] != quote:
        if src[j] == "\\":
            j += 2
        elif quote == "`" and src.startswith("${", j):
            j = _interp_end(src, j)
        else:
            j += 1
    return j + 1


def _strip_comments(src: str) -> str:
    """Blank `//` and `/* */` comments while PRESERVING newlines (line numbers stay exact)."""
    out, i, n = list(src), 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'`":
            i = _quoted_end(src, i)
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
        elif src.startswith("/*", i):
            j = src.find("*/", i)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def _literals(code: str):
    """Yield (offset, static text) for every quoted literal in comment-stripped code.

    A template literal's `${…}` interpolations are skipped, and only the text
    around them is kept: a marker built inside an interpolation is a variable or
    a conditional this scan cannot honestly see.
    """
    i, n = 0, len(code)
    while i < n:
        c = code[i]
        if c not in "\"'`":
            i += 1
            continue
        start, j, parts = i, i + 1, []
        while j < n:
            if code[j] == "\\":
                parts.append(code[j + 1 : j + 2])
                j += 2
            elif c == "`" and code.startswith("${", j):
                j = _interp_end(code, j)
            elif code[j] == c:
                break
            else:
                parts.append(code[j])
                j += 1
        yield start, "".join(parts)
        i = j + 1


def _needs_only_from_text(
    text: str, *, rel: str = "<text>"
) -> dict[tuple[frozenset[str], str], list[tuple[str, int]]]:
    """The needs-only steps in one source text, keyed by (set, message text) with sites.

    The message text is the literal with every `[needs: …]` marker stripped and
    whitespace collapsed to single spaces, so a duplicate assertion normalises
    to the same key while a new sentence does not. Pure apart from the `rel`
    label, so the guard can be exercised on planted text without a file on disk.
    """
    found: dict[tuple[frozenset[str], str], list[tuple[str, int]]] = {}
    code = _strip_comments(text)
    for start, literal in _literals(code):
        if "[needs:" not in literal:
            continue
        if _ASPECT_RE.search(literal) or "[setup]" in literal:
            continue
        tokens = frozenset(
            token
            for match in _NEEDS_RE.finditer(literal)
            for token in match.group(1).split()
        )
        if not tokens:
            continue
        message = " ".join(_NEEDS_RE.sub(" ", literal).split())
        found.setdefault((tokens, message), []).append(
            (rel, code.count("\n", 0, start) + 1)
        )
    return found


def needs_only_sets(
    grader_dir: Path | str | None = None,
) -> dict[tuple[frozenset[str], str], list[tuple[str, int]]]:
    """Every `[needs:]-only` step in the graded suite, keyed by (set, message text).

    `grader_dir` overrides the graded tree, so the guard can be pointed at a
    scratch copy (the bite proof) without touching the real suite.
    """
    root = Path(grader_dir) if grader_dir is not None else _GRADER_DIR
    found: dict[tuple[frozenset[str], str], list[tuple[str, int]]] = {}
    for directory in _SOURCE_DIRS:
        for path in sorted((root / directory).rglob("*.ts")):
            rel = path.relative_to(root).as_posix()
            sites = _needs_only_from_text(path.read_text(encoding="utf-8"), rel=rel)
            for key, key_sites in sites.items():
                found.setdefault(key, []).extend(key_sites)
    return found


def _fmt(key: frozenset[str]) -> str:
    return "{" + ", ".join(sorted(key)) + "}"


def _describe(entry: tuple[frozenset[str], str]) -> str:
    needs, message = entry
    return f"{_fmt(needs)} {message!r}"


# Each entry: needs-set -> (why the set is a same-measure idiom, the exact
# normalised sentences that may ride on it). A new sentence on a pinned set is
# NOT exempt — it must be judged and added here (or given its own [aspect:]).
PINNED: dict[frozenset[str], tuple[str, tuple[str, ...]]] = {
    # ── The board-visible idiom and its one-off same-measure waits ──
    frozenset({"P103"}): (
        "waits on P103 and reads the same drawn board's visibility it waits on (the shared open-the-page wait)",
        ("", "board never appeared at"),
    ),
    frozenset({"F03"}): (
        "a click that raised no move hint measures the same click-and-hint behaviour F03 judges",
        (
            "the last white checker on point 1 could not be picked up",
            "no piece on 5 to pick up",
            "no piece on 6 to pick up",
        ),
    ),
    frozenset({"F08"}): (
        "starting a Hard game after choosing Hard measures the difficulty change F08 judges",
        ("New Game did not start a Hard game",),
    ),
    frozenset({"F10"}): (
        "a white checker on the bar measures the barred-piece display F10 judges",
        ("",),
    ),
    frozenset({"F53"}): (
        "the win pop-up opening after the last bear-off is F53's own subject",
        ("",),
    ),
    frozenset({"F61"}): (
        "a Roll button that could not be clicked at the game's start is F61's autoroll finding",
        ("the Roll button could not be clicked at the start of a game",),
    ),
    frozenset({"F62"}): (
        "watchComputerTurn (core.spec.ts:1419) takes the marker as its turnNeeds parameter; F77 (:1501) passes the bare needs",
        ("", "the computer's pieces never moved on screen"),
    ),
    frozenset({"F64"}): (
        "a Fast Forward button that is not visible in a pure race measures what F64 judges",
        ("",),
    ),
    frozenset({"F66"}): (
        "the page stopped answering after Fast Forward measures F66's Pause/stop behaviour",
        ("the page stopped answering after Fast Forward was clicked",),
    ),
    frozenset({"F89"}): (
        "rollAndCheck (fixtures.ts:185) throws this with the ROLL_DEAD interceptor in the same message; the needs part is a helper fragment",
        (":",),
    ),
    frozenset({"F90"}): (
        "a pop-up left on screen after the take is what F90 judges",
        ("after the double was taken its pop-up stayed on screen",),
    ),
    frozenset({"F93"}): (
        "dice that never held still after the roll are F93's own settling fault",
        ("the dice never held still after the roll",),
    ),
    frozenset({"G06"}): (
        "a `needs` variable (:165) is interpolated beside [aspect: shutout]; the fragment alone is pinned",
        ("your server lists no way in for the checker on the bar —",),
    ),
    frozenset({"G06", "G40"}): (
        "a `needs` variable (:165) is interpolated beside [aspect: shutout]; the G40 wait rides the same step",
        ("",),
    ),
    frozenset({"G08"}): (
        "the lone bear-off move for a 5 is G08's own exact-distance subject",
        ("your server lists no way off the board —",),
    ),
    frozenset({"G08", "G40"}): (
        "the lone bear-off move for a 5 is G08's own exact-distance subject, waiting on the G40 contract check",
        ("your engine won't take —",),
    ),
    frozenset({"G10"}): (
        "a finished game's winner being white is G10's own win-class measurement",
        ("",),
    ),
    frozenset({"G11"}): (
        "canDouble on the player's seeded turn is G11's own subject",
        ("",),
    ),
    frozenset({"G12", "G20"}): (
        "who the server says owns a taken cube is G12's take decision and G20's cube state; F07 reads what the page shows",
        ("the server's cube owner after a taken double",),
    ),
    frozenset({"G13"}): (
        "the phase after a die is spent is G13's own turn-flow subject",
        ("",),
    ),
    frozenset({"G20", "G40"}): (
        "the computer's answer to a double is G20's own subject; G10 only reads what the passed game was worth, waiting on the G40 contract check",
        ("the computer's own decision is to pass the double, and the game goes on",),
    ),
    frozenset({"G22", "G40"}): (
        "the win chance at 350 against 2 pips is G22's own rising-chance measurement, waiting on the G40 contract check",
        (
            "[brief] at 1 pip against 350, your computer's win chance comes out , not over 0.90",
            "[brief] at 350 pips against 2, your computer's win chance comes out , not under 0.24",
        ),
    ),
    frozenset({"G24"}): (
        "waiting for the computer's double offer is the same doubles state G24's accept path measures",
        (
            "the computer's offer never came",
            "the computer's offer never showed, so nothing held the game",
        ),
    ),
    frozenset({"G31"}): (
        "who wins the opening, and the computer's opening turn coming back, are G31's own opening-roll subjects",
        (
            "the player did not win the opening 5-3",
            "the computer's opening turn never came back",
        ),
    ),
    frozenset({"G39"}): (
        "the difficulty aspect is chosen inside `${}` (`level`), so only needs is static; every branch carries its aspect",
        ("the computer played the when only the could be used, on",),
    ),
    frozenset({"G40"}): (
        "a reading check waits on G40 (the stage-1 contract check) so a wrong-shaped answer is told as the contract, never as broken behaviour",
        (
            "[brief]",
            "[brief] at 1 pip against 350 (win chance over 0.90), your computer offers on hard",
            "[brief] at 350 pips against 2 (win chance under 0.24), your computer takes the player's double on hard",
            "[brief] black 30 pips, white 61 with 4 off: at its own win chance of , your computer offers on easy",
            "[brief] black 30 pips, white 61 with 4 off: at its own win chance of , your computer on hard",
            "[brief] black 30 pips, white with off: at its own win chance of , your computer on hard",
            "[brief] on the setting,",
            "[brief] with both sides on 30 pips (win chance 0.5), your computer turns down the player's double on",
            "[brief] with both sides on 30 pips, your computer's win chance comes out , not 0.5",
            "after the hit the black checker is on the bar",
            "after the hit the move is reported as a hit",
            "after the hit the point white left is empty",
            "after the hit white is on that point",
            "on , with at , it answered to a double offered to it the first time and the second time",
            "on , with at , it answered to a double the first time and the second time",
            "on , with at , it chose the first time and the second time",
            "pip count for black on the starting position is 167",
            "pip count for white on the starting position is 167",
            "your cloneBoard shares point 10 with the board it copied",
            "your cloneBoard shares the black off count with the board it copied",
            "your cloneBoard shares the white bar count with the board it copied",
            "your computer's win chance goes down as black's pip lead grows",
            "your engine also offers —",
            "your engine lists the same position twice",
            "your engine offers a 6 from points for white",
            "your engine offers for white's 2 against the lone black checker on 6",
            "your engine offers for white's 3 with both landing points blocked",
            "your engine offers for white's 5 with checkers on 5 and 3",
            "your engine offers for white's 6 with checkers on 4 and 2",
            "your engine offers for white's 6",
            "your engine won't take —",
            "your engine's move list bears a checker off",
            "your engine's move list bears a checker off while white has a checker on the bar",
            "your move-chooser's moves are not legal",
        ),
    ),
    frozenset({"G51"}): (
        "G15's ask helper prepends this only on a refused bar entry (from === 0), the exact move G51 judges; the stop line it rides carries no aspect, so the marker stands alone",
        ("",),
    ),
    frozenset({"G52"}): (
        "G15's ask helper prepends this only on a refused bear-off (to === 25), the exact move G52 judges; the stop line it rides carries no aspect, so the marker stands alone",
        ("",),
    ),
    frozenset(
        {
            "E01",
            "E02",
            "E03",
            "E04",
            "E05",
            "E06",
            "E08",
            "E09",
            "E10",
            "G01",
            "G02",
            "G03",
            "G04",
            "G06",
            "G07",
            "G08",
            "G09",
            "G10",
            "G17",
            "G18",
            "G19",
            "G40",
            "G44",
            "G45",
            "G46",
            "G47",
            "G48",
            "G49",
            "G50",
        }
    ): (
        "G53's reference-corpus first-difference line waits on every engine check it subsumes",
        ("with , and , your engine's",),
    ),
    frozenset({"P501", "P601"}): (
        "a button that is not on screen measures what P501/P601 judge (buttons and info showing)",
        ("the difficulty control or New Game is covered or off screen",),
    ),
    frozenset({"REQ-HINT/hint"}): (
        "legal moves existing is the hint state the conformance hint check measures",
        ("", "clicking a movable piece showed no hints"),
    ),
    frozenset({"REQ-TESTID/point"}): (
        "a point column box found is what REQ-TESTID/point checks",
        ("",),
    ),
    # ── Two-fact idioms: the same screen read through two checks ──
    frozenset({"F07", "P103"}): (
        "a win pop-up after the computer passed the player's double: the P103 board wait plus the cube/win display F07 judges",
        (
            "",
            'the accept showed internal math: ""',
            'the decline showed internal math: ""',
        ),
    ),
    frozenset({"G12", "P103"}): (
        "the double offer's state with no internal math shown is the same doubles state G12 judges",
        ('the double offer showed internal math: ""',),
    ),
    frozenset({"F03", "F04"}): (
        "a bear-off hint that names neither 'off' nor its die is the hint wording F03/F04 own",
        ('no hint said "off" for the bear-off',),
    ),
    frozenset({"F03", "F45"}): (
        "picking up a piece and clicking its destination is the same pick-up/click pair",
        ("",),
    ),
    frozenset({"F45", "F47"}): (
        "the turn ending after a clicked move is what F47/F45 measure",
        ("",),
    ),
    frozenset({"F45", "F92"}): (
        "the move using up a die is what F92/F45 measure",
        ("the move did not use up a die",),
    ),
    frozenset({"F03", "REQ-HINT/hint"}): (
        "legal moves existing is the hint state F03 and the conformance hint check share",
        ("",),
    ),
    frozenset({"F04", "F75"}): (
        "a hint over point 10 for the 3 is what F04 (die) and F75 (every hint moves that piece) measure",
        ("no hint was drawn over point 10 for the 3",),
    ),
    frozenset({"F07", "G12"}): (
        "the cube at 2 with the computer after a take is what F07 and G12 measure",
        ("the computer's take did not leave the cube at 2 with it",),
    ),
    frozenset({"F39", "REQ-RENDER/die"}): (
        "two dice shown after a roll is what F39 and REQ-RENDER/die both count",
        ("", "no dice showed after the roll"),
    ),
    frozenset({"F61", "F89"}): (
        "rollAndCheck (fixtures.ts:181) throws this when Roll was not the player's to press: a helper fragment of F61's autoroll and F89's roll-press",
        ("Roll was not the player's to press: the game was at phase , to play",),
    ),
    frozenset({"F61", "REQ-RENDER/die"}): (
        "dice showing after the opening roll is F61's autoroll and REQ-RENDER/die's count",
        (
            "",
            "fewer than two dice after a roll",
            "fewer than two dice after rolling a double",
            "no dice showed after the roll",
        ),
    ),
    frozenset({"G11", "G35"}): (
        "canDouble on a seeded turn is what G11 and G35 both ask the server",
        ("",),
    ),
    frozenset({"G12", "G24"}): (
        "the computer's double offer arriving is the doubles state G12/G24 judge",
        ("",),
    ),
    frozenset({"REQ-RENDER/checker", "REQ-TESTID/checker"}): (
        "checkers read off the points is the drawn+tagged checker pair the same element carries",
        ("checkers never rendered at",),
    ),
    frozenset({"REQ-RENDER/off-tray", "REQ-TESTID/off-tray"}): (
        "an off-tray element on the board is exactly that render/tag pair",
        ("no part of the off tray clear of the hints to click",),
    ),
    frozenset({"REQ-RENDER/point", "REQ-TESTID/point"}): (
        "24 points to read is the render/tag pair every board read waits on (gameReady fixture)",
        (
            "",
            "board geometry never drew: no point renders a visible triangle within 5000ms ( pieces showing)",
            "points never rendered at",
        ),
    ),
    frozenset({"REQ-TESTID/checker", "REQ-TESTID/point"}): (
        "the column box holding both tags is the same tagged point/checker element",
        ("",),
    ),
    frozenset({"REQ-TESTID/testid.pipBlack", "REQ-TESTID/testid.pipWhite"}): (
        "the two pip tags holding a bare number are what those conformance keys check",
        ("did not hold a bare number",),
    ),
    # ── Whole-board idioms: one drawn board read through three or more checks ──
    frozenset({"F49", "G12", "P103"}): (
        "no way to take the double after the reload: board (P103), offer words (F49) and doubles state (G12) on one screen",
        (
            "no way to pass the double after the reload",
            "no way to take the double after the reload",
        ),
    ),
    frozenset({"F03", "F60", "REQ-HINT/hint"}): (
        "a hint after a column click is the hint state F03/F60 and the conformance hint check share",
        ("",),
    ),
    frozenset({"F03", "F59", "F60", "REQ-HINT/hint"}): (
        "a hint after a later roll is what F59's own pickup step measures; F03 and F60 pick up on the opening",
        ("",),
    ),
    frozenset({"F92", "G23", "F47"}): (
        "the played-out turn finishing and staying put is what F92, F47 and G23 measure",
        (
            "the 3-1 played through the server did not finish the turn",
            "the roll played through the server did not finish the turn",
        ),
    ),
    frozenset({"F03", "REQ-TESTID/checker", "REQ-TESTID/point"}): (
        "the tagged column box is what those tags and F03's click need",
        ("",),
    ),
    frozenset({"F39", "REQ-RENDER/die", "REQ-TESTID/die"}): (
        "the 3-5 roll showing two dice is F39 and the die render/tag pair",
        ("the 3-5 roll did not show two dice",),
    ),
    frozenset({"E03", "F03", "F04", "G08"}): (
        "an off-hint for the exact-distance bear-off is E03/G08's move plus F03/F04's hint",
        ("no hint bore the piece on the 6-point off with the 6",),
    ),
    frozenset({"E03", "F03", "F60", "G08", "REQ-HINT/hint"}): (
        "the same bear-off hint state through a column click: E03/G08's move, F03/F60's click and the hint tag",
        ("",),
    ),
}


def _pinned_keys() -> set[tuple[frozenset[str], str]]:
    return {
        (needs, sentence)
        for needs, (_reason, sentences) in PINNED.items()
        for sentence in sentences
    }


def _reason_for(entry: tuple[frozenset[str], str]) -> str:
    needs, _message = entry
    reason, _sentences = PINNED[needs]
    return reason


def test_every_needs_only_step_is_pinned() -> None:
    flagged = needs_only_sets()
    unpinned = sorted(
        set(flagged) - _pinned_keys(),
        key=lambda key: (sorted(key[0]), key[1], flagged[key]),
    )
    assert not unpinned, (
        f"{len(unpinned)} [needs:]-only step(s) carry no [aspect:] and no "
        "[setup], and are not pinned as a same-measure idiom (set + message):\n"
        + "\n".join(
            f"  {_describe(key)} at "
            + ", ".join(f"{rel}:{line}" for rel, line in flagged[key][:3])
            + " — give the step its own [aspect:], or pin this exact set + "
            "message in PINNED with its reason"
            for key in unpinned
        )
    )


def test_pinned_dict_has_no_stale_entries() -> None:
    flagged = needs_only_sets()
    stale = sorted(
        _pinned_keys() - set(flagged),
        key=lambda key: (sorted(key[0]), key[1]),
    )
    assert not stale, (
        "PINNED names [needs:]-only steps the grader no longer carries — shrink it:\n"
        + "\n".join(f"  {_describe(key)} — {_reason_for(key)}" for key in stale)
    )


def test_the_scanner_reads_markers_honestly() -> None:
    # The bite proof: a needs-only literal is flagged with its (set, message)
    # key, an aspect or [setup] beside it is honoured, several [needs:] in one
    # message union, and a marker built inside a `${…}` is NOT silently
    # credited with an aspect (its static remnant "[aspect: ]" stays in the
    # message text and the step stays needs-only).
    flagged = _needs_only_from_text(
        'expect(a, "[needs: F01] alone");\n'
        'expect(a, "[aspect: x] [needs: F01] judged");\n'
        'expect(a, "[setup] [needs: F28] an alarm");\n'
        "expect(a, `[aspect: ${name}] [needs: F02] invisible aspect`);\n"
        'expect(a, "[needs: F01] and [needs: G12] twice");\n'
        "// a comment: [needs: X99] is not a message"
    )
    assert set(flagged) == {
        (frozenset({"F01"}), "alone"),
        (frozenset({"F01", "G12"}), "and twice"),
        (frozenset({"F02"}), "[aspect: ] invisible aspect"),
    }
    assert flagged[(frozenset({"F01"}), "alone")] == [("<text>", 1)]
    assert flagged[(frozenset({"F02"}), "[aspect: ] invisible aspect")] == [
        ("<text>", 4)
    ]


if __name__ == "__main__":
    dump = needs_only_sets()
    for key in sorted(dump, key=lambda k: (len(k[0]), sorted(k[0]), k[1])):
        sites = dump[key]
        print(f"{_describe(key):70} {len(sites):4}x  {sites[0][0]}:{sites[0][1]}")

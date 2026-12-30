"""PLAYER ORDER: the model hears only the earliest failing stage's problems.

Every check the grader can report must have a stage — which stage it is in
decides whether the model hears about it (harness/adapters/challenge/stages.py).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.constants import _GRADER_DIR, _PACK
from harness.adapters.challenge.feedback import (
    gate_tokens_in_suite,
    load_feedback_overrides_from_failures,
)
from harness.adapters.challenge.stages import (
    UnstagedCheckError,
    load_stages,
    player_view,
    stage_of,
)

STAGES = load_stages(_GRADER_DIR / "checks.json")


def _infra(check: str) -> bool:
    return ChallengeRunner._is_harness_infra_check(check)


def test_every_gate_token_in_the_suite_has_a_stage() -> None:
    for token in sorted(gate_tokens_in_suite(_GRADER_DIR)):
        stage_of(f"[{token}] x", STAGES)


def _is_step(aspect: str) -> bool:
    """A step many checks take on the way, with one line for all of them."""
    return f"STEP.{aspect}" in load_feedback_overrides_from_failures(_PACK.dir)


def _beside_a_step(code: str, mark: re.Match[str]) -> bool:
    """Whether a `[needs:]` rides the same message as a step's `[aspect:]`."""
    line = code[code.rfind("\n", 0, mark.start()) + 1 : mark.start()]
    named = re.findall(r"\[aspect: ([a-z]+)\]", line)
    return bool(named) and _is_step(named[-1])


def test_every_complaint_key_and_every_drawn_or_tagged_element_has_a_stage() -> None:
    keys = list(json.loads((_GRADER_DIR / "feedback.json").read_text())["gates"])
    for label in ("point", "checker", "bar", "off-tray", "die"):
        keys += [f"REQ-RENDER/{label}", f"REQ-TESTID/{label}"]
    keys += ["REQ-TESTID/testid.anything", "REQ-STATE/state.anything"]
    for key in keys:
        if key.startswith("STEP."):
            continue  # a step's line is told at the stage of the check that met it
        # An aspect line (`G01.pieces`) belongs to its gate: same stage.
        check = key if key.startswith("REQ-") else f"[{key.split('.', 1)[0]}] x"
        stage_of(check, STAGES)


def test_the_most_specific_key_wins() -> None:
    assert stage_of("conformance:REQ-TESTID/die — dice tagged", STAGES).number == 7
    assert stage_of("conformance:REQ-TESTID/testid.board — tagged", STAGES).number == 1


def test_an_undeclared_check_is_refused_not_guessed() -> None:
    with pytest.raises(UnstagedCheckError):
        stage_of("[Z99] nothing", STAGES)


def test_only_the_earliest_failing_stage_is_told() -> None:
    problems = [
        {"check": "[G08] REQ-BEAROFF — bear-off"},  # stage 16
        {"check": "[G01] REQ-INIT — initial position"},  # stage 6
        {"check": "[F69] REQ-PIPUI — the pip elements hold just the number"},  # stage 6
        {"check": "[G14] REQ-AISTRENGTH — hard beats easy"},  # stage 12
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert view.stage is not None and view.stage.number == 6
    assert [p["check"][:5] for p in view.visible] == ["[G01]", "[F69]"]
    assert len(view.withheld) == 2


def test_the_board_as_it_opens_is_told_before_anything_played() -> None:
    # the operator, 2026-10-28: run 1793189038 round 3 told "the computer never made
    # its move" beside "pieces still run into each other" when the window
    # changes. The opening look, layout and resize come first, alone.
    view = player_view(
        [
            {
                "check": "[F88] REQ-OPENING — the computer plays when it wins the opening"
            },
            {"check": "[F69] REQ-PIPUI — the pip elements hold just the number"},
        ],
        STAGES,
        is_infra=_infra,
    )
    assert view.stage is not None and view.stage.number == 6
    assert [p["check"][:5] for p in view.visible] == ["[F69]"]


def test_a_stage_is_told_in_the_order_a_player_meets_it() -> None:
    # the operator, 2026-10-28: app loads → board → pieces → buttons → resizing. The
    # grader reports conformance, then backend, then frontend; the model must
    # read the stage's own order instead (WO-LI-GRADER-ORIENTATION).
    view = player_view(
        [
            {"check": "[F69] REQ-PIPUI — the pip elements hold just the number"},
            {"check": "[G01] REQ-INIT — initial position"},
            {"check": "[F91] REQ-RENDER — no pieces before the pieces layer"},
        ],
        STAGES,
        is_infra=_infra,
    )
    assert [p["check"][:5] for p in view.visible] == [
        "[F91]",
        "[G01]",
        "[F69]",
    ]


def test_the_first_look_is_told_big_picture_first() -> None:
    # the operator, 2026-11-11, on a build with its board centred, its buttons stacked
    # underneath, faint triangles and pieces already drawn: "the board and the
    # buttons aren't positioned correctly, i expect to see the board on the left
    # and the buttons on the right" — and nothing about the triangles or the
    # pieces. Placement is told alone; the board's drawing, the buttons' details
    # and the pieces each wait for the stage before them to be clean (a button
    # 4 px shorter than the rest is not told over points squeezed into a corner).
    # The retired layout checks (F35/F36/F30/F38) were replaced by live checks
    # at the same staged moments: buttons, pieces, first roll, first hint.
    told = [
        {"check": "[F03] REQ-HINT — clicking a piece shows its moves"},
        {
            "check": "[F61] REQ-OPENING — the opening roll shows both dice and the winner plays them"
        },
        {"check": "[F69] REQ-PIPUI — the pip elements hold just the number"},
        {"check": "[F91] REQ-RENDER — no pieces before the pieces layer"},
        {"check": "[F08] REQ-TESTID — difficulty selector"},
    ]
    order = []
    while told:
        view = player_view(told, STAGES, is_infra=_infra)
        assert view.stage is not None
        order.append([p["check"][:5] for p in view.visible])
        shown = {p["check"] for p in view.visible}
        told = [p for p in told if p["check"] not in shown]
    assert order == [
        ["[F08]"],
        ["[F91]", "[F69]"],
        ["[F61]"],
        ["[F03]"],
    ]


def test_a_clean_stage_unlocks_the_next_failing_one_skipping_clean_stages() -> None:
    view = player_view(
        [{"check": "[G10] REQ-WINCLASS — x"}, {"check": "[G14] x"}],
        STAGES,
        is_infra=_infra,
    )
    assert view.stage is not None and view.stage.number == 12


def test_runner_deaths_are_never_staged_or_told() -> None:
    view = player_view(
        [{"check": "backend:runner backend/gates-13-16.test.ts"}],
        STAGES,
        is_infra=_infra,
    )
    assert view.stage is None and view.visible == [] and view.withheld == []


def test_a_check_the_grader_never_reached_is_told_to_no_one() -> None:
    # Run 1790183923, attempt 4: POST /api/new returned 500, the pre-gate
    # skipped everything after it, and 30 skipped checks each became a specific
    # complaint ("their automation can't find the board"). Nobody observed any
    # of them; only the check that actually failed may be told.
    skipped = "never evaluated — an earlier step failed and skipped it"
    problems = [
        {
            "check": "conformance:REQ-TESTID/testid.board",
            "expected": "this check is evaluated",
            "observed": skipped,
        },
        {
            "check": "conformance:REQ-RENDER/checker",
            "expected": "this check is evaluated",
            "observed": skipped,
        },
        {
            "check": "conformance:REQ-TESTID/dom — page DOM exposes the required testids",
            "observed": "HTTP 500 from POST /api/new",
        },
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert [p["check"].split(" ")[0] for p in view.visible] == [
        "conformance:REQ-TESTID/dom"
    ]
    assert sorted(view.unevaluated) == [
        "conformance:REQ-RENDER/checker",
        "conformance:REQ-TESTID/testid.board",
    ]
    assert view.withheld == []
    only_skipped = player_view(problems[:2], STAGES, is_infra=_infra)
    assert (
        only_skipped.stage is None
        and only_skipped.visible == []
        and len(only_skipped.unevaluated) == 2
    )


def test_the_report_runners_own_death_is_never_staged_or_told() -> None:
    # grader/report.mjs publishes `runner:exception` when it throws (gradable
    # false). Unrecognised, it reached stage_of, which raises for an unstaged
    # check and aborts the campaign.
    view = player_view(
        [{"check": "runner:exception", "observed": "TypeError"}],
        STAGES,
        is_infra=_infra,
    )
    assert view.stage is None and view.visible == [] and view.withheld == []


# ── A CHECK THAT CANNOT GET STARTED IS NOT TOLD (the operator, 2026-09-24) ──


def _doubles(observed: str) -> dict[str, str]:
    return {
        "check": "[F33] REQ-DOUBLES — a double lets the player make four moves",
        "observed": observed,
    }


def test_a_stuck_check_is_not_told_when_the_check_for_that_step_failed_too() -> None:
    # FIX-2 mutation M27, no hints anywhere: the doubles gate told "I rolled a
    # double and could only make two moves" to a player who could make none.
    problems = [
        _doubles(
            "Error: move 1: no hint appeared [aspect: nomove] [needs: REQ-HINT/hint F03]"
        ),
        {
            "check": "[F03] REQ-HINT — clicking a piece shows its moves",
            "observed": "Error: Could not reveal hints",
        },
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert [p["check"][:5] for p in view.visible] == ["[F03]"]
    assert [c[:5] for c in view.unevaluated] == ["[F33]"]


def test_a_stuck_check_is_told_when_the_step_failed_only_in_its_own_situation() -> None:
    # Hints vanish only on a double: every ordinary-roll check passes, so the
    # double's own line is what the player saw — hiding it would skip stage 6.
    view = player_view(
        [_doubles("Error: move 1: no hint appeared [aspect: nomove] [needs: F92]")],
        STAGES,
        is_infra=_infra,
    )
    assert view.stage is not None and view.stage.number == 11
    assert [p["check"][:5] for p in view.visible] == [
        "[F33]"
    ] and view.unevaluated == []
    label, _ = ChallengeRunner._told_label(view.visible[0], pass_kind="first")
    assert label == ChallengeRunner._feedback_overrides()["F33.nomove"]["first"]


def test_a_stuck_check_is_told_when_the_check_it_needs_was_never_evaluated() -> None:
    # The needed check never ran, so no player complaint stands in for this one:
    # withholding both would tell nobody (WO-AUDIT-A class g, S4).
    problems = [
        _doubles("Error: move 1: no hint appeared [aspect: nomove] [needs: F03]"),
        {
            "check": "[F03] REQ-HINT — clicking a piece shows its moves",
            "observed": "never evaluated — an earlier step failed and skipped it",
        },
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert [p["check"][:5] for p in view.visible] == ["[F33]"]
    assert [c[:5] for c in view.unevaluated] == ["[F03]"]


def test_a_chain_of_stuck_checks_is_told_as_the_one_step_that_failed() -> None:
    problems = [
        _doubles("move 1: no checker to pick up [aspect: nomove] [needs: F03]"),
        {
            "check": "[F03] REQ-HINT — clicking a piece shows its moves",
            "observed": "[needs: REQ-HINT/hint]",
        },
        {
            "check": "conformance:REQ-HINT/hint — selecting a movable checker shows move hints",
            "observed": "none",
        },
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert [p["check"].split(" ")[0] for p in view.visible] == [
        "conformance:REQ-HINT/hint"
    ]
    assert sorted(c[:5] for c in view.unevaluated) == ["[F03]", "[F33]"]


def test_moves_after_the_first_are_the_doubles_checks_own_finding() -> None:
    # The player has made moves, so how many is the complaint. Moving a piece is
    # an earlier step than using the dice (the operator, 2026-10-28), so while F45 fails
    # the doubles line waits behind it; on its own it is told.
    problems = [
        _doubles("move 3: no hint appeared [aspect: two]"),
        {"check": "[F45] REQ-HINT — x", "observed": "x"},
    ]
    view = player_view(problems, STAGES, is_infra=_infra)
    assert [p["check"][:5] for p in view.visible] == ["[F45]"]
    assert [c[:5] for c in view.withheld] == ["[F33]"]
    alone = player_view(problems[:1], STAGES, is_infra=_infra)
    assert [p["check"][:5] for p in alone.visible] == ["[F33]"]
    label, _ = ChallengeRunner._told_label(
        _doubles("move 3: no hint appeared [aspect: two]"), pass_kind="first"
    )
    assert label.startswith("I rolled a double and could only make two moves.")


# ── Every marker in the graded suite resolves ────────────────────────────────
#
# Markers live in assertion messages, so nothing checks them at run time: an
# aspect with no line silently falls back to the gate's general line, and a
# needs marker naming a later stage, a check that does not exist, or a cycle
# would hide a fault the player meets. These read the graded sources the way
# gate_tokens_in_suite does and refuse all of those.

_TITLE = re.compile(r"\b(?:test|it)\(\s*[\"'`]\[([A-Z]+[0-9]*)\]")
_MARKER = re.compile(r"\[(aspect|needs): ([^\]]+)\]")
# A marker in a shared helper sits in no test: each is listed with the gates
# whose tests call the helper, so it is checked for each of them.
_LAYOUT = ("F37",)  # layout.spec.ts openAt / drawnBoard
# fixtures.ts waits for the drawn game on every open and reload of every
# frontend gate.
_FRONTEND = tuple(
    sorted(
        {
            m.group(1)
            for path in (_GRADER_DIR / "frontend").glob("*.spec.ts")
            for m in re.finditer(
                r"\b(?:test|it)\(\s*[\"'`]\[([A-Z]+[0-9]*)\]",
                path.read_text(encoding="utf-8"),
            )
        }
    )
)
_STATIC_TESTIDS = (
    "scoreWhite",
    "scoreBlack",
    "difficulty",
    "newGameBtn",
    "board",
    "playfield",
    "checkerLayer",
    "pointHints",
    "turnIndicator",
    "pipWhite",
    "pipBlack",
    "cube",
    "cubeVal",
    "cubeOwner",
    "dice",
    "rollBtn",
    "doubleBtn",
    "undoBtn",
    "endTurnBtn",
    "message",
    "modalOverlay",
    "modalTitle",
    "modalBody",
    "modalBtns",
)
_HELPER_MARKERS = {
    # playOwnFinishedTurn (core.spec.ts): a 3-1 played through the server that does
    # not finish the turn waits on the move and turn-end checks (2026-11-20). Its
    # users: the computer's-turn watcher (F62, F77) and F55.
    # playOutTheRoll / playRolledTurn (core.spec.ts): the player's roll played out
    # through the server, for checks that need the finished turn to stay theirs
    # (2026-11-21): F64's "after your moves", F67's race before the offer.
    ("frontend/core.spec.ts", "[needs: F92 G23 F47]"): (
        "F55",
        "F62",
        "F64",
        "F67",
        "F77",
    ),
    # playParkedCubeTurn (server-path-integrity.test.ts): a computer turn run with
    # the cube parked in the player's hands, told as the cube when the computer
    # doubles anyway and the turn goes unplayed (2026-11-21). Its users: G30, G39.
    ("backend/server-path-integrity.test.ts", "[aspect: cubeheld]"): ("G30", "G39"),
    ("backend/server-path-integrity.test.ts", "[needs: G25 G40]"): ("G30", "G39"),
    # offerRaces (server-path-integrity.test.ts): the races inside the build's own
    # offer window. None within reach is no fault of its own: a grader alarm (2026-12-27).
    ("backend/server-path-integrity.test.ts", "[needs: G12 G22 G40]"): ("G24", "G35"),
    # choose (gates-14-30.test.ts): a chooser that throws waits on G38, the
    # check that asks it a turn with no move (2026-11-16).
    ("backend/gates-14-30.test.ts", "[needs: G38 G40]"): ("G14",),
    ("backend/gates-14-30.test.ts", "[needs: G40]"): ("G14",),
    ("backend/gates-14-30.test.ts", "[aspect: throws]"): ("G14",),
    ("backend/gates-14-30.test.ts", "[aspect: engine]"): ("G14",),
    # rollAndCheck (fixtures.ts): a press of Roll that made no roll waits on F89.
    ("frontend/fixtures.ts", "[needs: F89]"): (
        "F03",
        "F04",
        "F05",
        "F10",
        "F24",
        "F33",
        "F39",
        "F45",
        "F47",
        "F48",
        "F58",
        "F60",
        "F61",
        "F63",
        "F75",
        "F84",
    ),
    # rollAndCheck (fixtures.ts): Roll greyed out because the game was past the
    # player's roll (the opening played itself) waits on F61's autoroll and F89.
    # F61 itself asserts autoroll before it ever presses Roll, so it is not here.
    ("frontend/fixtures.ts", "[needs: F61 F89]"): (
        "F03",
        "F04",
        "F05",
        "F10",
        "F24",
        "F33",
        "F39",
        "F45",
        "F47",
        "F48",
        "F58",
        "F60",
        "F63",
        "F75",
        "F84",
    ),
    # bearOffTheLastPiece: the player's own last bear-off, shared by the end-of-game checks.
    ("frontend/core.spec.ts", "[needs: F03]"): ("F51", "F53"),
    ("frontend/core.spec.ts", "[needs: F04]"): ("F51", "F53"),
    ("frontend/doubles.spec.ts", "[needs: REQ-RENDER/die F61]"): (
        "F39",
    ),  # rollThroughThePage
    ("frontend/doubles.spec.ts", "[needs: F61]"): ("F39",),  # rollThroughThePage
    ("frontend/core.spec.ts", "[needs: F61]"): (
        "F03",
        "F04",
        "F45",
        "F60",
        "F63",
    ),  # clickOpeningRoll
    (
        "frontend/fixtures.ts",
        "[needs: REQ-RENDER/point REQ-TESTID/point]",
    ): _FRONTEND,
    ("frontend/fixtures.ts", "[needs: REQ-RENDER/point]"): _FRONTEND,
    ("frontend/layout.spec.ts", "[needs: P103]"): _LAYOUT,
    ("frontend/layout.spec.ts", "[needs: REQ-RENDER/point]"): _LAYOUT,
    ("frontend/layout.spec.ts", "[needs: REQ-RENDER/point REQ-TESTID/point]"): _LAYOUT,
    # Every spec's shared open-the-page helper waits on the board check: with no
    # board, the checks that read it defer to it (run 1790452916; F01's, P103's since 12-17).
    **{
        (f"frontend/{spec}", "[needs: P103]"): tuple(
            sorted(
                {
                    m.group(1)
                    for m in _TITLE.finditer(
                        (_GRADER_DIR / "frontend" / spec).read_text(encoding="utf-8")
                    )
                }
                - {"P103"}
            )
        )
        for spec in (
            "core.spec.ts",
            "edges.spec.ts",
            "doubles.spec.ts",
        )
    },
    # pregate.ts flags a duplicated data-testid with an [aspect: dup] marker on
    # the same REQ-TESTID/testid.<tag> id; each tag owns the dup line.
    ("conformance/pregate.ts", "[aspect: dup]"): tuple(
        f"REQ-TESTID/testid.{t}" for t in _STATIC_TESTIDS
    ),
    # countedElement (conformance/pregate.ts): a part drawn as one picture (a
    # canvas) with zero tagged elements is the team's untagged finding, carried
    # by the REQ-TESTID/{point,bar,off-tray} gates.
    ("conformance/pregate.ts", "[aspect: picture]"): (
        "REQ-TESTID/point",
        "REQ-TESTID/bar",
        "REQ-TESTID/off-tray",
    ),
    # A die appended beside the dice container is caught on REQ-TESTID/die: the
    # nesting marker sits in that gate's own add() emit (pregate.ts, after the
    # reload-survival block).
    ("conformance/pregate.ts", "[aspect: nested]"): ("REQ-TESTID/die",),
    # takesItBack: a listed move played through the server and undone.
    ("backend/server-move-kinds.test.ts", "[aspect: undo]"): ("G51", "G52"),
    # entryOf / bearOffOf: the move they look for has to be on the engine's list.
    ("backend/server-move-kinds.test.ts", "[needs: G06]"): ("G51",),
    ("backend/server-move-kinds.test.ts", "[needs: G08]"): ("G52",),
}


def _string_end(src: str, i: int) -> int:
    quote, j, n = src[i], i + 1, len(src)
    while j < n and src[j] != quote:
        if src[j] == "\\":
            j += 2
            continue
        if quote == "`" and src.startswith("${", j):
            depth, j = 1, j + 2
            while j < n and depth:
                depth += {"{": 1, "}": -1}.get(src[j], 0)
                j += 1
            continue
        j += 1
    return j + 1


def _blank_comments(src: str) -> str:
    out, i, n = list(src), 0, len(src)
    while i < n:
        if src[i] in "\"'`":
            i = _string_end(src, i)
        elif src.startswith("//", i) or src.startswith("/*", i):
            end = src.find("\n", i) if src[i + 1] == "/" else src.find("*/", i) + 2
            end = n if end < 0 else end
            out[i:end] = " " * (end - i)
            i = end
        else:
            i += 1
    return "".join(out)


def _call_end(code: str, open_paren: int) -> int:
    depth, i = 0, open_paren
    while i < len(code):
        if code[i] in "\"'`":
            i = _string_end(code, i)
            continue
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[i], 0)
        if depth == 0:
            return i + 1
        i += 1
    raise AssertionError(f"unbalanced test call at offset {open_paren}")


def _suite_markers(
    grader_dir: Path | str | None = None,
) -> list[tuple[str, str, str, str]]:
    """(file, owning gate token, marker kind, marker value) across the graded suite.

    `grader_dir` overrides the graded tree, so the guard can be exercised on a
    scratch copy (the bite proof) without touching the real suite.
    """
    root = Path(grader_dir) if grader_dir is not None else _GRADER_DIR
    found = []
    for directory in ("backend", "frontend", "conformance"):
        for path in sorted((root / directory).rglob("*.ts")):
            code = _blank_comments(path.read_text(encoding="utf-8"))
            spans = [
                (m.group(1), m.start(), _call_end(code, code.index("(", m.start())))
                for m in _TITLE.finditer(code)
            ]
            rel = path.relative_to(root).as_posix()
            for mark in _MARKER.finditer(code):
                owners = [
                    token for token, start, end in spans if start <= mark.start() < end
                ]
                gates = owners[-1:] or _HELPER_MARKERS.get((rel, mark.group(0)))
                if not gates and mark.group(1) == "aspect" and _is_step(mark.group(2)):
                    continue  # a helper's step: one line for every check that takes it
                if (
                    not gates
                    and mark.group(1) == "needs"
                    and _beside_a_step(code, mark)
                ):
                    continue
                assert gates, (
                    f"{rel}: {mark.group(0)} sits in no gate's test — list it in _HELPER_MARKERS"
                )
                # A `[setup]` step's needs (stages.py is_setup) are read apart:
                # the step is never told, so the stage order below does not bind it.
                line_start = code.rfind("\n", 0, mark.start()) + 1
                line_end = code.find("\n", mark.start())
                kind = mark.group(1)
                if kind == "needs" and "[setup]" in code[line_start:line_end]:
                    kind = "setupneeds"
                found.extend((rel, gate, kind, mark.group(2)) for gate in gates)
    return found


def test_every_aspect_marker_has_its_gates_first_and_repeat_lines() -> None:
    lines = load_feedback_overrides_from_failures(_PACK.dir)
    aspects = {
        f"{owner}.{value}"
        for _, owner, kind, value in _suite_markers()
        if kind == "aspect"
    }
    assert (
        "F33.nomove" in aspects and "G03.plainmoves" in aspects
    )  # the scan sees the suite
    assert (
        sorted(a for a in aspects if a not in lines and not _is_step(a.split(".")[-1]))
        == []
    )
    # The runtime reads an aspect name as letters only (feedback.py _ASPECT_RE): a
    # name with a hyphen or digit is not seen, and the player is told the gate's
    # general line instead (run 1791314511: "someundrawn-left" told "the triangles
    # point outward").
    unreadable = sorted(
        {
            v
            for _, _, kind, v in _suite_markers()
            if kind == "aspect" and not re.fullmatch(r"[a-z]+", v)
        }
    )
    assert unreadable == []


def _message_after(code: str, at: int) -> str:
    """The rest of the string literal a marker sits in: the failure's own words."""
    start = max(code.rfind(q, 0, at) for q in "\"'`")
    quote = code[start]
    out, i, n = [], at, len(code)
    while i < n and code[i] != quote:
        if code[i] == "\\":
            out.append(code[i + 1 : i + 2])
            i += 2
            continue
        if quote == "`" and code.startswith("${", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if code[i] in "\"'`":
                    i = _string_end(code, i)
                    continue
                depth += {"{": 1, "}": -1}.get(code[i], 0)
                i += 1
            out.append("{…}")
            continue
        out.append(code[i])
        i += 1
    words = re.sub(r"\[(?:needs|brief|setup)[^\]]*\]", "", "".join(out))
    return re.sub(r"\s+", " ", words).strip(" :,.")


def _branch_messages(
    grader_dir: Path | str | None = None,
) -> dict[str, set[str]]:
    """gate.aspect → the distinct failure messages its asserts carry.

    `grader_dir` overrides the graded tree, so the guard can be exercised on a
    scratch copy (the bite proof) without touching the real suite.
    """
    root = Path(grader_dir) if grader_dir is not None else _GRADER_DIR
    found: dict[str, set[str]] = {}
    for directory in ("backend", "frontend", "conformance"):
        for path in sorted((root / directory).rglob("*.ts")):
            code = _blank_comments(path.read_text(encoding="utf-8"))
            spans = [
                (m.group(1), m.start(), _call_end(code, code.index("(", m.start())))
                for m in _TITLE.finditer(code)
            ]
            rel = path.relative_to(root).as_posix()
            for mark in _MARKER.finditer(code):
                if mark.group(1) != "aspect":
                    continue
                owners = [t for t, start, end in spans if start <= mark.start() < end]
                gates = owners[-1:] or _HELPER_MARKERS.get((rel, mark.group(0))) or ()
                words = _message_after(code, mark.end())
                if not words:
                    continue
                for gate in gates:
                    found.setdefault(f"{gate}.{mark.group(2)}", set()).add(words)
    return found


# Keys whose failures carry different messages and whose one line was judged true for
# every one of them. Anything else with more than one failure message needs its own
# aspect per failure, or a line that quotes {measured}.
_ONE_LINE_FITS_EVERY_BRANCH: dict[str, str] = {
    "F04.label": "both failures are hints that name no die; the line says the suggestions don't tell which die",
    "F07.owner": "the page is judged against the server's cube on purpose (run 1795107958): wrong either way, "
    "the cube on screen does not show the computer owning it",
    "F07.value": "the same: wrong either way, the cube on screen does not read 2",
    "F47.endsitself": "both failures are the turn ending on its own — it ended, or left the move phase — and the line names the turn ending before End Turn",
    "F49.answer": "the line names both answers, Accept (or Take) and Decline (or Pass)",
    "F61.dice": "a tied opening roll is an opening roll; the line says fewer than two dice stayed",
    "F66.running": "both are the running Fast Forward button never reading Pause",
    "F97.dice": "both failures are a screen showing other than two dice; the line says a different number of dice",
    "G33.early": "both are the computer doubling on its first turn from the even start",
}


def test_a_key_shared_by_different_failures_has_a_line_true_for_each() -> None:
    # One aspect is one told line. When a check's failures share an aspect, the line
    # must be true for every one of them, or it points the model at the wrong fault.
    # Run 1795650041 L3 (2026-11-25): F50's "took" and "passed" failures shared
    # [aspect: shown]; a build whose computer PASSED (its "AI declined your double."
    # overwritten by the win message) was told three rounds running that "nothing on
    # screen told me whether the computer took it", and kept working on the take.
    lines = load_feedback_overrides_from_failures(_PACK.dir)
    shared = {
        key: msgs
        for key, msgs in _branch_messages().items()
        if len(msgs) > 1
        and "{measured}" not in (lines.get(key) or {}).get("first", "")
        and key not in _ONE_LINE_FITS_EVERY_BRANCH
        # A step's line says what each place saw (tests/test_step_lines.py).
        and not (key not in lines and _is_step(key.split(".")[-1]))
    }
    assert shared == {}, "\n".join(
        f"{key}: {sorted(msgs)}" for key, msgs in sorted(shared.items())
    )


def test_the_shared_key_guard_flags_a_planted_two_message_aspect(tmp_path) -> None:
    # The bite proof: one aspect ("shared") carries two different failure
    # messages on a check with no line at all, so the guard's own filter must
    # name F990.shared. F990 is synthetic: no line, no one-line-fits exemption.
    (tmp_path / "frontend").mkdir(parents=True)
    (tmp_path / "frontend" / "planted.spec.ts").write_text(
        'test("[F990] REQ-X — a planted check", () => {\n'
        '  expect(a, "[aspect: shared] the piece moved").toBe(b);\n'
        '  expect(c, "[aspect: shared] the dice changed").toBe(d);\n'
        "});\n"
    )
    lines = load_feedback_overrides_from_failures(_PACK.dir)
    messages = _branch_messages(tmp_path)
    assert messages["F990.shared"] == {"the piece moved", "the dice changed"}
    shared = {
        key: msgs
        for key, msgs in messages.items()
        if len(msgs) > 1
        and "{measured}" not in (lines.get(key) or {}).get("first", "")
        and key not in _ONE_LINE_FITS_EVERY_BRANCH
    }
    assert list(shared) == ["F990.shared"]


# ── C21: every told failure point must carry its own claim ───────────────────
#
# A failure point is a place a check can fail and produce a message the model
# hears: an `expect(...)` / `expect.poll(...)` / `throw new Error(...)` in a test
# block, the same inside a shared helper reached through a call site, or a
# conformance pre-gate `add(...)` emit. A point that carries no marker of its own
# — no `[aspect: …]`, no `[setup]`, no `[needs: …]`-only, no interceptor marker
# (`ROLL DEAD`, `BOARD RESTLESS`, `SETUP REFUSED`, the HTTP form, `NO ANSWER`,
# `CLICK MISSED`, the boot form `SERVER NOT UP`) — is told its check's general
# line. This guard refuses any such point unless its check is allowlisted below,
# with the reason its general line is true for every unmarked point on that
# check. The reasons come from the WO-C21-CENSUS verdict-`a` records (one per
# point, condensed here per check): general-line-is-true points only — never a
# verdict-`b` (misleading) or `c` (interceptor) point.

_ALLOWLIST: dict[str, str] = {
    "E03": "the only failure is refusing the exact-distance bear-off the general line names",
    "E05": "the only failure is an offered move not starting on the bar, verbatim the general line",
    "E08": "a duplicate end position is the general line's own fault",
    "E09": "the copy-changes-the-original aliasing fault is exactly the general line",
    "F05": "with no moves the game showing nothing is the general line exactly",
    "F08": "the difficulty changed on the control but the game didn't is the general line exactly",
    "F12": "nothing announcing the win is byte-for-byte the general line",
    "F16": "the turn not surviving the reload is the general line exactly",
    "F17": "the score not coming back as it was is the general line exactly",
    "F18": "the dice not coming back as rolled is the general line exactly",
    "F19": "hard not surviving the reload is the general line exactly",
    "F20": "the cube resetting after a refresh is the general line exactly",
    "F21": "the remaining dice not surviving the reload is the general line exactly",
    "F23": "starting a fresh game by reloading the page is the general line's subject",
    "F33": "four UI moves leaving the dice unspent is the general line exactly",
    "F51": "the pop-up's 'Match score' line is the general line exactly",
    "F54": "the control no longer showing Hard after reload is the general line exactly",
    "F58": "the non-top stack piece moving to 11 is the same fact the general line reports",
    "F59": "the arriving piece landing at the edge is the same edge placement the general line describes",
    "F67": "the Fast Forward button carrying on is the general line's last bullet exactly",
    "F85": "a tied opening freezing with Roll doing nothing is the general line exactly",
    "F90": "accepting leaving the game frozen is the general line exactly",
    "F91": "pieces drawn before the board-only stage is the general line exactly",
    "F92": "pressing Roll letting the player roll again is the general line exactly",
    "F95": "clicking the off tray not bearing the piece off is the general line exactly",
    "G02": "a side's pip count missing 167 is exactly the general line",
    "G03": "a double not giving four moves is exactly the general line",
    "G04": "offering the blocked move is exactly 'a point held by two or more is closed'",
    "G05": "the game letting the player play the 3 is the general line exactly",
    "G07": "each of the four hit clauses is present and true in the general line",
    "G08": "the nearer-checker overshoot failure is the general line word for word",
    "G09": "bearing off while a checker is outside home is the general line exactly",
    "G11": "the player's-turn double being refused is the general line exactly",
    "G12": "each win-probability threshold is the general line's own number (several are dead reference checks)",
    "G13": "turn-flow and die-spending deviations are covered by the general line",
    "G14": "an illegal move returned by the chooser, or a die spent outside the roll, is the general line's fault",
    "G15": "a stuck or failing game is the general line's 'stops partway — stuck, or failing'",
    "G16": "each unmarked point is a state-shape assertion whose message fills the general line's {measured} slot, so the team hears its own measurement",
    "G17": "the only legal move being the one offered means 'no hit on offer' is exactly the line",
    "G18": "which checkers can move six, and onto-board-only, are the general line's clauses",
    "G19": "bearing off while a checker is on the bar is the general line exactly",
    "G21": "accepting the double and changing the cube after a roll is the general line exactly",
    "G22": "the win probability not rising as the computer pulls ahead is the general line exactly",
    "G23": "wrong points, bar, or borne-off counts are each named in the general line",
    "G25": "the turn not coming back to white is the general line exactly",
    "F100": "the half-played turn going on by itself is the general line exactly",
    "F102": "its {seen} slot names what is wrong with the pop-up: its order, its boxes or its place",
    "F103": "its {seen} slot names each number and what is wrong with it: its height, its place or its contrast",
    "F99": "its one told step, whose {seen} slot names the buttons and the moment each was lit",
    "G26": "a new game not starting with the cube at one in the middle is the general line exactly",
    "G29": "a 404 or empty page is the general line's 'no page at all'",
    "G35": "the seeded turn not doubling is the general line exactly",
    "G36": "rolling again and getting a new roll is literally the general line",
    "G37": "the board or bar not coming back exactly is the general line",
    "G39": "the {measured} pip slot is filled from this very message, so the team hears its own measurement",
    "G42": "every failure point is a same-question-twice divergence the general line states exactly",
    "G43": "every failure point is a server-turn divergence the general line states exactly",
    "G51": "no way in listed, the entry refused or played wrong, or its number not used: the general line states all of it",
    "G52": "no way off listed, a bear-off refused or played wrong, or its number not used: the general line states all of it",
    "REQ-API/health.body": "fires only on a JSON parse throw, which the general line names exactly",
    "REQ-API/health.body.status": "fires only when the body status is not 'ok', which the general line names",
    "REQ-API/health.status": "fires only when a response was obtained but status is not 200, which the general line names",
    "REQ-BIND/boot": "boot failure is exactly 'server never started', and bootObserved carries no interceptor",
    "REQ-BIND/health": "a bare fetch throws only on a network failure, exactly 'can't reach it at all'",
    "REQ-DEBUG/debug.roll": "fires only when the roll succeeds but the dice mismatch, which the general line names",
    "REQ-DEBUG/debug.same": "fires only when a queued roll leaves another state than the same random one, and the line's {measured} slot gives the dice, the field and both values",
    "REQ-RENDER/${label}": "each label's drawn-count fault is named by its own matching line",
    "REQ-STATE/state.${key}": "each of the field templates is true for the missing-field fault",
    "REQ-STATE/state.canDouble": "fires only when present but not boolean, which the general line covers",
    "REQ-STATE/state.lastRoll": "each unmarked point is a lastRoll shape assertion whose message fills the general line's {measured} slot, so the team hears its own measurement",
    "REQ-STATE/state.legalMoves": "fires only when present but not an array, which the general line covers",
    "REQ-STATE/state.afterRoll": "fires only when a normal roll leaves the wrong phase or numbers, and the line's {measured} slot gives both",
    "REQ-STATE/state.off.white": "fires only when the echoed off count is not 7, exactly the general line",
    "REQ-STATE/state.pip": "fires only when pip is present but malformed, which the general line covers",
    "REQ-STATE/state.points.length": "the wrong-length or wrong-shape fault is named by the general line directly",
    "REQ-TESTID/${label}": "the drawn-but-untagged fault is the general line exactly",
    "REQ-TESTID/dom": "fires only on a Playwright or DOM error, which {measured} carries",
    "REQ-TESTID/id.${id}": "each of the id templates is true for the missing-id fault",
    "REQ-TESTID/point-column": "the overlap fault is named by the general line exactly",
    "REQ-TESTID/bar-element": "the mismatch fault is named by the general line exactly (runs on past, or covers board that isn't the bar)",
    "REQ-TESTID/off-tray-element": "the mismatch fault is named by the general line exactly (runs on past, or covers board that isn't the off tray)",
    "REQ-TESTID/point-element": "the mismatch fault is named by the general line exactly (runs on past its tagged element, or takes in board that belongs to another point)",
    "REQ-TESTID/point-text": "text written on a point is the general line's own wording, filled by {measured}",
    "REQ-TESTID/pregate": "fires only on an outer browser-launch error: a [setup] alarm to the operator, never told",
    "REQ-TESTID/testid.${testId}": "each of the tag templates is true for the missing-tag fault",
}


def _strip_comments(src: str) -> str:
    """Blank `//` and `/* */` comments while PRESERVING newlines (line numbers stay exact)."""
    out, i, n = list(src), 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'`":
            i = _string_end(src, i)
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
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


def _brace_end(code: str, i: int) -> int:
    depth, n = 0, len(code)
    while i < n:
        c = code[i]
        if c in "\"'`":
            i = _string_end(code, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced brace")


def _test_spans(code: str) -> list[tuple[str, int, int]]:
    spans = []
    for m in _TITLE.finditer(code):
        op = code.index("(", m.start())
        end = _call_end(code, op)
        spans.append((m.group(1), m.start(), end))
    return spans


def _helper_spans(code: str) -> list[tuple[str, int, int]]:
    """Named helper functions (function/const-arrow) and their body spans."""
    spans = []
    for m in re.finditer(
        r"\b(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", code
    ):
        name = m.group(1)
        op = code.index("(", m.end(1))
        cp = _call_end(code, op)
        j = cp
        while j < len(code) and code[j] != "{":
            j += 1
        if j < len(code):
            spans.append((name, m.start(), _brace_end(code, j)))
    for m in re.finditer(
        r"\bconst\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?\(", code
    ):
        name = m.group(1)
        op = code.index("(", m.end(1))
        cp = _call_end(code, op)
        j = cp
        while j < len(code) and code[j] not in "=>;":
            j += 1
        if j < len(code) and code[j : j + 2] == "=>":
            k = j + 2
            while k < len(code) and code[k].isspace():
                k += 1
            if k < len(code) and code[k] == "{":
                spans.append((name, m.start(), _brace_end(code, k)))
    return spans


_INTERCEPTOR = re.compile(
    r"\b(SETUP_REFUSED|ROLL_DEAD|CLICK_MISSED|NO_ANSWER|SERVER_NOT_UP|BOARD_RESTLESS)\b"
)
_HTTP_FORM = re.compile(r"failed\s*\(\$\{|answered HTTP \$\{")
_MARK = re.compile(r"\[(?:aspect|needs|setup|brief)")


def _marker_consts(code: str) -> dict[str, str]:
    """`const NAME = <marker-carrying rhs>` — the one-hop literal resolution."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\bconst\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=", code):
        name = m.group(1)
        i = m.end()
        depth, j = 0, i
        while j < len(code):
            c = code[j]
            if c in "\"'`":
                j = _string_end(code, j)
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth < 0:
                    break
            elif c == ";" and depth == 0:
                break
            j += 1
        rhs = code[i:j]
        if _MARK.search(rhs) or _INTERCEPTOR.search(rhs):
            out[name] = rhs
    return out


def _resolve(args: str, consts: dict[str, str]) -> str:
    for name, lit in consts.items():
        args = re.sub(rf"\b{re.escape(name)}\b", lambda m, lit=lit: lit, args)
    return args


_FAILURE_RE = re.compile(
    r"\bexpect\s*\.\s*poll\s*\(|\bexpect\s*\(|\bthrow\s+new\s+Error\s*\("
)


def _compliant(text: str) -> bool:
    if re.search(r"\[aspect:", text):
        return True
    if "[setup]" in text:
        return True
    if re.search(r"\[needs:", text):
        return True
    if _INTERCEPTOR.search(text):
        return True
    if _HTTP_FORM.search(text):
        return True
    return "ASPECT_OF[" in text  # the dynamic aspect map in layout.spec.ts (F38)


def _line_of(code: str, off: int) -> int:
    return code.count("\n", 0, off) + 1


def _is_probe(code: str, call_end: int) -> bool:
    """An expect whose promise is `.then(...)`-handled is a probe, not a told failure."""
    tail = code[call_end : call_end + 250]
    semi = tail.find(";")
    if semi >= 0:
        tail = tail[:semi]
    return ".then(" in tail


def _swallow_try_spans(code: str) -> list[tuple[int, int]]:
    """`try { ... }` blocks followed by a `catch` (which swallows or wraps the expect)."""
    spans = []
    for m in re.finditer(r"\btry\s*\{", code):
        ob = code.index("{", m.start())
        end = _brace_end(code, ob)
        j = end
        while j < len(code) and code[j].isspace():
            j += 1
        if code[j : j + 5] == "catch":
            spans.append((ob, end))
    return spans


def _catch_spans(code: str) -> list[tuple[int, int]]:
    spans = []
    for m in re.finditer(r"\bcatch\s*(?:\([^)]*\))?\s*\{", code):
        ob = code.index("{", m.start())
        spans.append((ob, _brace_end(code, ob)))
    return spans


def _scan_ts(
    code: str, rel: str
) -> tuple[list[tuple[str, int, str]], list[tuple[str, int, str, str]]]:
    """(direct unmarked points, helper-callsite unmarked points) for one graded .ts file.

    Returns points as (check, line, args-text) tuples; the caller decides
    compliance via _compliant against the helper closure.
    """
    consts = _marker_consts(code)
    tests = _test_spans(code)
    helpers = _helper_spans(code)
    trys = _swallow_try_spans(code)
    catches = _catch_spans(code)
    helper_names = [n for n, _, _ in helpers]

    fps = []
    for m in _FAILURE_RE.finditer(code):
        op = code.index("(", m.start())
        end = _call_end(code, op)
        is_throw = code[m.start() : m.start() + 6] == "throw "
        fps.append((m.start(), end, is_throw))

    def _in(off: int, spans: list[tuple[int, int]]) -> bool:
        return any(s <= off < e for s, e in spans)

    def _enclosing(off: int) -> tuple[str | None, str | None]:
        tok = None
        for t, s, e in tests:
            if s <= off < e:
                tok = t
        hname = None
        for n, s, e in helpers:
            if s <= off < e:
                hname = n
        return tok, hname

    helper_msgs: dict[str, set[str]] = {}
    helper_calls: dict[str, set[str]] = {}
    direct: list[tuple[str, int, str]] = []
    for s, e, is_throw in fps:
        tok, hname = _enclosing(s)
        args = code[code.index("(", s) + 1 : e - 1]
        args = _resolve(args, consts)
        if is_throw and _in(s, catches):
            continue  # a rethrow: it wraps the original error, whose marker survives
        if not is_throw and (_in(s, trys) or _is_probe(code, e)):
            continue  # a probe or a swallowed expect is not a told failure
        if tok:
            direct.append((tok, _line_of(code, s), args))
        elif hname:
            helper_msgs.setdefault(hname, set()).add(args)

    for n, s, e in helpers:
        body = code[s:e]
        for h2 in helper_names:
            if h2 != n and re.search(rf"\b{re.escape(h2)}\s*\(", body):
                helper_calls.setdefault(n, set()).add(h2)

    closure: dict[str, set[str]] = {}
    changed = True
    while changed:
        changed = False
        for n in helper_names:
            cur = set(helper_msgs.get(n, set()))
            for c in helper_calls.get(n, ()):
                cur |= closure.get(c, set())
            if cur != closure.get(n, set()):
                closure[n] = cur
                changed = True

    callsites: list[tuple[str, int, str, str]] = []
    for tok, s, e in tests:
        body = code[s:e]
        for n in helper_names:
            if not closure.get(n):
                continue
            for cm in re.finditer(rf"\b{re.escape(n)}\s*\(", body):
                off = s + cm.start()
                if _in(off, trys):
                    continue  # a caught call tells nothing, like a caught expect
                op = body.index("(", cm.end() - 1)
                end = _call_end(body, op)
                callargs = _resolve(body[op + 1 : end - 1], consts)
                callsites.append((tok, _line_of(code, off), n, callargs))
    return direct, callsites, closure


def _scan_conformance(code: str) -> list[tuple[str, int, str]]:
    """(check-id, line, args) for every `add(...)` emit-site in pregate.ts."""
    consts: dict[str, str] = {}
    for m in re.finditer(r"\bconst\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*([`\"'])", code):
        consts[m.group(1)] = code[m.start(2) : _string_end(code, m.start(2))]
    out = []
    for m in re.finditer(r"(?<![.\w])add\s*\(", code):
        op = code.index("(", m.start())
        end = _call_end(code, op)
        args = code[op + 1 : end - 1]
        first = args
        depth, i = 0, 0
        while i < len(first):
            c = first[i]
            if c in "\"'`":
                i = _string_end(first, i)
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == "," and depth == 0:
                break
            i += 1
        firstarg = first[:i].strip()
        m2 = re.fullmatch(r"([A-Za-z_$][A-Za-z0-9_$]*)", firstarg)
        if m2 and m2.group(1) in consts:
            firstarg = consts[m2.group(1)]
        check = firstarg
        if check[:1] in ('"', "`", "'"):
            check = check[1:-1]
        check = check.split("\u2014", 1)[0].strip()
        out.append((check, _line_of(code, m.start()), args))
    return out


def _conformance_compliant(args: str) -> bool:
    if _compliant(args):
        return True
    if "never evaluated" in args:  # withheld by stages.py, never told the general line
        return True
    return (
        "errorLine(error)" in args and "REQ-DEBUG/" in args
    )  # HTTP-form / NO ANSWER interceptor


def _unmarked_failure_points(
    grader_dir: Path | str | None = None,
) -> list[tuple[str, str]]:
    """(check, "rel:line") for every unmarked failure point across the graded suite.

    `grader_dir` overrides the graded tree, so the guard can be exercised on a
    scratch copy (the bite proof) without touching the real suite.
    """
    root = Path(grader_dir) if grader_dir is not None else _GRADER_DIR
    unmarked: list[tuple[str, str]] = []
    for directory in ("backend", "frontend"):
        for path in sorted((root / directory).rglob("*.ts")):
            rel = path.relative_to(root).as_posix()
            code = _strip_comments(path.read_text(encoding="utf-8"))
            direct, callsites, closure = _scan_ts(code, rel)
            for tok, line, args in direct:
                if not _compliant(args):
                    unmarked.append((tok, f"{rel}:{line}"))
            for tok, line, hname, callargs in callsites:
                msgs = closure.get(hname, set())
                if (not _compliant(callargs)) and not any(_compliant(m) for m in msgs):
                    unmarked.append((tok, f"{rel}:{line}"))
    pregate = _strip_comments(
        (root / "conformance" / "pregate.ts").read_text(encoding="utf-8")
    )
    for check, line, args in _scan_conformance(pregate):
        if not _conformance_compliant(args):
            unmarked.append((check, f"conformance/pregate.ts:{line}"))
    return unmarked


def test_every_told_failure_point_says_what_failed() -> None:
    # A failure point that carries no marker of its own is told its check's
    # general line. Every such point must be one the general line is TRUE for —
    # allowlisted above with its reason — because a point the general line
    # mis-tells has to get its own [aspect: ...] instead. This guard refuses any
    # unmarked point whose check is not allowlisted, so a future failure point
    # added with a message that says nothing cannot silently inherit a line that
    # does not describe it.
    unmarked = _unmarked_failure_points()
    missing = sorted(
        f"{check} {loc}" for check, loc in unmarked if check not in _ALLOWLIST
    )
    assert missing == [], (
        f"{len(missing)} unmarked failure point(s) inherit their check's general "
        f"line with no claim of their own — mark them, or allowlist the check:\n"
        + "\n".join(missing)
    )


def test_the_failure_point_guard_flags_a_planted_unmarked_point(tmp_path) -> None:
    # The bite proof: a guard nobody has watched fail is not a guard (C15). The
    # planted check is F990 — synthetic, so no allowlist row can excuse it — and
    # its expect carries no marker at all, so the scan must name it.
    (tmp_path / "frontend").mkdir(parents=True)
    (tmp_path / "backend").mkdir(parents=True)
    (tmp_path / "conformance").mkdir(parents=True)
    (tmp_path / "conformance" / "pregate.ts").write_text("")
    (tmp_path / "frontend" / "planted.spec.ts").write_text(
        'test("[F990] REQ-X — a planted check", () => {\n  expect(a).toBe(b);\n});\n'
    )
    unmarked = _unmarked_failure_points(tmp_path)
    missing = sorted(
        f"{check} {loc}" for check, loc in unmarked if check not in _ALLOWLIST
    )
    assert missing == ["F990 frontend/planted.spec.ts:2"]


# No exclusive needs pairs remain: F30/F29's boardcolours-vs-blend cycle was
# retired with the layout checks (2026-12-17).
_EXCLUSIVE_NEEDS: frozenset[tuple[str, str]] = frozenset()


def _known_tokens() -> set[str]:
    """Tokens a check can be told by: a base line, or any aspect line of the gate."""
    lines = load_feedback_overrides_from_failures(_PACK.dir)
    return set(lines) | {
        key.split(".", 1)[0]
        for key in lines
        if re.fullmatch(r"[A-Z]+[0-9]*\.[a-z]+", key)
    }


def _needs_violations(
    markers: list[tuple[str, str, str, str]], known: set[str], stages: list
) -> list[str]:
    """The needs-marker violations the C16 guard refuses (empty = clean).

    A needed check must be one the player can hear: withholding a stuck check is
    only honest when the check it names has a complaint line of its own, is no
    later than its owner's stage (a setup step excepted), is not the owner
    itself, and closes no needs cycle. `markers` is `_suite_markers()` (a scratch
    tree's, for the bite proof), `known` the loaded complaint keys, `stages` the
    loaded STAGES.
    """
    violations: list[str] = []
    graph: dict[str, set[str]] = {}
    for rel, owner, kind, value in markers:
        if kind not in ("needs", "setupneeds"):
            continue
        own_stage = stage_of(f"[{owner}] x", stages).number
        for ident in value.split():
            if ident == owner:
                violations.append(f"{rel}: {owner} needs itself")
                continue
            if ident not in known:
                violations.append(
                    f"{rel}: {owner} needs {ident}, which has no complaint line"
                )
                continue
            needed = stage_of(
                ident if ident.startswith("REQ-") else f"[{ident}] x", stages
            ).number
            # A setup step is never told: when its owner fails, the owner is told
            # at its own moment, so a conformance check at the first moment may
            # wait on a gameplay check (G35's played turn waits on G11).
            if kind != "setupneeds" and needed > own_stage:
                violations.append(
                    f"{rel}: {owner} (stage {own_stage}) needs {ident} (stage {needed})"
                )
                continue
            if (owner, ident) in _EXCLUSIVE_NEEDS:
                continue
            graph.setdefault(owner, set()).add(ident)
    if not graph:
        violations.append("no needs markers found — the scan is not reading the suite")
        return violations

    def visit(node: str, path: tuple[str, ...]) -> None:
        if node in path:
            violations.append(f"needs cycle: {' -> '.join(path + (node,))}")
            return
        for nxt in graph.get(node, ()):
            visit(nxt, path + (node,))

    for start in graph:
        visit(start, ())
    return violations


def test_a_needed_check_exists_in_the_same_or_an_earlier_stage_and_never_in_a_cycle() -> (
    None
):
    # A needed check must be one the player can hear: withholding a stuck check
    # is only honest when the check it names has a complaint line of its own.
    known = _known_tokens()
    violations = _needs_violations(_suite_markers(), known, STAGES)
    assert violations == [], "\n".join(violations)


def test_the_needs_guard_flags_a_planted_self_need(tmp_path) -> None:
    # The bite proof: F33 needs itself, so withholding it would hide a fault the
    # player met behind a check that can never be clean. The real suite has no
    # self-need; this scratch tree does.
    (tmp_path / "frontend").mkdir(parents=True)
    (tmp_path / "frontend" / "planted.spec.ts").write_text(
        'test("[F33] REQ-DOUBLES — a double", () => {\n'
        '  expect(a, "[needs: F33] its own gate").toBe(b);\n'
        "});\n"
    )
    known = _known_tokens()
    violations = _needs_violations(_suite_markers(tmp_path), known, STAGES)
    assert any("F33 needs itself" in v for v in violations), violations


def test_a_new_complaint_from_a_check_already_told_is_a_first_sighting() -> None:
    # Run 1790345941: the off tray told "The off tray isn't showing", then — the
    # model drew the tray over the points — "The off tray is STILL drawn over some
    # of the points.", a complaint the player had never made. Repeats are per
    # complaint (check + aspect), not per check.
    check = "[P203] REQ-SHOWS — the off tray shows and stands out"
    told_before = {
        ChallengeRunner._complaint_id(
            {"check": check, "observed": "expected the off tray to be drawn"}
        )
    }
    record = {
        "check": check,
        "observed": "[aspect: covered] the off tray is drawn over points",
    }
    message = ChallengeRunner._build_feedback_prompt(
        problems=[record], repeat_complaints=told_before
    )
    lines = ChallengeRunner._feedback_overrides()["P203.covered"]
    first = ChallengeRunner._fill_measured(lines["first"], record["observed"])
    repeat = ChallengeRunner._fill_measured(lines["repeat"], record["observed"])
    assert first in message and repeat not in message
    again = ChallengeRunner._build_feedback_prompt(
        problems=[record],
        repeat_complaints=told_before | {ChallengeRunner._complaint_id(record)},
    )
    assert repeat in again


def test_every_needs_marker_in_one_message_counts() -> None:
    # Fourteen assertions write two markers; the runtime once read only the first.
    from harness.adapters.challenge.stages import needs_of

    assert needs_of(
        {"observed": "[needs: F01] [needs: G12] no way to take the double"}
    ) == ("F01", "G12")
    assert needs_of({"observed": "[aspect: shown] [needs: F01 G25] x"}) == (
        "F01",
        "G25",
    )
    assert needs_of({"observed": "nothing needed"}) == ()

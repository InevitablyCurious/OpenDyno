"""A line says what the check saw, in a player's words.

The operator, 2026-12-01, on the controls placement check (then F35.controls, now
P503.side) "Some of the buttons and game info aren't on the right of the board, like I
asked.": "if the buttons on the right are wrong we should either tell them what is
missing (more work on the grader side) or reference the build spec". And on the
triangles check (then F30.short, now P304), told three rounds running while the model
crept from 38% to 50% of the way: say where the triangles reach now. The check puts what
it saw in a `[seen: …]` marker (grader/frontend/player-words.ts, or a piece's own judge),
the line says it through `{seen|fallback}`. The retired layout and triangle respec files
(respec/F35.md, respec/F30.md) are gone: the P checks hand back no excerpt.
"""

import re
from pathlib import Path

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.feedback import load_feedback_overrides_from_failures

REPO = Path(__file__).resolve().parents[1]
PROMPTS = REPO / "task" / "backgammon" / "prompts"
GRADER = REPO / "grader"
CONTROLS = "[P503] REQ-RIGHT — the buttons are on the board's right"
TRIANGLES = "[P304] REQ-TRIANGLE — each point is a triangle with its wide end on the board's edge"
TWO_OFF = (
    "Error: [aspect: side] [seen: the difficulty setting and the New Game button] "
    "at 1280×800 not right of the board (it ends at x=1037): difficulty, newGameBtn\n\n"
    "expect(received).toEqual(expected)"
)
REACH = (
    "the ones along the top reach only about a quarter of the way down the board and the ones "
    "along the bottom about a quarter of the way up, so about half of the board's height is "
    "empty across the middle"
)
SHORT = (
    f"Error: [aspect: short] [brief] [seen: {REACH}] triangles standing out less than half way "
    "in from the rim on points: 13, 14, 15\n\nexpect(received).toEqual(expected)"
)


def test_the_line_names_the_parts_the_check_found() -> None:
    told = [{"check": CONTROLS, "observed": TWO_OFF}]
    prompt = ChallengeRunner._build_feedback_prompt(problems=told)
    assert (
        "I find the difficulty setting and the New Game button somewhere else on the page"
        in prompt
    )
    assert "{seen" not in prompt and "[seen:" not in prompt
    assert "like I asked" not in prompt


def test_the_repeat_says_how_far_the_triangles_reach() -> None:
    line = ChallengeRunner._fill_seen(
        "The triangles still stop well short of the middle: {seen|more than half the "
        "board's height is empty across the middle}. I expect …",
        SHORT,
    )
    assert (
        line
        == f"The triangles still stop well short of the middle: {REACH}. I expect …"
    )


def test_an_unmeasured_slot_says_its_own_fallback() -> None:
    unmeasured = (
        "Error: [aspect: short] [brief] triangles standing out less than half way"
    )
    line = ChallengeRunner._fill_seen(
        "Short: {seen|more than half the board's height is empty}.", unmeasured
    )
    assert line == "Short: more than half the board's height is empty."


def test_the_layout_check_hands_back_no_brief_and_says_what_it_saw() -> None:
    # The retired layout respec (respec/F35.md) is gone: P503 hands nothing back,
    # and the seen words ride the line itself instead.
    for observed in (
        TWO_OFF,
        "Error: [aspect: side] at 1280×800 the difficulty box is left of the board",
    ):
        respec = ChallengeRunner._respec_for(
            [{"check": CONTROLS, "observed": observed}]
        )
        assert respec == []
    repeat = (
        "Still not everything is on the right of the board: I find {seen|some of them} "
        "somewhere else on the page."
    )
    assert (
        ChallengeRunner._fill_seen(repeat, TWO_OFF)
        == "Still not everything is on the right of the board: I find the difficulty "
        "setting and the New Game button somewhere else on the page."
    )
    # Without a seen marker the line says its own fallback words.
    assert (
        ChallengeRunner._fill_seen(
            repeat,
            "Error: [aspect: side] at 1280×800 the difficulty box is left of the board",
        )
        == "Still not everything is on the right of the board: I find some of them "
        "somewhere else on the page."
    )


def test_short_triangles_say_what_the_check_saw() -> None:
    observed = (
        "Error: [aspect: outwardtop] [seen: the wide ends are on the inside] "
        "the top row's points are widest toward the middle\n\n"
        "expect(received).toEqual(expected)"
    )
    # P304 hands back no respec (respec/F30.md is gone); the seen words ride the
    # repeat line instead.
    assert (
        ChallengeRunner._respec_for([{"check": TRIANGLES, "observed": observed}]) == []
    )
    repeat = (
        "The triangles in the top row still point up toward the edge: "
        "{seen|the wide end is on the inside}. I expect each one's wide end at the top "
        "edge and its tip pointing down toward the middle."
    )
    assert (
        ChallengeRunner._fill_seen(repeat, observed)
        == "The triangles in the top row still point up toward the edge: the wide ends "
        "are on the inside. I expect each one's wide end at the top edge and its tip "
        "pointing down toward the middle."
    )
    # Without a seen marker the line says its own fallback words.
    assert (
        ChallengeRunner._fill_seen(
            repeat,
            "Error: [aspect: outwardtop] the top row's points are widest toward the middle",
        )
        == "The triangles in the top row still point up toward the edge: the wide end "
        "is on the inside. I expect each one's wide end at the top edge and its tip "
        "pointing down toward the middle."
    )


def test_pieces_drawn_early_hand_back_the_brief() -> None:
    told = [
        {
            "check": "[F91] REQ-RENDER — no pieces before the pieces layer",
            "observed": "Error: [brief] at layer 1 30 pieces are drawn on the board: expected 30 to be 0",
        }
    ]
    respec = ChallengeRunner._respec_for(told)
    assert (
        len(respec) == 1
        and "Build only the piece I ask for now, and leave room for the rest."
        in respec[0]
    )


def test_the_seen_marker_never_reaches_a_measured_line() -> None:
    line = ChallengeRunner._fill_measured("Their measurements: {measured}.", TWO_OFF)
    assert line == (
        "Their measurements: at 1280×800 not right of the board (it ends at x=1037): "
        "difficulty, newGameBtn."
    )


def test_a_seen_marker_on_a_later_line_is_not_read() -> None:
    # Markers are read from the message alone (stages.finding_message): a code frame
    # showing a neighbouring assertion never names what was seen.
    observed = "Error: [aspect: side] at 1280×800 not right\n\n  > 12 | `[seen: the Roll button]`"
    assert (
        ChallengeRunner._fill_seen("I find {seen|some of them}.", observed)
        == "I find some of them."
    )


_TITLE = re.compile(r"""\b(?:test|it)\(\s*["'`]\[([A-Z]+[0-9]*)\]""")


#: The ways a check's own source line says what it saw: the marker by hand, the
#: helper that writes it, and the helpers that write a whole marked phrase
#: (grader/frontend/player-words.ts); and the pieces' shared judges, which hand back
#: the aspect with what was seen (grader/pieces/stacks.ts).
_SAYS_SEEN = re.compile(
    r"\[seen:|\bseen: `|\b(?:seenMarker|clickedInWords|noPieceInWords|atTheEdge|aside)\("
)


_HELD = re.compile(r"^\s*(?:const|let)\s+(\w+)\b[^=]*=")


def _assertions_with(gate: str, aspect: str) -> list[str]:
    """The source lines of `gate`'s test that carry `[aspect: <aspect>]`.

    A line that already says what it saw stands for its aspect on its own. An aspect
    kept in a variable (`const where = … "[aspect: place] "`) is said by the messages
    that use the variable, so those lines stand in for it — but only within the same
    test: a later gate reusing the name does not say this aspect."""
    found: list[str] = []
    for path in [
        *GRADER.glob("frontend/*.spec.ts"),
        *GRADER.glob("pieces/*.spec.ts"),
        *GRADER.glob("backend/*.test.ts"),
    ]:
        owner = None
        owner_line = -1
        lines = path.read_text(encoding="utf-8").splitlines()
        titles = [i for i, line in enumerate(lines) if _TITLE.search(line)]
        for i, line in enumerate(lines):
            if m := _TITLE.search(line):
                owner = m.group(1)
                owner_line = i
            if line.lstrip().startswith("//"):
                continue
            if owner != gate or f"[aspect: {aspect}]" not in line:
                continue
            if _SAYS_SEEN.search(line):
                found.append(line)
                continue
            # The statement that holds it may start a few lines up, back to this check's title.
            binding = next(
                (
                    h.group(1)
                    for back in lines[owner_line : i + 1][::-1]
                    if (h := _HELD.match(back))
                ),
                None,
            )
            # A user of the binding, but only within this same check (up to the next title).
            end = next((t for t in titles if t > i), len(lines))
            users = (
                [u for u in lines[i + 1 : end] if "${" + binding in u]
                if binding
                else []
            )
            found.extend(users or [line])
    if not found and gate.startswith("P"):
        # Judged by a helper the pieces share, not in the check's own lines.
        found = [
            line
            for path in GRADER.glob("pieces/*.ts")
            if not path.name.endswith(".spec.ts")
            for line in path.read_text(encoding="utf-8").splitlines()
            if f"[aspect: {aspect}]" in line
        ]
    return found


def _assertions_without(gate: str) -> list[str]:
    """The source lines of `gate`'s tests that carry no `[aspect:`."""
    found: list[str] = []
    for path in [
        *GRADER.glob("frontend/*.spec.ts"),
        *GRADER.glob("pieces/*.spec.ts"),
        *GRADER.glob("backend/*.test.ts"),
    ]:
        owner = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if m := _TITLE.search(line):
                owner = m.group(1)
            if line.lstrip().startswith("//"):
                continue
            # An aspect chosen by a ternary is not always there: the gate's own line is spoken too.
            always = re.sub(r'\$\{[^}]*\[aspect: [a-z]+\] " : ""\}', "", line)
            if owner == gate and "[aspect:" not in always:
                found.append(line)
    return found


def _seen_lines() -> dict[str, dict[str, str]]:
    lines = load_feedback_overrides_from_failures(PROMPTS)
    # A step's line (STEP.*) is held to its places by tests/test_step_lines.py.
    return {
        k: v
        for k, v in lines.items()
        if "{seen" in v["first"] + v["repeat"] and not k.startswith("STEP.")
    }


def test_every_seen_line_has_a_check_that_says_what_it_saw() -> None:
    keys = _seen_lines()
    assert keys, "no line says {seen|…} — the scan is broken"
    for key in keys:
        gate, _, aspect = key.partition(".")
        if not aspect:
            # The gate's own line: spoken by its assertions that name no aspect.
            assert any(_SAYS_SEEN.search(src) for src in _assertions_without(gate)), (
                f"{key}: no aspect-less assertion of {gate} says what it saw"
            )
            continue
        sources = _assertions_with(gate, aspect)
        assert sources, f"{key}: no assertion carries [aspect: {aspect}]"
        for src in sources:
            assert _SAYS_SEEN.search(src), (
                f"{key}: its assertion says nothing it saw, and the line would say its fallback: {src.strip()}"
            )


def test_every_seen_slot_carries_its_fallback() -> None:
    for key, forms in _seen_lines().items():
        for form, text in forms.items():
            if not isinstance(text, str):
                continue
            slots = re.findall(r"\{seen[^}]*\}", text)
            for slot in slots:
                assert re.fullmatch(r"\{seen\|[^}|]+\}", slot), (
                    f"{key} {form}: {slot} needs its fallback words, {{seen|…}}"
                )


def test_the_name_map_covers_every_item_the_layout_check_places() -> None:
    src = (GRADER / "frontend" / "layout.spec.ts").read_text(encoding="utf-8")
    right = re.search(r"const RIGHT_SIDE = \[(.*?)\];", src, re.DOTALL)
    assert right
    placed = set(re.findall(r'"(\w+)"', right.group(1)))
    # The layout checks' PLAYER_NAME map was retired 12-17 with the layout
    # checks; the pieces that own the controls name them now: piece 5's
    # LABEL (buttons) and piece 6's CALLED (game info), with the difficulty
    # box named by piece 5's `called` fallback.
    buttons_src = (GRADER / "pieces" / "piece-5.spec.ts").read_text(encoding="utf-8")
    info_src = (GRADER / "pieces" / "piece-6.spec.ts").read_text(encoding="utf-8")
    labels = re.search(
        r"const LABEL: Record<string, string> = \{(.*?)\};", buttons_src, re.DOTALL
    )
    called = re.search(
        r"const CALLED: Record<string, string> = \{(.*?)\};", info_src, re.DOTALL
    )
    assert labels and called
    assert '"the difficulty box"' in buttons_src
    named = (
        set(re.findall(r'(\w+):\s*"', labels.group(1)))
        | set(re.findall(r'(\w+):\s*"', called.group(1)))
        | {"difficulty"}
    )
    assert placed <= named, f"placed but not named {placed - named}"

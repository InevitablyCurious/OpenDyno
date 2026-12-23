"""Class C04 — a told line must not name the server or the page.

The engine (phase 1) and AI (phase 2) checks are graded with the server and the
page still stubs, so a told line for those checks that says "server", "page",
"click" or "app" describes something the build was never asked to provide yet.
The lines that needed a neutral subject were reworded to a part that matches the
phase that tells them (G08's exact line still says "your engine"); this guard
locks the whole phase-1/2 set in, on BOTH the runtime ``failures/*.md`` source
and the ``grader/feedback.json`` preflight mirror, and proves it actually trips.

``PINNED`` lists the handful of lines that legitimately keep a forbidden word:
they are server-phase aspects declared only by a phase-3 slug, so they are never
told at phase 1/2 at all.

MULTI-PHASE GUARD (class C04, second half). A gate declared in more than one
grading phase is told the SAME line whichever phase fails it — the line is
looked up by gate token, not by the phase-specific test title. So any line
reachable at more than one phase must name no part at all: "your engine" is
true at phase 1 and false at phase 3, where the same line is told to a model
that was asked for the server. G03 and G10 are the only two-phase tokens; their
general lines and the aspects declared in both a phase-1/2 test and a phase-3
test are the shared set, and this guard proves every one of them is part-free
on both the runtime source and the mirror.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PHASE_PLAN = REPO / "task/backgammon/prompts/phase-plan.json"
FAILURES = REPO / "task/backgammon/prompts/failures"
FEEDBACK = REPO / "grader/feedback.json"

FORBIDDEN = re.compile(r"\b(server|page|click|app)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"\[([A-Z]+[0-9]*)\]")
BARE_ID_RE = re.compile(r"[A-Z]+[0-9]+")
#: A vitest opener: `it("TITLE"` / `test('TITLE'` / `it(`TITLE``. Captures the
#: quoting character and the title so an aspect marker can be attributed to the
#: test whose body contains it.
OPENER_RE = re.compile(r"\b(?:it|test)\(\s*([\"'`])(.*?)\1", re.DOTALL)
#: An `[aspect: x]` marker inside a failure message — lowercase names only.
ASPECT_RE = re.compile(r"\[aspect:\s*([a-z][a-z0-9]*)\]")

EXPECTED_TOKENS = frozenset(
    {
        "G01",
        "G02",
        "G03",
        "G04",
        "G06",
        "G07",
        "G08",
        "G09",
        "G10",
        "G12",
        "G14",
        "G17",
        "G18",
        "G19",
        "G22",
        "G38",
        "G40",
        "G42",
        "G44",
        "G45",
        "G46",
        "G47",
        "G48",
        "G49",
        "G50",
        "G53",
        "E01",
        "E02",
        "E03",
        "E04",
        "E05",
        "E06",
        "E08",
        "E09",
        "E10",
    }
)

#: `(key, kind)` -> why this line may keep a forbidden word. Every entry is a
#: server-phase aspect declared only by a phase-3 slug; the phase-1/2 checks
#: never tell these lines, so the words are not false there.
PINNED: dict[tuple[str, str], str] = {
    ("G03.doubles", "first"): (
        "server-phase aspect — declared only by the phase-3 G03 slug "
        "(server-path-integrity.test.ts:122,125), rolls /api/roll; never told "
        "at phase 1/2."
    ),
    ("G03.random", "first"): (
        "server-phase aspect — declared only by the phase-3 G03 slug "
        "(server-path-integrity.test.ts:191,195,199), rolls /api/roll; never "
        "told at phase 1/2."
    ),
    ("G03.nomove", "first"): (
        "server-phase aspect — declared only by the phase-3 G03 slug "
        "(server-path-integrity.test.ts:130); never told at phase 1/2."
    ),
    ("G10.nomove", "first"): (
        "server-phase aspect — declared only by the phase-3 G10 slug "
        "(server-path-integrity.test.ts:162); never told at phase 1/2."
    ),
    ("G10.nomove", "repeat"): (
        "server-phase aspect — declared only by the phase-3 G10 slug "
        "(server-path-integrity.test.ts:162); never told at phase 1/2."
    ),
    ("G10.winner", "first"): (
        "server-phase aspect — declared only by the phase-3 G10 slug "
        "(server-path-integrity.test.ts:165); never told at phase 1/2."
    ),
}


#: Bracket tokens declared in MORE THAN ONE grading phase. G03 (engine, phase 1)
#: and G10 (win classification, phase 1) are also declared by phase-3 server
#: slugs, so the same told line is used at both.
MULTI_PHASE_TOKENS = frozenset({"G03", "G10"})

#: `<token>.<aspect>` keys whose aspect is declared in BOTH a phase-1/2 test and
#: a phase-3 test, so the aspect line is reachable at both phases too.
MULTI_PHASE_ASPECTS = frozenset({"G03.doublemoves", "G10.gammon"})

#: A line told at more than one phase may name NO part: "engine" is the phase-1
#: name for a thing phase 3 calls "server", so either word is wrong for half its
#: audience. Whole words, case-insensitive.
SHARED_FORBIDDEN = re.compile(r"\b(engine|server|app|page|click)\b", re.IGNORECASE)

#: `(key, kind)` -> why a multi-phase line may still name a part. EMPTY BY
#: DESIGN: a line reachable at more than one phase must name no part, so unlike
#: `PINNED` there is no legitimate entry. It exists only so `_shared_violations`
#: mirrors `_violations` and a reviewer sees the exemption list is empty on
#: purpose, never forgotten.
SHARED_PINNED: dict[tuple[str, str], str] = {}


# ── helpers ──────────────────────────────────────────────────────────────────


def _phase12_tokens() -> set[str]:
    """The bracket tokens of every phase-1 and phase-2 check in the plan."""
    tokens: set[str] = set()
    for phase in json.loads(PHASE_PLAN.read_text(encoding="utf-8"))["phases"]:
        if phase.get("index") not in (1, 2):
            continue
        for check in phase.get("checks", []):
            if BARE_ID_RE.fullmatch(check):
                tokens.add(check)
                continue
            match = TOKEN_RE.search(check)
            if match:
                tokens.add(match.group(1))
    return tokens


def _phase3_tokens() -> set[str]:
    """The bracket tokens of every phase-3 check in the plan.

    Phase-3 checks are mostly bare ids (`G11`); the rest are slugs whose last
    title segment carries the bracket token.
    """
    tokens: set[str] = set()
    for phase in json.loads(PHASE_PLAN.read_text(encoding="utf-8"))["phases"]:
        if phase.get("index") != 3:
            continue
        for check in phase.get("checks", []):
            if BARE_ID_RE.fullmatch(check):
                tokens.add(check)
                continue
            match = TOKEN_RE.search(check)
            if match:
                tokens.add(match.group(1))
    return tokens


def _multi_phase_tokens() -> set[str]:
    """The tokens declared in a phase-1/2 check AND a phase-3 check."""
    return _phase12_tokens() & _phase3_tokens()


def _multi_phase_aspects() -> set[str]:
    """`<token>.<aspect>` keys declared in both a phase-1/2 and a phase-3 test.

    A token told at two phases is found in the plan; an ASPECT is told at two
    phases only if its `[aspect: x]` marker sits inside a test declared in each.
    Position-based, no brace-matching: every aspect marker is attributed to the
    nearest PRECEDING `it(`/`test(` opener in the same file.
    """
    it_phase: dict[tuple[str, str], int] = {}
    for phase in json.loads(PHASE_PLAN.read_text(encoding="utf-8"))["phases"]:
        index = phase.get("index")
        if index not in (1, 2, 3):
            continue
        for check in phase.get("checks", []):
            if "::" not in check:
                continue
            slug_file, rest = check.split("::", 1)
            # The last ` > ` segment is the `it` title; earlier ones are
            # `describe` blocks.
            it_title = rest.split(" > ", 1)[-1]
            it_phase[(slug_file, it_title)] = index

    aspect_phases: dict[tuple[str, str], set[int]] = {}
    for path in sorted((REPO / "grader").rglob("*.test.ts")):
        rel = str(path.relative_to(REPO / "grader"))
        text = path.read_text(encoding="utf-8")
        openers = [(m.start(), m.group(2)) for m in OPENER_RE.finditer(text)]
        if not openers:
            continue
        for marker in ASPECT_RE.finditer(text):
            preceding = [opener for opener in openers if opener[0] < marker.start()]
            if not preceding:
                continue
            title = preceding[-1][1]
            phase = it_phase.get((rel, title))
            if phase is None:
                continue
            token_match = TOKEN_RE.search(title)
            if not token_match:
                continue
            aspect_phases.setdefault(
                (token_match.group(1), marker.group(1)), set()
            ).add(phase)

    multi = _multi_phase_tokens()
    return {
        f"{token}.{aspect}"
        for (token, aspect), phases in aspect_phases.items()
        if token in multi and phases & {1, 2} and 3 in phases
    }


def _shared_line_keys() -> set[tuple[str, str]]:
    """Every `(key, kind)` reachable at MORE THAN ONE phase."""
    keys: set[tuple[str, str]] = set()
    for token in _multi_phase_tokens():
        keys.add((token, "first"))
        keys.add((token, "repeat"))
    for aspect in _multi_phase_aspects():
        keys.add((aspect, "first"))
        keys.add((aspect, "repeat"))
    return keys


def _key_and_kind(stem: str) -> tuple[str, str]:
    """Mirror ``feedback.py:_key_from_base`` plus the `-repeat` suffix split."""
    if stem.endswith("-repeat"):
        kind = "repeat"
        base = stem[: -len("-repeat")]
    else:
        kind = "first"
        base = stem
    match = re.match(r"^(REQ-[A-Z]+)-(.*)$", base)
    if match:
        key = f"{match.group(1)}/{match.group(2)}"
    else:
        key = base.replace("-", "", 1)
    return key, kind


def _violations(items) -> list[tuple[str, str]]:
    """The `(key, kind)` of every item with a forbidden word that is not pinned."""
    return [
        (key, kind)
        for key, kind, text in items
        if FORBIDDEN.search(text) and (key, kind) not in PINNED
    ]


def _shared_violations(items) -> list[tuple[str, str]]:
    """The `(key, kind)` of every MULTI-PHASE line that names a part.

    Mirrors `_violations` but over `SHARED_FORBIDDEN` (which also forbids
    "engine") and the shared key set, deducting `SHARED_PINNED`.
    """
    keys = _shared_line_keys()
    return [
        (key, kind)
        for key, kind, text in items
        if (key, kind) in keys
        and SHARED_FORBIDDEN.search(text)
        and (key, kind) not in SHARED_PINNED
    ]


def _failure_items():
    """``(key, kind, text)`` for each phase-1/2 `.md` runtime told line."""
    for path in sorted(FAILURES.glob("*.md")):
        key, kind = _key_and_kind(path.stem)
        if key.split(".")[0] not in _phase12_tokens():
            continue
        yield key, kind, path.read_text(encoding="utf-8")


def _mirror_items():
    """``(key, kind, text)`` for each phase-1/2 `feedback.json` mirror line."""
    gates = json.loads(FEEDBACK.read_text(encoding="utf-8"))["gates"]
    for key, value in gates.items():
        if key.split(".")[0] not in _phase12_tokens():
            continue
        yield key, "first", value["first"]
        yield key, "repeat", value["repeat"]


# ── tests ────────────────────────────────────────────────────────────────────


def test_phase12_token_set_is_the_expected_35() -> None:
    assert _phase12_tokens() == EXPECTED_TOKENS
    assert len(EXPECTED_TOKENS) == 35


def test_no_forbidden_words_in_phase12_told_lines() -> None:
    assert _violations(_failure_items()) == []
    assert _violations(_mirror_items()) == []


def test_guard_flags_a_planted_forbidden_line() -> None:
    planted = (
        "Their checks: with checkers on the 5 and the 3 point, your server's "
        "move list offered the 5 for the piece on 3 as well."
    )
    assert _violations([("G08.exact", "first", planted)]) == [("G08.exact", "first")]

    for text in ("the page reloaded", "a click did nothing", "your app"):
        assert _violations([("ZZ9.synthetic", "first", text)]) == [
            ("ZZ9.synthetic", "first")
        ]


def test_pinned_entries_still_carry_a_forbidden_word() -> None:
    texts = {(key, kind): text for key, kind, text in _mirror_items()}
    for key, kind in PINNED:
        assert FORBIDDEN.search(texts[(key, kind)]), (
            f"{key} ({kind}) is pinned but no longer carries a forbidden word; "
            "prune the stale pin."
        )


def test_render_of_corrected_g08_exact_line() -> None:
    from harness.adapters.challenge import ChallengeRunner

    told = ChallengeRunner._humanize_check(
        "[G08] REQ-BEAROFF — bear off incl overshoot",
        observed=(
            "[aspect: exact] [needs: E03] your engine's move list offered the 5 "
            "for the piece on 3"
        ),
    )
    assert "your engine's move list" in told
    assert "server" not in told


def test_render_of_corrected_g03_line() -> None:
    from harness.adapters.challenge import ChallengeRunner

    told = ChallengeRunner._humanize_check(
        "[G03] REQ-DICE — dice → moves",
        observed="TypeError: game.maxPlies is not a function",
    )
    assert "how many moves a roll allows" in told
    assert not SHARED_FORBIDDEN.search(told), (
        f"the G03 general line names a part at phase 1: {told!r}"
    )


def test_multi_phase_token_set_is_expected() -> None:
    assert _multi_phase_tokens() == MULTI_PHASE_TOKENS


def test_multi_phase_aspects_are_expected() -> None:
    assert _multi_phase_aspects() == MULTI_PHASE_ASPECTS


def test_no_part_words_in_multi_phase_lines() -> None:
    assert _shared_violations(_failure_items()) == []
    assert _shared_violations(_mirror_items()) == []


def test_shared_guard_flags_planted_part_words() -> None:
    # (a) the wording the last change removed from G03's general line: true at
    # phase 1, false at phase 3, so it must never come back.
    assert _shared_violations(
        [
            (
                "G03",
                "first",
                (
                    "They ask your engine how many moves a roll allows, and the "
                    "number it gives back doesn't match."
                ),
            )
        ]
    ) == [("G03", "first")]

    # (b) a planted part word in a shared ASPECT line.
    assert _shared_violations(
        [
            (
                "G10.gammon",
                "first",
                "They finish a gammon through your server and it's scored wrong.",
            )
        ]
    ) == [("G10.gammon", "first")]

    # (c) every forbidden part, whole-word and case-insensitive, on a shared key.
    for text in (
        "They ask your app how many moves a roll allows.",
        "They ask your page how many moves a roll allows.",
        "A click on the roll said nothing, and the count was wrong.",
        "They ask your Engine how many moves a roll allows.",
    ):
        assert _shared_violations([("G03.doublemoves", "repeat", text)]) == [
            ("G03.doublemoves", "repeat")
        ], f"guard missed a part in {text!r}"

    # (d) the same part word on a NON-shared key is left to `_violations`: the
    # shared guard is scoped to lines reachable at more than one phase.
    assert (
        _shared_violations([("G03.doubles", "first", "They roll through your app.")])
        == []
    )


def test_g03_general_line_is_one_text_true_at_both_phases() -> None:
    from harness.adapters.challenge import ChallengeRunner

    phase1 = ChallengeRunner._humanize_check(
        "[G03] REQ-DICE — dice → moves",
        observed="TypeError: game.maxPlies is not a function",
    )
    phase3 = ChallengeRunner._humanize_check(
        "[G03] REQ-DICE — a real doubles roll through /api/roll yields four dice",
        observed="AssertionError: expected 2 to be 1",
    )
    assert phase1 == phase3, (
        "the G03 general line must be ONE line, told identically at phase 1 and "
        f"phase 3; got {phase1!r} vs {phase3!r}"
    )
    assert not SHARED_FORBIDDEN.search(phase1), (
        f"the shared G03 general line names a part: {phase1!r}"
    )

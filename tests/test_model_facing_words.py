"""Guard: no model-facing word sounds like a grader reading the model's code.

Model-facing text — the prompt markdown, the phase plan's name/work fields, the
human-written feedback lines, and the string literals the harness sends as
messages — must stay in the team's or the player's voice. A word that suggests
a program reading, parsing, or asserting on the model's code leaks that the
model is being measured, so the guard fails if any banned word appears there.

MATCH RULE
- Case-insensitive throughout.
- Banned words are matched as WHOLE WORDS: `\\b(grader|parse|parser|automation)\\b`.
- `assert` is matched as a word PREFIX: `\\bassert\\w*\\b`, so it covers
  assert, asserts, asserted, asserting, assertion, assertions, and any other
  word beginning with `assert`.
- `test harness` is matched as the PHRASE `\\btest harness\\b`.
- Ordinary words that merely contain the letters are NOT flagged: `data-testid`
  and `testid` are not "test harness"; `parsers`, `reparse`, and `upgrader` are
  not whole-word matches.

The banned list lives in `BANNED_WORDS`, `BANNED_PREFIXES`, and `BANNED_PHRASES`
at the top of this module so the final list can be dropped in there.

The scanned model-facing surface is exactly:
1. every `.md` under `task/backgammon/prompts/` (root chunks and AGENTS.md,
   failures/, general/, nudges/, pieces/, repair/, respec/);
2. `task/backgammon/prompts/phase-plan.json` — only `phases[*].name` and
   `phases[*].work` (string fields; other keys are internal);
3. `grader/feedback.json` — only `gates.<key>.first` and `.repeat` strings
   (top-level `_`-prefixed keys such as `_comment` are comments, not
   model-facing);
4. non-docstring string constants in `harness/prompt_pack.py`,
   `harness/adapters/challenge/messages.py`, and
   `harness/adapters/challenge/feedback.py`. A constant that is internal (an
   error message, path component, or operator alarm that never reaches the
   model) and happens to carry a banned word is excluded explicitly in
   `INTERNAL_STRING_EXCLUSIONS` with its exact value and a reason — never by
   skipping a whole file or path.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = REPO_ROOT / "task" / "backgammon" / "prompts"
PHASE_PLAN = PROMPTS_DIR / "phase-plan.json"
FEEDBACK_JSON = REPO_ROOT / "grader" / "feedback.json"

# The guard's own banned list — drop Claude's final list in here.
BANNED_WORDS: tuple[str, ...] = ("grader", "parse", "parser", "automation")
BANNED_PREFIXES: tuple[str, ...] = ("assert",)
BANNED_PHRASES: tuple[str, ...] = ("test harness",)

MATCH_RULE = (
    "case-insensitive; banned words as whole words "
    "(\\b(grader|parse|parser|automation)\\b); `automation` as a whole word "
    "(\\bautomation\\b); `assert` as a word prefix "
    "(\\bassert\\w*\\b); `test harness` as the phrase \\btest harness\\b"
)


def _build_banned_pattern() -> re.Pattern[str]:
    groups: list[str] = []
    if BANNED_WORDS:
        words = "|".join(re.escape(word) for word in BANNED_WORDS)
        groups.append(rf"\b(?:{words})\b")
    if BANNED_PREFIXES:
        prefixes = "|".join(re.escape(prefix) + r"\w*" for prefix in BANNED_PREFIXES)
        groups.append(rf"\b(?:{prefixes})\b")
    if BANNED_PHRASES:
        phrases = "|".join(re.escape(phrase) for phrase in BANNED_PHRASES)
        groups.append(rf"\b(?:{phrases})\b")
    return re.compile("|".join(groups), re.IGNORECASE)


BANNED_RE = _build_banned_pattern()

# The three code-held model-facing surfaces named by the guard's charter.
CODE_HELD_FILES: tuple[str, ...] = (
    "harness/prompt_pack.py",
    "harness/adapters/challenge/messages.py",
    "harness/adapters/challenge/feedback.py",
)

# Exact non-docstring string constants in CODE_HELD_FILES that carry a banned
# word but NEVER reach the model. Keyed by the exact literal value so an
# unrelated model-facing string can never be excused by a path-level skip.
INTERNAL_STRING_EXCLUSIONS: dict[str, str] = {
    "grader": (
        "prompt_pack.py _GRADER_DIR path component (the repo's internal "
        "grader/ directory); never sent to the model"
    ),
    (
        "). A phase's `checks` ids are validated against the grader's own "
        "registries; without them a typo would grade less than the phase says "
        "it grades."
    ): (
        "MissingPromptError text raised when a phase's checks registry file "
        "cannot be read; a local load failure, never model-facing"
    ),
    ", which is not a check in grader/checks.json.": (
        "MissingPromptError text raised when a phase's checks id is missing "
        "from grader/checks.json; a local load failure, never model-facing"
    ),
    ", which is not a check in grader/layers.json.": (
        "MissingPromptError text raised when a phase's conformance check id is "
        "missing from grader/layers.json; a local load failure, never "
        "model-facing"
    ),
    (
        "). The feedback voice is single-system: every gate must carry a "
        "human-written symptom line in grader/feedback.json. Run the bench "
        "preflight to list the missing gates."
    ): (
        "MissingFeedbackOverrideError text raised for a missing gate override; "
        "a local preflight error, never model-facing"
    ),
    (
        "a feedback round with no told finding — the runner raises a "
        "GRADER ALARM before building one"
    ): (
        "ValueError text for an impossible empty feedback round; an "
        "operator-side alarm raised before a round is built, never model-facing"
    ),
}

Offender = tuple[str, int, str]


def scan_lines(text: str, *, rel: str = "<text>") -> list[Offender]:
    """Every banned-word match in plain text, as (rel, line, snippet)."""
    offenders: list[Offender] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in BANNED_RE.finditer(line):
            snippet = " ".join(line.split())[:160]
            offenders.append((rel, lineno, f"{snippet} — matched {match.group(0)!r}"))
    return offenders


def _report(offenders: list[Offender], what: str) -> str:
    lines = [f"  {rel}:{lineno}: {snippet}" for rel, lineno, snippet in offenders]
    return f"{len(offenders)} {what}:\n" + "\n".join(lines) + f"\nRule: {MATCH_RULE}"


def _json_field_line(lines: list[str], field: str, value: str) -> int:
    """Line in a JSON source where `field` carries the string `value`."""
    field_marker = json.dumps(field, ensure_ascii=False) + ":"
    value_marker = json.dumps(value, ensure_ascii=False)
    for lineno, line in enumerate(lines, 1):
        if field_marker in line and value_marker in line:
            return lineno
    for lineno, line in enumerate(lines, 1):
        if value_marker in line:
            return lineno
    return 1


def _gate_field_line(lines: list[str], key: str, field: str, value: str) -> int:
    """Line in grader/feedback.json where gate `key`'s `field` carries `value`."""
    key_marker = json.dumps(key, ensure_ascii=False) + ":"
    field_marker = json.dumps(field, ensure_ascii=False) + ":"
    value_marker = json.dumps(value, ensure_ascii=False)
    for lineno, line in enumerate(lines, 1):
        if key_marker not in line:
            continue
        stop = min(lineno + 4, len(lines))
        for probe in range(lineno, stop + 1):
            candidate = lines[probe - 1]
            if field_marker in candidate and value_marker in candidate:
                return probe
    for lineno, line in enumerate(lines, 1):
        if value_marker in line:
            return lineno
    return 1


def _phase_plan_offenders() -> tuple[list[Offender], int]:
    rel = PHASE_PLAN.relative_to(REPO_ROOT).as_posix()
    raw = PHASE_PLAN.read_text(encoding="utf-8")
    lines = raw.splitlines()
    phases = json.loads(raw).get("phases", [])
    offenders: list[Offender] = []
    for index, phase in enumerate(phases):
        if not isinstance(phase, dict):
            continue
        for field in ("name", "work"):
            value = phase.get(field)
            if not isinstance(value, str):
                continue
            for match in BANNED_RE.finditer(value):
                lineno = _json_field_line(lines, field, value)
                snippet = " ".join(value.split())[:160]
                offenders.append(
                    (
                        rel,
                        lineno,
                        f"phases[{index}].{field}: {snippet} — matched "
                        f"{match.group(0)!r}",
                    )
                )
    return offenders, len(phases)


def _feedback_offenders() -> tuple[list[Offender], int]:
    rel = FEEDBACK_JSON.relative_to(REPO_ROOT).as_posix()
    raw = FEEDBACK_JSON.read_text(encoding="utf-8")
    lines = raw.splitlines()
    data = json.loads(raw)
    # Only `gates` is model-facing; top-level `_comment` (and any other
    # `_`-prefixed top-level key) is a comment and never scanned.
    gates = data.get("gates", {})
    offenders: list[Offender] = []
    for key in sorted(gates):
        gate = gates[key]
        if not isinstance(gate, dict):
            continue
        for field in ("first", "repeat"):
            value = gate.get(field)
            if not isinstance(value, str):
                continue
            for match in BANNED_RE.finditer(value):
                lineno = _gate_field_line(lines, key, field, value)
                snippet = " ".join(value.split())[:160]
                offenders.append(
                    (
                        rel,
                        lineno,
                        f"gates.{key}.{field}: {snippet} — matched {match.group(0)!r}",
                    )
                )
    return offenders, len(gates)


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            ids.add(id(body[0].value))
    return ids


def _string_constants(path: Path) -> list[tuple[int, str]]:
    """Non-docstring string constants in one Python source, in source order."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = _docstring_ids(tree)
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docs
    ]
    nodes.sort(key=lambda node: (node.lineno, node.col_offset))
    return [(node.lineno, node.value) for node in nodes]


def _code_offenders() -> tuple[list[Offender], set[str]]:
    offenders: list[Offender] = []
    excluded_seen: set[str] = set()
    for rel in CODE_HELD_FILES:
        path = REPO_ROOT / rel
        for lineno, value in _string_constants(path):
            match = BANNED_RE.search(value)
            if match is None:
                continue
            if value in INTERNAL_STRING_EXCLUSIONS:
                excluded_seen.add(value)
                continue
            snippet = " ".join(value.split())[:160]
            offenders.append((rel, lineno, f"{snippet} — matched {match.group(0)!r}"))
    return offenders, excluded_seen


def test_prompt_markdown_has_no_banned_words() -> None:
    offenders: list[Offender] = []
    for path in sorted(PROMPTS_DIR.glob("**/*.md")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        offenders.extend(scan_lines(text, rel=rel))
    assert not offenders, _report(offenders, "model-facing prompt markdown hit(s)")


def test_phase_plan_model_facing_fields_have_no_banned_words() -> None:
    offenders, _phases = _phase_plan_offenders()
    assert not offenders, _report(offenders, "model-facing phase-plan field hit(s)")


def test_feedback_json_gates_have_no_banned_words() -> None:
    offenders, _gates = _feedback_offenders()
    assert not offenders, _report(
        offenders, "model-facing feedback.json gate line hit(s)"
    )


def test_code_held_model_facing_literals_have_no_banned_words() -> None:
    offenders, _excluded = _code_offenders()
    assert not offenders, _report(
        offenders, "code-held model-facing string literal hit(s)"
    )


def test_internal_exclusions_are_all_live_and_explained() -> None:
    _offenders, excluded_seen = _code_offenders()
    stale = sorted(set(INTERNAL_STRING_EXCLUSIONS) - excluded_seen)
    assert not stale, (
        "internal-string exclusion(s) no longer match any banned constant — "
        f"remove them: {stale!r}"
    )
    for value, reason in INTERNAL_STRING_EXCLUSIONS.items():
        assert reason.strip(), f"internal exclusion has a blank reason: {value!r}"


def test_the_enumerated_surface_is_non_empty() -> None:
    assert sorted(PROMPTS_DIR.glob("**/*.md")), (
        f"no prompt markdown under {PROMPTS_DIR}"
    )
    phase_plan = json.loads(PHASE_PLAN.read_text(encoding="utf-8"))
    assert phase_plan.get("phases"), "phase-plan.json declares no phases"
    feedback = json.loads(FEEDBACK_JSON.read_text(encoding="utf-8"))
    assert feedback.get("gates"), "grader/feedback.json has no gates"
    for rel in CODE_HELD_FILES:
        assert _string_constants(REPO_ROOT / rel), (
            f"no string constants collected from {rel}"
        )


@pytest.mark.parametrize(
    "planted",
    [
        "The grader reads the file.",
        "It will parse the source.",
        "The parser is unhappy.",
        "Do not assert this here.",
        "That value asserts a total.",
        "The check asserted equality.",
        "It raised an assertion.",
        "Those assertions failed.",
        "This is a test harness note.",
    ],
)
def test_scanner_bites_on_a_planted_banned_word(planted: str) -> None:
    assert BANNED_RE.search(planted), f"scanner missed planted text: {planted!r}"


def test_scanner_bites_and_ignores_ordinary_words() -> None:
    planted = (
        "nothing here\n"
        "The grader reads the file.\n"
        "This is a test harness note.\n"
        "the end\n"
    )
    found = scan_lines(planted, rel="<planted>")
    assert [(rel, line) for rel, line, _snippet in found] == [
        ("<planted>", 2),
        ("<planted>", 3),
    ]
    assert "grader" in found[0][2]
    assert "test harness" in found[1][2]

    clean = (
        "Keep data-testid on each element; testid is fine.\n"
        "A reparse stays out; parsers and upgrader are not whole words.\n"
        "A separate paragraph is not a harness either.\n"
    )
    assert scan_lines(clean, rel="<clean>") == []
    for word in ("testharness", "parsers", "reparse", "upgrader", "data-testid"):
        assert not BANNED_RE.search(word), f"plain word wrongly flagged: {word!r}"

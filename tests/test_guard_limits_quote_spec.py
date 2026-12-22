"""GUARD: every piece limit quotes a spec sentence, and its number matches it.

`grader/pieces/limits.ts` is the one place for every piece limit: one entry per
line, each holding the limit's number(s) `n`, the spec file name, and the exact
spec sentence it comes from.  This guard keeps that honest:

1. `test_every_limit_quotes_its_spec_sentence` — the quoted sentence really
   appears in `task/backgammon/prompts/pieces/<spec>` (both sides normalised:
   backticks and markdown emphasis stripped, whitespace collapsed).
2. `test_limit_numbers_match_the_sentence` — where the sentence states a number,
   the entry's `n` agrees with it.
3. `test_limits_keys_referenced_exist` — every literal `LIMITS["..."]` /
   `LIMITS[`...`]` reference in `grader/pieces/*.ts` names an entry that exists.

4. `test_every_limit_is_read_by_its_check` — every LIMITS entry is read by its
   check/helper (its dotted literal string appears in `grader/pieces/*.ts`
   outside limits.ts), so no entry is left declarative-only.

Read-through gap is CLOSED and enforced by `test_every_limit_is_read_by_its_check`:
every entry is now read by its check/helper. `P112.still` is exempted as
unmeasured-only (its check emits `unmeasured`, never a numeric comparison), and
the two dynamically-templated `P305.*` keys are listed in `DYNAMIC_READS`.

Read-only: this file never edits limits.ts or any spec.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMITS_TS = ROOT / "grader" / "pieces" / "limits.ts"
PIECES_DIR = ROOT / "grader" / "pieces"
SPEC_DIR = ROOT / "task" / "backgammon" / "prompts" / "pieces"

EPS = 1e-6

_CONST_RE = re.compile(r"^export const (\w+) = ([0-9.]+);", re.MULTILINE)
_ENTRY_RE = re.compile(
    r'^\s*"(?P<key>[^"]+)":\s*\{\s*n:\s*(?P<n>.+?),\s*'
    r'spec:\s*"(?P<spec>[^"]+)",\s*'
    r'sentence:\s*"(?P<sentence>(?:[^"\\]|\\.)*)"\s*\},?\s*$'
)
_LIMITS_REF_RE = re.compile(r"""LIMITS\[\s*(?:"([^"]+)"|'([^']+)'|`([^`$]+)`)\s*\]""")

# Sentence number tokens.  Point labels ("points 1 and 24") are references, not
# quantities, so they are removed before bare numbers are read.
_POINT_LABEL_RE = re.compile(r"\bpoints?\s+\d+(?:\s+and\s+\d+)?", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*%")
_BARE_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.%])")
_FRACTION_RES = (
    (re.compile(r"\b(?:one|a)\s+sixth\b", re.IGNORECASE), 1 / 6),
    (re.compile(r"\b(?:one|a)\s+third\b", re.IGNORECASE), 1 / 3),
)

# Values a quoted sentence states only COMPARATIVELY, never as a literal number.
# P803.six: "the steps are shorter than in a smaller stack, but at least 60% of
# a checker's width" — only 60% is literal; 0.985 is the derived upper bound
# ("shorter than" a five-stack, whose ceiling is 105%).
NON_LITERAL_BOUNDS = {
    "P803.six": {
        0.985: "derived upper bound for 'shorter than in a smaller stack' "
        "(a five-stack's ceiling is 105%)"
    },
}


@dataclass(frozen=True)
class LimitEntry:
    key: str
    n_raw: str
    spec: str
    sentence: str
    line: int


def _parse_limits() -> dict[str, LimitEntry]:
    """Parse the one-line LIMITS entries out of limits.ts (textually)."""
    source = LIMITS_TS.read_text(encoding="utf-8")
    entries: dict[str, LimitEntry] = {}
    unparsed: list[str] = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        if "sentence:" not in line or ": {" not in line:
            continue
        match = _ENTRY_RE.match(line)
        if not match:
            unparsed.append(f"limits.ts:{lineno}: {line.strip()}")
            continue
        key = match.group("key")
        raw_sentence = match.group("sentence")
        # Decode the TS string literal escapes (\" and \\) like JSON.
        sentence = json.loads(f'"{raw_sentence}"')
        entries[key] = LimitEntry(
            key=key,
            n_raw=match.group("n").strip(),
            spec=match.group("spec"),
            sentence=sentence,
            line=lineno,
        )
    assert not unparsed, "could not parse LIMITS entries:\n" + "\n".join(unparsed)
    assert entries, f"no LIMITS entries parsed from {LIMITS_TS}"
    return entries


def _read_constants() -> dict[str, float]:
    source = LIMITS_TS.read_text(encoding="utf-8")
    return {name: float(value) for name, value in _CONST_RE.findall(source)}


def _number(expr: str, constants: dict[str, float]) -> float | None:
    """Evaluate a plain number or `a / b`; None means a skipped constant."""
    text = expr.strip()
    if text in constants:
        return None  # operator allowance constant (EXACT_PX/RANGE_PX/FRAME_PX)
    fraction = re.fullmatch(r"([0-9.]+)\s*/\s*([0-9.]+)", text)
    if fraction:
        return float(fraction.group(1)) / float(fraction.group(2))
    return float(text)


def _numeric_values(
    n_raw: str, constants: dict[str, float]
) -> float | list[float] | None:
    """The entry's number(s), or None when the number check must skip it."""
    text = n_raw.strip()
    if text.startswith('"'):
        return None  # a string value (the colour "#D9A066")
    if text in constants:
        return None  # an operator allowance constant
    if text.startswith("[") and text.endswith("]"):
        values: list[float] = []
        for part in text[1:-1].split(","):
            value = _number(part, constants)
            if value is None:
                return None
            values.append(value)
        return values
    return _number(text, constants)


def _normalise(text: str) -> str:
    """Strip markdown backticks/emphasis and collapse all whitespace to spaces."""
    text = text.replace("`", "")
    text = re.sub(r"\*\*|\*|_", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _sentence_numbers(sentence: str) -> list[float]:
    """Numeric tokens the sentence states: NN% -> NN/100, bare numbers, fractions."""
    working = _POINT_LABEL_RE.sub(" ", sentence)
    values = [float(m.group(1)) / 100.0 for m in _PERCENT_RE.finditer(working)]
    # Remove percentages so the bare-number pass cannot re-read "70" from "70%".
    working = _PERCENT_RE.sub(" ", working)
    values.extend(float(m.group(1)) for m in _BARE_RE.finditer(working))
    for pattern, fraction in _FRACTION_RES:
        if pattern.search(sentence):
            values.append(fraction)
    return values


def _matches(value: float, candidates: list[float]) -> bool:
    return any(abs(value - candidate) < EPS for candidate in candidates)


def test_every_limit_quotes_its_spec_sentence() -> None:
    """Every LIMITS entry's sentence appears in its named spec file."""
    limits = _parse_limits()
    spec_cache: dict[str, str] = {}
    unmatched: list[str] = []
    for entry in limits.values():
        spec_path = SPEC_DIR / entry.spec
        assert spec_path.is_file(), (
            f"{entry.key}: named spec file does not exist: {spec_path}"
        )
        if entry.spec not in spec_cache:
            spec_cache[entry.spec] = _normalise(spec_path.read_text(encoding="utf-8"))
        sentence = _normalise(entry.sentence)
        if sentence not in spec_cache[entry.spec]:
            unmatched.append(
                f"{entry.key} (limits.ts:{entry.line}): sentence not found in "
                f"{entry.spec}:\n  {entry.sentence!r}"
            )
    assert not unmatched, (
        "every limit must quote a sentence that appears in its named spec file:\n"
        + "\n".join(unmatched)
    )


def test_limit_numbers_match_the_sentence() -> None:
    """Where the sentence states a number, the entry's n agrees with it."""
    limits = _parse_limits()
    constants = _read_constants()
    problems: list[str] = []
    checked = 0
    for entry in limits.values():
        n_values = _numeric_values(entry.n_raw, constants)
        if n_values is None:
            # SKIP: n is a constant (EXACT_PX/RANGE_PX/FRAME_PX — operator
            # allowances) or a string (a colour, e.g. "#D9A066").
            continue
        candidates = _sentence_numbers(entry.sentence)
        if not candidates:
            # SKIP: the sentence states no numeric token (a numberless sentence
            # such as "the same width", or a word form outside the sixth/third
            # forms, e.g. "a quarter of a checker").
            continue
        values = n_values if isinstance(n_values, list) else [n_values]
        allowed = NON_LITERAL_BOUNDS.get(entry.key, {})
        for value in values:
            if _matches(value, candidates):
                continue
            if any(abs(value - bound) < EPS for bound in allowed):
                continue
            problems.append(
                f"{entry.key} (limits.ts:{entry.line}): n value {value!r} matches "
                f"no number in its sentence {candidates!r}:\n  {entry.sentence!r}"
            )
        checked += 1
    assert checked >= 15, (
        f"expected a real number check over many limits, only checked {checked}"
    )
    assert not problems, (
        "a limit's number must match the number its sentence states:\n"
        + "\n".join(problems)
    )


def test_limits_keys_referenced_exist() -> None:
    """Every literal LIMITS["..."] / LIMITS[`...`] key used in pieces/*.ts exists.

    Dynamic `LIMITS[key]` lookups and interpolated template keys (e.g.
    `LIMITS[`P305.${aspect}`]`) are not literal references and are not checked.

    The inverse guard — every LIMITS entry IS read by its check/helper, never
    left declarative-only — is now CLOSED and enforced by
    `test_every_limit_is_read_by_its_check` (`P112.still` is exempted there as
    unmeasured-only).
    """
    limits = _parse_limits()
    dangling: list[str] = []
    referenced = 0
    for path in sorted(PIECES_DIR.glob("*.ts")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in _LIMITS_REF_RE.finditer(line):
                key = next(group for group in match.groups() if group is not None)
                referenced += 1
                if key not in limits:
                    rel = path.relative_to(ROOT)
                    dangling.append(f"{rel}:{lineno}: LIMITS[{key!r}]")
    assert referenced > 0, "no literal LIMITS[...] references found in pieces/*.ts"
    assert not dangling, (
        "pieces/*.ts references a LIMITS key missing from limits.ts:\n"
        + "\n".join(dangling)
    )


# Keys read via a dynamic reference that no literal string reproduces.
# `LIMITS[`P305.${aspect}`]` in piece-3.spec.ts expands to these two keys.
DYNAMIC_READS: dict[str, str] = {
    "P305.width": "piece-3.spec.ts LIMITS[`P305.${aspect}`]",
    "P305.length": "piece-3.spec.ts LIMITS[`P305.${aspect}`]",
}

# Keys no check can read: P112 is unmeasured-only (emits unmeasured, never a
# numeric pass/fail comparison).
UNREAD_BY_DESIGN: dict[str, str] = {
    "P112.still": (
        "unmeasured-only check — no numeric limit to read (the 5 s spec "
        "statement is a detection-window prose, implemented as a 12 s give-up "
        "budget, not a pass/fail limit)"
    ),
}


def _referenced_keys() -> set[str]:
    """Keys whose dotted literal string `"P<digits>.<aspect>"` appears in pieces/*.ts.

    Covers `LIMITS["key"]` / `LIMITS['key']` / `LIMITS[`key`]` literal reads AND
    helper-argument reads (`number("P202.covered")`, `range("P207.wide")`), which
    pass the key as a string literal. Dynamic `${}`-templated keys (P305.width/
    P305.length) are not reproduced as a literal and are handled by DYNAMIC_READS.
    """
    limits = _parse_limits()
    keys: set[str] = set()
    for path in sorted(PIECES_DIR.glob("*.ts")):
        if path.name == "limits.ts":
            continue
        text = path.read_text(encoding="utf-8")
        for key in limits:
            if re.search(r"[\"'`]" + re.escape(key) + r"[\"'`]", text):
                keys.add(key)
    return keys


def test_every_limit_is_read_by_its_check() -> None:
    """Every LIMITS entry is read by its check/helper (never declarative-only).

    The operator's rule: "The checks read their numbers from [limits.ts]." A limit no
    check reads is declarative-only — editing limits.ts would not change any
    check. This test fails on exactly that: a key whose dotted string literal
    never appears in pieces/*.ts (outside limits.ts), unless it is a dynamic
    `${}`-templated read (DYNAMIC_READS) or genuinely unreadable by design
    (UNREAD_BY_DESIGN).
    """
    limits = _parse_limits()
    read = _referenced_keys() | set(DYNAMIC_READS)
    unread = [
        f"{key} (limits.ts:{entry.line}): never read by any check/helper"
        for key, entry in limits.items()
        if key not in read and key not in UNREAD_BY_DESIGN
    ]
    assert not unread, (
        "every limit must be read by its check (edit the check to read "
        'LIMITS["<key>"].n, or add the key to DYNAMIC_READS/UNREAD_BY_DESIGN '
        "with a reason):\n" + "\n".join(unread)
    )

"""Feedback-override and chunk-completion leaves for the challenge adapter.

Extracted verbatim from harness/adapters/challenge/__init__.py
(WO-LI15-I1B STAGE 1B) and re-exported there, so every name stays
resolvable as harness.adapters.challenge.<name>.

STAGE 2B (WO-LI15-I2B) adds FeedbackMixin: the feedback-voice method group
moved out of ChallengeRunner, which inherits the mixin, so every self./cls.
cross-call resolves through the MRO with zero call-site changes. This module
must not import from the package __init__ -- the package __init__ imports
this module. The gate/tester class attributes the classmethods read
(_CONF_KEY_RE, _GATE_TOKEN_KEY_RE, _TESTER_CONF_PREFIXES,
_TESTER_CONF_EXACT, _HARNESS_INFRA_CHECK_RE) stay on ChallengeRunner and
resolve via cls.

_build_pass_verdict became a @classmethod in the move (orchestrator decision,
WO-LI15-I2B): its two sibling calls were hardcoded to the ChallengeRunner
global, which does not exist in this module; cls. resolves them through the
MRO. No subclass of ChallengeRunner exists, so behavior is identical.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import datetime as _dt
import json
from pathlib import Path
import re
from typing import Any

from .constants import (
    _CHUNK_STUB_FILE,
    _CONSTRAINTS,
    _EXCUSE_ELIMINATOR,
    _FEEDBACK_HEADER_FIRST,
    _FEEDBACK_HEADER_REPEAT,
    _FIXED_OPENER_MANY,
    _FIXED_OPENER_MANY_BACKEND,
    _GRADER_DIR,
    _FIXED_OPENER_ONE,
    _FIXED_OPENER_ONE_BACKEND,
    _PACK,
    _SPEC,
    _PASS_VERDICT_MAX_LISTED,
    _BROKE_EARLIER_HEADER,
    _REGRESSION_HEADER,
    _STUB_SENTINEL,
    _TEAM_EXCUSE_ELIMINATOR,
    _TEAM_HEADER,
    _TEAM_HEADER_AI,
    _TEAM_HEADER_ALONE,
    _TEAM_HEADER_ENGINE,
    _TEAM_HEADER_SERVER,
    _TEAM_REGRESSION_HEADER,
)
from .exceptions import MissingFeedbackOverrideError
from .stages import (
    _REFUSAL_ASPECTS,
    check_id,
    finding_message,
    is_brief,
    refusal_aspect,
    refusal_route,
)


# One backend team header per backend phase, keyed by the phase-plan index
# (phase 1 = engine, 2 = AI, 3 = server — the phase plan's fixed order).
_BACKEND_TEAM_HEADERS = {
    1: _TEAM_HEADER_ENGINE,
    2: _TEAM_HEADER_AI,
    3: _TEAM_HEADER_SERVER,
}


def load_feedback_overrides(path: Path) -> dict[str, dict[str, str]]:
    """Load `grader/feedback.json` — the human-written symptom line per gate.

    THE CONTRACT. Keys are a gate's bracket token (`"E08"`, `"F12"`), a
    conformance sub-check key (`"REQ-STATE/state.pip"`), or the exact raw check
    string. Values are ONE complaint per line (a general line may list what a
    part of the game should look like under it), in one of two voices: a person
    playing the game describing WHAT THEY SAW (the tester), or a software team
    integrating against the app describing what their tooling and API reads
    could not find or got wrong (the team) — the SYMPTOM, never the cause and
    never the fix. A token key covers every test sharing that token, which is
    the normal case and is deliberately coarse: a coarser report reveals less.

    WHY A FILE AND NOT DERIVED TEXT. The derived string is the test title, and a
    test title states the RULE ("a checker on the bar counts a full 25 pips").
    Handing that to the model after a failure answers the question the gate
    exists to ask. A human writes these once; the grader never generates them.

    SINGLE-SYSTEM (WO-FEEDBACK-VOICE-3, 2026-08-30). This file is the ONLY source
    of what the model hears. There is NO title-derived fallback: a gate with no
    override RAISES `MissingFeedbackOverrideError` when humanised. Completeness
    is enforced before a run starts (bench preflight) and pinned by a test, so
    a missing key is a misconfiguration, not a graceful degradation.

    TWO LINES PER GATE (schema 2, 2026-09-02). Each value is an object with
    `first` (the player's first report) and `repeat` (the same fault seen again
    on a replay, after a failed fix). The returned mapping is
    ``{gate: {"first": ..., "repeat": ...}}``.

    WHY TWO. Byte-identical text across attempts returns zero new information —
    a failed fix reads exactly like a fix never attempted. WO-FEEDBACK-1 solved
    that by appending the grader's own assertion text on a repeat, which worked
    and LEAKED: an assertion states the rule, the one thing this file exists to
    withhold. A second human line carries the gradient without the leak.

    LOADER TOLERANCE. The loader itself still returns `{}` on a missing or
    unreadable file rather than raising, so a broken file surfaces as a
    completeness failure at the preflight/test boundary with a clear name —
    not as an opaque exception mid-load. The hard-fail lives at the humanise
    call, not in the loader. A gate whose entry is malformed or is missing
    either line is DROPPED rather than half-loaded, so it reports as missing at
    that same boundary instead of failing later with a partial record.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    gates = raw.get("gates") if isinstance(raw, dict) else None
    if not isinstance(gates, dict):
        return {}
    loaded: dict[str, dict[str, str]] = {}
    for key, value in gates.items():
        if not isinstance(value, dict):
            continue
        # Ends trimmed, inside kept: a general line lists its expectation on
        # lines of its own (operator, 2026-11-11), exactly as the `.md` source
        # the model hears it.
        first = str(value.get("first", "")).strip()
        repeat = str(value.get("repeat", "")).strip()
        if not first or not repeat:
            continue
        loaded[str(key)] = {"first": first, "repeat": repeat}
    return loaded


def _key_from_base(base: str) -> str:
    """Reconstruct a gate KEY from a `failures/*.md` filename base.

    Inverse of the emit scheme that wrote `grader/feedback.json` out as one
    `.md` per line: `/` in a key became `-` in the filename, so `REQ-STATE/
    state.pip` emitted as `REQ-STATE-state.pip.md`. The `REQ-<PHASE>` prefix
    is the only place a real `-` precedes the key's own `/`, so the first
    `-` after it is the one to undo. Bracket tokens (`G-01` → `G01`) simply
    drop their separator.
    """
    m = re.match(r"^(REQ-[A-Z]+)-(.*)$", base)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return base.replace("-", "", 1)


#: The longest told line delivered whole. 1000 since 2026-11-11: a general line
#: states the whole expectation for a part of the game (the operator: "the triangles
#: aren't drawn right, I expect …" as one list), not one symptom per check, and
#: runs to ~800 characters. A written line longer than this fails
#: tests/test_challenge_feedback_channels.py rather than being cut at delivery.
TOLD_LINE_CAP = 1000


def load_feedback_overrides_from_failures(
    prompts_dir: Path,
) -> dict[str, dict[str, str]]:
    """Load the per-gate symptom lines from `<prompts_dir>/failures/*.md`.

    THE RUNTIME SOURCE (WO-LI-EXTRACT-FAILURE-PROMPTS). The text that used to
    live in `grader/feedback.json` now lives as one `.md` file per line —
    `<base>.md` is a gate's `first` line, `<base>-repeat.md` its `repeat` —
    with `<base>` mapped back to the gate key by `_key_from_base`. The JSON
    file remains on disk for the preflight/completeness tooling; this loader
    is what the repair loop hears.

    BYTE-IDENTICAL BY CONSTRUCTION. Only trailing newlines are stripped
    (`.rstrip("\\n")`, matching `PromptPack.text`); no whitespace
    normalization — the files hold the exact sentence the model reads.

    Same tolerance contract as `load_feedback_overrides`: a missing directory
    returns `{}`, and a gate missing either line is DROPPED rather than
    half-loaded, so it surfaces as a completeness failure at the
    preflight/test boundary instead of a partial record mid-run.
    """
    failures_dir = Path(prompts_dir) / "failures"
    if not failures_dir.is_dir():
        return {}
    loaded: dict[str, dict[str, str]] = {}
    for path in sorted(failures_dir.glob("*.md")):
        stem = path.stem
        is_repeat = stem.endswith("-repeat")
        base = stem[: -len("-repeat")] if is_repeat else stem
        key = _key_from_base(base)
        text = path.read_text(encoding="utf-8").rstrip("\n")
        loaded.setdefault(key, {})["repeat" if is_repeat else "first"] = text
    return {k: v for k, v in loaded.items() if v.get("first") and v.get("repeat")}


def load_general_lines(prompts_dir: Path) -> dict[str, dict[str, Any]]:
    """The GENERAL lines: one per part of the board (operator, 2026-11-11/12).

    `<prompts_dir>/general/parts.json` names each part's member findings (gate
    or gate.aspect) and its BIG findings; `general/<part>.md` holds the line. A
    part is told as its general line only while one of its big findings fails —
    the picture is wrong — and only the first round it is: after that each
    finding tells its own specific line (operator, 2026-11-13), so a general line
    has no repeat form. Missing directory: no general lines.
    """
    root = Path(prompts_dir) / "general"
    spec_path = root / "parts.json"
    if not spec_path.is_file():
        return {}
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    parts: dict[str, dict[str, Any]] = {}
    for part, entry in spec.items():
        if part.startswith("_"):
            continue
        members = frozenset(entry["members"])
        parts[part] = {
            "line": (root / f"{part}.md").read_text(encoding="utf-8").rstrip("\n"),
            "members": members,
            "big": frozenset(entry["big"]),
            "gates": frozenset(k.split(".", 1)[0] for k in members),
        }
    return parts


def gate_tokens_in_suite(gates_dir: Path) -> set[str]:
    """Every `[XXX]` gate token declared by a graded gate file.

    Scanned from the source files rather than from a roster so this needs no
    `npx` and cannot go stale against a roster captured for some other run.
    The graded surface is `backend/`, `frontend/` and `conformance/` — `meta/`
    grades the grader, not the candidate, and is deliberately excluded.
    """
    pattern = re.compile(r'["\'`]\s*\[([A-Z]+[0-9]*)\]')
    found: set[str] = set()
    for directory in _SPEC.grader_phases:
        root = gates_dir / directory
        if not root.is_dir():
            continue
        for path in root.rglob("*.ts"):
            found.update(pattern.findall(path.read_text(encoding="utf-8")))
    # The pre-gate's test titles carry `[CONF]`, but its findings are named by
    # their REQ key (`conformance:REQ-…/…`) and told by those keys' own lines;
    # `[CONF]` itself is never told (no catch-all since 2026-11-24).
    found.discard("CONF")
    return found


def missing_feedback_overrides(gates_dir: Path) -> set[str]:
    """Gate tokens in the graded suite that have NO human-written symptom line.

    WO-FEEDBACK-VOICE-3: completeness is mandatory. Any token returned here is a
    gate that — absent an override — would have fallen back to its LEAKY
    title-derived text. The old fallback is deleted, so every returned token is
    a gate whose repair-loop message cannot be built: preflight refuses to start
    a run that returns non-empty, and the test suite refuses to go green.
    """
    tokens = gate_tokens_in_suite(gates_dir)
    overrides = load_feedback_overrides(gates_dir / "feedback.json")
    return {t for t in tokens if t not in overrides}


def count_stub_sentinels(path: Path) -> int | None:
    """Occurrences of the scaffold stub sentinel in ``path``; None if unreadable."""
    try:
        return path.read_text(encoding="utf-8").count(_STUB_SENTINEL)
    except OSError:
        return None


def build_chunk_completion(
    *,
    chunk_reports: Sequence[Mapping[str, Any]],
    expected: int,
    worktree: Path | None = None,
) -> list[dict[str, Any]]:
    """Fold ``chunk_reports`` into one operator-facing row per build chunk.

    THREE STATES, NOT TWO (plus ``seeded``: a resumed cell's phases up to its
    check-point, whose code came from the check-point's tree). `chunk_reports.append(report)` runs BEFORE the
    chunked driver's `exit_code != 0` early return, so a chunk that died still
    carries an entry while every chunk after it carries none:

      complete     entry, exit_code 0    - the drive ran to a clean idle
      died         entry, exit_code != 0 - it ran and the drive ended badly
      not_reached  no entry at all       - it never got a turn

    THE STATE IS THE TRANSPORT'S VERDICT, NOT THE MODEL'S (WO-MARKER-RIP,
    2026-09-09). `complete` used to mean "the model printed CHUNK FINISHED",
    which a model could print having written nothing and withhold having
    written everything. It now means the drive reached idle without a
    transport failure — an event the harness observes rather than a claim it
    is handed. `stubs_remaining` beside it is what says whether the work was
    actually done.

    Collapsing the last two into one "incomplete" list is what makes an
    operator read "4, 5, 6 are broken" when the truth is "4 broke, and 5 and 6
    never started because of it". Naming the culprit is the whole value.
    """
    by_index: dict[int, Mapping[str, Any]] = {}
    for report in chunk_reports or ():
        idx = report.get("chunk")
        if isinstance(idx, int):
            by_index[idx] = report

    rows: list[dict[str, Any]] = []
    for index in range(1, max(0, int(expected)) + 1):
        report = by_index.get(index)
        stub_file = _CHUNK_STUB_FILE.get(index)
        stubs = None
        if stub_file is not None and worktree is not None:
            stubs = count_stub_sentinels(worktree / stub_file)

        if report is None:
            rows.append(
                {
                    "chunk": index,
                    "state": "not_reached",
                    "nudges": 0,
                    "reason": None,
                    "stub_file": stub_file,
                    "stubs_remaining": stubs,
                }
            )
            continue

        if report.get("seeded") is True:
            # A RESUMED cell's phases up to its check-point: their code is the
            # seeded tree, nothing was driven here (runner, resume_phase).
            rows.append(
                {
                    "chunk": index,
                    "state": "seeded",
                    "nudges": 0,
                    "reason": None,
                    "stub_file": stub_file,
                    "stubs_remaining": stubs,
                }
            )
            continue

        clean = int(report.get("exit_code", 0) or 0) == 0
        rows.append(
            {
                "chunk": index,
                "state": "complete" if clean else "died",
                # Recovery pressure on this chunk: how many times the harness
                # re-drove it after an upstream proxy terminal. Zero on a chunk
                # that ran straight through.
                "nudges": int(report.get("recovery_nudges", 0) or 0),
                # Why the drive ended badly. `killed_reason` names the real
                # cause (run_timeout / turn_stalled); exit_code alone would say
                # only "not zero", which tells an operator nothing actionable.
                "reason": None
                if clean
                else (report.get("killed_reason") or _died_reason(report)),
                "stub_file": stub_file,
                "stubs_remaining": stubs,
            }
        )
    return rows


def _died_reason(report: Mapping[str, Any]) -> str:
    """Best available explanation for a chunk whose drive ended badly."""
    exit_code = report.get("exit_code")
    if isinstance(exit_code, int) and exit_code != 0:
        return f"exit_code={exit_code}"
    return "no_exit_signal"


def _default_progress(message: str) -> None:
    stamp = _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    print(f"[bg] {stamp} {message}", flush=True)


# ── A SETUP THAT DID NOT TAKE ───────────────────────────────────────────────
#
# The grader marks a gate whose debug-endpoint setup was refused or dropped
# (grader/lib/harness.ts SETUP_REFUSED) before it judges any behaviour. The
# gate's own line would then be false — it describes a player experience that
# never happened ("I picked the hard computer, refreshed the page…", run
# 1790183923). What IS true is what an integrating team saw: they set a
# position through the app's debug endpoint and it did not read back. Said in
# the team's voice, naming the fields the grader found missing.
SETUP_REFUSED = "SETUP REFUSED"
_ASPECT_RE = re.compile(r"\[aspect: ([a-z]+)\]")
_SETUP_FIELDS_RE = re.compile(
    r"did not take (?P<missed>.+?)(?: \(sent (?P<sent>.+?)\))?(?: \[error: (?P<error>.*)\])?$"
)
_SETUP_HTTP_RE = re.compile(r"answered HTTP (?P<code>\d{3})")
# A roll queued through the debug endpoint that the roll after it never used
# (grader lib/harness.ts assertRollTook). A roll has no fields to read back, so
# it gets its own sentence: what was queued, and what came up.
_SETUP_ROLL_RE = re.compile(
    r"/api/debug/roll did not take dice \(sent (?P<sent>[^)]*)\) \[rolled (?P<rolled>.*?)\](?: \[moment: (?P<moment>[a-z]+)\])?"
)
_ROLL_LINE_FIRST = "They queued a roll of {sent} through your app's debug endpoint, and {moment} came up {rolled}."
_ROLL_LINE_REPEAT = "They queued {sent} through your debug endpoint again, and {moment} still came up {rolled}."


def _dice_words(text: str) -> str:
    """'3, 5' -> '3 and 5'; '4, 4, 4, 4' -> '4, 4, 4 and 4'."""
    if "[" in str(text):
        # Not a plain list of dice (e.g. [[6,5],6]): said as the answer carried it,
        # without the extra die, which differs every time and would repeat the line.
        try:
            parsed = json.loads(str(text))
        except ValueError:
            return str(text).strip()
        inner = (
            parsed[0]
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], list)
            else None
        )
        if inner is not None:
            return f"a list holding the list [{', '.join(str(n) for n in inner)}] instead of the dice themselves"
        return str(text).strip()
    nums = [n.strip() for n in str(text).split(",") if n.strip()]
    return nums[0] if len(nums) == 1 else ", ".join(nums[:-1]) + " and " + nums[-1]


_ROLL_MOMENT_PHRASES = {
    "opening": "the opening throw",
    "computer": "the computer's roll",
    "white": "your roll",
}


# THE WHOLE RULE AT THE MOMENT IT SWINGS (12-23, run 1798000481): the model
# alternated three times between the opening throw ignoring the queue and the
# computer's opening turn using it. Each line now carries the other half.
_ROLL_MOMENT_RULES = {
    "opening": (
        " The opening throw takes a queued roll as the player's die then the computer's;"
        " the computer's opening turn that follows plays those two numbers and throws"
        " nothing, so a later queued roll waits for the next throw."
    ),
}


def _roll_moment_phrase(moment: str | None) -> str:
    """The refused roll's moment in words, or 'the roll that followed' when unknown."""
    return _ROLL_MOMENT_PHRASES.get(moment, "the roll that followed")


# Names what they SENT, because the request is the finding: a whole position
# and a one-field update are different calls (run 1790191629 — told "a
# position", the model tested a full board, saw it work, and never tried the
# one-field update the gate had sent).
_SETUP_LINE_FIRST = (
    "They sent your app's debug endpoint {sent} to set up something they were checking, "
    "and it didn't take: {missed} didn't read back as what they sent."
)
_SETUP_LINE_REPEAT = (
    "They sent your debug endpoint {sent} again and it still didn't take: "
    "{missed} still didn't read back as what they sent."
)
# A body carrying the board is a whole position; anything less is an update of
# just those fields.
_POSITION_KEYS = {"points", "bar", "off"}


def _describe_sent(keys: list[str]) -> str:
    if _POSITION_KEYS <= set(keys):
        return "a whole game position"
    quoted = ", ".join(f'"{k}"' for k in keys)
    return f"an update with just {quoted}"


# ── THE APP ANSWERED AN API CALL WITH AN ERROR ─────────────────────────────
#
# When a check failed because the app answered one of its own API calls with an
# error status, that status and the app's own error text ARE the finding — what
# an integrating team pastes into a bug report. The gate's line described
# something downstream instead: run 1790183923 turned one "HTTP 500 from POST
# /api/new: EROFS …" into "their automation fell over while reading your page"
# and thirty tag complaints, and the model never learned the call was failing.
_HTTP_ERROR_RES = (
    re.compile(
        r"HTTP (?P<code>\d{3}) from (?P<method>GET|POST) (?P<path>/\S*?):?\s(?P<detail>.*)"
    ),
    re.compile(r"(?P<method>GET|POST) (?P<path>/\S+) failed \((?P<code>\d{3})\)"),
)
_HTTP_LINE_FIRST = "When they called {method} {path} on your app it answered HTTP {code} instead of the game state{detail}."
_HTTP_LINE_REPEAT = (
    "They called {method} {path} again and it still answers HTTP {code}{detail}."
)


def http_error_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a failed API call, or None when none is recorded."""
    first = str(observed or "").strip().split("\n", 1)[0]
    for rx in _HTTP_ERROR_RES:
        if m := rx.search(first):
            if not m.group("code").startswith(("4", "5")):
                return None
            raw = (m.groupdict().get("detail") or "").strip()
            detail = f' — the response said: "{raw[:140]}"' if raw else ""
            template = _HTTP_LINE_REPEAT if pass_kind == "repeat" else _HTTP_LINE_FIRST
            return template.format(
                method=m.group("method"),
                path=m.group("path"),
                code=m.group("code"),
                detail=detail,
            )
    return None


# ── A CALL THAT GOT NO ANSWER AT ALL ────────────────────────────────────────
#
# The sibling of the block above, for the other half of a failed call: the app
# never answered — the connection was refused, the socket reset — so there is no
# status to report. The grader marks it (grader/lib/harness.ts NO_ANSWER) with
# the call's method and path; without this, the finding fell through to the
# check's own line, which describes something downstream that never happened.
NO_ANSWER = "NO ANSWER"
_NO_ANSWER_RES = re.compile(r"NO ANSWER:\s*(?P<method>GET|POST)\s+(?P<path>/\S+)")
_NO_ANSWER_FIRST = "When they called {method} {path} on your app, nothing answered — the connection failed."
_NO_ANSWER_REPEAT = "They called {method} {path} again and still nothing answered."


def no_answer_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a call that got no answer at all, or None."""
    text = finding_message(observed)
    if NO_ANSWER not in text:
        return None
    m = _NO_ANSWER_RES.search(text)
    if not m:
        return None
    template = _NO_ANSWER_REPEAT if pass_kind == "repeat" else _NO_ANSWER_FIRST
    return template.format(method=m.group("method"), path=m.group("path"))


# ── A MOVE A CHECK PLAYED TO SET UP ITS POSITION, THAT DID NOT TAKE ──────────
# Checks play to their positions (class C08). A scripted move the build refuses
# leaves the check judging a turn that never happened; the grader marks it
# (grader/lib/harness.ts MOVE_REFUSED) with the move, and it is told as what the
# team saw, whatever check met it (run 1795614488 a3: G39 told the computer
# "moved 0 pips" of a turn it never had, because its server refused 3->2).
MOVE_REFUSED = "MOVE REFUSED"
_MOVE_REFUSED_RE = re.compile(
    r"MOVE REFUSED:\s*(?P<frm>\d+)->(?P<to>\d+) with the (?P<die>\d)"
    r"(?:\s*\[position: (?P<pos>[^\]]+)\])?"
)
_MOVE_REFUSED_FIRST = "They played {frm}->{to} with the {die} through your server, a legal move in that position, and it did not take."
_MOVE_REFUSED_REPEAT = "They played {frm}->{to} with the {die} through your server again, and it still did not take."
# The position it was refused in, from the grader's `[position: …]` (grader/lib/harness.ts
# describePosition): proof run 1796155153 heard the move three rounds without the position
# and never found it (open issue O-007, 2026-12-01).
_MOVE_REFUSED_WHERE = " The position: {pos}."


def move_refused_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a setup move the build refused, or None."""
    text = finding_message(observed)
    if MOVE_REFUSED not in text:
        return None
    m = _MOVE_REFUSED_RE.search(text)
    if not m:
        return None
    template = _MOVE_REFUSED_REPEAT if pass_kind == "repeat" else _MOVE_REFUSED_FIRST
    line = template.format(frm=m.group("frm"), to=m.group("to"), die=m.group("die"))
    if m.group("pos"):
        line += _MOVE_REFUSED_WHERE.format(pos=m.group("pos").strip())
    return line


# ── A PRESS OF ROLL THAT ROLLED NOTHING ─────────────────────────────────────
# The grader marks it (grader/lib/harness.ts ROLL_DEAD) wherever it happens; the
# gate's own line would describe a later step the player never reached.
ROLL_DEAD = "ROLL DEAD"
_ROLL_DEAD_FIRST = "I pressed Roll and nothing happened."
_ROLL_DEAD_REPEAT = "I pressed Roll again and still nothing happened."


BOARD_RESTLESS = "BOARD RESTLESS"
_RESTLESS_FIRST = "The board never stops moving — the pieces keep shifting on their own, even when I'm not doing anything."
_RESTLESS_REPEAT = "The board still keeps shifting on its own; the pieces never settle."


def restless_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a board whose pieces never hold still, or None."""
    if BOARD_RESTLESS not in finding_message(observed):
        return None
    return _RESTLESS_REPEAT if pass_kind == "repeat" else _RESTLESS_FIRST


def roll_dead_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a press of Roll that rolled nothing, or None."""
    if ROLL_DEAD not in finding_message(observed):
        return None
    return _ROLL_DEAD_REPEAT if pass_kind == "repeat" else _ROLL_DEAD_FIRST


# ── A SERVER THAT NEVER CAME UP ──────────────────────────────────────────────
# The grader marks a build's server failing to come up (grader/lib/harness.ts
# SERVER_NOT_UP) — it exited before healthy, the /health timeout expired, or the
# build declared no entrypoint. The gate's own line would describe a later step
# the check never reached; what is true is that the team started the server for
# this check and it never came up.
SERVER_NOT_UP = "SERVER NOT UP"
_SERVER_NOT_UP_RE = re.compile(r"SERVER NOT UP:\s*([^\n]+)")
_SERVER_NOT_UP_FIRST = (
    "They started your server for this check and it never came up: {what}."
)
_SERVER_NOT_UP_REPEAT = (
    "They started your server again and it still never came up: {what}."
)


def server_not_up_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a server that never came up, or None."""
    text = finding_message(observed)
    if SERVER_NOT_UP not in text:
        return None
    m = _SERVER_NOT_UP_RE.search(text)
    what = m.group(1).strip() if m else "the server never became healthy"
    template = _SERVER_NOT_UP_REPEAT if pass_kind == "repeat" else _SERVER_NOT_UP_FIRST
    return template.format(what=what)


# ── A CLICK THAT NEVER LANDED ───────────────────────────────────────────────
# The grader marks it (CLICK MISSED) wherever a click cannot reach what it aimed
# at — something lay over the target, or the target kept moving. The gate's own
# line would describe a later step the player never reached.
CLICK_MISSED = "CLICK MISSED"
_CLICK_COVERED_FIRST = "I tried to click {thing}, but something on screen lay over it, so my click never reached it."
_CLICK_COVERED_REPEAT = (
    "I tried to click {thing} again and something still lies over it."
)
_CLICK_MOVING_FIRST = (
    "I tried to click {thing}, but it kept moving, so my click never landed on it."
)
_CLICK_MOVING_REPEAT = (
    "I tried to click {thing} again and it still wouldn't hold still."
)


def _click_missed_parts(observed: str) -> tuple[str, str, str] | None:
    """`(kind, label, cause)` read off a CLICK MISSED finding, or None.

    The marker is thrown as `CLICK MISSED: <kind>: <cause>`, and a button names
    itself in the middle: `CLICK MISSED: button: <label>: <cause>`. The kind is
    the first field, the cause the last, so a label carrying a colon of its own
    stays whole. Anything that does not read as one of the kinds and causes the
    marker is defined for is declined: a player line invented from a shape this
    module does not understand would be a false report.
    """
    text = finding_message(observed)
    if CLICK_MISSED not in text:
        return None
    fields = [f.strip() for f in text.split(CLICK_MISSED, 1)[1].split(":") if f.strip()]
    if len(fields) < 2:
        return None
    kind, cause = fields[0], fields[-1]
    if kind not in ("piece", "hint", "button") or cause not in ("covered", "moving"):
        return None
    label = ": ".join(fields[1:-1]) if kind == "button" else ""
    return kind, label, cause


def _click_missed_thing(kind: str, label: str) -> str:
    """What the player says they tried to click."""
    if kind == "piece":
        return "my piece"
    if kind == "hint":
        return "a move hint"
    return f"the {label} button" if label else "the button"


def click_missed_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a click that never landed on what it aimed at, or None."""
    parts = _click_missed_parts(observed)
    if parts is None:
        return None
    kind, label, cause = parts
    if cause == "covered":
        template = (
            _CLICK_COVERED_REPEAT if pass_kind == "repeat" else _CLICK_COVERED_FIRST
        )
    else:
        template = (
            _CLICK_MOVING_REPEAT if pass_kind == "repeat" else _CLICK_MOVING_FIRST
        )
    return template.format(thing=_click_missed_thing(kind, label))


def setup_refusal_line(observed: str, *, pass_kind: str) -> str | None:
    """The true line for a refused setup, or None when the gate's setup took."""
    text = str(observed or "")
    if SETUP_REFUSED not in text:
        return None
    first = text[text.index(SETUP_REFUSED) :].split("\n", 1)[0]
    if r := _SETUP_ROLL_RE.search(first):
        template = _ROLL_LINE_REPEAT if pass_kind == "repeat" else _ROLL_LINE_FIRST
        return template.format(
            sent=_dice_words(r.group("sent")),
            rolled=_dice_words(r.group("rolled")),
            moment=_roll_moment_phrase(r.group("moment")),
        ) + _ROLL_MOMENT_RULES.get(r.group("moment") or "", "")
    if h := _SETUP_HTTP_RE.search(first):
        if pass_kind == "repeat":
            return f"They sent your debug endpoint the same setup again and it still answers HTTP {h.group('code')}."
        return (
            "They sent your app's debug endpoint a request to set up something they were checking, "
            f"and it answered HTTP {h.group('code')}."
        )
    m = _SETUP_FIELDS_RE.search(first)
    missed = (
        ", ".join(f'"{k.strip()}"' for k in m.group("missed").split(","))
        if m
        else "what they set"
    )
    sent_keys = (
        [k.strip() for k in m.group("sent").split(",")] if m and m.group("sent") else []
    )
    sent = _describe_sent(sent_keys) if sent_keys else "a request"
    template = _SETUP_LINE_REPEAT if pass_kind == "repeat" else _SETUP_LINE_FIRST
    said = (
        f' The response said: "{m.group("error").strip()[:140]}".'
        if m and m.group("error")
        else ""
    )
    return template.format(sent=sent, missed=missed) + said


class FeedbackMixin:
    @classmethod
    def _check_looks(cls) -> dict[str, str]:
        """Where each check looks — "page" or "code" (grader/checks.json), loaded once."""
        cached = getattr(cls, "_CHECK_LOOKS_CACHE", None)
        if cached is None:
            data = json.loads((_GRADER_DIR / "checks.json").read_text(encoding="utf-8"))
            cached = {
                key: str(entry.get("looks", "page"))
                for key, entry in (data.get("checks") or {}).items()
                if isinstance(entry, dict)
            }
            cls._CHECK_LOOKS_CACHE = cached
        return cached

    @classmethod
    def _team_keys(cls) -> frozenset[str]:
        """Page checks and aspects the software team tells (grader/voices.json), loaded once."""
        cached = getattr(cls, "_TEAM_KEYS_CACHE", None)
        if cached is None:
            data = json.loads((_GRADER_DIR / "voices.json").read_text(encoding="utf-8"))
            cached = frozenset(str(k) for k in data.get("team") or [])
            cls._TEAM_KEYS_CACHE = cached
        return cached

    @classmethod
    def feedback_channel(cls, check: str, aspect: str | None = None) -> str:
        """`"tester"` or `"team"` for one check (and, given, the aspect it names).

        WHO TELLS WHAT (operator, 2026-11-17): the software team does the heavy
        lifting — every check that looks at the code underneath is theirs, by
        where the check looks (grader/checks.json "looks"), never by a hand list;
        a page check, or one of its aspects, in grader/voices.json is theirs
        too. The player says only what a person sees and does on the page.
        Single source of truth."""
        m = cls._CONF_KEY_RE.match(str(check or "").strip())
        if not m:
            token = cls._GATE_TOKEN_KEY_RE.match(str(check or "").strip())
            if not token:
                return "tester"
            gate = token.group(1)
            team = cls._team_keys()
            if cls._check_looks().get(gate) == "code" or gate in team:
                return "team"
            if aspect and f"{gate}.{aspect}" in team:
                return "team"
            return "tester"
        key = m.group(1)
        if key.startswith(cls._TESTER_CONF_PREFIXES):
            return "tester"
        if any(
            key == exact or key.startswith(f"{exact} ")
            for exact in cls._TESTER_CONF_EXACT
        ):
            return "tester"
        return "team"

    @classmethod
    def _is_backend_phase(cls, phase_index: int, layer: int | None) -> bool:
        """A phase is backend-only when it is engine (1), AI (2) or server (3).

        THE ONE PLACE the telling branches on phase. The phase plan fixes the three
        backend phases at indices 1..3 and they declare no grader layer; every
        later phase is a frontend phase (a layered phase, or a layer-less piece
        phase whose grade is its page/board checks). A backend phase's grade is its
        backend check set alone — no page/layer checks — so the player never plays
        there and the team speaks alone. The ``layer is None`` clause keeps a
        synthetic layered fixture phase (layer 3) that happens to sit at a low
        index from being read as backend.
        """
        return phase_index <= 3 and layer is None

    @classmethod
    def _backend_team_header(cls, phase_index: int) -> str:
        """The team header for one backend phase, naming only what it checked."""
        try:
            return _BACKEND_TEAM_HEADERS[phase_index]
        except KeyError:
            raise ValueError(
                f"no backend team header for phase {phase_index}; a backend "
                "phase is exactly engine (1), AI (2) or server (3)"
            ) from None

    @classmethod
    def _feedback_overrides(cls) -> dict[str, dict[str, str]]:
        """Human-written symptom lines, keyed by gate token or exact check text.

        Cached on the class; read from the challenge's `prompts/failures/*.md`
        files — see `load_feedback_overrides_from_failures` for the contract.
        """
        cached = getattr(cls, "_FEEDBACK_OVERRIDES_CACHE", None)
        if cached is None:
            cached = load_feedback_overrides_from_failures(_PACK.dir)
            cls._FEEDBACK_OVERRIDES_CACHE = cached
        return cached

    @classmethod
    def _general_lines(cls) -> dict[str, dict[str, Any]]:
        """The general lines per part (`load_general_lines`), cached on the class."""
        cached = getattr(cls, "_GENERAL_LINES_CACHE", None)
        if cached is None:
            cached = load_general_lines(_PACK.dir)
            cls._GENERAL_LINES_CACHE = cached
        return cached

    @classmethod
    def _finding_key(cls, record: dict[str, Any]) -> str | None:
        """A problem as the parts file names it: `F30`, or `F30.short`."""
        gate = check_id(str(record.get("check", "")))
        if not gate:
            return None
        aspect = cls._complaint_aspect(record)
        return f"{gate}.{aspect}" if aspect else gate

    @classmethod
    def _general_part(
        cls, record: dict[str, Any], among: list[dict[str, Any]]
    ) -> str | None:
        """The part whose general line tells this problem this round, or None.

        BIG PICTURE OR DETAIL (operator, 2026-11-12). When a part's picture is
        wrong — one of its big findings fails among this round's problems — every
        finding of that part is told as the one general line. When only details
        are off, each tells its own line: a board that is close gets told what
        is left, not the whole list again.
        """
        key = cls._finding_key(record)
        if key is None:
            return None
        for part, spec in cls._general_lines().items():
            if key in spec["members"]:
                keys = {cls._finding_key(r) for r in among if isinstance(r, dict)}
                return part if keys & spec["big"] else None
        return None

    # A PREFERENCE IS HANDED BACK, NEVER GUESSED (operator, 2026-11-04). The cube's
    # house numbers are the build brief's choice, not something play reveals: a
    # model that misses them is not told "it doubles at the wrong moments" and
    # left to guess (runs 1793736621–1793780359 tuned thresholds for seventy
    # runs), it is given that part of the brief again, word for word, from
    # `prompts/respec/<gate>.md` (tests/test_respec.py pins it to the brief).
    @classmethod
    def _respec_text(cls, gate: str) -> str | None:
        # Read once per run (audit item 27): a held round's text never picks up a
        # file edited mid-run.
        cache = cls.__dict__.get("_RESPEC_CACHE")
        if cache is None:
            cache = {}
            cls._RESPEC_CACHE = cache
        if gate not in cache:
            path = _PACK.dir / "respec" / f"{gate}.md"
            cache[gate] = (
                path.read_text(encoding="utf-8").strip() if path.is_file() else None
            )
        return cache[gate]

    @classmethod
    def _respec_for(cls, visible: Sequence[dict[str, Any]]) -> list[str]:
        """The brief excerpts to hand back: a gate's, once, when one of its
        `[brief]` assertions — the ones that judge that excerpt (stages.py
        is_brief) — is told this round. Any other finding of the gate hands
        nothing back."""
        gates: list[str] = []
        for p in visible:
            gate = check_id(str(p.get("check", "")).strip())
            if not gate or gate in gates or cls._respec_text(gate) is None:
                continue
            if is_brief(p):
                gates.append(gate)
        # Gates that share one part of the brief (F24/G13 the stuck turn;
        # G11/G21/G35 when a double may be offered) hand it back once.
        texts = [text for g in gates if (text := cls._respec_text(g))]
        return list(dict.fromkeys(texts))

    @classmethod
    def _fill_seconds(cls, line: str, observed: str | None) -> str:
        """Substitute `{seconds}` in a symptom line from the grader's `observed`.

        ONE NUMBER, ONE PLACE — the same contract the nudge files use for
        `{write_limit}`. The sentence stays hand-written; only the duration is
        filled in, because only the grader knows how long it actually waited.

        A stall line without a real duration would be worse than one with no
        number at all: "it hung for 0 seconds" is a false report. So an
        unresolvable number degrades to the vaguer human phrasing rather than
        inventing a figure, and the tests pin that the stall path always
        supplies one.

        THE PLACEHOLDER CARRIES ITS UNIT. `{seconds}` renders as "63 seconds",
        not "63" — so the fallback can be a phrase ("a long while") and the
        sentence still reads as English either way. A bare number would leave
        the fallback as "a long while seconds".
        """
        line = cls._fill_seen(cls._fill_measured(line, observed), observed)
        if "{seconds}" not in line:
            return line
        m = re.search(r"(\d+)\s*s\b", str(observed or ""))
        filled = f"{m.group(1)} seconds" if m else "a long while"
        return line.replace("{seconds}", filled)

    @classmethod
    def _fill_measured(cls, line: str, observed: str | None) -> str:
        """Substitute `{measured}` with the grader's own finding, in its words.

        A team line that quotes the measurement is true by construction: the
        number is the one the check read off this build ("the off tray is 112 px
        wide; a point is 71 px"), never one a sentence guessed at. Taken from the
        failing assertion's message — its first line, without the markers, the
        "Error:" prefix or the test runner's "expected … to …" tail.
        """
        if "{measured}" not in line:
            return line
        first = str(observed or "").strip().split("\n", 1)[0]
        first = re.sub(r"^\w*Error:\s*", "", first)
        first = re.sub(
            r"\[(?:aspect|needs|seen):[^\]]*\]\s*|\[(?:setup|brief)\]\s*", "", first
        ).strip()
        first = re.split(r":\s*expected\b", first, maxsplit=1)[0].strip().rstrip(".")
        return line.replace("{measured}", first or "what their check measured")

    _SEEN_RE = re.compile(r"\[seen: ([^\]]+)\]")
    _SEEN_SLOT = re.compile(r"\{seen\|([^}]+)\}")

    @classmethod
    def _fill_seen(cls, line: str, observed: str | None) -> str:
        """Fill `{seen|fallback}` with what the check saw, in a player's words.

        A LINE NEVER LEANS ON WHAT THE MODEL WAS TOLD BEFORE (the operator,
        2026-12-01). "Some of the buttons and game info aren't on the right of
        the board, like I asked" pointed a model that may have been compacted at
        a brief it no longer holds; "the triangles reach less than half way …
        about nine-tenths of the way", told three rounds running, gave a target
        the model could not place itself against. The check says what this build
        shows in a player's words (`[seen: the difficulty setting and the New Game
        button]`, `[seen: the ones along the top reach only about a quarter of the
        way down the board …]`, grader/frontend/player-words.ts) and the line says
        it. Every slot carries the words it falls back to when the check could not
        measure (a guard test pins both).
        """
        if "{seen|" not in line:
            return line
        m = cls._SEEN_RE.search(finding_message(observed))
        return cls._SEEN_SLOT.sub(
            lambda slot: m.group(1).strip() if m else slot.group(1), line
        )

    @classmethod
    def _missing_aspect_key(cls, check: str, observed: Any = None) -> str | None:
        """The `<gate>.<aspect>` key a named aspect is missing, or None.

        A step that names its situation — `[aspect: arrived]` — must carry that
        situation's own told line. When `<gate>.<aspect>` is absent, the
        measurement is still valid but the grader's feedback data is
        misconfigured: the step must never be told, and must never fall back to
        the gate's general line (C21 root). So it is surfaced as a GRADER ALARM
        in `player_view.aspect_alarms` — the operator fixes the grader, the
        model is told nothing for it, and the grade CONTINUES so every other
        finding is still told.

        The BARE-gate miss still raises: a gate with no line at all has no
        `<gate>.x` to withhold the step for, and `_humanize_check` refuses to
        invent one.

        Mirrors `_humanize_check`'s own aspect detection exactly, so the two
        can never disagree about which key a finding names.
        """
        raw = str(check or "").strip()
        token_key = m.group(1) if (m := cls._GATE_TOKEN_KEY_RE.match(raw)) else None
        conf_key = m.group(1) if (m := cls._CONF_KEY_RE.match(raw)) else None
        aspect = (
            m.group(1) if (m := _ASPECT_RE.search(finding_message(observed))) else None
        )
        if not (aspect and (token_key or conf_key)):
            return None
        key = f"{token_key or conf_key}.{aspect}"
        return None if cls._aspect_line_key(key, aspect) else key

    @classmethod
    def _aspect_line_key(cls, key: str | None, aspect: str) -> str | None:
        """Where a named aspect's line lives: the check's own, else the step's.

        A STEP ON THE WAY HAS WORDS OF ITS OWN (the operator, 2026-12-25: the
        feedback channel must be accurate). Many checks take the same steps before
        they reach their subject — the board is on the screen, a piece can be
        picked up, a hint comes. Such a step used to have no aspect, and speak its
        check's general line, about something it never reached. It names itself now,
        and one line per step, `STEP.<aspect>`, serves every check that takes it.
        """
        overrides = cls._feedback_overrides()
        if key is not None and key in overrides:
            return key
        step = f"STEP.{aspect}"
        return step if key is not None and step in overrides else None

    @classmethod
    def _humanize_check(
        cls, check: str, *, pass_kind: str = "first", observed: str | None = None
    ) -> str:
        """Render a gate id as the phrase a person would actually say.

        `pass_kind` selects which of the gate's two lines to use: `"first"` the
        first time the model hears about this gate, `"repeat"` once it has
        already tried to fix it and failed. See `load_feedback_overrides` for
        why there are two.

        SINGLE-SYSTEM (WO-FEEDBACK-VOICE-3, 2026-08-30). The ONLY sentence a gate
        may carry is the human-written line in `grader/feedback.json`. Deriving
        the sentence from the TEST TITLE leaks the fix whenever the title states
        the rule rather than the symptom — measured on the deepseek-chat run
        1788099503: gate E08 failed on attempt 1, the model was told
        "full-turn sequences are distinct by RESULTING BOARD", and it passed on
        attempt 2. That sentence IS the requirement, so the gate stopped
        measuring whether the model could infer it. The title-derived fallback
        is therefore DELETED.

        `feedback.json` maps a gate to what a PERSON PLAYING THE GAME would
        report — the symptom, not the cause. A gate with NO override RAISES
        `MissingFeedbackOverrideError`: it is a misconfigured benchmark, and the
        completeness preflight + test are what guarantee it never happens at
        run time. The raw ids stay in `failed_gates`/`gate_results` untouched.

        `[G05] REQ-HIGHER-DIE — use higher die` becomes whatever `feedback.json`
        says for `G05` (here: the human symptom sentence), never the title.
        """
        raw = str(check or "").strip()
        overrides = cls._feedback_overrides()
        line = "repeat" if pass_kind == "repeat" else "first"

        # Lookup order: a named aspect's line, else — when no aspect is named —
        # the exact check text, the bracket token, then the conformance
        # sub-check key. There is no catch-all (operator, 2026-11-24: no vague
        # lines): "Something about the app isn't behaving, but I couldn't pin
        # down what." is gone, and a conformance check with no line of its own
        # raises like any gate.
        token_key = m.group(1) if (m := cls._GATE_TOKEN_KEY_RE.match(raw)) else None
        conf_key = m.group(1) if (m := cls._CONF_KEY_RE.match(raw)) else None
        # ONE TEST, SEVERAL SITUATIONS: a gate whose assertions carry an
        # `[aspect: X]` message names the one that failed, and its `<gate>.X`
        # line says just that. G01's single line listed "the pieces, the cube,
        # or whose turn" — the model re-checked the cube and turn six times and
        # never looked at the black layout, the only thing wrong (run
        # 1790196821). Absent the marker, the gate's own line.
        aspect = (
            m.group(1) if (m := _ASPECT_RE.search(finding_message(observed))) else None
        )
        aspect_key = (
            f"{token_key or conf_key}.{aspect}"
            if (token_key or conf_key) and aspect
            else None
        )
        if aspect is not None:
            # A NAMED ASPECT'S LINE IS MANDATORY. The runtime grade path
            # withholds a step whose `<gate>.<aspect>` line is missing
            # (`_missing_aspect_key` → `player_view.aspect_alarms`), so a run
            # never reaches here with that gap; a DIRECT caller does — and so
            # does a bare gate id, which cannot form `<gate>.<aspect>` at all.
            # Neither may be handed the gate's general line: the step named one
            # situation, and that line describes another.
            aspect_key = cls._aspect_line_key(aspect_key, aspect)
            if aspect_key is None:
                gate = token_key or conf_key or raw
                raise MissingFeedbackOverrideError(
                    f"no feedback override for aspect {aspect!r} of gate "
                    f"{gate!r} (check: {raw!r}). A step that names its "
                    f"situation '[aspect: {aspect}]' must carry its own "
                    f"'{gate}.{aspect}' symptom line — the gate's general line "
                    "describes a different situation and is never told for this "
                    "one. Add the missing line to the challenge's "
                    "prompts/failures files (and the feedback.json mirror)."
                )
            return cls._fill_seconds(overrides[aspect_key][line], observed)

        # No aspect named: the check's own text, then the gate token, then the
        # conformance sub-check key. The bare-gate and no-line misses raise
        # below.
        for key in (raw, token_key, conf_key):
            if key and key in overrides:
                return cls._fill_seconds(overrides[key][line], observed)

        if cls._HARNESS_INFRA_CHECK_RE.match(raw):
            raise MissingFeedbackOverrideError(
                f"harness-infra check {raw!r} reached _humanize_check. These "
                "check names are born only when a gate RUNNER dies mid-run; "
                "they are not gates and must be filtered before feedback "
                "composition, never resolved to a symptom line. See "
                "_HARNESS_INFRA_CHECK_RE."
            )

        token = token_key or conf_key or "??"
        raise MissingFeedbackOverrideError(
            f"no feedback override for gate token {token!r} "
            f"(check: {raw!r}). The feedback voice is single-system: every gate "
            "must carry a human-written symptom line in grader/feedback.json. "
            "Run the bench preflight to list the missing gates."
        )

    @classmethod
    def _is_harness_infra_check(cls, check: str) -> bool:
        """True for runner-death check names that are NOT gates.

        See `_HARNESS_INFRA_CHECK_RE`. They stay in `failed_gates` /
        `problems` (the graded artifacts record the runner death exactly as
        published), but are excluded from feedback composition: the repair
        prompt is for gates the model can fix, and no symptom line can exist
        for a name the preflight has never seen.
        """
        return bool(cls._HARNESS_INFRA_CHECK_RE.match(str(check or "").strip()))

    @classmethod
    def _complaint_aspect(cls, record: dict[str, Any]) -> str | None:
        """The aspect a problem names, or None (the check's general line).

        A press of Roll that rolled nothing, a board that never settles and a
        click that never landed are complaints of their own whatever check met
        them (roll_dead_line, restless_line, click_missed_line): a check told
        its own line last round and Roll-dead now is a NEW complaint, never "I
        pressed Roll again" (run 1793897465 round 10 told the repeat beside the
        first sighting in one message).
        """
        observed = finding_message(record.get("observed", ""))
        if ROLL_DEAD in observed:
            return "rolldead"
        if BOARD_RESTLESS in observed:
            return "restless"
        if CLICK_MISSED in observed:
            return "unclickable"
        if SERVER_NOT_UP in observed:
            return "boot"
        if MOVE_REFUSED in observed:
            return "moverefused"
        if SETUP_REFUSED in observed:
            return refusal_aspect(observed)
        m = _ASPECT_RE.search(observed)
        return m.group(1) if m else None

    @classmethod
    def _complaint_id(cls, record: dict[str, Any]) -> str:
        """Which complaint a problem is: its check, plus the aspect it names.

        One check can say different things ("the off tray isn't showing", "the
        off tray is drawn over some of the points"); only the SAME complaint made
        again is a repeat. Keyed on the check alone, run 1790345941 told "The off
        tray is still drawn over some of the points." the first time a player
        could have said it.
        """
        raw = str(record.get("check", "")).strip()
        aspect = cls._complaint_aspect(record)
        if aspect in _REFUSAL_ASPECTS:
            # A refused setup is one complaint per ROUTE, never per check: the
            # second sighting of the same route is a repeat whichever check met it.
            return refusal_route(finding_message(record.get("observed", ""))) or aspect
        if aspect and (gate := check_id(raw)):
            # The same step met by two checks is one complaint.
            key = cls._aspect_line_key(f"{gate}.{aspect}", aspect)
            if key is not None and key.startswith("STEP."):
                return key
        return f"{raw} [aspect: {aspect}]" if aspect else raw

    _THREW_RE = re.compile(r"\[threw: ([^\]]+)\]")

    @classmethod
    def _threw_sentence(cls, record: dict[str, Any], channel: str) -> str:
        """What the page threw while a failing check played, or "".

        A player sees the game stop; the error behind it is on nobody's screen, so
        the team's monitoring says it, as it does for an error on load (P101). The
        grader puts it on the check's own finding (grader/frontend/fixtures.ts).
        """
        m = cls._THREW_RE.search(finding_message(record.get("observed", "")))
        if not m:
            return ""
        whose, who = (
            ("Their", "they") if channel == "team" else ("My software team's", "I")
        )
        return (
            f"{whose} monitoring shows your page throwing an error while "
            f"{who} did this: {m.group(1).strip()}."
        )

    @classmethod
    def _told_label(
        cls,
        record: dict[str, Any],
        *,
        pass_kind: str,
        among: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        """The line the model is told for one problem, and whose voice says it.

        One place, so the complaint list and the "that fixed it" list can never
        disagree about what was said. A refused setup or a failed API call is
        the team's finding whatever the gate's channel; otherwise the gate's
        own line in its own channel.
        """
        raw_check = str(record.get("check", "")).strip()
        observed = str(record.get("observed", "") or "")
        roll_line = (
            roll_dead_line(observed, pass_kind=pass_kind)
            or restless_line(observed, pass_kind=pass_kind)
            or click_missed_line(observed, pass_kind=pass_kind)
        )
        if roll_line:
            return roll_line, "tester"
        setup_line = (
            server_not_up_line(observed, pass_kind=pass_kind)
            or setup_refusal_line(observed, pass_kind=pass_kind)
            or http_error_line(observed, pass_kind=pass_kind)
            or no_answer_line(observed, pass_kind=pass_kind)
            or move_refused_line(observed, pass_kind=pass_kind)
        )
        if setup_line:
            return setup_line, "team"
        # `among` is this round's problems: a part whose picture is wrong is
        # told as its general line (`_general_part`).
        if among is not None and (part := cls._general_part(record, among)):
            return cls._general_lines()[part]["line"], "tester"
        label = cls._humanize_check(
            raw_check.split("\n", 1)[0],
            pass_kind=pass_kind,
            # A stall line names how long the tester waited; the duration
            # only exists on the grader's finding.
            observed=observed,
        )
        return label, cls.feedback_channel(raw_check, cls._complaint_aspect(record))

    @classmethod
    def _build_pass_verdict(
        cls,
        *,
        newly_passing: list[str],
        told: dict[str, str],
        still_failing: list[str] | tuple[str, ...] = (),
        backend_phase: bool = False,
    ) -> str:
        """What the player says about the complaints that are now gone.

        SAME VOICE, SAME SHAPE as the failure message: a short opener, then a
        numbered list of the things they are no longer running into. Each item
        is the line the model was FIRST told for that check (`told`, recorded
        by the runner) — the person is referring back to what they reported,
        so it must be what they actually said. It used to be the gate's own
        first line whatever had been said: run 1790194347 told the model a
        debug-endpoint finding for F19, then thanked it for fixing "I picked
        the hard computer, refreshed the page…" — a complaint it never got —
        and the model built difficulty persistence the next round.

        WHAT THIS REPLACED. The old form spliced the symptom into a clause it
        did not fit: "That fixed it — {symptom} works now", which rendered as
        "That fixed it — Sometimes the same die gets used twice in one turn
        works now." A symptom sentence describes the PROBLEM, so appending
        "works now" to one produces a sentence that says the opposite of what
        it means. It was broken before the two-pass rewrite too (it read "also
        the numbers … works now"); the rewrite only made it visible.
        """
        if not newly_passing:
            return ""

        # A GENERAL line is fixed only when nothing it covers still fails
        # (operator, 2026-11-12): one of its findings passing while another fails
        # put "That fixed it — the pieces aren't set out right" above "The
        # pieces still aren't set out right" in one message.
        failing_gates = {check_id(c) for c in still_failing}
        general = cls._general_lines()

        def still_open(label: str) -> bool:
            return any(
                label == spec["line"] and spec["gates"] & failing_gates
                for spec in general.values()
            )

        deduped: list[str] = []
        seen: set[str] = set()
        for item in newly_passing:
            first_line = str(item).split("\n", 1)[0]
            if cls._is_harness_infra_check(first_line):
                continue
            # Only what was said can be reported fixed; never a line composed now.
            sanitized = told.get(str(item).strip())
            if not sanitized:
                continue
            # Same cap and reasoning as the failure list: a human symptom
            # sentence legitimately runs long, and a cut mid-clause is the tell
            # that no person wrote it.
            # TOLD_LINE_CAP, the failure list's cap: a told line quoted back must
            # read whole — at 200 it cut the setup line mid-quote ("The response
            # said:…", run 1790196821); at 320 it cut the general pieces line.
            if len(sanitized) > TOLD_LINE_CAP:
                sanitized = f"{sanitized[:TOLD_LINE_CAP].rsplit(' ', 1)[0]}…"
            if not sanitized or sanitized in seen or still_open(sanitized):
                continue
            seen.add(sanitized)
            deduped.append(sanitized)

        if not deduped:
            return ""

        if backend_phase:
            opener = (
                _FIXED_OPENER_ONE_BACKEND
                if len(deduped) == 1
                else _FIXED_OPENER_MANY_BACKEND
            )
        else:
            opener = _FIXED_OPENER_ONE if len(deduped) == 1 else _FIXED_OPENER_MANY
        # Generous, but bounded: naming what got fixed is the signal that stops
        # the model undoing it, and a numbered list holds far more than the old
        # comma-spliced sentence could. The tail keeps a mass pass from turning
        # one message into a wall.
        shown = deduped[:_PASS_VERDICT_MAX_LISTED]
        lines = [opener, ""]
        for index, text in enumerate(shown, start=1):
            lines.append(f"{index}) {text}")
        remaining = len(deduped) - len(shown)
        if remaining:
            noun = "thing" if remaining == 1 else "things"
            lines.append("")
            if backend_phase:
                lines.append(
                    f"({remaining} other {noun} the team mentioned look fine now too.)"
                )
            else:
                lines.append(
                    f"({remaining} other {noun} I mentioned look fine now too.)"
                )
        return "\n".join(lines)

    @classmethod
    def _build_feedback_prompt(
        cls,
        *,
        problems: list[dict[str, Any]] | None = None,
        checks: list[str] | None = None,
        repeat_complaints: set[str] | None = None,
        repeat_parts: set[str] | None = None,
        withheld: list[str] | None = None,
        unevaluated: list[str] | None = None,
        regressions: set[str] | None = None,
        respec: Sequence[str] | None = None,
        found: list[dict[str, Any]] | None = None,
        phase_index: int | None = None,
        broke_earlier: set[str] | None = None,
        phase_work: str | None = None,
        backend_phase: bool = False,
    ) -> str:
        """Compose the message the model receives after a failed attempt.

        THE VOICE (2026-09-02). One person who played the finished game and is
        listing what they hit. Two openers, chosen by whether EVERY complaint on
        the list is one they reported before and have seen in every round since
        (``repeat_complaints``); a list with anything new on it opens as a
        report, and the repeated lines say "still" for themselves:

          first  "I've checked your work thoroughly, and I want to list the
                  issues that I've encountered while playing the game:"
          repeat "I've checked your resolution for the problems that were given
                  before, played the game in full again, and I'm still seeing
                  these problems:"

        Then a numbered list, one complaint per line. The old shape was a
        bulleted `- {label}: FAILING`, and every symptom in `feedback.json`
        began with the word "also" so the bullets would read as one continuous
        grumble. Under a real opener that "also" is a tic, and `FAILING` is
        grader vocabulary a player would never use — both are gone.

        THE GRADIENT, AND HOW IT STOPPED LEAKING. Before WO-FEEDBACK-1 this
        listed gate names and nothing else, so a gate failing in attempt 2 and
        again in attempt 3 produced BYTE-IDENTICAL text. A failed fix returned
        zero new information and the model could not tell "closer" from "no
        change" — across a 3-attempt ceiling the loop had no gradient at all.

        WO-FEEDBACK-1 fixed that by appending one sanitised line of the
        grader's own assertion on a repeat failure. It worked, and it leaked:
        an assertion states the RULE, which is precisely what `feedback.json`
        exists to withhold. A gate that answers itself measures attempt count,
        not capability — the same defect the title-derived fallback was deleted
        for.

        So the gradient now comes from a SECOND HUMAN LINE per gate rather than
        from the grader. A repeat failure sends the same person's second
        sighting of the same fault — what they did differently, what they
        watched for — which carries "your fix missed, and I looked again"
        without carrying where to look. `observed` is no longer read here at
        all; it stays in the graded artifacts, unchanged, for the operator.

        Repeats are keyed on the complaint — gate id plus the aspect it names
        (stable) — never the rendered sentence (lossy).

        THE EXCUSE ELIMINATOR (2026-09-04). Every failure verdict — first or
        repeat — OPENS with `_EXCUSE_ELIMINATOR`: the harness-side fact that
        grading runs in a clean browser (cache cleared, no saved session, a
        brand-new game). It pre-empts the stale-page / hard-refresh /
        saved-session excuse class measured on OFF-cell run 1788499216, where
        the model deflected to "the user needs to hard-refresh" over ten
        failures that had nothing to do with caching. It is constant across the
        gradient on purpose: it is a fact about how grading happens, not a
        sighting, so it carries no new information and only the opener and the
        per-gate lines carry the gradient.

        REGRESSIONS (2026-09-28). A check that PASSED the immediately-previous
        graded round and fails now is the model's own fix undoing code that
        worked — a different event from an ordinary complaint. ``regressions``
        carries those raw check strings (aspect-free, runner-side
        ``_regressed_checks``); each channel heads its regressed labels with
        its own opener (_REGRESSION_HEADER / _TEAM_REGRESSION_HEADER) BEFORE
        the ordinary complaint list, and the ordinary tester header reflects
        only the ordinary labels. With ``regressions`` empty the message is
        byte-identical to the shape without it.
        """
        # Accept either the rich problem records or a bare check list, so older
        # callers and tests keep working unchanged.
        records: list[dict[str, Any]]
        if problems is not None:
            records = [p for p in problems if isinstance(p, dict)]
        else:
            records = [{"check": c} for c in (checks or [])]

        repeats = repeat_complaints or set()
        regressions = regressions or set()

        # The excuse eliminator opens the message; then the opener; then the
        # numbered complaints. See the docstring for why it is first.
        # ── TWO PEOPLE, TWO LISTS, ONE MESSAGE ──────────────────────────────
        #
        # A player cannot observe a missing JSON field or an absent automation
        # attribute. There is no honest player sentence for either, and forcing
        # one is exactly how eleven conformance findings became "The game
        # doesn't seem to start up correctly at all" — a sentence contradicted
        # by the fifteen complaints under it and by the 36 gates that passed.
        #
        # The fix is not to abandon prose, it is to stop pretending the only
        # available human is a player. A team integrating against the app is an
        # ordinary person who reads API responses, and everything they report is
        # something they could genuinely have hit.
        #
        # Both lists are numbered from 1: they are two people's accounts, not
        # one list with a divider.
        by_channel: dict[str, list[str]] = {"tester": [], "team": []}
        # The REGRESSED labels per channel, in record order: checks told this
        # round that passed the immediately-previous graded round on changed
        # code, keyed on the raw check string (runner._regressed_checks).
        # by_channel still holds EVERY label — tester_speaks, the filler and
        # the team gate all read it — this dict only splits the emission.
        regressed: dict[str, list[str]] = {"tester": [], "team": []}
        # A check from an earlier, finished phase that this phase broke: told
        # first, under its own opener naming what this phase was doing (operator,
        # 2026-11-13: "hang on a minute you just broke the board … it was good
        # before and you broke it when you tried to put your pieces on it").
        broke: list[str] = []
        # Pass-kinds of the NON-regressed tester labels only: a regression is
        # always a first sighting, and the ordinary header ("still seeing")
        # must describe only the ordinary list it heads.
        tester_ordinary_kinds: list[str] = []
        seen: set[str] = set()
        # A tester-channel check whose line went to the team (the app refused its
        # setup, or an API call failed) is a tester who could not say what they
        # saw. Set in the loop below; extended with withheld/unevaluated after.
        tester_fell_silent = False

        # A line belongs to a gate id and aspect, not to one check: two checks
        # of one gate tell one line, and when either was told before, the line
        # is a repeat. Chosen per check, run 1793760587 round 2 told G12's
        # first sighting and its repeat one under the other — one complaint,
        # twice, in one message.
        def line_of(record: dict[str, Any]) -> tuple[str, str | None]:
            raw = str(record.get("check", "")).strip()
            aspect = cls._complaint_aspect(record)
            # One Roll-dead, restless, unclickable or boot line however many
            # checks met them: they share one pass kind, so they render as one
            # sentence.
            if aspect in (
                "rolldead",
                "restless",
                "unclickable",
                "boot",
                "refusedroll",
                "refusedstate",
            ):
                return (aspect, None)
            return (check_id(raw) or raw, aspect)

        repeat_lines = {line_of(r) for r in records if cls._complaint_id(r) in repeats}
        # A general line is a repeat when any finding it tells was told before:
        # one line per part, so its "still" can't split across two items.
        # Whether a part's picture is wrong is judged on EVERYTHING the grade
        # found (`found`), not only what is told: a big finding waiting on a
        # smaller one ([needs:]) still means the picture is wrong — run
        # 1794469703's "pieces on the wrong points" waited on "cut off".
        among = [p for p in (found or records) if isinstance(p, dict)]
        # A part told as its general line before whose picture has stayed wrong
        # since (``repeat_parts``, kept by the runner) — or whose general line is
        # a repeat — is past its first telling: its findings are told by their
        # own lines below, not the general list again.
        general_repeat = {
            part
            for r in records
            if (part := cls._general_part(r, among))
            and (line_of(r) in repeat_lines or part in (repeat_parts or set()))
        }

        for record in records:
            raw_check = str(record.get("check", "")).strip()
            if not raw_check:
                continue
            # Harness-infra check names (`backend:runner <file>`,
            # `frontend:boot`, ...) are born when a gate RUNNER dies mid-run.
            # They are not gates: no feedback line can exist for them, the
            # model cannot repair the gate tooling from inside its cell, and
            # routing them into `_humanize_check` would raise and abort the
            # whole campaign after the graded attempt was already recorded
            # (measured: run 1788122095, attempt 3). Recorded in the scored
            # artifacts; excluded from the repair prompt.
            if cls._is_harness_infra_check(raw_check):
                continue
            # THE GRADIENT, chosen per complaint: a complaint the model has
            # already been told and failed to fix gets its second-sighting line.
            # Keyed on the gate id plus the aspect it names (_complaint_id),
            # never on the rendered sentence, which differs between passes.
            pass_kind = "repeat" if line_of(record) in repeat_lines else "first"
            # THE PICTURE ONCE, THEN THE SPECIFICS (operator, 2026-11-13: "we have
            # generalizing for broad failures but the specific failure list
            # should still be there"). A part whose picture is wrong is told as
            # its general line the first round; while it stays wrong after that,
            # each failing finding is told by its own line, so the model learns
            # WHICH expectation it still misses. Run 1794592634 heard the same
            # five-bullet triangles list three rounds running while its points
            # went from outward-pointing to plain stripes.
            part = cls._general_part(record, among)
            # WHAT BROKE IS SAID BY ITSELF. Under "these were working last time, and
            # they're broken now" the whole list of what a part should do says all of
            # it broke (run 1798251350: one play-out that stopped early, told as six
            # bullets broken). The finding's own line says what did.
            broke_now = raw_check in regressions or raw_check in (
                broke_earlier or set()
            )
            if part and part not in general_repeat and not broke_now:
                # WHAT WAS SEEN GOES FIRST (the operator, 2026-12-25: every message
                # says what happened and what is expected). The list of what a part
                # should do said neither which of it was wrong nor what the player
                # met; the big finding's own line says that, and the list follows.
                if cls._finding_key(record) in cls._general_lines()[part]["big"]:
                    own, own_channel = cls._told_label(record, pass_kind="first")
                    if own and own not in seen:
                        seen.add(own)
                        by_channel[own_channel].append(own)
                label, channel = cls._told_label(record, pass_kind="first", among=among)
            else:
                label, channel = cls._told_label(record, pass_kind=pass_kind)
            if channel == "team" and cls.feedback_channel(raw_check) == "tester":
                tester_fell_silent = True
            # TOLD_LINE_CAP (1000 since 2026-11-11; 320 before, 200 before
            # that). The comment below has been right twice
            # over: at 200 it was ALREADY truncating two hand-written tester
            # lines (E04 at 267 characters, E02 at 244), and the software team's
            # lines are legitimately longer still because each one states what
            # the missing thing IS, not merely that it is missing.
            #
            # That length is not padding. The build prompt is not in the model's
            # context when it reads this — a normal run compacts between the six
            # build chunks, and a SEEDED run never ran the build at all — so
            # "there's no winType" is cryptic to a model that no longer knows,
            # or never knew, what winType was supposed to be. The definition has
            # to travel with the complaint.
            #
            # Truncating one mid-clause loses the symptom AND reads like a
            # machine wrote it — the exact tell this voice exists to avoid.
            if len(label) > TOLD_LINE_CAP:
                label = f"{label[:TOLD_LINE_CAP].rsplit(' ', 1)[0]}…"
            if not label or label in seen:
                continue
            # One error met by several checks is said with the first of them.
            threw = cls._threw_sentence(record, channel)
            # A STEP SEVERAL CHECKS MET IS SAID ONCE, as the first of them met it: two
            # checks that couldn't get a hint saw it on different pieces, and the same
            # complaint twice in one message reads as two faults.
            line_id = cls._complaint_id(record)
            if str(line_id).startswith("STEP."):
                if line_id in seen:
                    continue
                seen.add(line_id)
            seen.add(label)
            if threw and threw not in seen:
                seen.add(threw)
                label = f"{label} {threw}"
            if backend_phase and channel == "tester":
                # At a backend phase the player never plays, so the team speaks
                # alone: a check the per-check routing assigned to the tester
                # (only a server-phase boot finding can be one) is told by the
                # team under the per-phase header, never dropped.
                channel = "team"
            by_channel[channel].append(label)
            if channel == "tester" and raw_check in (broke_earlier or set()):
                broke.append(label)
                continue
            is_regression = raw_check in regressions
            if is_regression:
                regressed[channel].append(label)
            if channel == "tester" and not is_regression:
                tester_ordinary_kinds.append(pass_kind)

        # NOTHING TO TELL NEVER REACHES THE MODEL (operator, 2026-11-23: no untold
        # checks). The runner stops the cell with a GRADER ALARM before a round
        # with no told finding; the old filler "Something is still broken but I
        # couldn't pin down what it was" sent a model hunting with no lead.
        if not by_channel["tester"] and not by_channel["team"]:
            raise ValueError(
                "a feedback round with no told finding — the runner raises a "
                "GRADER ALARM before building one"
            )

        # "I'm still seeing these problems" only over problems they are still
        # seeing: a stage that just unlocked lists new ones, and heading them
        # "still" told the model it had heard them before (run 1790349319).
        header = (
            _FEEDBACK_HEADER_REPEAT
            if tester_ordinary_kinds
            and all(kind == "repeat" for kind in tester_ordinary_kinds)
            else _FEEDBACK_HEADER_FIRST
        )

        # A TESTER WHO COULD NOT SAY WHAT THEY SAW stays out of it. Run 1790597957
        # round 2 dropped every tag the team reads, every check of the board
        # stopped behind the team's finding, and the tester said "Nothing jumped
        # out at me" of a board of four coloured blocks. What a player sees there
        # is unknown, so the team speaks alone.
        #
        # The round's failing checks NOT told as a tester line: the later-stage
        # checks the runner withheld, the checks it never evaluated (never
        # reached, or stopped at a `[needs:]` the player did report), and a
        # visible tester-channel check whose line went to the team (flagged in
        # the loop above). Classified on the CHECK via feedback_channel, never
        # by _told_label's voice: a refused setup is still a tester-channel check.
        tester_fell_silent = tester_fell_silent or any(
            cls.feedback_channel(check) == "tester"
            for check in ((withheld or []) + (unevaluated or []))
        )
        tester_speaks = (
            bool(by_channel["tester"])
            or not by_channel["team"]
            or not tester_fell_silent
        ) and not backend_phase

        lines: list[str] = [] if backend_phase else [_EXCUSE_ELIMINATOR, ""]
        if tester_speaks:
            # A REGRESSION GETS ITS OWN OPENER, FIRST: a check that passed the
            # immediately-previous graded round and fails now is the model's own
            # fix undoing working code, and that news heads the tester's list
            # before the ordinary complaints. Numbered from 1 like every list:
            # two sightings by the same person, not one list with a divider.
            if broke:
                if not phase_work:
                    raise ValueError(
                        "an earlier phase's check broke, but this phase declares no "
                        "`work` in phase-plan.json to say what broke it"
                    )
                lines += [_BROKE_EARLIER_HEADER.replace("{work}", phase_work), ""]
                for n, label in enumerate(broke, start=1):
                    lines.append(f"{n}) {label}")
            if regressed["tester"]:
                if broke:
                    lines.append("")
                lines += [_REGRESSION_HEADER, ""]
                for n, label in enumerate(regressed["tester"], start=1):
                    lines.append(f"{n}) {label}")
            regressed_tester = set(regressed["tester"]) | set(broke)
            ordinary_tester = [
                label for label in by_channel["tester"] if label not in regressed_tester
            ]
            # The ordinary header heads the ordinary list — and the filler line
            # below, which IS the tester's list when they have nothing to name.
            # With `regressions` empty this is byte-identical to the old shape.
            if ordinary_tester or not by_channel["tester"]:
                if regressed["tester"] or broke:
                    lines.append("")
                lines += [header, ""]
                for n, label in enumerate(ordinary_tester, start=1):
                    lines.append(f"{n}) {label}")

            # The tester always speaks when the team has something, even with
            # nothing of their own to report: the opener has already promised a
            # list, and an opener with no list under it reads as a truncated
            # message rather than a clean run.
            if not by_channel["tester"]:
                lines.append(
                    "1) Nothing jumped out at me this time while I was playing."
                )

        # The team section appears ONLY when the team has something to say.
        # Announcing an integration attempt and then listing nothing would be a
        # sentence with no content, and it would still hand the model a party to
        # argue with.
        if by_channel["team"]:
            # The team's regressions head its section, under the team's own
            # regression opener. The leading blank separates from the tester
            # block; when the tester is silent the excuse-eliminator's trailing
            # "" is already exactly that blank — never double it.
            if regressed["team"]:
                if tester_speaks:
                    lines.append("")
                lines += [_TEAM_REGRESSION_HEADER, ""]
                for n, label in enumerate(regressed["team"], start=1):
                    lines.append(f"{n}) {label}")
            regressed_team = set(regressed["team"])
            ordinary_team = [
                label for label in by_channel["team"] if label not in regressed_team
            ]
            if ordinary_team:
                # _TEAM_HEADER_ALONE only when the ordinary list is the team's
                # FIRST sub-list AND the tester is silent; a regression list or
                # a tester list ahead of it makes the "Also," variant correct.
                team_alone = not tester_speaks and not regressed["team"]
                if not team_alone:
                    lines.append("")
                if backend_phase:
                    lines += [cls._backend_team_header(phase_index), ""]
                else:
                    lines += [_TEAM_HEADER_ALONE if team_alone else _TEAM_HEADER, ""]
                for n, label in enumerate(ordinary_team, start=1):
                    lines.append(f"{n}) {label}")
            lines += ["", _TEAM_EXCUSE_ELIMINATOR]

        # The brief, handed back for a preference the model missed, follows
        # the complaints it explains (_respec_text).
        for text in respec or ():
            lines += ["", text]

        # The integration surface closes EVERY repair message, team or no
        # team: it names what the checking depends on, so the model stops
        # renaming or removing it while fixing the complaints above.
        lines += ["", cls._constraints_for(phase_index)]

        return "\n".join(lines)

    _TAG_LINE = "- the data-testid tags: "
    _DYNAMIC = "; and on the dynamic elements "

    @classmethod
    def _constraints_for(cls, phase_index: int | None) -> str:
        """The integration surface, naming only tags the spec so far names.

        THE SPEC SO FAR, NEVER AHEAD (operator, 2026-11-13) — the same rule as the
        build-step message (prompt_pack._BUILD_HEADER). The block lists every
        tag of the finished product; closing a phase-5 repair message it named
        ``fastForwardBtn``, and run 1794603490's model built a Fast Forward
        button while still placing pieces. A tag is named once the spec
        through this phase names it (as `tag` or "tag"). No phase: the whole
        block.
        """
        if phase_index is None:
            return _CONSTRAINTS
        spec = _PACK.spec_through(phase_index)

        def named(tag: str) -> bool:
            return f"`{tag}`" in spec or f'"{tag}"' in spec

        out: list[str] = []
        for line in _CONSTRAINTS.splitlines():
            if line.startswith(cls._TAG_LINE):
                static, _, dynamic = line[len(cls._TAG_LINE) :].partition(cls._DYNAMIC)
                keep_static = [t for t in static.split(", ") if named(t)]
                keep_dynamic = [t for t in dynamic.split(", ") if t and named(t)]
                line = cls._TAG_LINE + ", ".join(keep_static)
                if keep_dynamic:
                    line += cls._DYNAMIC + ", ".join(keep_dynamic)
            out.append(line)
        return "\n".join(out)

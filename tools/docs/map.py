"""Deterministic check map and gap report for the grader.

Builds on :mod:`tools.docs.sources` and :mod:`tools.docs.specs`. Every
relationship is derived from the config files and source text those modules
load; nothing here imports or runs the grader.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from tools.docs import sources, specs

NOT_RECORDED = "not recorded"

_PIECES_REL = Path("task/backgammon/prompts/pieces")

_GAP_SECTIONS = (
    ("no_spec_sentence", "1. Checks with no spec sentence behind them", "check"),
    ("unjudged_sentences", "2. Spec sentences that no check judges", "sentence"),
    ("untold_planted", "3. Told sentences with no planted case", "key"),
    ("unstated_limits", "4. Limits used but stated nowhere in the spec", "key"),
)


_MARKER_BACKTICK = re.compile(r"`([^`]*)`")
_MARKER_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_MARKER_ITALIC = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_MARKER_HEADING = re.compile(r"^#{1,6}\s*")
_MARKER_BLOCKQUOTE = re.compile(r"^\s*>\s?")
_MARKER_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")


def _norm(text: str) -> str:
    text = _MARKER_BACKTICK.sub(r"\1", text)
    text = _MARKER_BOLD.sub(r"\1", text)
    text = _MARKER_ITALIC.sub(r"\1", text)
    text = _MARKER_HEADING.sub("", text)
    text = _MARKER_BLOCKQUOTE.sub("", text)
    text = _MARKER_BULLET.sub("", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def _show(value: object) -> str:
    return NOT_RECORDED if value is None else str(value)


def _fmt_n(value: object) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(str(item) for item in value) + "]"
    return str(value)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def check_entries(root: Path) -> list[dict]:
    """One entry per check id, in sorted id order."""
    checks = sources.load_checks(root)
    phases = specs.load_phase_plan(root)
    stages = sources.load_stages(root)
    owned = specs.load_owned(root)
    limits = sources.load_limits(root)
    team = sources.load_voices_team(root)
    feedback = sources.load_feedback(root)
    needs = specs.load_needs(root)
    planted = specs.load_planted(root)

    owned_by_owner: dict[str, list[str]] = {}
    for entry in owned:
        owned_by_owner.setdefault(entry.owner, []).append(entry.sentence)

    entries: list[dict] = []
    for check_id in sorted(checks):
        check = checks[check_id]
        prefix = check_id + "."

        phase: str | None = None
        for position, item in enumerate(phases, start=1):
            phase_checks = item.get("checks")
            if isinstance(phase_checks, list) and check_id in phase_checks:
                index = item.get("index", position)
                phase = f"phase {index} — {item.get('name')}"
                break

        sentences = list(owned_by_owner.get(check_id, []))
        if not sentences:
            for key in sorted(limits):
                if key == check_id or key.startswith(prefix):
                    limit = limits[key]
                    sentences.append(f"{limit.sentence}  [{limit.spec}]")
        sentences = _dedupe(sentences)

        limit_values: dict[str, object] = {}
        for key in sorted(limits):
            if key.startswith(prefix):
                limit_values[key[len(prefix) :]] = limits[key].n

        stage: str | None = None
        for item in stages:
            if check_id in item.checks:
                stage = f"stage {item.number} — {item.name}"
                break

        if check.looks == "code":
            voice = "team"
        else:
            voice = "team" if check_id in team else "tester"

        reads: dict[str, dict[str, str]] = {}
        if check_id in feedback:
            told = feedback[check_id]
            reads[""] = {"first": told.first, "repeat": told.repeat}
        for key in sorted(feedback):
            if key.startswith(prefix):
                aspect = key[len(prefix) :]
                told = feedback[key]
                reads[aspect] = {"first": told.first, "repeat": told.repeat}

        waits = needs.get(check_id)

        planted_rows: set[str] = set(planted.get(check_id, ()))
        for key in sorted(planted):
            if key.startswith(prefix):
                planted_rows.update(planted[key])

        entries.append(
            {
                "number": check_id,
                "name": check.name,
                "phase": phase,
                "verifies": check.what,
                "how": check.how,
                "looks": check.looks,
                "spec_sentence": sentences or None,
                "limit": limit_values or None,
                "stage": stage,
                "voice": voice,
                "reads": reads or None,
                "waits_on": list(waits) if waits else None,
                "planted": sorted(planted_rows) or None,
            }
        )
    return entries


def gap_report(root: Path) -> dict:
    """Return the four deterministic lists of gaps."""
    checks = sources.load_checks(root)
    setup_keys = sources.load_setup_keys(root)
    owned = specs.load_owned(root)
    known_gaps = specs.load_known_gaps(root)
    limits = sources.load_limits(root)
    feedback = sources.load_feedback(root)
    planted = specs.load_planted(root)

    owned_owners = {entry.owner for entry in owned}

    no_spec_sentence: list[dict] = []
    for check_id in sorted(checks):
        check = checks[check_id]
        has_limit = any(
            key == check_id or key.startswith(check_id + ".") for key in limits
        )
        if check_id in owned_owners or has_limit:
            continue
        no_spec_sentence.append(
            {
                "check": check_id,
                "file": sources.CHECKS_REL,
                "line": sources.json_key_line(root, sources.CHECKS_REL, check_id),
                "classification": "recording-hole" if check.looks == "page" else "real",
                "basis": "no OWNED sentence and no limits.ts entry",
            }
        )

    live = set(checks) | set(setup_keys)
    template_patterns = [
        re.compile("^" + re.escape(key).replace(r"\{x\}", r"[^/]+") + "$")
        for key in setup_keys
        if "{x}" in key
    ]

    def _is_live(owner: str) -> bool:
        if owner in live:
            return True
        return any(pattern.match(owner) for pattern in template_patterns)

    unjudged_sentences: list[dict] = []
    for entry in owned:
        if _is_live(entry.owner):
            continue
        unjudged_sentences.append(
            {
                "sentence": entry.sentence,
                "file": specs.OWNED_REL,
                "line": entry.line,
                "classification": "recording-hole",
                "basis": f"owner '{entry.owner}' is not a live check or setup key",
            }
        )
    for entry in known_gaps:
        unjudged_sentences.append(
            {
                "sentence": entry.sentence,
                "file": specs.OWNED_REL,
                "line": entry.line,
                "classification": "real",
                "basis": f"declared gap: {entry.owner}",
            }
        )
    unjudged_sentences.sort(key=lambda gap: gap["sentence"])

    untold_planted: list[dict] = []
    for key in sorted(feedback):
        if key in planted:
            continue
        untold_planted.append(
            {
                "key": key,
                "file": sources.FEEDBACK_REL,
                "line": sources.json_key_line(root, sources.FEEDBACK_REL, key),
                "classification": "real",
                "basis": "no fault-catalogue row names this key in "
                "expect.told/unmeasured",
            }
        )

    pieces_dir = root / _PIECES_REL
    other_files: list[tuple[str, str]] = []
    if pieces_dir.is_dir():
        for path in sorted(pieces_dir.glob("*.md"), key=lambda p: p.name):
            other_files.append((path.name, _norm(path.read_text(encoding="utf-8"))))

    unstated_limits: list[dict] = []
    for key in sorted(limits):
        limit = limits[key]
        sentence = _norm(limit.sentence)
        named_path = pieces_dir / limit.spec
        named_text: str | None = None
        if named_path.is_file():
            named_text = _norm(named_path.read_text(encoding="utf-8"))
        if named_text is not None and sentence in named_text:
            continue
        found_in: str | None = None
        for name, text in other_files:
            if name == limit.spec:
                continue
            if sentence in text:
                found_in = name
                break
        if found_in is not None:
            classification = "recording-hole"
            basis = (
                f"sentence present in {found_in}, not in the 'spec' field's "
                f"file ({limit.spec})"
            )
        else:
            classification = "real"
            basis = f"sentence not found in {limit.spec}"
        unstated_limits.append(
            {
                "key": key,
                "file": sources.LIMITS_REL,
                "line": limit.line,
                "classification": classification,
                "basis": basis,
            }
        )

    return {
        "no_spec_sentence": no_spec_sentence,
        "unjudged_sentences": unjudged_sentences,
        "untold_planted": untold_planted,
        "unstated_limits": unstated_limits,
    }


def render_check_map_json(entries: list[dict]) -> str:
    return json.dumps(entries, indent=2, sort_keys=True, ensure_ascii=False)


def render_gap_report_json(report: dict) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False)


def render_check_map_markdown(entries: list[dict]) -> str:
    sections: list[str] = []
    for entry in entries:
        lines = [f"## {entry['number']} — {entry['name']}", ""]
        lines.append(f"- phase: {_show(entry.get('phase'))}")
        lines.append(f"- verifies: {entry['verifies']}")
        lines.append(f"- how: {entry['how']}")
        lines.append(f"- looks: {entry['looks']}")
        sentences = entry.get("spec_sentence")
        if sentences:
            lines.append(f"- spec sentence: {' || '.join(sentences)}")
        else:
            lines.append(f"- spec sentence: {NOT_RECORDED}")
        limit = entry.get("limit")
        if limit:
            formatted = "; ".join(
                f"{aspect} -> {_fmt_n(value)}"
                for aspect, value in sorted(limit.items())
            )
            lines.append(f"- limit: {formatted}")
        else:
            lines.append(f"- limit: {NOT_RECORDED}")
        lines.append(f"- told at: {_show(entry.get('stage'))}")
        lines.append(f"- voice: {entry['voice']}")
        reads = entry.get("reads") or {}
        bare = reads.get("")
        lines.append(f"- reads (first): {bare['first'] if bare else NOT_RECORDED}")
        lines.append(f"- reads (repeat): {bare['repeat'] if bare else NOT_RECORDED}")
        for aspect in sorted(key for key in reads if key != ""):
            told = reads[aspect]
            lines.append(
                f"- reads ({aspect}) first: {told['first']} / repeat: {told['repeat']}"
            )
        waits = entry.get("waits_on")
        lines.append(f"- waits on: {', '.join(waits) if waits else NOT_RECORDED}")
        planted = entry.get("planted")
        lines.append(
            f"- planted cases: {', '.join(planted) if planted else NOT_RECORDED}"
        )
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def render_gap_report_markdown(report: dict) -> str:
    sections: list[str] = []
    for name, heading, primary_field in _GAP_SECTIONS:
        gaps = sorted(report.get(name, []), key=lambda gap: str(gap[primary_field]))
        lines = [f"## {heading}", f"Count: {len(gaps)}"]
        for gap in gaps:
            lines.append(
                f"- {gap[primary_field]} — {gap['classification']} — "
                f"{gap['file']}:{gap['line']} — {gap['basis']}"
            )
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def write_outputs(root: Path, out_dir: Path) -> dict:
    """Write the four artifacts to out_dir and return their counts."""
    entries = check_entries(root)
    report = gap_report(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "check-map.md": render_check_map_markdown(entries),
        "check-map.json": render_check_map_json(entries),
        "gap-report.md": render_gap_report_markdown(report),
        "gap-report.json": render_gap_report_json(report),
    }
    for filename, text in outputs.items():
        if not text.endswith("\n"):
            text += "\n"
        (out_dir / filename).write_text(text, encoding="utf-8")
    return {
        "checks": len(entries),
        "gaps": {name: len(gaps) for name, gaps in report.items()},
    }

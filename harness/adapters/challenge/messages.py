"""Pure troubleshoot-message composers for the challenge runner.

One small function per message kind, no class state, so the roll-back vs
non-roll-back split and the closing conformance block are each testable in
isolation. Model-facing wording lives in ``task/backgammon/prompts/pieces/*.md``
and ``repair/constraints.md``; this module assembles it and owns the two method
names.
"""

from __future__ import annotations

from typing import Any

#: The two troubleshooting methods, named once and never re-derived.
ROLLBACK_WORK = "roll-back"
NON_ROLLBACK_WORK = "non-roll-back"

#: The closing line every troubleshooting message opens its conformance block with.
PHASE_LINE = (
    "You are working on phase {K}: {name}. Work only on what this phase asks for."
)

#: The frozen what-broke prefix (byte-identical to the first sentence of
#: ``pieces/rollback.md``, which is never edited).
_WHAT_BROKE = "That broke something that was working: {measured}."

#: The frozen roll-back instruction (byte-identical to the second sentence of
#: ``pieces/rollback.md``).
_ROLLBACK_ACTION = (
    "Roll back to the commit tagged {last_good}, then build this piece again."
)

#: Naming rules the spec states beside a tag, phase-gated. A rule appears only
#: once the phase that states it has come, never before (mirrors
#: ``_constraints_for``'s "spec so far, never ahead" rule).
NAMING_RULES: tuple[tuple[int, str], ...] = (
    (4, "Every checker is tagged `checker`, and every die is tagged `die`."),
    (5, "The bar is tagged `bar`, and the off tray is tagged `off-tray`."),
    (
        6,
        "Each of the 24 points is tagged `point` and carries `data-point` numbered 1 to 24.",
    ),
    (
        10,
        "Each checker carries `data-color` of `white` or `black`, and `data-loc` of its point number, `bar`, or `off`.",
    ),
    (
        11,
        "A point holding seven or more checkers shows a `checkerCount` element on its top piece.",
    ),
    (13, "Each move hint is tagged `hint`."),
    (13, "Each die is tagged `die`, nested inside the `dice` container."),
    (13, "During the opening roll each die carries `data-owner` of `you` or `ai`."),
    (13, "The Fast Forward button is tagged `fastForwardBtn`."),
)


def rollback_causing_problems(
    phase: Any,
    problems: list[dict[str, Any]],
    judged: set[str],
    first_phase_of_check: dict[str, int],
    check_id: Any,
) -> list[dict[str, Any]]:
    """The problems that cause a roll-back — the UNCHANGED decision.

    A review problem causes roll-back only when the phase is roll-back-capable
    (``phase.rollback is not None``), its check is judged (in ``judged`` =
    visible ∪ withheld), and its first graded phase is strictly earlier than the
    current phase. Unresolved ids fall back to the current phase and never count.
    """
    return [
        p
        for p in problems
        if phase.rollback is not None
        and isinstance(p, dict)
        and (check := str(p.get("check", "")).strip()) in judged
        and first_phase_of_check.get(check_id(check) or "", phase.index) < phase.index
    ]


def troubleshooting_method(
    phase: Any,
    problems: list[dict[str, Any]],
    judged: set[str],
    first_phase_of_check: dict[str, int],
    check_id: Any,
) -> str:
    """The method of this round: roll-back work or non-roll-back work."""
    if rollback_causing_problems(
        phase, problems, judged, first_phase_of_check, check_id
    ):
        return ROLLBACK_WORK
    return NON_ROLLBACK_WORK


def naming_rules_for(phase_index: int | None) -> str:
    """The naming rules whose phase has come (gate <= phase_index), one per line."""
    if phase_index is None:
        return "\n".join(sentence for _, sentence in NAMING_RULES)
    return "\n".join(sentence for gate, sentence in NAMING_RULES if gate <= phase_index)


def conformance(
    phase_index: int,
    phase_name: str,
    constraints: str,
    naming_rules: str,
) -> str:
    """The one block closing every troubleshooting message: phase line, keep-list, naming rules."""
    parts = [PHASE_LINE.format(K=phase_index, name=phase_name)]
    if constraints:
        parts.append(constraints)
    if naming_rules:
        parts.append(naming_rules)
    return "\n\n".join(parts)


def rollback_message(
    *,
    measured: str,
    last_good: str,
    own_spec: str,
    phase_index: int,
    phase_name: str,
    constraints: str,
    naming_rules: str,
    commit: str,
) -> str:
    """what-broke → roll-back instruction → phase N's own spec → conformance → commit."""
    opening = f"{_WHAT_BROKE.format(measured=measured)} {_ROLLBACK_ACTION.format(last_good=last_good)}"
    return "\n\n".join(
        [
            opening,
            own_spec,
            conformance(phase_index, phase_name, constraints, naming_rules),
            commit,
        ]
    )


def restore_message(
    *,
    measured: str,
    restored: str,
    own_spec: str,
    phase_index: int,
    phase_name: str,
    constraints: str,
    naming_rules: str,
    commit: str,
) -> str:
    """what-broke → "the last good build is back in place" → own spec → conformance → commit."""
    opening = f"{_WHAT_BROKE.format(measured=measured)} {restored}"
    return "\n\n".join(
        [
            opening,
            own_spec,
            conformance(phase_index, phase_name, constraints, naming_rules),
            commit,
        ]
    )


def non_rollback_message(
    *,
    problem_speak: str,
    phase_index: int,
    phase_name: str,
    constraints: str,
    naming_rules: str,
) -> str:
    """problem-speak (already ending in the keep-list) → conformance (re-homes the keep-list).

    ``_build_feedback_prompt`` already closes with ``_constraints_for(phase_index)``;
    that keep-list is re-homed inside the conformance block so it appears exactly
    once, after the phase line, before the naming rules.
    """
    suffix = "\n\n" + constraints
    if constraints and problem_speak.endswith(suffix):
        problem_speak = problem_speak[: -len(suffix)]
    return (
        problem_speak
        + "\n\n"
        + conformance(phase_index, phase_name, constraints, naming_rules)
    )

"""Render the player-told sentences from a grader report's `problems[]`.

The told sentence is NOT stored in the report: it is composed by the live
runner's feedback code. So this module imports that same code and calls it with
the exact recipe the runner uses; a second, hand-written rendering would drift
from the real one and prove the wrong line.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRADER = ROOT / "grader"

_RUNNER = None
_PLAYER_VIEW = None
_CHECK_ID = None
_NEEDS_OF = None


def _harness():
    """Import the harness once; hand back the names the recipe calls."""
    global _RUNNER, _PLAYER_VIEW, _CHECK_ID, _NEEDS_OF
    if _RUNNER is None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from harness.adapters.challenge.runner import ChallengeRunner as R
        from harness.adapters.challenge.stages import check_id, needs_of, player_view

        _RUNNER, _PLAYER_VIEW, _CHECK_ID, _NEEDS_OF = R, player_view, check_id, needs_of
    return _RUNNER, _PLAYER_VIEW, _CHECK_ID, _NEEDS_OF


def render_told(problems, checks, unmeasured=None) -> dict:
    """The first failing stage's told lines, plus what was withheld.

    `problems` is a report's `problems` list (None/empty is fine); `checks` is
    the cumulative check-id scope the row was graded by; `unmeasured` is the
    report's `unmeasured` list (None/empty is fine) — a `[needs: X]` waiter whose
    needed check X only went unmeasured is withheld, never told. Each returned
    line is the bracketed check title, its gate token, the aspect it names (if
    any), whose voice says it, and the sentence as first seen and as repeated.
    """
    R, player_view, check_id, _needs_of = _harness()
    records = [p for p in (problems or []) if isinstance(p, dict)]
    # The run's own rule: a check that only waits on an unmeasured one, down the
    # chain, is no finding (ChallengeRunner._drop_unmeasured_waiters).
    records = R._drop_unmeasured_waiters(
        R.__new__(R), {"problems": records, "unmeasured": list(unmeasured or [])}
    )["problems"]
    stages = R._player_stages()
    layer_map = R._player_layers()
    view = player_view(
        records,
        stages,
        is_infra=R._is_harness_infra_check,
        layer=None,
        layer_map=layer_map,
        checks=tuple(checks or ()),
        aspect_alarm=lambda p: R._missing_aspect_key(
            str(p.get("check", "")), p.get("observed")
        ),
    )

    lines = []
    for problem in view.visible:
        check = str(problem.get("check", "")).split("\n")[0]
        first, channel = R._told_label(problem, pass_kind="first", among=records)
        repeat, _ = R._told_label(problem, pass_kind="repeat")
        # What the page threw is said after the line, as the harness says it.
        if threw := R._threw_sentence(problem, channel):
            first, repeat = f"{first} {threw}", f"{repeat} {threw}"
        lines.append(
            {
                "check": check,
                "gate": check_id(check),
                "aspect": R._complaint_aspect(problem),
                "channel": channel,
                "first": first,
                "repeat": repeat,
            }
        )

    return {
        "stage": view.stage.number if view.stage else None,
        "visible": lines,
        "withheld": len(view.withheld),
        "aspect_alarms": view.aspect_alarms,
        # A failed [setup] step whose needs all passed: the runner stops the run
        # with a GRADER ALARM on it, so a row or broken copy that shows one is a
        # grader gap, never a told finding (two-round pairs test, 12-23: sweep 2
        # called nine such copies "killed").
        "alarms": list(view.alarms),
    }

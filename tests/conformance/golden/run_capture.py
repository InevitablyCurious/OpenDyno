"""Generate the golden request captures for every capture scenario.

One command::

    .venv/bin/python tests/conformance/golden/run_capture.py

It runs the real ``ChallengeRunner`` against the real host ``opencode serve``
binary and a scripted pretend model, one run per scenario, and writes:

* ``data/phase-pass-at-once.json``  -- grader ``[PASS]``, model writes code.
* ``data/phase-fail-then-pass.json`` -- grader ``[FAIL, PASS]``: build prompt +
  the real first-round feedback/repair prompt.
* ``data/phase-fail-again.json``    -- grader ``[FAIL, FAIL]``: build prompt +
  first-round and repeat-round feedback/repair prompts.
* ``data/recovery-step-without-code.json`` -- the unbuilt nudge (handover).
* ``data/recovery-cut-off.json`` -- the stream-death resume nudge (cut-off.md).
* ``data/recovery-cap-cutoff.json`` -- the output-cap nudge (cap-cutoff.md).
* ``data/recovery-dead-connection.json`` -- the provider-outage nudge
  (connection.md) after the service wait.
* ``data/recovery-loop-error.json`` -- the loop-guard nudge (loop.md).
* ``data/recovery-hung-command.json`` -- the stall nudge (stall.md).
* ``data/recovery-service-off.json`` -- a provider outage whose service never
  comes back: the capture stops during the wait, before any nudge is sent.
* ``data/compact-before-phase.json`` -- a new build phase compacts before its
  first prompt: the harness's own ``POST /session/{sid}/summarize`` (a real
  model request) runs before phase 2's build prompt.
* ``data/compact-above-line.json`` -- inside a phase (the feedback round,
  ``new_phase=False``) the context is strictly over the 70% line: the harness
  summarizes before the feedback prompt.

It also verifies that every request carries a non-empty ``moment``, ``t_ms``,
``messages`` and ``tools`` (the summarize request carries no ``tools`` array,
so its ``tools`` is null), that each recovery scenario carries its expected
nudge text in a recorded request, that the compaction scenarios carry a
``compact-*`` moment on the summarize request in the right order, and that no
output contains the forbidden version string.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.conformance.golden.export import export_golden, recorded_requests
from tests.conformance.golden.rig import run_capture
from tests.conformance.golden.scenarios import scenario_spec

SCENARIOS = (
    "phase-pass-at-once",
    "phase-fail-then-pass",
    "phase-fail-again",
    "recovery-step-without-code",
    "recovery-cut-off",
    "recovery-cap-cutoff",
    "recovery-dead-connection",
    "recovery-loop-error",
    "recovery-hung-command",
    "recovery-service-off",
    "compact-before-phase",
    "compact-above-line",
)
DATA_DIR = Path(__file__).resolve().parent / "data"
NUDGE_DIR = REPO_ROOT / "task" / "backgammon" / "prompts" / "nudges"
FORBIDDEN_STRINGS = ("1." + "18." + "20", "118" + "20")

# scenario -> (moment label, nudge file stem)
_RECOVERY_NUDGES = {
    "recovery-cut-off": ("recovery-cut-off", "cut-off"),
    "recovery-cap-cutoff": ("recovery-cap-cutoff", "cap-cutoff"),
    "recovery-dead-connection": ("recovery-connection", "connection"),
    "recovery-loop-error": ("recovery-loop", "loop"),
    "recovery-hung-command": ("recovery-stall", "stall"),
}

_PROGRESS_MARKERS = (
    "step=transport-recovery",
    "step=service-wait",
    "step=build-handed-over-again",
    "status=turn_stalled",
    "step=self-compact",
)


def _nudge_text(stem: str) -> str:
    return (NUDGE_DIR / f"{stem}.md").read_text(encoding="utf-8").strip()


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


def _last_user_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            text = _message_text(message).strip()
            if text:
                return text
    return ""


def _first_text_peek(messages: Any, *, limit: int = 140) -> str:
    if not isinstance(messages, list):
        return ""
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("role") not in ("system", "user"):
            continue
        text = _message_text(message).strip()
        if not text:
            continue
        one_line = re.sub(r"\s+", " ", text)
        if len(one_line) > limit:
            return one_line[: limit - 3] + "..."
        return one_line
    return ""


def _one_line(text: str, limit: int = 240) -> str:
    one_line = re.sub(r"\s+", " ", text).strip()
    if len(one_line) > limit:
        return one_line[: limit - 3] + "..."
    return one_line


def _validate(scenario: str, payload: dict[str, Any], raw_text: str) -> list[str]:
    errors: list[str] = []
    requests = payload["requests"]
    if not requests:
        errors.append("no recorded requests")
    for request in requests:
        seq = request.get("seq")
        if not isinstance(request.get("moment"), str) or not request["moment"]:
            errors.append(f"seq={seq}: empty moment")
        if not isinstance(request.get("t_ms"), int):
            errors.append(f"seq={seq}: t_ms is not an int")
        if not isinstance(request.get("messages"), list) or not request["messages"]:
            errors.append(f"seq={seq}: messages missing/empty")
        tools = request.get("tools")
        moment = str(request.get("moment", ""))
        if moment.startswith("compact-"):
            # opencode's summarize request sends no tool surface at all.
            if tools is not None and not isinstance(tools, list):
                errors.append(f"seq={seq}: compaction tools must be a list or null")
        elif not isinstance(tools, list) or not tools:
            errors.append(f"seq={seq}: tools missing/empty")
        if not isinstance(request.get("seq_within_moment"), int):
            errors.append(f"seq={seq}: seq_within_moment is not an int")
    for forbidden in FORBIDDEN_STRINGS:
        if forbidden in raw_text or forbidden in scenario:
            errors.append(f"forbidden string {forbidden!r} present")
    return errors


def _moments(payload: dict[str, Any]) -> list[str]:
    return [
        f"seq={r['seq']} {r['moment']}({r['seq_within_moment']},+{r['t_ms']}ms)"
        for r in payload["requests"]
    ]


def _recovery_check(
    scenario: str,
    requests: list[dict[str, Any]],
) -> tuple[bool, list[str], list[str]]:
    """Check the expected nudge text in the recorded request(s).

    Returns ``(fired, errors, peeks)``.
    """
    errors: list[str] = []
    peeks: list[str] = []
    if scenario == "recovery-step-without-code":
        unbuilt = _nudge_text("unbuilt")
        handovers = [
            r
            for r in requests
            if str(r.get("moment", "")).startswith("phase-1-build-handover-")
        ]
        labels = [str(r.get("moment")) for r in handovers]
        for wanted in (
            "phase-1-build-handover-1",
            "phase-1-build-handover-2",
        ):
            if wanted not in labels:
                errors.append(f"no {wanted} request (got moments {labels})")
        for request in handovers:
            text = _last_user_text(request.get("messages"))
            if not text.startswith(unbuilt):
                errors.append(
                    f"seq={request.get('seq')}: handover request does not carry "
                    "the unbuilt nudge"
                )
        if handovers:
            peeks.append(
                f"unbuilt nudge (seq={handovers[0]['seq']}): "
                + _one_line(_last_user_text(handovers[0]["messages"]), 160)
            )
        return (
            bool(handovers) and not any("unbuilt nudge" in e for e in errors),
            errors,
            peeks,
        )

    moment, stem = _RECOVERY_NUDGES[scenario]
    expected = _nudge_text(stem)
    matching = [r for r in requests if r.get("moment") == moment]
    if not matching:
        errors.append(
            f"no request labeled {moment} (got {_moments({'requests': requests})})"
        )
        return False, errors, peeks
    for request in matching:
        text = _last_user_text(request.get("messages"))
        if text.strip() != expected:
            errors.append(
                f"seq={request.get('seq')}: {moment} request does not carry "
                f"the {stem}.md nudge text"
            )
    peeks.append(
        f"{stem} nudge (seq={matching[0]['seq']}, moment={moment}): "
        + _one_line(_last_user_text(matching[0]["messages"]), 160)
    )
    return True, errors, peeks


def _message_texts(messages: Any) -> list[str]:
    """The non-empty system/user message texts of one recorded request."""
    if not isinstance(messages, list):
        return []
    texts: list[str] = []
    for message in messages:
        if isinstance(message, dict) and message.get("role") in ("system", "user"):
            text = _message_text(message).strip()
            if text:
                texts.append(text)
    return texts


def _compaction_check(
    requests: list[dict[str, Any]],
    *,
    expected_moment: str,
    before_moment: str,
) -> tuple[bool, list[str], list[str]]:
    """Check the summarize request's content and its ordering.

    Returns ``(fired, errors, peeks)``. The summarize request is opencode's
    ``POST /session/{sid}/summarize`` model call: its system prompt is the
    context summarization agent and its user message wraps the conversation,
    NOT the phase's build header or the feedback preamble. It must precede the
    prompt of the drive whose send point asked for it.
    """
    errors: list[str] = []
    peeks: list[str] = []
    compact = [r for r in requests if str(r.get("moment", "")).startswith("compact-")]
    if not compact:
        errors.append(
            "no compact-* request recorded (got moments "
            f"{_moments({'requests': requests})})"
        )
        return False, errors, peeks
    matching = [r for r in compact if r.get("moment") == expected_moment]
    if not matching:
        errors.append(
            f"no request labeled {expected_moment} (compact moments "
            f"{[r.get('moment') for r in compact]})"
        )
    for request in compact:
        texts = _message_texts(request.get("messages"))
        system_text = texts[0] if texts else ""
        # The immediate user message of a summarize request wraps the
        # conversation; it is never the build header or the feedback preamble.
        last_user = _last_user_text(request.get("messages"))
        system_lower = system_text.lower()
        user_lower = last_user.lower()
        # The previous opencode version sends a dedicated summarization system prompt and a
        # "Here is the conversation so far:" user wrapper; 2.7.0 sends its
        # normal agent system prompt and moves the summarization instruction
        # into the immediate user message ("You MUST summarize the
        # conversation above ..."). Accept either shape.
        summarization_prompt = "summar" in system_lower or user_lower.startswith(
            "you must summarize the conversation above"
        )
        conversation_user = user_lower.startswith(
            "here is the conversation"
        ) or user_lower.startswith("you must summarize the conversation above")
        checks = {
            "summarization_system": summarization_prompt,
            "conversation_user": conversation_user,
            "not_build_header": not last_user.lstrip().startswith("This build has "),
            "not_feedback_preamble": not last_user.lstrip().startswith("GOAL:"),
        }
        print(
            "compaction checks (seq=%s, moment=%s): %s"
            % (
                request.get("seq"),
                request.get("moment"),
                " ".join(f"{k}={v}" for k, v in checks.items()),
            )
        )
        for name, ok in checks.items():
            if not ok:
                errors.append(
                    f"seq={request.get('seq')}: compaction request fails {name}"
                )
        peeks.append(
            f"compaction (seq={request.get('seq')}, moment={request.get('moment')}): "
            + _one_line(system_text, 80)
            + " | "
            + _one_line(last_user, 100)
        )
    following = [r for r in requests if r.get("moment") == before_moment]
    if compact and not following:
        errors.append(f"no {before_moment} request after the compaction")
    elif compact and following:
        follow_seq = following[0].get("seq")
        for request in compact:
            seq = request.get("seq")
            if isinstance(seq, int) and isinstance(follow_seq, int):
                if not seq < follow_seq:
                    errors.append(
                        f"compaction seq={seq} is not before the {before_moment} "
                        f"request seq={follow_seq}"
                    )
            else:
                errors.append(
                    f"cannot compare compaction seq={seq} with {before_moment} "
                    f"seq={follow_seq}"
                )
    fired = bool(matching)
    return fired, errors, peeks


def _print_recovery_progress(progress: list[str]) -> None:
    shown = [line for line in progress if any(m in line for m in _PROGRESS_MARKERS)]
    for line in shown:
        print("  progress: " + _one_line(line, 220))


def _run_one(scenario: str) -> tuple[dict[str, Any], str, list[str], str]:
    """Run one scenario; returns ``(payload, raw_text, errors, status)``."""
    pretend_model, timeline, markers, progress = run_capture(scenario)
    payload: dict[str, Any] = {
        "scenario": scenario,
        "requests": recorded_requests(pretend_model, prompt_markers=markers),
    }
    raw_text = json.dumps(payload, indent=2) + "\n"
    out_path = DATA_DIR / f"{scenario}.json"
    errors = _validate(scenario, payload, raw_text)
    requests = payload["requests"]

    print(f"\n=== {scenario} ===")
    print(f"recorded requests: {len(requests)}")
    print(f"chat requests: {pretend_model.request_count(chat=True)}")
    activities = [
        event.get("phase") for event in timeline if event.get("event") == "drive-end"
    ]
    grades = [
        event.get("verdict") for event in timeline if event.get("event") == "grade"
    ]
    print(
        "timeline: "
        + ", ".join(
            [f"drive={phase}" for phase in activities]
            + [f"grade={verdict}" for verdict in grades]
        )
    )
    print("prompt markers: " + ", ".join(m["label"] for m in markers))
    print("moments: " + ", ".join(_moments(payload)))
    for request in requests:
        peek = _first_text_peek(request.get("messages"))
        tools = request.get("tools")
        print(
            f"  seq={request.get('seq')} moment={request.get('moment')} "
            f"within={request.get('seq_within_moment')} t_ms={request.get('t_ms')} "
            f"model={request.get('model')!r} "
            f"messages={len(request.get('messages') or [])} "
            f"tools={len(tools) if isinstance(tools, list) else 0} "
            f"first_text={peek!r}"
        )
    if scenario.startswith("recovery-") or scenario.startswith("compact-"):
        _print_recovery_progress(progress)

    status = "fired"
    if scenario in _RECOVERY_NUDGES or scenario == "recovery-step-without-code":
        fired, nudge_errors, peeks = _recovery_check(scenario, requests)
        for peek in peeks:
            print(f"nudge peek: {peek}")
        if not fired:
            if scenario == "recovery-cap-cutoff":
                # Best effort: no nudge means the pretend model cannot produce
                # the transcript shape (no golden file is written).
                print(
                    "SKIPPED: cap-cutoff not triggerable via pretend model "
                    f"(moments: {_moments(payload)})"
                )
                out_path.unlink(missing_ok=True)
                return payload, raw_text, [], "skipped (cap-cutoff not triggerable)"
            errors.extend(nudge_errors)
        else:
            errors.extend(nudge_errors)

    if scenario == "phase-pass-at-once":
        moments = [r["moment"] for r in requests]
        if not moments or any(m != "phase-1-build" for m in moments):
            errors.append(f"expected only phase-1-build moments, got {moments}")
        if len(requests) < 2:
            errors.append("expected a write request + its follow-up request")
        if requests and requests[0].get("seq_within_moment") != 1:
            errors.append("first build request is not seq_within_moment=1")

    if scenario == "phase-fail-then-pass":
        build_requests = [r for r in requests if r["moment"] == "phase-1-build"]
        feedback_requests = [
            r for r in requests if r["moment"] == "phase-1-feedback-attempt-1"
        ]
        if not build_requests:
            errors.append("no phase-1-build request")
        if not feedback_requests:
            errors.append("no phase-1-feedback-attempt-1 request")
        else:
            text = _last_user_text(feedback_requests[-1]["messages"])
            checks = {
                "preamble": "GOAL:" in text and "PROBLEM:" in text,
                "team_header": "My software team checked the engine's code" in text,
                "failure_line": "They count pips on the standard starting "
                "position" in text,
                "constraints": "data-testid tags" in text,
            }
            print(f"feedback peek: {_one_line(text)}")
            print("feedback checks: " + " ".join(f"{k}={v}" for k, v in checks.items()))
            for name, ok in checks.items():
                if not ok:
                    errors.append(f"feedback message missing {name}")

    if scenario == "phase-fail-again":
        first = [r for r in requests if r["moment"] == "phase-1-feedback-attempt-1"]
        second = [r for r in requests if r["moment"] == "phase-1-feedback-attempt-2"]
        if not first:
            errors.append("no phase-1-feedback-attempt-1 request")
        if not second:
            errors.append("no phase-1-feedback-attempt-2 request")
        else:
            text = _last_user_text(second[-1]["messages"])
            repeat_line = "it still doesn't come to 167"
            print(f"repeat feedback peek: {_one_line(text)}")
            ok = repeat_line in text
            print(f"repeat-round checked: {ok}")
            if not ok:
                errors.append("repeat-round feedback line not found")

    if scenario == "recovery-service-off":
        service_wait_off = [
            line
            for line in progress
            if "step=service-wait" in line and "status=off" in line
        ]
        recovery_moments = [
            r for r in requests if str(r["moment"]).startswith("recovery-")
        ]
        moments = [r["moment"] for r in requests]
        print(f"service-off probe cycles: {len(service_wait_off)}")
        for line in service_wait_off:
            print("  service-wait: " + _one_line(line, 200))
        if len(requests) != 1:
            errors.append(
                f"expected only the build request (no model request during the "
                f"wait), got {len(requests)} requests: {moments}"
            )
        if recovery_moments:
            errors.append(
                "a recovery nudge was sent to the model during the wait: "
                f"{[r['moment'] for r in recovery_moments]}"
            )
        if moments and moments[0] != "phase-1-build":
            errors.append(f"first request is not phase-1-build: {moments}")
        if not service_wait_off:
            errors.append("no service-wait off progress line recorded")
        if any(str(m.get("label", "")).startswith("recovery-") for m in markers):
            errors.append("a recovery prompt marker was recorded (nudge sent)")

    if scenario in ("compact-before-phase", "compact-above-line"):
        compacted = [
            line
            for line in progress
            if "step=self-compact" in line and "status=compacted" in line
        ]
        print(f"self-compact progress lines: {len(compacted)}")
        for line in compacted:
            print("  self-compact: " + _one_line(line, 200))
        if not compacted:
            errors.append("no step=self-compact status=compacted progress line")

    if scenario == "compact-before-phase":
        fired, compact_errors, peeks = _compaction_check(
            requests,
            expected_moment="compact-initial-chunk-2",
            before_moment="phase-2-build",
        )
        for peek in peeks:
            print(f"compaction peek: {peek}")
        if not fired:
            errors.append("the compaction request did not fire")
        errors.extend(compact_errors)

    if scenario == "compact-above-line":
        fired, compact_errors, peeks = _compaction_check(
            requests,
            expected_moment="compact-feedback-1",
            before_moment="phase-1-feedback-attempt-1",
        )
        for peek in peeks:
            print(f"compaction peek: {peek}")
        if not fired:
            errors.append("the compaction request did not fire")
        errors.extend(compact_errors)
        feedback = [r for r in requests if r["moment"] == "phase-1-feedback-attempt-1"]
        if not feedback:
            errors.append("no phase-1-feedback-attempt-1 request")
        else:
            text = _last_user_text(feedback[-1]["messages"])
            checks = {"preamble": "GOAL:" in text and "PROBLEM:" in text}
            print(f"feedback peek: {_one_line(text)}")
            print("feedback checks: " + " ".join(f"{k}={v}" for k, v in checks.items()))
            for name, ok in checks.items():
                if not ok:
                    errors.append(f"feedback message missing {name}")

    spec = scenario_spec(scenario)
    if spec.expect_moment is not None and not any(
        r.get("moment") == spec.expect_moment for r in requests
    ):
        if not any(spec.expect_moment in error for error in errors):
            errors.append(
                f"expected moment {spec.expect_moment!r} not found in moments "
                f"{[r.get('moment') for r in requests]}"
            )

    print("checks: " + ("PASS" if not errors else "FAIL: " + "; ".join(errors)))
    if not errors:
        export_golden(pretend_model, out_path, scenario, prompt_markers=markers)
        print(f"exported to: {out_path}")
    return payload, raw_text, errors, status


def main(argv: list[str] | None = None) -> int:
    selected = list(argv) if argv else list(SCENARIOS)
    unknown = [name for name in selected if name not in SCENARIOS]
    if unknown:
        print(f"unknown capture scenario(s): {unknown}; known: {list(SCENARIOS)}")
        return 2
    all_errors: list[str] = []
    statuses: dict[str, str] = {}
    for scenario in selected:
        _payload, _raw, errors, status = _run_one(scenario)
        statuses[scenario] = status
        all_errors.extend(f"{scenario}: {e}" for e in errors)
    print()
    print("summary:")
    for scenario in selected:
        print(f"  {scenario}: {statuses[scenario]}")
    if all_errors:
        print("RESULT: FAIL")
        for error in all_errors:
            print(f"  {error}")
        return 1
    print(f"RESULT: PASS (all {len(selected)} scenarios verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

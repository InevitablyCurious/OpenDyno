"""The compaction rule proved through the contract with a scripted fake harness.

No Docker, no network, no opencode: every check goes through ``HarnessAdapter``
+ ``should_compact`` / ``line_text`` / ``line_tokens`` + ``compact_with_retry`` /
``compact_if_needed`` + ``check_capabilities``. Covers RESEARCH §E2.
"""

from __future__ import annotations

import pytest

from harness.compaction_driver import (
    CompactionOutcome,
    compact_if_needed,
    compact_with_retry,
)
from harness.compaction_rule import (
    OFF,
    line_text,
    line_tokens,
    should_compact,
)
from harness.harness_contract import (
    SELF_REPORTED,
    SELF_UNREPORTED,
    CompactResult,
    Context,
    HarnessStatement,
    check_capabilities,
)
from tests._fake_harness import FakeHarness

WINDOW = 262_144
LINE = 70
LINE_TOKENS = line_tokens(LINE, WINDOW)  # 183_500
PHASES = ("build", "repair", "roll-back", "board")


def _stmt(**overrides: object) -> HarnessStatement:
    fields: dict[str, object] = {
        "name": "fake",
        "version": "1.0",
        "reports_size": True,
        "can_compact": True,
        "self_compaction": SELF_REPORTED,
        "self_compacts_at": 230_144,
    }
    fields.update(overrides)
    return HarnessStatement(**fields)  # type: ignore[arg-type]


def _fake(
    statement: HarnessStatement | None = None,
    *,
    context: list[Context] | None = None,
    results: list[CompactResult | Exception] | None = None,
    self_compactions: int = 0,
) -> FakeHarness:
    return FakeHarness(
        statement or _stmt(),
        script_context=context,
        compact_results=results,
        self_compaction_count=self_compactions,
    )


def _send_point_driver(
    fake: FakeHarness, session: str, turns: list[str], line: int | None
) -> list[CompactionOutcome]:
    """A minimal caller: check once BEFORE each send, never after the last turn."""
    outcomes: list[CompactionOutcome] = []
    for text in turns:
        outcomes.append(compact_if_needed(fake, session, line))
        fake.send(session, text)
    return outcomes


# ── percentages ──────────────────────────────────────────────────────────────


def test_percentage_boundaries_are_strictly_over_line() -> None:
    assert LINE == 70
    assert LINE_TOKENS == 183_500
    assert should_compact(183_499, WINDOW, LINE) is False  # below the line
    assert should_compact(183_500, WINDOW, LINE) is False  # exactly the line
    assert should_compact(183_501, WINDOW, LINE) is True  # one token over


@pytest.mark.parametrize(
    ("used", "status", "attempts"),
    [
        (183_499, "not_needed", 0),
        (183_500, "not_needed", 0),
        (183_501, "completed", 1),
    ],
    ids=["below-line", "exactly-at-line", "one-token-over"],
)
def test_send_point_driver_compacts_only_over_line(
    used: int, status: str, attempts: int
) -> None:
    fake = _fake(
        context=[Context(used=used, size=WINDOW)],
        results=[CompactResult("completed", "ok", used)],
    )
    outcome = compact_if_needed(fake, fake.open("boundary"), LINE)
    assert outcome.status == status
    assert outcome.attempts == attempts
    assert len(fake.compact_calls) == attempts


def test_unknown_context_never_compacts() -> None:
    fake = _fake(
        context=[Context(used=None, size=WINDOW)],
        results=[CompactResult("completed", "ok", 250_000)],
    )
    outcome = compact_if_needed(fake, fake.open("unknown"), LINE)
    assert outcome.status == "not_needed"
    assert outcome.attempts == 0
    assert outcome.used_before is None
    assert fake.compact_calls == []
    assert should_compact(None, WINDOW, LINE) is False


def test_line_none_is_off_and_never_compacts() -> None:
    fake = _fake(
        context=[Context(used=250_000, size=WINDOW)],
        results=[CompactResult("completed", "ok", 250_000)],
    )
    outcome = compact_if_needed(fake, fake.open("off"), None)
    assert outcome.status == "not_needed"
    assert outcome.attempts == 0
    assert fake.compact_calls == []
    assert should_compact(250_000, WINDOW, None) is False
    assert line_text(None, WINDOW) == OFF


# ── phases: decision depends only on used/size/line ─────────────────────────


@pytest.mark.parametrize("used", [183_499, 183_500, 183_501])
def test_decision_is_identical_under_every_phase_label(used: int) -> None:
    verdicts = {phase: should_compact(used, WINDOW, LINE) for phase in PHASES}
    assert len(set(verdicts.values())) == 1
    assert next(iter(verdicts.values())) is should_compact(used, WINDOW, LINE)


# ── retry once ───────────────────────────────────────────────────────────────


def test_retry_once_then_completes() -> None:
    fake = _fake(
        results=[
            CompactResult("failed", "first failed", 183_501),
            CompactResult("completed", "second worked", 183_501),
        ]
    )
    session = fake.open("retry-ok")
    outcome = compact_with_retry(fake, session)
    assert outcome == CompactionOutcome("completed", 2, "second worked", 183_501)
    assert fake.compact_calls == [session, session]


def test_two_failures_end_failed_after_two_attempts() -> None:
    fake = _fake(
        results=[
            CompactResult("failed", "first failed", 183_501),
            CompactResult("failed", "second failed", 183_501),
        ]
    )
    session = fake.open("retry-fail")
    outcome = compact_with_retry(fake, session)
    assert outcome == CompactionOutcome("failed", 2, "second failed", 183_501)
    assert fake.compact_calls == [session, session]


def test_success_on_first_attempt_does_not_retry() -> None:
    fake = _fake(results=[CompactResult("completed", "ok", 183_501)])
    session = fake.open("first-ok")
    outcome = compact_with_retry(fake, session)
    assert outcome == CompactionOutcome("completed", 1, "ok", 183_501)
    assert fake.compact_calls == [session]


def test_raised_error_is_a_failure_and_retries_once() -> None:
    fake = _fake(
        results=[
            RuntimeError("transport boom"),
            CompactResult("completed", "second worked", 183_501),
        ]
    )
    outcome = compact_with_retry(fake, "s")
    assert outcome == CompactionOutcome("completed", 2, "second worked", 183_501)
    assert len(fake.compact_calls) == 2


def test_two_raised_errors_end_failed_after_two_attempts() -> None:
    fake = _fake(
        results=[RuntimeError("first boom"), RuntimeError("second boom")],
    )
    outcome = compact_with_retry(fake, "s")
    assert outcome == CompactionOutcome("failed", 2, "second boom", None)
    assert len(fake.compact_calls) == 2


# ── two-self-compactions stop ───────────────────────────────────────────────


def _two_self_compactions_stop(fake: FakeHarness, session: str) -> bool:
    return len(fake.self_compactions(session)) >= 2


def test_asked_compaction_never_counts_as_self_and_threshold_is_two() -> None:
    fake = _fake(results=[CompactResult("completed", "ok", 183_501)])
    session = fake.open("self-count")
    assert len(fake.self_compactions(session)) == 0

    outcome = compact_with_retry(fake, session)  # one ASKED compaction
    assert outcome.status == "completed"
    assert len(fake.self_compactions(session)) == 0  # asked did not bump self count

    fake.self_compaction_count = 1  # the harness's one own compaction
    assert len(fake.self_compactions(session)) == 1  # unchanged by the asked compact()
    assert _two_self_compactions_stop(fake, session) is False

    fake.self_compaction_count = 2  # the harness's second own compaction
    assert len(fake.self_compactions(session)) == 2
    assert _two_self_compactions_stop(fake, session) is True


# ── no compaction after the last turn ───────────────────────────────────────


def test_no_compaction_when_nothing_is_sent() -> None:
    fake = _fake(
        context=[Context(used=250_000, size=WINDOW)],
        results=[CompactResult("completed", "ok", 250_000)],
    )
    session = fake.open("no-send")
    outcomes = _send_point_driver(fake, session, [], LINE)
    assert outcomes == []
    assert fake.sent == []
    assert fake.compact_calls == []  # over-line context, but no send -> no check


def test_check_runs_before_the_send_and_never_after_the_last_turn() -> None:
    fake = _fake(
        context=[Context(used=250_000, size=WINDOW)],
        results=[CompactResult("completed", "ok", 250_000)],
    )
    session = fake.open("one-send")
    outcomes = _send_point_driver(fake, session, ["do the work"], LINE)
    assert [outcome.status for outcome in outcomes] == ["completed"]
    assert fake.sent == ["do the work"]
    assert fake.compact_calls == [session]  # nothing compacts after the last turn


# ── refusals by name (C3 / C5) ──────────────────────────────────────────────


def test_refusal_missing_compact_names_the_mode_off_remedy() -> None:
    verdict = check_capabilities(_stmt(can_compact=False), pct=70, size=WINDOW)
    assert verdict.blocked is True
    assert [problem.item for problem in verdict.refusals] == ["compact"]
    assert "set BENCH_COMPACT_ABOVE=off" in verdict.refusals[0].message


def test_refusal_line_at_or_above_self_line_names_both_numbers() -> None:
    statement = _stmt(self_compaction=SELF_REPORTED, self_compacts_at=230_144)
    assert line_tokens(88, WINDOW) >= 230_144
    verdict = check_capabilities(statement, pct=88, size=WINDOW)
    assert verdict.blocked is True
    assert [problem.item for problem in verdict.refusals] == ["self_compacts_at"]
    message = verdict.refusals[0].message
    assert "88% of 262144" in message
    assert "230,144" in message
    assert str(line_tokens(88, WINDOW)) in message


def test_unreported_self_compactions_with_manual_compact_is_a_warning() -> None:
    # Pi case: manual compaction (can_compact=True) allows unreported own
    # compactions; only the stop rule is ruled down to a warning.
    statement = _stmt(self_compaction=SELF_UNREPORTED, self_compacts_at=None)
    verdict = check_capabilities(statement, pct=70, size=WINDOW)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [problem.item for problem in verdict.warnings] == ["self_compactions"]
    assert "cannot be detected" in verdict.warnings[0].message


def test_rule_off_unreported_self_compactions_is_a_warning_not_blocked() -> None:
    statement = _stmt(self_compaction=SELF_UNREPORTED, self_compacts_at=None)
    verdict = check_capabilities(statement, pct=None, size=WINDOW)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [problem.item for problem in verdict.warnings] == ["self_compactions"]
    assert "does not report its own compactions" in verdict.warnings[0].message


# ── fingerprint ─────────────────────────────────────────────────────────────


def test_line_fingerprint_is_same_value_for_same_percentage_and_window() -> None:
    assert line_text(70, WINDOW) == line_text(70, WINDOW)
    assert line_text(70, WINDOW) == "new phases, and above 70% of 262144"
    assert line_text(70, WINDOW) != line_text(71, WINDOW)
    assert line_text(70, WINDOW) != line_text(70, 200_000)

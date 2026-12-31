"""Unit tests for the harness-agnostic compaction contract."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from harness.compaction_rule import line_tokens
from harness.harness_contract import (
    SELF_NEVER,
    SELF_REPORTED,
    SELF_UNREPORTED,
    CapabilityProblem,
    CapabilityVerdict,
    CompactResult,
    Context,
    Ended,
    HarnessStatement,
    check_capabilities,
)

# ── dataclasses ─────────────────────────────────────────────────────────────


def test_statement_fields_and_default() -> None:
    stmt = HarnessStatement(
        name="opencode",
        version="2.7.0",
        reports_size=True,
        can_compact=True,
        self_compaction=SELF_REPORTED,
    )
    assert stmt.name == "opencode"
    assert stmt.version == "2.7.0"
    assert stmt.reports_size is True
    assert stmt.can_compact is True
    assert stmt.self_compaction == "reported"
    assert stmt.self_compacts_at is None


def test_statement_is_frozen() -> None:
    stmt = HarnessStatement("opencode", "2.7.0", True, True, SELF_NEVER)
    with pytest.raises(FrozenInstanceError):
        stmt.name = "other"  # type: ignore[misc]


def test_ended_defaults() -> None:
    ended = Ended(status="finished")
    assert ended.status == "finished"
    assert ended.text == ""
    assert Ended("error", "boom").text == "boom"


def test_context_fields() -> None:
    ctx = Context(used=1000, size=262144)
    assert (ctx.used, ctx.size) == (1000, 262144)
    unknown = Context(used=None, size=None)
    assert (unknown.used, unknown.size) == (None, None)


def test_compact_result_defaults() -> None:
    result = CompactResult(status="completed")
    assert result.status == "completed"
    assert result.reason == ""
    assert result.used_before is None
    failed = CompactResult("failed", "no answer", 1234)
    assert (failed.status, failed.reason, failed.used_before) == (
        "failed",
        "no answer",
        1234,
    )


def test_verdict_and_problem_fields() -> None:
    problem = CapabilityProblem(item="context", message="missing")
    verdict = CapabilityVerdict(blocked=True, refusals=[problem], warnings=[])
    assert verdict.blocked is True
    assert verdict.refusals == [problem]
    assert verdict.warnings == []


def _capable(**overrides: object) -> HarnessStatement:
    fields: dict[str, object] = {
        "name": "fake",
        "version": "1.0",
        "reports_size": True,
        "can_compact": True,
        "self_compaction": SELF_REPORTED,
        "self_compacts_at": 230144,
    }
    fields.update(overrides)
    return HarnessStatement(**fields)  # type: ignore[arg-type]


# ── check_capabilities: rule on ─────────────────────────────────────────────


def test_rule_on_fully_capable_is_not_blocked() -> None:
    verdict = check_capabilities(_capable(), pct=70, size=262144)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert verdict.warnings == []


def test_rule_on_missing_context_is_refused() -> None:
    verdict = check_capabilities(_capable(reports_size=False), pct=70, size=262144)
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["context"]
    assert "fake" in verdict.refusals[0].message
    assert "does not report its context size" in verdict.refusals[0].message


def test_rule_on_missing_compact_is_refused_with_remedy() -> None:
    verdict = check_capabilities(_capable(can_compact=False), pct=70, size=262144)
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["compact"]
    assert (
        "set BENCH_COMPACT_ABOVE=off to run this harness" in verdict.refusals[0].message
    )


def test_rule_on_unreported_self_compactions_with_manual_compact_warns() -> None:
    # Pi case: can_compact=True + self_compaction=unreported is allowed, with
    # the uncountable "two self-compactions" stop ruled down to a warning.
    verdict = check_capabilities(
        _capable(self_compaction=SELF_UNREPORTED, self_compacts_at=None),
        pct=70,
        size=262144,
    )
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [p.item for p in verdict.warnings] == ["self_compactions"]
    assert "cannot be detected" in verdict.warnings[0].message
    assert "cannot count" in verdict.warnings[0].message


def test_rule_on_unreported_self_compactions_without_compact_is_refused() -> None:
    verdict = check_capabilities(
        _capable(
            can_compact=False,
            self_compaction=SELF_UNREPORTED,
            self_compacts_at=None,
        ),
        pct=70,
        size=262144,
    )
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["compact", "self_compactions"]
    assert "can't count" in verdict.refusals[1].message


def test_rule_on_reported_without_self_line_is_refused() -> None:
    verdict = check_capabilities(
        _capable(self_compaction=SELF_REPORTED, self_compacts_at=None),
        pct=70,
        size=262144,
    )
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["self_compacts_at"]


def test_rule_on_line_at_or_above_self_line_is_refused() -> None:
    stmt = _capable(self_compacts_at=230144)
    # 88% of 262144 = 230686 tokens, at or above the harness's own 230144-token line.
    assert line_tokens(88, 262144) >= 230144
    verdict = check_capabilities(stmt, pct=88, size=262144)
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["self_compacts_at"]
    message = verdict.refusals[0].message
    assert "88% of 262144" in message
    assert "230,144" in message
    assert str(line_tokens(88, 262144)) in message


def test_rule_on_line_below_self_line_is_not_blocked() -> None:
    stmt = _capable(self_compacts_at=230144)
    assert line_tokens(70, 262144) < 230144
    verdict = check_capabilities(stmt, pct=70, size=262144)
    assert verdict.blocked is False
    assert verdict.refusals == []


def test_rule_on_never_self_compacts_does_not_require_self_line() -> None:
    verdict = check_capabilities(
        _capable(self_compaction=SELF_NEVER, self_compacts_at=None),
        pct=88,
        size=262144,
    )
    assert verdict.blocked is False
    assert verdict.refusals == []


# ── check_capabilities: helpers at-once cap ─────────────────────────────────


def test_helpers_over_statement_cap_is_refused_by_name() -> None:
    stmt = _capable(name="pi", helpers="joined", helpers_at_once=3)
    verdict = check_capabilities(stmt, pct=70, size=262144, helpers=4)
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["helpers"]
    assert (
        verdict.refusals[0].message
        == "pi allows at most 3 helpers at once, and the start asks for 4"
    )


def test_helpers_over_cap_is_refused_with_rule_off_too() -> None:
    stmt = _capable(name="pi", helpers="joined", helpers_at_once=3)
    verdict = check_capabilities(stmt, pct=None, size=262144, helpers=8)
    assert verdict.blocked is True
    assert [p.item for p in verdict.refusals] == ["helpers"]
    assert (
        verdict.refusals[0].message
        == "pi allows at most 3 helpers at once, and the start asks for 8"
    )


def test_helpers_at_statement_cap_is_not_refused() -> None:
    stmt = _capable(name="pi", helpers="joined", helpers_at_once=3)
    verdict = check_capabilities(stmt, pct=70, size=262144, helpers=3)
    assert verdict.blocked is False
    assert verdict.refusals == []


def test_helpers_with_no_known_cap_are_not_refused() -> None:
    # opencode: helpers_at_once is None (no known cap).
    stmt = _capable(name="opencode", helpers="detached", helpers_at_once=None)
    verdict = check_capabilities(stmt, pct=70, size=262144, helpers=8)
    assert verdict.blocked is False
    assert verdict.refusals == []


def test_helpers_unlimited_against_statement_cap_is_not_refused() -> None:
    # Pi: helpers_at_once is 3. "unlimited" means the harness's own limit, not a
    # refusal, and must not compare the string against the numeric cap.
    stmt = _capable(
        name="pi",
        helpers="joined",
        helpers_at_once=3,
        helper_context="live",
    )
    verdict = check_capabilities(stmt, pct=70, size=262144, helpers="unlimited")
    assert verdict.blocked is False
    assert [p.item for p in verdict.refusals] == []


def test_helpers_unlimited_with_no_known_cap_is_not_refused() -> None:
    # opencode: helpers_at_once is None (no known cap).
    stmt = _capable(
        name="opencode",
        helpers="detached",
        helpers_at_once=None,
        helper_context="live",
    )
    verdict = check_capabilities(stmt, pct=70, size=262144, helpers="unlimited")
    assert verdict.blocked is False
    assert verdict.refusals == []


# ── check_capabilities: rule off ────────────────────────────────────────────


def test_rule_off_missing_context_warns_not_reported() -> None:
    verdict = check_capabilities(_capable(reports_size=False), pct=None, size=262144)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [p.item for p in verdict.warnings] == ["context"]
    assert "not reported" in verdict.warnings[0].message


def test_rule_off_unreported_self_compactions_warns() -> None:
    verdict = check_capabilities(
        _capable(self_compaction=SELF_UNREPORTED, self_compacts_at=None),
        pct=None,
        size=262144,
    )
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [p.item for p in verdict.warnings] == ["self_compactions"]
    message = verdict.warnings[0].message
    assert 'the "two self-compactions before one grade" stop can\'t work' in message
    assert "can't work" in message


def test_rule_off_never_checks_compact() -> None:
    stmt = _capable(
        can_compact=False,
        reports_size=False,
        self_compaction=SELF_UNREPORTED,
        self_compacts_at=None,
    )
    verdict = check_capabilities(stmt, pct=None, size=262144)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert [p.item for p in verdict.warnings] == ["context", "self_compactions"]

"""Unit tests for the helpers part of the harness-agnostic contract.

Covers RESEARCH-HELPERS D1/D2/D7: the four statement fields, the ``Helper``
record, and the helper refusals/warnings of ``check_capabilities``.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    SELF_REPORTED,
    CapabilityProblem,
    HarnessStatement,
    Helper,
    check_capabilities,
)

WINDOW = 262_144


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


def _items(problems: list[CapabilityProblem]) -> list[str]:
    return [problem.item for problem in problems]


# ── statement fields ────────────────────────────────────────────────────────


def test_statement_helper_fields_default_to_off() -> None:
    stmt = _stmt()
    assert stmt.helpers == "none"
    assert stmt.helpers_at_once is None
    assert stmt.helper_context == "none"
    assert stmt.helper_view == "none"


def test_statement_helper_fields_can_be_set() -> None:
    stmt = _stmt(
        helpers="joined",
        helpers_at_once=4,
        helper_context="live",
        helper_view="screen",
    )
    assert stmt.helpers == "joined"
    assert stmt.helpers_at_once == 4
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "screen"


# ── Helper record ───────────────────────────────────────────────────────────


def test_helper_state_constants() -> None:
    assert (
        HELPER_WORKING,
        HELPER_FINISHED,
        HELPER_ERROR,
        HELPER_ABORTED,
        HELPER_UNKNOWN,
    ) == ("working", "finished", "error", "aborted", "unknown")


def test_helper_accepts_every_documented_field() -> None:
    helper = Helper(
        id="ses_abc",
        round=1,
        parent=None,
        name="Check the doubling cube",
        kind="general",
        state=HELPER_WORKING,
        started=1798487940000,
        ended=1798488000000,
        used=41250,
        size=WINDOW,
        moved=1798487990000,
        error=None,
    )
    assert helper.id == "ses_abc"
    assert helper.round == 1
    assert helper.parent is None
    assert helper.name == "Check the doubling cube"
    assert helper.kind == "general"
    assert helper.state == "working"
    assert helper.started == 1798487940000
    assert helper.ended == 1798488000000
    assert helper.used == 41250
    assert helper.size == WINDOW
    assert helper.moved == 1798487990000
    assert helper.error is None


def test_helper_optional_fields_default_to_none() -> None:
    helper = Helper(
        id="call_7#2",
        round=2,
        parent=None,
        name="Check the cube",
        kind=None,
        state=HELPER_ERROR,
    )
    assert helper.started is None
    assert helper.ended is None
    assert helper.used is None
    assert helper.size is None
    assert helper.moved is None
    assert helper.error is None


def test_helper_is_frozen() -> None:
    helper = Helper("ses_abc", 1, None, "subagent", None, HELPER_WORKING)
    with pytest.raises(FrozenInstanceError):
        helper.state = HELPER_FINISHED  # type: ignore[misc]


# ── check_capabilities: helpers on, refusals by name (D7) ───────────────────


def test_helpers_on_with_statement_none_is_refused_by_name() -> None:
    stmt = _stmt(helpers="none")
    verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=1)
    assert verdict.blocked is True
    assert _items(verdict.refusals) == ["helpers"]
    assert (
        verdict.refusals[0].message
        == "this harness has no helpers — set BENCH_HELPERS=off to run it"
    )


def test_helpers_on_with_joined_live_is_not_refused_or_warned() -> None:
    stmt = _stmt(helpers="joined", helper_context="live")
    verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=1)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert verdict.warnings == []


def test_helpers_on_with_detached_is_allowed() -> None:
    # Background (detached) helpers are no longer refused here: proving them is
    # a later concern, so the verdict must not block or name a helper refusal.
    stmt = _stmt(helpers="detached", helper_context="live")
    verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=2)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert _items(verdict.refusals) != ["helpers"]


@pytest.mark.parametrize("helper_context", ["at_end", "none"])
def test_helpers_on_without_live_context_warns_not_refuses(
    helper_context: str,
) -> None:
    stmt = _stmt(helpers="joined", helper_context=helper_context)
    verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=1)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert _items(verdict.warnings) == ["helper_context"]
    assert verdict.warnings[0].message == (
        "helpers' context is not reported live; the start screen says not reported"
    )


def test_helpers_refusal_applies_when_compaction_rule_is_off() -> None:
    stmt = _stmt(helpers="none")
    verdict = check_capabilities(stmt, pct=None, size=WINDOW, helpers=1)
    assert verdict.blocked is True
    assert _items(verdict.refusals) == ["helpers"]


# ── check_capabilities: helpers off leaves compaction checks unchanged ──────


def test_helpers_off_never_refuses_for_any_statement() -> None:
    for helpers_value in ("none", "joined", "detached"):
        stmt = _stmt(
            helpers=helpers_value,
            helper_context="none",
            helper_view="none",
        )
        verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=None)
        assert verdict.blocked is False
        assert verdict.refusals == []
        assert verdict.warnings == []


def test_helpers_off_keeps_compaction_refusals_by_name() -> None:
    stmt = _stmt(helpers="none", can_compact=False)
    verdict = check_capabilities(stmt, pct=70, size=WINDOW, helpers=None)
    assert verdict.blocked is True
    assert _items(verdict.refusals) == ["compact"]
    assert "set BENCH_COMPACT_ABOVE=off" in verdict.refusals[0].message


def test_helpers_off_keeps_rule_off_warnings_by_name() -> None:
    stmt = _stmt(helpers="none", reports_size=False)
    verdict = check_capabilities(stmt, pct=None, size=WINDOW, helpers=None)
    assert verdict.blocked is False
    assert verdict.refusals == []
    assert _items(verdict.warnings) == ["context"]

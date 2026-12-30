"""Contract-level pin for multi-level helpers, both helper kinds, and windows.

Fake-harness tests only (no Docker, no network, no real model). They pin the
new contract truths the adapters must keep:

- ``state()`` is ``"idle"`` only when the lead, every helper at every level,
  and anything waiting to wake the lead are quiet; a helper working at any
  level, or a pending wake message, is never ``"idle"`` — including the
  in-between moment when a level-2 helper finished and its level-1 parent is
  still consuming the result.
- ``state()`` is ``"waiting"`` (the lead waits on its helpers, i.e.
  ``lead_waiting``) for BOTH helper kinds: ``lead-waits`` (joined) and
  ``background`` (detached); the statement carries the kind and each helper
  record carries its ``level`` and its ``model``.
- A helper's window (``Helper.size``) is its OWN model's window, smaller than
  and distinct from the lead's ``Context.size`` (Change 2).
- ``abort()`` leaves every level quiet and nothing re-wakes the lead; the
  session stays ``"idle"`` over re-checks.
- ``check_capabilities`` does not refuse ``helpers="detached"`` with
  ``BENCH_HELPERS`` on; ``helpers="none"`` is refused by name; neither verdict
  changes when ``helper_levels``/``allowed_models`` are set.
"""

from __future__ import annotations

import pytest

from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_FINISHED,
    HELPER_WORKING,
    SELF_REPORTED,
    Context,
    HarnessStatement,
    Helper,
    check_capabilities,
)
from tests._fake_harness import FakeHarness

LEAD_WINDOW = 262_144
SMALL_WINDOW = 131_072
TINY_WINDOW = 65_536
SESSION = "fake-session-1"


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


def _helper(
    helper_id: str,
    *,
    level: int = 1,
    parent: str | None = None,
    state: str = HELPER_WORKING,
    model: str | None = None,
    size: int | None = None,
    used: int | None = None,
) -> Helper:
    return Helper(
        id=helper_id,
        round=1,
        parent=parent,
        name=f"task {helper_id}",
        kind="general",
        state=state,
        used=used,
        size=size,
        level=level,
        model=model,
    )


def _two_level_family() -> list[Helper]:
    return [
        _helper("h1", level=1, parent=None),
        _helper("h2", level=2, parent="h1"),
    ]


# ── 1. done is never false in between (multi-level family) ──────────────────


def test_two_level_family_never_reads_idle_in_between() -> None:
    fake = FakeHarness(
        _stmt(helpers="joined", helper_kind="lead-waits", helper_levels=2),
        script_helpers=_two_level_family(),
    )
    fake.helpers_waiting = True

    # Both levels working: the lead does nothing, so the family waits.
    assert fake.state(SESSION) == "waiting"

    # H2 finished, H1 is still consuming H2's result: the in-between moment
    # must NOT read idle.
    fake.set_helper_state("h2", HELPER_FINISHED)
    assert fake.state(SESSION) == "waiting"
    assert fake.state(SESSION) != "idle"

    # H1 finished too, but a message is still waiting to wake the lead.
    fake.set_helper_state("h1", HELPER_FINISHED)
    fake.wake_pending = True
    assert fake.state(SESSION) in ("waiting", "busy")
    assert fake.state(SESSION) != "idle"

    # Once every level AND the pending wake are quiet, the family is done.
    fake.wake_pending = False
    assert fake.state(SESSION) == "idle"


def test_busy_lead_and_working_helper_are_never_idle() -> None:
    fake = FakeHarness(
        _stmt(helpers="joined", helper_kind="lead-waits", helper_levels=2),
        script_state=["busy"],
        script_helpers=[_helper("h1", state=HELPER_FINISHED)],
    )
    fake.helpers_waiting = True
    assert fake.state(SESSION) == "busy", "a busy lead is never idle"
    assert fake.state(SESSION) == "idle", "quiet helpers and quiet lead are idle"

    fake.script_helpers = _two_level_family()
    assert fake.state(SESSION) == "waiting", "a working helper at any level is not idle"


# ── 2. lead_waiting for BOTH helper kinds ──────────────────────────────────


@pytest.mark.parametrize(
    ("helpers", "helper_kind"),
    [
        ("joined", "lead-waits"),
        ("detached", "background"),
    ],
)
def test_lead_waiting_is_true_for_both_helper_kinds(
    helpers: str, helper_kind: str
) -> None:
    stmt = _stmt(
        helpers=helpers,
        helper_kind=helper_kind,
        helper_levels=2,
        allowed_models=("model-a", "model-b"),
    )
    assert stmt.helper_kind == helper_kind, "the statement carries the kind"

    fake = FakeHarness(
        stmt,
        script_helpers=[
            _helper("h1", level=1, parent=None, model="model-a"),
            _helper("h2", level=2, parent="h1", model="model-b"),
        ],
    )
    fake.helpers_waiting = True

    # The lead itself does nothing while its helpers work: state "waiting"
    # is lead_waiting, true for joined and detached helpers alike.
    assert fake.state(SESSION) == "waiting"
    assert fake.state(SESSION) == "waiting"

    # The lead working itself is "busy", not "waiting".
    fake.script_state = ["busy"]
    assert fake.state(SESSION) == "busy"

    by_id = {helper.id: helper for helper in fake.helpers(SESSION)}
    assert (by_id["h1"].level, by_id["h2"].level) == (1, 2)
    assert by_id["h1"].parent is None
    assert by_id["h2"].parent == "h1"
    assert (by_id["h1"].model, by_id["h2"].model) == ("model-a", "model-b")


# ── 3. helper context vs its OWN model window (Change 2) ────────────────────


def test_helper_size_is_its_own_model_window_not_the_leads() -> None:
    stmt = _stmt(
        helpers="detached",
        helper_kind="background",
        helper_levels=2,
        allowed_models=("lead-model", "small-model"),
    )
    fake = FakeHarness(
        stmt,
        script_context=[Context(used=10_000, size=LEAD_WINDOW)],
        script_helpers=[
            _helper(
                "h1",
                level=1,
                model="small-model",
                size=SMALL_WINDOW,
                used=2_000,
            ),
            _helper(
                "h2",
                level=2,
                parent="h1",
                model="tiny-model",
                size=TINY_WINDOW,
                used=500,
            ),
        ],
    )

    lead = fake.context(SESSION)
    assert lead.size == LEAD_WINDOW, "context() is the lead's own window"

    h1, h2 = fake.helpers(SESSION)
    assert (h1.model, h1.size) == ("small-model", SMALL_WINDOW)
    assert (h2.model, h2.size) == ("tiny-model", TINY_WINDOW)
    assert h1.size != lead.size and h1.size < lead.size
    assert h2.size < h1.size < lead.size
    assert stmt.allowed_models == ("lead-model", "small-model")


# ── 4. abort stays quiet (no re-wake at any level) ───────────────────────────


@pytest.mark.parametrize(
    ("helpers", "helper_kind"),
    [
        ("joined", "lead-waits"),
        ("detached", "background"),
    ],
)
def test_abort_leaves_every_level_quiet_and_nothing_re_wakes_the_lead(
    helpers: str, helper_kind: str
) -> None:
    fake = FakeHarness(
        _stmt(helpers=helpers, helper_kind=helper_kind, helper_levels=2),
        script_state=["busy", "busy"],
        script_helpers=_two_level_family(),
    )
    fake.helpers_waiting = True
    fake.wake_pending = True

    fake.abort(SESSION)
    assert fake.aborts == [SESSION]

    kept = fake.helpers(SESSION)
    assert [helper.id for helper in kept] == ["h1", "h2"], "records across levels stay"
    assert all(helper.state == HELPER_ABORTED for helper in kept)

    # Re-check over several reads: idle and still quiet, no re-wake.
    assert [fake.state(SESSION) for _ in range(3)] == ["idle", "idle", "idle"]


# ── 5. check_capabilities: detached allowed, none refused, new fields inert ─


@pytest.mark.parametrize(
    ("helper_levels", "allowed_models"),
    [
        (None, None),
        (2, ("model-a",)),
        (2, ("model-a", "model-b")),
    ],
)
def test_detached_helpers_are_not_refused_with_new_fields(
    helper_levels: int | None, allowed_models: tuple[str, ...] | None
) -> None:
    stmt = _stmt(
        helpers="detached",
        helper_context="live",
        helper_kind="background",
        helper_levels=helper_levels,
        allowed_models=allowed_models,
    )
    verdict = check_capabilities(stmt, pct=70, size=LEAD_WINDOW, helpers=2)
    assert verdict.blocked is False
    assert verdict.refusals == []


@pytest.mark.parametrize(
    ("helper_levels", "allowed_models"),
    [
        (None, None),
        (2, ("model-a",)),
        (1, ("model-a", "model-b")),
    ],
)
def test_helpers_none_is_refused_by_name_regardless_of_new_fields(
    helper_levels: int | None, allowed_models: tuple[str, ...] | None
) -> None:
    stmt = _stmt(
        helpers="none",
        helper_kind="lead-waits",
        helper_levels=helper_levels,
        allowed_models=allowed_models,
    )
    verdict = check_capabilities(stmt, pct=70, size=LEAD_WINDOW, helpers=1)
    assert verdict.blocked is True
    assert [problem.item for problem in verdict.refusals] == ["helpers"]
    assert (
        verdict.refusals[0].message
        == "this harness has no helpers — set BENCH_HELPERS=off to run it"
    )

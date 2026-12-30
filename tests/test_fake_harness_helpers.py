"""The scripted FakeHarness knows helpers: list, waiting state, stop_helper."""

from __future__ import annotations

from harness.harness_contract import (
    HELPER_FINISHED,
    HELPER_WORKING,
    SELF_REPORTED,
    HarnessStatement,
    Helper,
)
from tests._fake_harness import FakeHarness


def _stmt(helpers: str = "joined") -> HarnessStatement:
    return HarnessStatement(
        name="fake",
        version="1.0",
        reports_size=True,
        can_compact=True,
        self_compaction=SELF_REPORTED,
        self_compacts_at=230_144,
        helpers=helpers,
    )


def _helper(
    helper_id: str,
    *,
    state: str = HELPER_WORKING,
    round: int = 1,
) -> Helper:
    return Helper(
        id=helper_id,
        round=round,
        parent=None,
        name=f"task {helper_id}",
        kind="general",
        state=state,
    )


def test_fake_harness_returns_scripted_helpers_oldest_first() -> None:
    first = _helper("h1")
    second = _helper("h2")
    fake = FakeHarness(_stmt(), script_helpers=[first, second])
    assert fake.helpers("fake-session-1") == [first, second]


def test_fake_harness_has_no_helpers_by_default() -> None:
    fake = FakeHarness(_stmt(helpers="none"))
    assert fake.helpers("fake-session-1") == []


def test_fake_harness_state_returns_scripted_waiting() -> None:
    fake = FakeHarness(_stmt(), script_state=["busy", "waiting"])
    assert fake.state("fake-session-1") == "busy"
    assert fake.state("fake-session-1") == "waiting"
    assert fake.state("fake-session-1") == "idle"


def test_fake_harness_helpers_waiting_returns_waiting_while_helper_works() -> None:
    fake = FakeHarness(_stmt(), script_helpers=[_helper("h1")])
    fake.helpers_waiting = True
    assert fake.state("fake-session-1") == "waiting"


def test_fake_harness_helpers_waiting_is_idle_once_helper_finishes() -> None:
    fake = FakeHarness(
        _stmt(),
        script_helpers=[_helper("h1", state=HELPER_FINISHED)],
    )
    fake.helpers_waiting = True
    assert fake.state("fake-session-1") == "idle"


def test_fake_harness_script_state_wins_over_helpers_waiting() -> None:
    fake = FakeHarness(
        _stmt(),
        script_state=["busy"],
        script_helpers=[_helper("h1")],
    )
    fake.helpers_waiting = True
    assert fake.state("fake-session-1") == "busy"
    assert fake.state("fake-session-1") == "waiting"


def test_fake_harness_stop_helper_records_and_removes_the_helper() -> None:
    first = _helper("h1")
    second = _helper("h2")
    fake = FakeHarness(_stmt(), script_helpers=[first, second])
    fake.stop_helper("fake-session-1", "h1")
    assert fake.stopped_helpers == ["h1"]
    assert fake.helpers("fake-session-1") == [second]

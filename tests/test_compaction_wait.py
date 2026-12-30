"""The compactions-before-grade count INSIDE ``ServeClient.wait_idle_detailed``.

The drive tests (``tests/test_compaction_in_drive.py``) prove the drive hands the
wait a grade watermark and maps the wait's reason onto the turn result. They
drive a CANNED fake wait, so they say nothing about the wait's own behaviour.
This file drives the REAL ``wait_idle_detailed`` loop with only the two probes
it touches (``session_busy`` and ``open_delta_counter``) scripted, and pins the
decisions that live there:

* a NEVER-IDLE session is still judged -- two SELF compactions observed on the
  wait's DeltaCounter end the wait at ``compactions_before_grade`` (the hole
  this closed: a model calling tools forever inside one agent turn never
  reaches a turn boundary, so a turn-end check never saw the compaction storm);
* a self-compaction landing just before idle is not missed (the final count
  before the idle return);
* BUILD never counts -- with no watermark the check never runs;
* ONE self-compaction continues to the normal budget exit.
"""

from __future__ import annotations

from harness.serve_client import COMPACTIONS_BEFORE_GRADE_WAIT_REASON, ServeClient


class _FakeDeltas:
    """The wait's streamed-delta counter, with a scripted ``session.compaction.ended``
    count (the self-compactions opencode performed during the wait)."""

    def __init__(self, compacted: int) -> None:
        self._compacted = compacted
        self.closed = False

    def count(self) -> int:
        return 0

    def compacted_count(self) -> int:
        return self._compacted

    def close(self) -> None:
        self.closed = True


class _WaitClient(ServeClient):
    """The REAL wait loop, with only its two probes scripted and no clock wait.

    ``wait_idle_detailed`` is called with ``stall_timeout_s=None``, so it never
    probes progress or tool state: the loop's only calls into the client are
    ``session_busy`` on every tick and, when the compaction rule is armed,
    ``open_delta_counter`` for the self-compaction count.
    """

    def __init__(self, *, busy: bool, compacted: int = 0) -> None:
        super().__init__("http://fake", poll_interval=0.0)
        self._busy = busy
        self._compacted = compacted

    def session_busy(self, session_id: str) -> bool:  # type: ignore[override]
        return self._busy

    def open_delta_counter(self, session_id: str):  # type: ignore[override]
        return _FakeDeltas(self._compacted)


def test_two_compactions_while_busy_end_the_wait() -> None:
    """The never-idle case: the session never goes idle, the count still decides."""
    client = _WaitClient(busy=True, compacted=2)

    reached, reason = client.wait_idle_detailed(
        "sid", timeout_s=0.5, compaction_watermark=0
    )

    assert (reached, reason) == (False, COMPACTIONS_BEFORE_GRADE_WAIT_REASON)


def test_two_compactions_then_idle_end_the_wait() -> None:
    """A compaction landing just before idle is caught by the final count."""
    client = _WaitClient(busy=False, compacted=2)

    reached, reason = client.wait_idle_detailed(
        "sid", timeout_s=0.5, compaction_watermark=0
    )

    assert (reached, reason) == (False, COMPACTIONS_BEFORE_GRADE_WAIT_REASON)


def test_no_watermark_never_counts() -> None:
    """Build passes no watermark, so the self-compaction check never runs."""
    client = _WaitClient(busy=True, compacted=3)

    reached, reason = client.wait_idle_detailed("sid", timeout_s=0.2)

    assert (reached, reason) == (False, "timeout")


def test_one_compaction_does_not_end_the_wait() -> None:
    """One compaction is absorbed: the wait runs on to its own budget."""
    client = _WaitClient(busy=True, compacted=1)

    reached, reason = client.wait_idle_detailed(
        "sid", timeout_s=0.2, compaction_watermark=0
    )

    assert (reached, reason) == (False, "timeout")

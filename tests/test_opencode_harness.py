"""Unit tests for the opencode harness adapter (opencode 2.7.0 shapes).

A fake serve client stands in for the real ServeClient (no network): each test
feeds flat transcript messages / health / model-list payloads directly and
checks the adapter's contract translation.
"""

from __future__ import annotations

import math

import pytest

from harness.adapters import opencode_harness
from harness.adapters.opencode_harness import OpencodeHarness
from harness.harness_contract import (
    HELPER_KIND_BACKGROUND,
    SELF_REPORTED,
    CompactResult,
    Context,
    Ended,
    SelfCompaction,
    TurnSizeMissing,
)
from harness.serve_client import ServeClientError

QWEN = "local-llm-proxy/qwen3.6-35b-a3b-bench"
SIZE = 262_144
OUTPUT = 32_768


class FakeServeClient:
    """Duck-typed stand-in for the 2.7.0 ServeClient with scripted responses."""

    def __init__(self, messages=None):
        self.messages = [] if messages is None else messages
        self.busy = False
        self.helper_busy = False
        self.children_result: list[str] = []
        self.jobs_result: list = []
        self.health_result = {"version": "2.7.0"}
        self.providers_result = [
            {
                "providerID": "local-llm-proxy",
                "modelID": "qwen3.6-35b-a3b-bench",
                "limit": {"context": SIZE},
            }
        ]
        self.compaction_message: dict | None = None
        self.compact_error: Exception | None = None
        self.compact_calls: list[str] = []
        self.created: list[str | None] = []
        self.sent: list[tuple[str, str]] = []
        self.aborted: list[str] = []
        self.abort_error: Exception | None = None
        self.idle_waits: list[tuple[str, float]] = []
        self.goes_idle = True

    def get_messages(self, session_id: str) -> list:
        if isinstance(self.messages, Exception):
            raise self.messages
        return list(self.messages)

    def session_busy(self, session_id: str) -> bool:
        return self.busy

    def children(self, session_id: str) -> list[str]:
        return list(self.children_result)

    def _jobs(self, session_id: str, *, descendants: bool = False) -> list:
        return list(self.jobs_result)

    def family_busy(self, lead_id: str, *, helper_ids=None) -> bool:
        return self.busy or self.helper_busy

    def create_session(self, title: str | None = None) -> str:
        self.created.append(title)
        return "ses_1"

    def send_prompt(self, session_id: str, prompt: str) -> None:
        self.sent.append((session_id, prompt))

    def abort(self, session_id: str) -> None:
        self.aborted.append(session_id)
        if self.abort_error is not None:
            raise self.abort_error

    def compact(self, session_id: str) -> None:
        self.compact_calls.append(session_id)
        if self.compact_error is not None:
            raise self.compact_error
        if self.compaction_message is not None and isinstance(self.messages, list):
            self.messages.append(self.compaction_message)

    def wait_idle(self, session_id: str, *, timeout_s: float) -> bool:
        self.idle_waits.append((session_id, timeout_s))
        return self.goes_idle

    def health(self) -> dict:
        if isinstance(self.health_result, Exception):
            raise self.health_result
        return self.health_result

    def providers(self) -> list:
        if isinstance(self.providers_result, Exception):
            raise self.providers_result
        return self.providers_result


def _assistant(total: int | None = None, **extra) -> dict:
    message = {"type": "assistant", **extra}
    if total is not None:
        message["tokens"] = {"total": total}
    return message


def _user() -> dict:
    return {"type": "user"}


def _compaction(status: str = "completed", reason: str = "manual", **extra) -> dict:
    return {
        "type": "compaction",
        "status": status,
        "reason": reason,
        **extra,
    }


def _aborted() -> dict:
    return _assistant(error={"type": "aborted", "message": "Step interrupted"})


def _harness(client: FakeServeClient, *, model: str = QWEN) -> OpencodeHarness:
    return OpencodeHarness(client, model=model, version="2.7.0")


@pytest.fixture(autouse=True)
def _fixed_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": SIZE, "output": OUTPUT},
    )
    # compact() polls with a 0.5 s sleep; let scripted compaction messages be
    # read on the first pass without slowing the suite.
    monkeypatch.setattr(opencode_harness.time, "sleep", lambda _seconds: None)


# ── context ─────────────────────────────────────────────────────────────────


def test_context_reads_used_and_size_from_finished_assistant_message():
    client = FakeServeClient([_user(), _assistant(1234)])
    assert _harness(client).context("ses") == Context(used=1234, size=SIZE)


def test_context_unknown_after_a_compaction_never_the_old_number():
    client = FakeServeClient(
        [_assistant(1234), _compaction(status="completed"), _user()]
    )
    assert _harness(client).context("ses") == Context(None, SIZE)


def test_context_is_the_first_answer_after_a_compaction():
    client = FakeServeClient(
        [_assistant(9000), _compaction(status="completed"), _user(), _assistant(700)]
    )
    assert _harness(client).context("ses") == Context(700, SIZE)


@pytest.mark.parametrize("last", [[_user()], [_user(), _aborted()], [_assistant(None)]])
def test_an_unanswered_or_aborted_request_leaves_the_size_before_it(last):
    """A full session whose last turn was aborted is still a full session."""
    client = FakeServeClient([_assistant(200_000, finish="stop"), *last])
    assert _harness(client).context("ses") == Context(200_000, SIZE)


def test_a_failed_compaction_changed_nothing():
    client = FakeServeClient(
        [_assistant(200_000), _compaction(status="failed", reason="manual")]
    )
    assert _harness(client).context("ses") == Context(200_000, SIZE)


def test_context_unknown_on_an_empty_or_unreadable_transcript():
    assert _harness(FakeServeClient([])).context("ses") == Context(None, SIZE)
    client = FakeServeClient(ServeClientError("boom"))
    assert _harness(client).context("ses") == Context(None, SIZE)


def test_a_finished_turn_without_a_size_breaks_the_contract():
    client = FakeServeClient([_assistant(500), _assistant(0, finish="stop")])
    with pytest.raises(TurnSizeMissing):
        _harness(client).context("ses")


# ── compact ─────────────────────────────────────────────────────────────────


def test_compact_completed_records_used_before():
    client = FakeServeClient([_assistant(4321)])
    client.compaction_message = _compaction(status="completed", reason="manual")
    result = _harness(client).compact("ses")
    assert result == CompactResult("completed", "", 4321)
    assert client.compact_calls == ["ses"]
    assert client.aborted == []


def test_a_post_failure_is_aborted_so_the_session_is_idle():
    client = FakeServeClient([_assistant(4321)])
    client.compact_error = ServeClientError("compact: timed out")
    result = _harness(client).compact("ses")
    assert result == CompactResult("failed", "compact: timed out", 4321)
    assert client.aborted == ["ses"]


def test_a_session_that_will_not_let_go_is_said_in_the_reason():
    client = FakeServeClient([_assistant(4321)])
    client.compact_error = ServeClientError("compact: timed out")
    client.goes_idle = False
    assert "still busy 60 s after the abort" in _harness(client).compact("ses").reason
    client.abort_error = ServeClientError("no route")
    assert "the abort failed too: no route" in _harness(client).compact("ses").reason


def test_compact_with_unknown_fill_has_no_used_before():
    client = FakeServeClient([])
    client.compaction_message = _compaction(status="completed", reason="manual")
    result = _harness(client).compact("ses")
    assert result == CompactResult("completed", "", None)


@pytest.mark.parametrize(
    "message",
    ["Nothing to compact yet", "nothing to compact yet", "NOTHING TO COMPACT YET"],
)
def test_compact_nothing_to_compact_yet_is_a_no_op_not_a_failure(message):
    """opencode reports 'nothing to compact' as status failed, 0 model requests:
    it is a no-op and must never be treated as a compaction failure."""
    client = FakeServeClient([_assistant(4321)])
    client.compaction_message = _compaction(
        status="failed",
        reason="manual",
        error={"type": "compaction.failed", "message": message},
    )
    result = _harness(client).compact("ses")
    assert result == CompactResult("nothing_to_compact", "nothing to compact", 4321)
    assert client.aborted == []


class _ArrivingCompactionClient(FakeServeClient):
    """POST arms a sequence of compaction messages, one read per poll."""

    def __init__(self, messages, arriving):
        super().__init__(messages)
        self.arriving = list(arriving)
        self._armed = False

    def compact(self, session_id: str) -> None:
        self.compact_calls.append(session_id)
        self._armed = True

    def get_messages(self, session_id: str) -> list:
        if self._armed and self.arriving:
            self.messages.append(self.arriving.pop(0))
        return super().get_messages(session_id)


def test_compact_waits_past_opencodes_auto_compaction_for_our_manual_one():
    """A completed reason==auto receipt is opencode's own background compaction,
    not our result: keep waiting until our reason==manual receipt lands."""
    client = _ArrivingCompactionClient(
        [_assistant(4321)],
        [
            _compaction(status="completed", reason="auto"),
            _compaction(status="completed", reason="manual"),
        ],
    )
    result = _harness(client).compact("ses")
    assert result == CompactResult("completed", "", 4321)
    assert client.compact_calls == ["ses"]
    assert client.aborted == []


def test_compact_template_mismatch_reports_the_compaction_error():
    client = FakeServeClient([_assistant(4321)])
    client.compaction_message = _compaction(
        status="failed",
        reason="manual",
        error={
            "type": "compaction.failed",
            "message": "Compaction summary did not match the required template",
        },
    )
    result = _harness(client).compact("ses")
    assert result == CompactResult(
        "failed",
        "Compaction summary did not match the required template",
        4321,
    )
    assert client.aborted == []


class _SmallClock:
    """A monotonic clock that ticks 1 s per read so the compact poll ends."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self) -> float:
        self.now += 1.0
        return self.now

    def sleep(self, _seconds: float) -> None:
        pass


@pytest.mark.parametrize(
    "tail",
    [
        None,
        {"type": "assistant"},
        {"type": "compaction", "status": "running", "reason": "manual"},
        {"type": "compaction", "status": "completed", "reason": "auto"},
    ],
    ids=["missing", "not-a-compaction", "still-running", "completed-auto"],
)
def test_compact_without_a_finished_compaction_message_times_out_and_aborts(
    monkeypatch: pytest.MonkeyPatch, tail
):
    monkeypatch.setattr(opencode_harness, "COMPACT_TIMEOUT_S", 2.0)
    monkeypatch.setattr(opencode_harness, "time", _SmallClock())
    client = FakeServeClient([_assistant(4321)])
    client.compaction_message = tail
    result = _harness(client).compact("ses")
    assert result == CompactResult("failed", "compaction timed out after 2 s", 4321)
    assert client.compact_calls == ["ses"]
    assert client.aborted == ["ses"]
    assert client.idle_waits == [("ses", opencode_harness.ABORT_WAIT_S)]


# ── ended ───────────────────────────────────────────────────────────────────


def test_ended_aborted_error_maps_to_aborted():
    client = FakeServeClient([_aborted()])
    assert _harness(client).ended("ses") == Ended("aborted", "aborted Step interrupted")


def test_ended_aborted_signature_inside_the_error_text_maps_to_aborted():
    client = FakeServeClient(
        [_assistant(error={"type": "error", "message": "Step interrupted"})]
    )
    assert _harness(client).ended("ses") == Ended("aborted", "error Step interrupted")


def test_ended_other_error_joins_type_message_status():
    client = FakeServeClient(
        [
            _assistant(
                0,
                error={
                    "type": "provider_unavailable",
                    "message": "upstream down",
                    "status": 503,
                },
            )
        ]
    )
    assert _harness(client).ended("ses") == Ended(
        "error", "provider_unavailable upstream down 503"
    )


def test_ended_error_message_falls_back_to_err_message():
    client = FakeServeClient(
        [_assistant(0, error={"type": "APIError", "message": "oops"})]
    )
    assert _harness(client).ended("ses") == Ended("error", "APIError oops")


def test_ended_finished_on_finish_or_idle():
    client = FakeServeClient([_assistant(10, finish="stop")])
    assert _harness(client).ended("ses") == Ended("finished")
    client = FakeServeClient([_assistant(10)])
    assert _harness(client).ended("ses") == Ended("finished")
    client = FakeServeClient(
        [_assistant(10, finish="stop"), {"type": "idle", "outcome": "succeeded"}]
    )
    assert _harness(client).ended("ses") == Ended("finished")


def test_ended_error_on_empty_or_failed_read():
    assert _harness(FakeServeClient([])).ended("ses") == Ended(
        "error", "transcript read failed"
    )
    client = FakeServeClient(ServeClientError("boom"))
    assert _harness(client).ended("ses") == Ended("error", "transcript read failed")


# ── statement & delegation ──────────────────────────────────────────────────


def test_statement_reports_opencode_capabilities_and_self_compaction_line():
    stmt = _harness(FakeServeClient()).statement
    assert stmt.name == "opencode"
    assert stmt.version == "2.7.0"
    assert stmt.reports_size is True
    assert stmt.can_compact is True
    assert stmt.self_compaction == SELF_REPORTED
    assert stmt.self_compacts_at == math.ceil(SIZE * 0.85)
    assert stmt.helpers == "detached"
    assert stmt.helpers_at_once is None
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "screen"
    assert stmt.helper_kind == HELPER_KIND_BACKGROUND
    assert stmt.helper_levels == 2
    assert stmt.allowed_models == (QWEN,)


def test_statement_self_compacts_at_uses_model_limits_context(monkeypatch):
    seen = []
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: seen.append(model) or {"context": 200_000, "output": 10_000},
    )
    stmt = _harness(FakeServeClient(), model=QWEN).statement
    assert seen == [QWEN]
    assert stmt.self_compacts_at == 170_000


def test_self_compactions_are_auto_completed_with_opencodes_own_numbers():
    took = {"created": 1_798_033_439_491, "completed": 1_798_033_727_044}
    client = FakeServeClient(
        [
            _assistant(190_000),
            _compaction(status="completed", reason="manual"),  # asked by OpenDyno
            _assistant(231_000),
            _compaction(status="completed", reason="auto", time=took),  # opencode's
            _assistant(30_000),
            _compaction(status="failed", reason="auto"),  # killed before finishing
        ]
    )
    assert _harness(client).self_compactions("ses") == [
        SelfCompaction(231_000, 287_553)
    ]


@pytest.mark.parametrize(
    "reason,status,expected",
    [
        ("auto", "completed", [SelfCompaction(1_000, None)]),
        ("manual", "completed", []),
        ("auto", "failed", []),
        ("manual", "failed", []),
    ],
)
def test_self_compactions_counts_only_completed_auto(reason, status, expected):
    client = FakeServeClient(
        [_assistant(1_000), _compaction(status=status, reason=reason)]
    )
    assert _harness(client).self_compactions("ses") == expected


def test_self_compactions_never_go_down_on_a_failed_read():
    with pytest.raises(ServeClientError):
        _harness(FakeServeClient(ServeClientError("boom"))).self_compactions("ses")


def test_open_send_state_abort_delegate():
    client = FakeServeClient()
    h = _harness(client)
    assert h.open("title") == "ses_1"
    assert client.created == ["title"]
    h.send("ses_1", "hello")
    assert client.sent == [("ses_1", "hello")]
    client.busy = True
    assert h.state("ses_1") == "busy"
    client.busy = False
    assert h.state("ses_1") == "idle"
    h.abort("ses_1")
    assert client.aborted == ["ses_1"]


# ── probes ──────────────────────────────────────────────────────────────────


def test_version_probe_parses_health_version():
    client = FakeServeClient()
    client.health_result = {"version": "2.7.0"}
    assert _harness(client).version_probe() == "2.7.0"


def test_version_probe_none_on_failure_or_bad_shape():
    client = FakeServeClient()
    client.health_result = ServeClientError("down")
    assert _harness(client).version_probe() is None
    client.health_result = {"healthy": True}
    assert _harness(client).version_probe() is None


def test_window_probe_parses_model_list():
    client = FakeServeClient()
    assert _harness(client).window_probe() == SIZE


def test_window_probe_none_when_model_or_shape_missing():
    client = FakeServeClient()
    client.providers_result = [
        {"providerID": "other", "modelID": "other", "limit": {"context": SIZE}}
    ]
    assert _harness(client).window_probe() is None
    client.providers_result = "not-a-list"
    assert _harness(client).window_probe() is None
    client.providers_result = [
        {"providerID": "local-llm-proxy", "modelID": "qwen3.6-35b-a3b-bench"}
    ]
    assert _harness(client).window_probe() is None
    client.providers_result = [
        {
            "providerID": "local-llm-proxy",
            "modelID": "qwen3.6-35b-a3b-bench",
            "limit": {},
        }
    ]
    assert _harness(client).window_probe() is None


def test_window_probe_none_when_providers_call_fails():
    client = FakeServeClient()
    client.providers_result = ServeClientError("down")
    assert _harness(client).window_probe() is None


# ── one helper ───────────────────────────────────────────────────────────────


class _Family(FakeServeClient):
    """A lead and one helper, each with a transcript of its own."""

    def __init__(self, lead: list, helper: list, *, at_work: bool) -> None:
        super().__init__()
        self.transcripts = {"ses_lead": lead, "ses_h": helper}
        self.at_work = at_work

    def get_messages(self, session_id: str) -> list:
        return self.transcripts[session_id]

    def children(self, session_id: str) -> list[str]:
        return ["ses_h"] if session_id == "ses_lead" else []

    def session_busy(self, session_id: str) -> bool:
        return session_id == "ses_h" and self.at_work


def _start(created: int, **launched: int) -> dict:
    """The lead's message in which it gives the helper work."""
    part = {
        "type": "tool",
        "name": "subagent",
        "time": {"created": created, **launched},
        "state": {
            "input": {"description": "Read the brief", "agent": "explore"},
            "metadata": {"sessionID": "ses_h"},
        },
    }
    return _assistant(finish="tool-calls", content=[part])


def _call(used: int | None, **extra) -> dict:
    tokens = {} if used is None else {"input": used, "output": 0, "reasoning": 0}
    return _assistant(tokens=tokens, **extra)


def test_a_working_helpers_size_is_its_newest_finished_call():
    """The message it is writing has no counts yet: that is not "unknown"."""
    writing = [_call(5_000, finish="tool-calls"), _call(7_000), _call(None)]
    [h] = _harness(_Family([_start(1)], writing, at_work=True)).helpers("ses_lead")
    assert (h.state, h.used) == ("working", 7_000)
    first = [_call(None)]
    [h] = _harness(_Family([_start(1)], first, at_work=True)).helpers("ses_lead")
    assert h.used is None, "before its first call is over nobody knows"
    cleaned = [_call(90_000, finish="stop"), _compaction(), _call(None)]
    [h] = _harness(_Family([_start(1)], cleaned, at_work=True)).helpers("ses_lead")
    assert h.used is None, "what stood before a clean-up is no longer its size"


def test_a_helper_that_waited_for_a_place_began_when_it_got_one():
    """Above the limit the lead's call stays open until another helper is done."""
    lead = [_start(1_000, ran=1_010, completed=52_000)]
    [h] = _harness(_Family(lead, [_call(None)], at_work=True)).helpers("ses_lead")
    assert h.started == 52_000


def test_a_helper_that_gets_work_again_begins_a_new_round():
    lead = [_start(1_000), _assistant(finish="stop"), _start(9_000)]
    transcript = [_call(5_000, finish="stop", time={"completed": 4_000}), _call(None)]
    [h] = _harness(_Family(lead, transcript, at_work=True)).helpers("ses_lead")
    assert (h.round, h.started, h.ended) == (2, 9_000, None)

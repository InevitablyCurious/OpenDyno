"""Unit tests for the opencode harness adapter.

A fake serve client stands in for the real ServeClient (no network): each test
feeds transcript shapes / health / providers dicts directly and checks the
adapter's contract translation.
"""

from __future__ import annotations

import pytest

from harness.adapters import opencode_harness
from harness.adapters.opencode_harness import OpencodeHarness
from harness.context_budget import OPENCODE_OUTPUT_TOKEN_CAP
from harness.harness_contract import (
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
LIMIT_LINE = SIZE - min(OUTPUT, OPENCODE_OUTPUT_TOKEN_CAP)


class FakeServeClient:
    """Duck-typed stand-in for ServeClient with scripted responses."""

    def __init__(self, messages=None):
        self.messages = [] if messages is None else messages
        self.busy = False
        self.helper_busy = False
        self.children_result: list = []
        self.health_result = {"healthy": True, "version": "1.18.20"}
        self.providers_result = {
            "providers": [
                {
                    "id": "local-llm-proxy",
                    "models": {"qwen3.6-35b-a3b-bench": {"limit": {"context": SIZE}}},
                }
            ],
            "default": {},
        }
        self.summarize_error: Exception | None = None
        self.summarize_calls: list[tuple] = []
        self.created: list[str | None] = []
        self.sent: list[tuple[str, str]] = []
        self.aborted: list[str] = []
        self.abort_error: Exception | None = None
        self.goes_idle = True

    def get_messages(self, session_id: str) -> list:
        if isinstance(self.messages, Exception):
            raise self.messages
        return list(self.messages)

    def summarize(self, session_id, *, provider_id, model_id, auto=False) -> None:
        self.summarize_calls.append((session_id, provider_id, model_id, auto))
        if self.summarize_error is not None:
            raise self.summarize_error

    def completed_compactions_since(self, session_id: str, watermark: int) -> int:
        return 0

    def session_busy(self, session_id: str) -> bool:
        return self.busy

    def children(self, session_id: str) -> list:
        return list(self.children_result)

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

    def wait_idle(self, session_id: str, *, timeout_s: float) -> bool:
        return self.goes_idle

    def health(self) -> dict:
        if isinstance(self.health_result, Exception):
            raise self.health_result
        return self.health_result

    def providers(self) -> dict:
        if isinstance(self.providers_result, Exception):
            raise self.providers_result
        return self.providers_result


def _assistant(total: int | None = None, **info_extra) -> dict:
    info = {"role": "assistant", **info_extra}
    if total is not None:
        info["tokens"] = {"total": total}
    return {"info": info, "parts": []}


def _user() -> dict:
    return {"info": {"role": "user"}, "parts": []}


def _harness(client: FakeServeClient, *, model: str = QWEN) -> OpencodeHarness:
    return OpencodeHarness(client, model=model, version="1.18.20")


@pytest.fixture(autouse=True)
def _fixed_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": SIZE, "output": OUTPUT},
    )


# ── context ─────────────────────────────────────────────────────────────────


def test_context_reads_used_and_size_from_finished_assistant_message():
    client = FakeServeClient([_user(), _assistant(1234)])
    assert _harness(client).context("ses") == Context(used=1234, size=SIZE)


def _summary(total: int = 600, **info_extra) -> dict:
    return _assistant(total, summary=True, finish="stop", **info_extra)


def _marker(auto: bool) -> dict:
    return {
        "info": {"role": "user"},
        "parts": [{"type": "compaction", "auto": auto, "overflow": False}],
    }


def _aborted() -> dict:
    return _assistant(0, error={"name": "MessageAbortedError"})


def test_context_unknown_after_a_compaction_never_the_old_number():
    client = FakeServeClient([_assistant(1234), _marker(False), _summary()])
    assert _harness(client).context("ses") == Context(None, SIZE)


def test_context_is_the_first_answer_after_a_compaction():
    client = FakeServeClient([_assistant(9000), _summary(), _user(), _assistant(700)])
    assert _harness(client).context("ses") == Context(700, SIZE)


@pytest.mark.parametrize("last", [[_user()], [_user(), _aborted()], [_assistant(None)]])
def test_an_unanswered_or_aborted_request_leaves_the_size_before_it(last):
    """A full session whose last turn was aborted is still a full session."""
    client = FakeServeClient([_assistant(200_000, finish="stop"), *last])
    assert _harness(client).context("ses") == Context(200_000, SIZE)


def test_a_failed_compaction_changed_nothing():
    failed = _assistant(5, summary=True, error={"name": "UnknownError"})
    client = FakeServeClient([_assistant(200_000), _marker(False), failed])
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


def test_compact_completed_records_used_before_and_splits_model_slug():
    client = FakeServeClient([_assistant(4321)])
    result = _harness(client).compact("ses")
    assert result == CompactResult("completed", "", 4321)
    assert client.summarize_calls == [
        ("ses", "local-llm-proxy", "qwen3.6-35b-a3b-bench", False)
    ]
    assert client.aborted == []


def test_a_failed_compaction_is_aborted_so_the_session_is_idle():
    client = FakeServeClient([_assistant(4321)])
    client.summarize_error = ServeClientError("summarize: timed out")
    result = _harness(client).compact("ses")
    assert result == CompactResult("failed", "summarize: timed out", 4321)
    assert client.aborted == ["ses"]


def test_a_session_that_will_not_let_go_is_said_in_the_reason():
    client = FakeServeClient([_assistant(4321)])
    client.summarize_error = ServeClientError("summarize: timed out")
    client.goes_idle = False
    assert "still busy 60 s after the abort" in _harness(client).compact("ses").reason
    client.abort_error = ServeClientError("no route")
    assert "the abort failed too: no route" in _harness(client).compact("ses").reason


def test_compact_with_unknown_fill_has_no_used_before():
    client = FakeServeClient([])
    result = _harness(client).compact("ses")
    assert result == CompactResult("completed", "", None)


# ── ended ───────────────────────────────────────────────────────────────────


def test_ended_aborted_error_maps_to_aborted():
    client = FakeServeClient(
        [_assistant(10, error={"name": "MessageAbortedError", "data": {}})]
    )
    assert _harness(client).ended("ses") == Ended("aborted", "MessageAbortedError")


def test_ended_other_error_joins_name_type_code_message():
    client = FakeServeClient(
        [
            _assistant(
                0,
                error={
                    "name": "APIError",
                    "data": {
                        "type": "provider_unavailable",
                        "code": 503,
                        "message": "upstream down",
                    },
                },
            )
        ]
    )
    assert _harness(client).ended("ses") == Ended(
        "error", "APIError provider_unavailable 503 upstream down"
    )


def test_ended_error_message_falls_back_to_err_message():
    client = FakeServeClient(
        [_assistant(0, error={"name": "APIError", "message": "oops"})]
    )
    assert _harness(client).ended("ses") == Ended("error", "APIError oops")


def test_ended_finished_on_finish_or_idle():
    client = FakeServeClient([_assistant(10, finish="stop")])
    assert _harness(client).ended("ses") == Ended("finished")
    client = FakeServeClient([_assistant(10)])
    assert _harness(client).ended("ses") == Ended("finished")


def test_ended_error_on_empty_or_failed_read():
    assert _harness(FakeServeClient([])).ended("ses") == Ended(
        "error", "transcript read failed"
    )
    client = FakeServeClient(ServeClientError("boom"))
    assert _harness(client).ended("ses") == Ended("error", "transcript read failed")


# ── statement & delegation ──────────────────────────────────────────────────


def test_statement_reports_opencode_capabilities_and_self_compaction_line(
    monkeypatch,
):
    monkeypatch.setattr(opencode_harness, "context_limit_tokens", lambda model: 230_144)
    stmt = _harness(FakeServeClient()).statement
    assert stmt.name == "opencode"
    assert stmt.version == "1.18.20"
    assert stmt.reports_size is True
    assert stmt.can_compact is True
    assert stmt.self_compaction == SELF_REPORTED
    assert stmt.self_compacts_at == 230_144


def test_statement_self_compacts_at_uses_context_limit_tokens(monkeypatch):
    seen = []
    monkeypatch.setattr(
        opencode_harness,
        "context_limit_tokens",
        lambda model: seen.append(model) or LIMIT_LINE,
    )
    stmt = _harness(FakeServeClient(), model=QWEN).statement
    assert seen == [QWEN]
    assert stmt.self_compacts_at == LIMIT_LINE


def test_self_compactions_are_the_ones_marked_auto_with_opencodes_own_numbers():
    took = {"created": 1_798_033_439_491, "completed": 1_798_033_727_044}
    client = FakeServeClient(
        [
            _assistant(190_000),
            _marker(False),  # asked for by OpenDyno
            _summary(),
            _assistant(231_000),
            _marker(True),  # opencode's own
            _summary(time=took),
            _assistant(30_000),
            _marker(True),  # its own, killed before it finished
            _assistant(0, summary=True, error={"name": "MessageAbortedError"}),
        ]
    )
    assert _harness(client).self_compactions("ses") == [
        SelfCompaction(231_000, 287_553)
    ]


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


def test_version_probe_parses_health_dict():
    client = FakeServeClient()
    client.health_result = {"healthy": True, "version": "1.18.20"}
    assert _harness(client).version_probe() == "1.18.20"


def test_version_probe_none_on_failure_or_bad_shape():
    client = FakeServeClient()
    client.health_result = ServeClientError("down")
    assert _harness(client).version_probe() is None
    client.health_result = {"healthy": True}
    assert _harness(client).version_probe() is None


def test_window_probe_parses_providers_dict():
    client = FakeServeClient()
    assert _harness(client).window_probe() == SIZE


def test_window_probe_none_when_model_or_shape_missing():
    client = FakeServeClient()
    client.providers_result = {
        "providers": [{"id": "other", "models": {}}],
        "default": {},
    }
    assert _harness(client).window_probe() is None
    client.providers_result = {"providers": "not-a-list"}
    assert _harness(client).window_probe() is None
    client.providers_result = {
        "providers": [{"id": "local-llm-proxy", "models": "nope"}]
    }
    assert _harness(client).window_probe() is None
    client.providers_result = {
        "providers": [
            {
                "id": "local-llm-proxy",
                "models": {"qwen3.6-35b-a3b-bench": {"limit": {}}},
            }
        ]
    }
    assert _harness(client).window_probe() is None


def test_window_probe_none_when_providers_call_fails():
    client = FakeServeClient()
    client.providers_result = ServeClientError("down")
    assert _harness(client).window_probe() is None

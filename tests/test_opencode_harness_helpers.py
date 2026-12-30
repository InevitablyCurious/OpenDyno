"""Unit tests for the opencode adapter's helpers side of the contract.

opencode 2.7.0 column: the statement fields, family-aware ``state()``,
``helpers()`` from subagent jobs + child transcripts, and ``stop_helper()``.
A fake serve client stands in for ``ServeClient`` (no network).
"""

from __future__ import annotations

import pytest

from harness.adapters import opencode_harness
from harness.adapters.opencode_harness import OpencodeHarness
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_KIND_BACKGROUND,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    Helper,
    check_capabilities,
)
from harness.serve_client import ServeClientError

QWEN = "local-llm-proxy/qwen3.6-35b-a3b-bench"
SIZE = 262_144
OUTPUT = 32_768
LEAD = "ses_lead"
HELPER = "ses_h1"
START_MS = 1_700_000_000_000
DONE_MS = START_MS + 5_000


class FakeServeClient:
    """Duck-typed stand-in for the 2.7.0 ServeClient with scripted helpers."""

    def __init__(self):
        self.children_result: list[str] = []
        self.children_by_session: dict[str, list[str]] = {}
        self.jobs_result: list | Exception = []
        self.messages: dict[str, list | Exception] = {}
        self.busy: set[str] = set()
        self.aborted: list[str] = []
        self.children_calls: list[str] = []
        self.jobs_calls: list[tuple[str, bool]] = []
        self.reads: list[str] = []
        self.family_busy_calls: list[tuple[str, list[str] | None]] = []

    def children(self, session_id: str) -> list[str]:
        self.children_calls.append(session_id)
        if session_id in self.children_by_session:
            return list(self.children_by_session[session_id])
        if session_id == LEAD:
            return list(self.children_result)
        return []

    def session_busy(self, session_id: str) -> bool:
        return session_id in self.busy

    def family_busy(self, lead_id: str, *, helper_ids=None) -> bool:
        self.family_busy_calls.append(
            (lead_id, None if helper_ids is None else list(helper_ids))
        )
        ids = [lead_id]
        if helper_ids is None:
            ids += list(self.children_result)
        else:
            ids += list(helper_ids)
        return any(sid in self.busy for sid in ids)

    def get_messages(self, session_id: str) -> list:
        self.reads.append(session_id)
        value = self.messages.get(session_id, [])
        if isinstance(value, Exception):
            raise value
        return list(value)

    def _jobs(self, session_id: str, *, descendants: bool = False) -> list:
        self.jobs_calls.append((session_id, descendants))
        if isinstance(self.jobs_result, Exception):
            raise self.jobs_result
        return list(self.jobs_result)

    def abort(self, session_id: str) -> None:
        self.aborted.append(session_id)


def _job(
    child_id: str,
    *,
    description: str = "Check the doubling cube",
    agent: str = "general",
    title: str = "t",
    status: str = "running",
    started: int = START_MS,
) -> dict:
    return {
        "kind": "subagent",
        "childSessionID": child_id,
        "agent": agent,
        "description": description,
        "title": title,
        "status": status,
        "time": {"started": started},
    }


def _assistant(
    *,
    total: int | None = None,
    finish: str | None = None,
    error: dict | None = None,
    created: int | None = None,
    completed: int | None = None,
    model: dict | None = None,
) -> dict:
    message: dict = {"type": "assistant"}
    if finish is not None:
        message["finish"] = finish
    if error is not None:
        message["error"] = error
    if total is not None:
        message["tokens"] = {"total": total}
    timing: dict = {}
    if created is not None:
        timing["created"] = created
    if completed is not None:
        timing["completed"] = completed
    if timing:
        message["time"] = timing
    if model is not None:
        message["model"] = model
    return message


def _harness(client: FakeServeClient) -> OpencodeHarness:
    return OpencodeHarness(client, model=QWEN, version="2.7.0")


@pytest.fixture(autouse=True)
def _fixed_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": SIZE, "output": OUTPUT},
    )


# ── statement ───────────────────────────────────────────────────────────────


def test_statement_declares_background_helpers_watchable_on_screen():
    stmt = _harness(FakeServeClient()).statement
    assert stmt.helpers == "detached"
    assert stmt.helpers_at_once is None
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "screen"
    assert stmt.helper_kind == HELPER_KIND_BACKGROUND
    assert stmt.helper_levels == 2
    assert stmt.name == "opencode"
    assert stmt.version == "2.7.0"
    assert stmt.reports_size is True
    assert stmt.can_compact is True


def test_statement_accepts_helpers_on_detached():
    """2.7.0 helpers are detached, so check_capabilities accepts helpers-on."""
    stmt = _harness(FakeServeClient()).statement
    verdict = check_capabilities(stmt, pct=70, size=SIZE, helpers=2)
    assert verdict.blocked is False
    assert verdict.refusals == []


# ── state: busy / waiting / idle ────────────────────────────────────────────


def test_state_busy_when_the_lead_is_busy():
    client = FakeServeClient()
    client.busy.add(LEAD)
    client.children_result = [HELPER]
    assert _harness(client).state(LEAD) == "busy"
    assert client.family_busy_calls == []


def test_state_waiting_when_the_lead_is_idle_and_a_helper_works():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.busy.add(HELPER)
    assert _harness(client).state(LEAD) == "waiting"
    assert client.family_busy_calls == [(LEAD, [HELPER])]


def test_state_idle_when_the_whole_family_is_quiet():
    client = FakeServeClient()
    client.children_result = [HELPER]
    assert _harness(client).state(LEAD) == "idle"
    assert client.family_busy_calls == [(LEAD, [HELPER])]


def test_state_idle_with_no_children_skips_the_family_probe():
    client = FakeServeClient()
    assert _harness(client).state(LEAD) == "idle"
    assert client.family_busy_calls == []


# ── helpers() ───────────────────────────────────────────────────────────────


def test_helpers_maps_a_child_and_its_subagent_job_into_a_helper():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [
        _job(
            HELPER,
            description="Check the doubling cube",
            agent="general",
            status="completed",
            started=START_MS + 10,
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=41_250,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            model={
                "id": "qwen3.6-35b-a3b-bench",
                "providerID": "local-llm-proxy",
            },
        )
    ]
    assert _harness(client).helpers(LEAD) == [
        Helper(
            id=HELPER,
            round=1,
            parent=None,
            name="Check the doubling cube",
            kind="general",
            state=HELPER_FINISHED,
            started=START_MS + 10,
            ended=DONE_MS,
            used=41_250,
            size=SIZE,
            moved=DONE_MS,
            error=None,
            model=QWEN,
        )
    ]
    assert client.jobs_calls == [(LEAD, False), (HELPER, True)]


def test_helpers_derives_name_kind_and_start_from_the_subagent_job():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [
        _job(
            HELPER,
            description="Audit the rules",
            agent="explore",
            status="completed",
            started=START_MS + 77,
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=900,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.name == "Audit the rules"
    assert helper.kind == "explore"
    assert helper.started == START_MS + 77
    assert helper.state == HELPER_FINISHED


def test_a_helper_from_a_subagent_job_is_round_one_level_one():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="completed")]
    client.messages[HELPER] = [
        _assistant(total=500, finish="stop", created=START_MS, completed=DONE_MS)
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.round == 1
    assert helper.level == 1
    assert helper.parent is None


def test_a_helper_with_a_running_shell_job_is_still_working_not_finished():
    """Row 25: a helper that ended its turn but left background work running."""
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [
        _job(HELPER, status="completed"),
        {
            "kind": "shell",
            "id": "sh_1",
            "sessionID": HELPER,
            "shellID": "sh_1",
            "status": "running",
        },
    ]
    client.messages[HELPER] = [
        _assistant(total=9_500, finish="stop", created=START_MS, completed=DONE_MS)
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_WORKING
    assert helper.ended is None


def test_a_helper_with_only_a_completed_shell_job_is_finished():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [
        _job(HELPER, status="completed"),
        {
            "kind": "shell",
            "id": "sh_1",
            "sessionID": HELPER,
            "shellID": "sh_1",
            "status": "completed",
        },
    ]
    client.messages[HELPER] = [
        _assistant(total=9_500, finish="stop", created=START_MS, completed=DONE_MS)
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_FINISHED


def test_helpers_preserve_children_order_oldest_first():
    client = FakeServeClient()
    client.children_result = ["ses_a", "ses_b"]
    client.jobs_result = [
        _job("ses_b", description="Second"),
        _job("ses_a", description="First"),
    ]
    helpers = _harness(client).helpers(LEAD)
    assert [helper.id for helper in helpers] == ["ses_a", "ses_b"]
    assert [helper.name for helper in helpers] == ["First", "Second"]


def test_helpers_used_is_the_newest_assistant_messages_tokens_not_a_sum():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="completed")]
    client.messages[HELPER] = [
        _assistant(
            total=100,
            finish="tool-calls",
            created=START_MS,
            completed=START_MS + 10,
        ),
        _assistant(
            total=250,
            finish="stop",
            created=START_MS + 20,
            completed=DONE_MS,
        ),
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.used == 250


def test_helpers_name_is_one_line_cut_to_sixty_chars():
    description = "check the cube\nand then also " + "x" * 80
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, description=description, status="completed")]
    client.messages[HELPER] = [
        _assistant(total=1, finish="stop", created=START_MS, completed=DONE_MS)
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert len(helper.name) == 60
    assert helper.name == " ".join(description.split())[:60]


# ── helper state classification ─────────────────────────────────────────────


def test_helpers_state_working_for_a_busy_child_even_after_a_finished_round():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="running")]
    client.busy.add(HELPER)
    client.messages[HELPER] = [
        _assistant(
            total=10,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
        ),
        _assistant(total=20, created=DONE_MS + 1),
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_WORKING
    assert helper.ended is None


def test_helpers_state_working_when_it_has_not_gone_idle_yet():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="completed")]
    client.messages[HELPER] = [_assistant(total=100, created=START_MS)]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_WORKING
    assert helper.ended is None


def test_helpers_state_error_reads_the_child_error_and_job_failure():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="error")]
    client.messages[HELPER] = [
        _assistant(
            total=0,
            finish="error",
            error={"type": "APIError", "message": "refused"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ERROR
    assert helper.error == "APIError refused"
    assert helper.ended == DONE_MS

    client.messages[HELPER] = [_assistant(total=0, created=START_MS, completed=DONE_MS)]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ERROR
    assert helper.error is None


def test_helpers_state_aborted_on_job_cancelled_or_message_aborted():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="cancelled")]
    client.messages[HELPER] = [_assistant(total=0, created=START_MS, completed=DONE_MS)]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ABORTED
    assert helper.error is None

    client.jobs_result = [_job(HELPER, status="running")]
    client.messages[HELPER] = [
        _assistant(
            error={"type": "aborted", "message": "Step interrupted"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ABORTED
    assert helper.error == "aborted Step interrupted"


def test_helpers_state_aborted_on_an_interrupted_error_signature():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="completed")]
    client.messages[HELPER] = [
        _assistant(
            error={"type": "error", "message": "Step interrupted"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ABORTED
    assert helper.error == "error Step interrupted"


def test_helpers_unreadable_transcript_is_unknown_and_never_crashes():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = [_job(HELPER, status="running")]
    client.messages[HELPER] = ServeClientError("boom")
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_UNKNOWN
    assert helper.ended is None
    assert helper.used is None
    assert helper.moved is None
    assert helper.error is None


@pytest.mark.parametrize("jobs_read", [[], ServeClientError("boom")])
def test_helpers_without_a_job_list_still_lists_the_child(jobs_read):
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.jobs_result = jobs_read
    client.messages[HELPER] = [
        _assistant(total=10, finish="stop", created=START_MS, completed=DONE_MS)
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.id == HELPER
    assert helper.name == ""
    assert helper.kind is None
    assert helper.started is None
    assert helper.state == HELPER_FINISHED


# ── stop_helper and lead-only methods ───────────────────────────────────────


def test_stop_helper_aborts_only_the_helper_session():
    client = FakeServeClient()
    _harness(client).stop_helper(LEAD, HELPER)
    assert client.aborted == [HELPER]


def test_lead_only_methods_never_read_a_helper_transcript():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        {"type": "user", "text": "hello"},
        _assistant(total=4_000, finish="stop", created=START_MS, completed=DONE_MS),
    ]
    client.messages[HELPER] = [
        _assistant(
            total=999,
            finish="error",
            error={"type": "APIError", "message": "boom"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    harness = _harness(client)
    assert harness.ended(LEAD).status == "finished"
    assert harness.context(LEAD).used == 4_000
    assert harness.self_compactions(LEAD) == []
    assert set(client.reads) == {LEAD}

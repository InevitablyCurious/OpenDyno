"""Unit tests for the opencode adapter's helpers side of the contract.

RESEARCH-HELPERS D2/D5 (opencode 1.18.20 column): the four statement fields,
family-aware ``state()``, ``helpers()`` and ``stop_helper()``. A fake serve
client stands in for ``ServeClient`` (no network).
"""

from __future__ import annotations

import pytest

from harness.adapters import opencode_harness
from harness.adapters.opencode_harness import OpencodeHarness
from harness.harness_contract import (
    HELPER_ABORTED,
    HELPER_ERROR,
    HELPER_FINISHED,
    HELPER_UNKNOWN,
    HELPER_WORKING,
    Helper,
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
    """Duck-typed stand-in for ServeClient with scripted helper responses."""

    def __init__(self):
        self.children_result: list = []
        self.messages: dict[str, list | Exception] = {}
        self.busy: set[str] = set()
        self.aborted: list[str] = []
        self.children_calls: list[str] = []
        self.reads: list[str] = []
        self.family_busy_calls: list[tuple[str, list[str] | None]] = []

    def children(self, session_id: str) -> list:
        self.children_calls.append(session_id)
        return list(self.children_result)

    def session_busy(self, session_id: str) -> bool:
        return session_id in self.busy

    def family_busy(self, lead_id: str, *, helper_ids=None) -> bool:
        self.family_busy_calls.append(
            (lead_id, None if helper_ids is None else list(helper_ids))
        )
        ids = [lead_id]
        if helper_ids is None:
            ids += [
                item["id"] if isinstance(item, dict) else item
                for item in self.children_result
            ]
        else:
            ids += list(helper_ids)
        return any(sid in self.busy for sid in ids)

    def get_messages(self, session_id: str) -> list:
        self.reads.append(session_id)
        value = self.messages.get(session_id, [])
        if isinstance(value, Exception):
            raise value
        return list(value)

    def abort(self, session_id: str) -> None:
        self.aborted.append(session_id)


def _task_part(
    child_id: str,
    *,
    description: str = "Check the doubling cube",
    subagent_type: str | None = "general",
    status: str = "running",
    error: str | None = None,
    start: int = START_MS,
) -> dict:
    state: dict = {
        "status": status,
        "input": {"description": description, "prompt": "do it"},
        "metadata": {"sessionId": child_id},
        "time": {"start": start},
    }
    if subagent_type is not None:
        state["input"]["subagent_type"] = subagent_type
    if error is not None:
        state["error"] = error
    return {"type": "tool", "tool": "task", "state": state}


def _lead(*parts: dict) -> dict:
    return {"info": {"role": "assistant"}, "parts": list(parts)}


def _assistant(
    *,
    total: int | None = None,
    finish: str | None = None,
    error: dict | None = None,
    created: int | None = None,
    completed: int | None = None,
    step_finish: int | None = None,
) -> dict:
    info: dict = {"role": "assistant"}
    if finish is not None:
        info["finish"] = finish
    if error is not None:
        info["error"] = error
    if total is not None:
        info["tokens"] = {"total": total}
    timing: dict = {}
    if created is not None:
        timing["created"] = created
    if completed is not None:
        timing["completed"] = completed
    if timing:
        info["time"] = timing
    parts: list[dict] = []
    if step_finish is not None:
        parts.append(
            {
                "type": "step-finish",
                "reason": "stop",
                "tokens": {"total": step_finish},
            }
        )
    return {"info": info, "parts": parts}


def _harness(client: FakeServeClient) -> OpencodeHarness:
    return OpencodeHarness(client, model=QWEN, version="1.18.20")


@pytest.fixture(autouse=True)
def _fixed_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        opencode_harness,
        "model_limits",
        lambda model: {"context": SIZE, "output": OUTPUT},
    )


# ── statement ───────────────────────────────────────────────────────────────


def test_statement_declares_joined_live_helpers_watchable_on_screen():
    stmt = _harness(FakeServeClient()).statement
    assert stmt.helpers == "joined"
    assert stmt.helpers_at_once is None
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "screen"
    assert stmt.name == "opencode"
    assert stmt.reports_size is True
    assert stmt.can_compact is True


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


def test_state_reads_helper_ids_from_child_objects_too():
    client = FakeServeClient()
    client.children_result = [{"id": HELPER, "title": "x"}]
    client.busy.add(HELPER)
    assert _harness(client).state(LEAD) == "waiting"
    assert client.family_busy_calls == [(LEAD, [HELPER])]


# ── helpers() ───────────────────────────────────────────────────────────────


def test_helpers_maps_a_child_and_its_lead_task_part_into_a_helper():
    client = FakeServeClient()
    client.children_result = [
        {
            "id": HELPER,
            "title": "Check the doubling cube (@general subagent)",
            "agent": "general",
            "time": {"created": START_MS},
        }
    ]
    client.messages[LEAD] = [
        _lead(
            _task_part(
                HELPER,
                description="Check the doubling cube",
                subagent_type="general",
                status="completed",
                start=START_MS + 10,
            )
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=41_250,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            step_finish=41_250,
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
            started=START_MS,
            ended=DONE_MS,
            used=41_250,
            size=SIZE,
            moved=DONE_MS,
            error=None,
        )
    ]


def test_helpers_derives_name_kind_and_start_from_the_task_part_for_id_children():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        _lead(
            _task_part(
                HELPER,
                description="Audit the rules",
                subagent_type="explore",
                status="completed",
                start=START_MS + 77,
            )
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=900,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            step_finish=900,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.name == "Audit the rules"
    assert helper.kind == "explore"
    assert helper.started == START_MS + 77
    assert helper.state == HELPER_FINISHED


def test_helpers_round_increments_when_the_same_helper_gets_work_again():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        _lead(
            _task_part(HELPER, description="First task", start=START_MS),
            _task_part(HELPER, description="Second task", start=START_MS + 1_000),
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=500,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            step_finish=500,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.round == 2
    assert helper.name == "Second task"


def test_helpers_preserve_children_order_oldest_first():
    client = FakeServeClient()
    client.children_result = ["ses_a", "ses_b"]
    client.messages[LEAD] = [
        _lead(
            _task_part("ses_a", description="First"),
            _task_part("ses_b", description="Second"),
        )
    ]
    helpers = _harness(client).helpers(LEAD)
    assert [helper.id for helper in helpers] == ["ses_a", "ses_b"]
    assert [helper.name for helper in helpers] == ["First", "Second"]


def test_helpers_used_is_the_newest_step_finish_not_a_sum():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [_lead(_task_part(HELPER))]
    client.messages[HELPER] = [
        _assistant(
            total=100,
            finish="tool-calls",
            created=START_MS,
            completed=START_MS + 10,
            step_finish=100,
        ),
        _assistant(
            total=250,
            finish="stop",
            created=START_MS + 20,
            completed=DONE_MS,
            step_finish=250,
        ),
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.used == 250


def test_helpers_name_is_one_line_cut_to_sixty_chars():
    description = "check the cube\nand then also " + "x" * 80
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [_lead(_task_part(HELPER, description=description))]
    client.messages[HELPER] = [
        _assistant(
            total=1,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            step_finish=1,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert len(helper.name) == 60
    assert helper.name == " ".join(description.split())[:60]


# ── helper state classification ─────────────────────────────────────────────


def test_helpers_state_working_for_a_busy_child_even_after_a_finished_round():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.busy.add(HELPER)
    client.messages[LEAD] = [_lead(_task_part(HELPER, status="running"))]
    client.messages[HELPER] = [
        _assistant(
            total=10,
            finish="stop",
            created=START_MS,
            completed=DONE_MS,
            step_finish=10,
        ),
        _assistant(total=20, created=DONE_MS + 1),
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_WORKING
    assert helper.ended is None


def test_helpers_state_working_when_it_has_not_gone_idle_yet():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [_lead(_task_part(HELPER, status="running"))]
    client.messages[HELPER] = [_assistant(total=100, created=START_MS)]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_WORKING
    assert helper.ended is None


def test_helpers_state_error_reads_the_child_error_and_task_failure():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        _lead(
            _task_part(
                HELPER,
                status="error",
                error="Subagent failed (task_id: ses_h1)",
            )
        )
    ]
    client.messages[HELPER] = [
        _assistant(
            total=0,
            finish="error",
            error={"name": "APIError", "data": {"message": "refused"}},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ERROR
    assert helper.error == "APIError refused"
    assert helper.ended == DONE_MS


def test_helpers_state_aborted_on_task_cancelled_or_message_aborted():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        _lead(_task_part(HELPER, status="error", error="Task cancelled"))
    ]
    client.messages[HELPER] = [_assistant(total=0, created=START_MS, completed=DONE_MS)]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ABORTED
    assert helper.error == "Task cancelled"

    client.messages[LEAD] = [_lead(_task_part(HELPER, status="running"))]
    client.messages[HELPER] = [
        _assistant(
            total=0,
            error={"name": "MessageAbortedError"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_ABORTED
    assert helper.error == "MessageAbortedError"


def test_helpers_unreadable_transcript_is_unknown_and_never_crashes():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [_lead(_task_part(HELPER, status="running"))]
    client.messages[HELPER] = ServeClientError("boom")
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.state == HELPER_UNKNOWN
    assert helper.ended is None
    assert helper.used is None
    assert helper.moved is None
    assert helper.error is None


def test_helpers_without_a_lead_transcript_still_lists_the_child():
    client = FakeServeClient()
    client.children_result = [
        {"id": HELPER, "title": "Review the cube", "agent": "general"}
    ]
    client.messages[LEAD] = ServeClientError("boom")
    (helper,) = _harness(client).helpers(LEAD)
    assert helper.id == HELPER
    assert helper.name == "Review the cube"
    assert helper.kind == "general"
    assert helper.state == HELPER_UNKNOWN


# ── stop_helper and lead-only methods ───────────────────────────────────────


def test_stop_helper_aborts_only_the_helper_session():
    client = FakeServeClient()
    _harness(client).stop_helper(LEAD, HELPER)
    assert client.aborted == [HELPER]


def test_lead_only_methods_never_read_a_helper_transcript():
    client = FakeServeClient()
    client.children_result = [HELPER]
    client.messages[LEAD] = [
        {"info": {"role": "user"}, "parts": []},
        _assistant(total=4_000, finish="stop", created=START_MS, completed=DONE_MS),
    ]
    client.messages[HELPER] = [
        _assistant(
            total=999,
            finish="error",
            error={"name": "APIError"},
            created=START_MS,
            completed=DONE_MS,
        )
    ]
    harness = _harness(client)
    assert harness.ended(LEAD).status == "finished"
    assert harness.context(LEAD).used == 4_000
    assert harness.self_compactions(LEAD) == []
    assert set(client.reads) == {LEAD}

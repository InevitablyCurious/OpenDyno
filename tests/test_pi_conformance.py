"""Offline unit tests for the Pi 1.12.0 conformance config and driver helpers.

No real ``pi`` process is started here: these pin the isolated config shape,
the single-mode ``subagent`` tool-call encoding, the neutral transcript
translation and the honest stall CANT.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(REPO_ROOT), str(REPO_ROOT / "tests" / "conformance" / "pi_1120")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import pi_config as pc

from harness.harness_contract import Helper
from tests.conformance.pi_1120.driver import PiDriver
from tests.conformance.shared.suite import RowCant


def test_models_config_points_pretend_provider_at_base_url():
    config = pc.build_models_config("http://127.0.0.1:1234")
    provider = config["providers"]["pretend"]
    assert provider["baseUrl"] == "http://127.0.0.1:1234/v1"
    assert provider["api"] == "openai-completions"
    assert provider["apiKey"] == "pretend"
    assert provider["compat"] == {
        "sendSessionAffinityHeaders": True,
        "sessionAffinityFormat": "openrouter",
    }
    assert provider["models"] == [
        {"id": "testmodel", "contextWindow": 262144, "maxTokens": 32000}
    ]


def test_settings_config_has_two_retries():
    assert pc.build_settings_config() == {"retry": {"maxRetries": 2}}


def test_pi_home_isolation_writes_config_and_env(tmp_path):
    home = pc.PiHome(tmp_path / "iso", "http://127.0.0.1:9")
    home.prepare()
    assert (home.agent_dir / "models.json").is_file()
    assert (home.agent_dir / "settings.json").is_file()
    assert (home.workdir / "hello.txt").is_file()
    env = home.env()
    assert env["HOME"] == str(home.home)
    assert env["PI_CODING_AGENT_DIR"] == str(home.agent_dir)
    assert env["PI_OFFLINE"] == "1"
    assert "PI_BINARY" not in env


def test_noop_extension_has_agents_and_empty_extension(tmp_path):
    index = pc.build_noop_extension(tmp_path / "noh")
    assert index.is_file()
    assert "registerTool" not in index.read_text(encoding="utf-8")
    agents = sorted((index.parent / "agents").glob("*.md"))
    assert agents


def test_driver_capabilities_and_helper_tool_call(tmp_path):
    driver = PiDriver(tmp_path)
    assert driver.helper_tool_name == "subagent"
    assert driver.stop_one_supported is False
    assert driver.helper_reuse_supported is False
    assert driver.event_reconnect_supported is False
    assert driver.external_hold is False
    assert driver.helper_tool_call("Write one.txt", "[H1] write one.txt") == {
        "name": "subagent",
        "arguments": {"agent": "worker", "task": "[H1] write one.txt"},
    }
    with pytest.raises(TypeError):
        driver.helper_tool_call("x", "[H1] x", task_id="ses_1")


def test_translate_messages_merges_tool_result_and_marks_summary():
    raw = [
        {"role": "system", "content": ""},
        {
            "role": "user",
            "content": [{"type": "text", "text": "do the work"}],
        },
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "checking"},
                {
                    "type": "toolCall",
                    "id": "call_1",
                    "name": "read",
                    "arguments": {"path": "hello.txt"},
                },
            ],
            "usage": {"totalTokens": 60000},
            "stopReason": "toolUse",
        },
        {
            "role": "toolResult",
            "toolCallId": "call_1",
            "toolName": "read",
            "content": [{"type": "text", "text": "hello"}],
            "isError": False,
        },
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "done"}],
            "usage": {"totalTokens": 90000},
            "stopReason": "stop",
        },
        {"role": "compactionSummary", "summary": "short"},
    ]
    messages = PiDriver._translate_messages(raw)
    assert [m["info"]["role"] for m in messages] == [
        "system",
        "user",
        "assistant",
        "assistant",
        "assistant",
    ]
    first_assistant = messages[2]
    assert first_assistant["info"]["tokens"] == {"total": 60000}
    assert first_assistant["info"]["finish"] == "tool-calls"
    tool_part = first_assistant["parts"][1]
    assert tool_part["type"] == "tool"
    assert tool_part["tool"] == "read"
    assert tool_part["state"]["status"] == "completed"
    assert tool_part["state"]["output"] == "hello"
    summary = messages[-1]
    assert summary["info"]["summary"] is True
    assert summary["info"]["finish"] == "stop"


class _StubHarness:
    def __init__(self, helpers):
        self._helpers = helpers

    def state(self, session):
        return "idle" if not self._helpers else "busy"

    def helpers(self, session):
        return list(self._helpers)


class _StubClient:
    def last_event_monotonic(self):
        return 1.0


def test_wait_idle_detailed_returns_idle_when_family_quiet(tmp_path):
    driver = PiDriver(tmp_path)
    driver.harness = _StubHarness([])
    driver.client = _StubClient()
    assert driver.wait_idle_detailed("ses", timeout_s=1.0) == (True, "idle")


def test_wait_idle_detailed_reports_stall_as_cant(tmp_path):
    driver = PiDriver(tmp_path)
    helper = Helper(
        id="call_1#0",
        round=1,
        parent=None,
        name="[H1] stream",
        kind="worker",
        state="working",
        started=1,
        moved=1,
    )
    driver.harness = _StubHarness([helper])
    driver.client = _StubClient()
    started = time.monotonic()
    with pytest.raises(RowCant, match="cannot tell a streaming helper"):
        driver.wait_idle_detailed("ses", timeout_s=2.0, stall_timeout_s=0.15)
    assert time.monotonic() - started < 1.5

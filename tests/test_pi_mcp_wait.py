"""The Pi run's MCP wait: the same contract and fault text as opencode.

``PiClient.wait_for_mcp`` runs ``pi mcp list --json`` in the cell through the
same exec seam the RPC transport uses, maps every server through the shared
``tool_server_wrong`` helper, and raises ``ServeClientError("the setup isn't
ready: ...")`` naming the missing server — never a silent no-op when a setup's
MCP server is down. A client with no exec seam (statement-only use) still
does nothing.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from harness.adapters.harness_factory import build_harness
from harness.adapters.pi_client import PiClient
from harness.serve_client import ServeClientError


class _FakeExec:
    """A fake ``exec_argv``: each call returns argv that prints a scripted reply.

    The last reply repeats when the wait polls past the scripted sequence.
    """

    def __init__(self, replies: list[tuple[str, str, int]]) -> None:
        self.replies = list(replies)
        self.calls: list[list[str]] = []

    def __call__(self, inner: list[str]) -> list[str]:
        self.calls.append(list(inner))
        stdout, stderr, rc = (
            self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        )
        code = (
            "import sys;"
            f"sys.stdout.write({stdout!r});"
            f"sys.stderr.write({stderr!r});"
            f"sys.exit({rc})"
        )
        return [sys.executable, "-c", code]


def _server(
    name: str,
    *,
    state: str = "connected",
    tools: tuple[str, ...] = ("query",),
    enabled: bool = True,
    error: str | None = None,
) -> dict:
    entry: dict = {
        "name": name,
        "scope": "global",
        "source": "/home/worker/.pi/agent/mcp.json",
        "enabled": enabled,
        "exposure": "codemode",
        "state": state,
        "tools": list(tools),
    }
    if error is not None:
        entry["error"] = error
    return entry


def _json_reply(
    servers: list[dict],
    *,
    errors: list[str] | None = None,
    rc: int = 0,
) -> tuple[str, str, int]:
    payload = {"servers": servers, "errors": list(errors or [])}
    return json.dumps(payload, indent=2), "", rc


def _client(replies: list[tuple[str, str, int]]) -> tuple[PiClient, _FakeExec]:
    exec_argv = _FakeExec(replies)
    return PiClient(SimpleNamespace(), exec_argv=exec_argv), exec_argv


def _ask(**over) -> dict:
    return {
        "location_directory": "/work",
        "timeout_s": 1.0,
        "poll_interval_s": 0.0,
        **over,
    }


def test_a_connected_server_with_tools_passes() -> None:
    client, exec_argv = _client(
        [_json_reply([_server("codegraph", tools=("query", "index"))])]
    )
    assert client.wait_for_mcp(**_ask()) is None
    assert exec_argv.calls == [["pi", "mcp", "list", "--json"]]


def test_a_failed_server_ends_the_run_naming_it() -> None:
    client, _ = _client(
        [
            _json_reply(
                [
                    _server(
                        "codegraph",
                        state="failed",
                        tools=(),
                        error="ENOENT codegraph\n  at spawn",
                    )
                ],
                rc=1,
            )
        ]
    )
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(**_ask())
    assert str(caught.value) == (
        "the setup isn't ready: its tool `codegraph` doesn't start: ENOENT codegraph"
    )


def test_a_connected_server_with_no_tools_offers_nothing() -> None:
    client, _ = _client([_json_reply([_server("codegraph", tools=())])])
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(**_ask())
    assert str(caught.value) == (
        "the setup isn't ready: its tool `codegraph` starts but offers nothing. "
        "Does it look at /work?"
    )


def test_no_mcp_servers_returns_at_once() -> None:
    client, exec_argv = _client([_json_reply([])])
    assert client.wait_for_mcp(**_ask()) is None
    assert len(exec_argv.calls) == 1


def test_a_disabled_server_is_skipped() -> None:
    client, _ = _client(
        [
            _json_reply(
                [
                    _server("off", state="disabled", tools=(), enabled=False),
                    _server("codegraph"),
                ]
            )
        ]
    )
    assert client.wait_for_mcp(**_ask()) is None


def test_a_server_still_connecting_is_polled_until_connected() -> None:
    client, exec_argv = _client(
        [
            _json_reply([_server("codegraph", state="connecting", tools=())]),
            _json_reply([_server("codegraph", tools=("query",))]),
        ]
    )
    assert client.wait_for_mcp(**_ask()) is None
    assert len(exec_argv.calls) == 2


def test_one_still_connecting_at_the_deadline_is_not_up() -> None:
    client, _ = _client(
        [_json_reply([_server("codegraph", state="connecting", tools=())])]
    )
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(**_ask(timeout_s=0.1, poll_interval_s=0.05))
    assert "the setup isn't ready: its tool `codegraph` isn't up after" in str(
        caught.value
    )


def test_a_config_error_names_the_server_it_is_about() -> None:
    client, _ = _client(
        [
            _json_reply(
                [],
                errors=[
                    '/home/worker/.pi/agent/mcp.json: server "codegraph" needs '
                    '"command" or "url", or a global server to override'
                ],
                rc=1,
            )
        ]
    )
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(**_ask())
    assert str(caught.value).startswith(
        "the setup isn't ready: its tool `codegraph` doesn't start:"
    )


def test_human_output_is_read_when_json_is_refused() -> None:
    json_refused = ("", "Unknown option: --json\n", 1)
    human = (
        "codegraph: connected, 2 tools (codemode, global)\n"
        "  codegraph serve\n"
        "  tools: query, index\n",
        "",
        0,
    )
    client, exec_argv = _client([json_refused, human])
    assert client.wait_for_mcp(**_ask()) is None
    assert exec_argv.calls == [
        ["pi", "mcp", "list", "--json"],
        ["pi", "mcp", "list"],
    ]


def test_human_output_names_a_failed_server() -> None:
    json_refused = ("", "Unknown option --json.\n", 1)
    human = (
        "codegraph: failed (codemode, global)\n"
        "  codegraph serve\n"
        "  ENOENT codegraph\n"
        "  at spawn\n",
        "",
        1,
    )
    client, _ = _client([json_refused, human])
    with pytest.raises(ServeClientError) as caught:
        client.wait_for_mcp(**_ask())
    assert str(caught.value) == (
        "the setup isn't ready: its tool `codegraph` doesn't start: ENOENT codegraph"
    )


def test_without_an_exec_seam_it_does_nothing() -> None:
    client = PiClient(SimpleNamespace())
    assert client.wait_for_mcp(**_ask()) is None


def test_the_factory_hands_the_client_the_exec_seam() -> None:
    from tests._model_card import TEST_MODEL, make_card
    from harness.model_card import use_card

    use_card(make_card(context=131_072))

    def exec_argv(inner: list[str]) -> list[str]:
        return ["docker", "exec", "-i", "-w", "/work", "cell", *inner]

    client, _ = build_harness(
        "pi", exec_argv=exec_argv, model=TEST_MODEL, extension_paths=()
    )
    assert client._exec_argv is exec_argv

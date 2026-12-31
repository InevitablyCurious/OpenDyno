"""The Pi check's MCP arrival: honest about tools and codemode namespaces."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness import setup_check
from harness.setup import model_line, resolve_setup

PI_FILES = {
    "install.sh": "",
    ".env": "GATHER_MODEL=openrouter/a/b\n",
    "pi-1.12.0/AGENTS.md": "# Rules\n\nWrite a test first.\n",
    "pi-1.12.0/agents/gather.md": "---\nname: gather\n---\nRead.\n",
    "pi-1.12.0/mcp.json": json.dumps(
        {"mcpServers": {"codegraph": {"command": "codegraph", "args": ["serve"]}}}
    ),
}


def _pi_setup(tmp_path: Path, **changed: str | None):
    folder = tmp_path / "setups" / "p"
    for rel, text in {**PI_FILES, **changed}.items():
        if text is not None:
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return resolve_setup(tmp_path, "p")


def _lead(*requests: dict) -> str:
    """Consecutive model request records, as Pi's pretend model receives them."""
    return "".join(json.dumps(request) for request in requests)


def _codemode(*entries: str) -> str:
    return "<codemode>\n" + "\n".join(entries) + "\n</codemode>"


# ── a Pi helper's model: the same rules as opencode ─────────────────────────


def test_pi_helper_follows_the_same_model_rules_as_opencode(tmp_path: Path) -> None:
    """A helper's own file naming a model is read and noted, the .env line takes
    precedence, and with no line the helper runs on the lead's model."""
    gather = "pi-1.12.0/agents/gather.md"
    named_file = "---\nname: gather\nmodel: provider/from-file\n---\nRead.\n"
    key = model_line("gather")
    assert key == "GATHER_MODEL"

    # (a)+(b) the file names a model, and the .env line wins over it.
    with_line = _pi_setup(
        tmp_path / "with-line",
        **{gather: named_file, ".env": f"{key}=openrouter/from-env\n"},
    )
    [helper] = [h for h in with_line.helpers if h.id == "gather"]
    assert helper.named == "provider/from-file"
    assert helper.key == key
    assert with_line.models["gather"] == "openrouter/from-env"
    lines, notes = setup_check.look(with_line)
    assert (lines, notes) == ([], [])

    # (c) no .env line: omitted from models (it runs on the lead), and the note
    # says what its own file names does not count.
    no_line = _pi_setup(
        tmp_path / "no-line",
        **{gather: named_file, ".env": ""},
    )
    [helper] = [h for h in no_line.helpers if h.id == "gather"]
    assert helper.named == "provider/from-file"
    assert helper.key not in no_line.models
    lines, notes = setup_check.look(no_line)
    assert lines == []
    assert notes == [
        f"`gather` has no line {key}= in .env, so it runs on the lead's model "
        "and not on provider/from-file, which its own file names"
    ]


# ── reading mcp.json, the request's system prompt ───────────────────────────


def test_pi_mcp_servers_reads_mcp_json(tmp_path: Path) -> None:
    setup = _pi_setup(tmp_path)
    assert setup_check._pi_mcp_servers(setup) == {
        "codegraph": {"command": "codegraph", "args": ["serve"]}
    }
    assert (
        setup_check._pi_mcp_servers(_pi_setup(tmp_path, **{"pi-1.12.0/mcp.json": "{}"}))
        == {}
    )


def test_request_text_reads_a_top_level_system_field() -> None:
    request = {
        "system": "<codemode>\n- mcp__codegraph\n</codemode>",
        "messages": [
            {"role": "user", "content": "hello"},
            {"role": "system", "content": [{"type": "text", "text": "last"}]},
        ],
    }
    text = setup_check._request_text(request)
    assert text == "<codemode>\n- mcp__codegraph\n</codemode>\nhello\nlast"


# ── arrival: direct exposure names a tool count, codemode names no count ─────


def test_direct_exposure_server_names_its_tools_and_count() -> None:
    lead = _lead(
        {
            "messages": [],
            "tools": [
                {"type": "function", "function": {"name": "mcp__codegraph__search"}},
                {"type": "function", "function": {"name": "mcp__codegraph__index"}},
                {"type": "function", "function": {"name": "read"}},
            ],
        }
    )
    server = {"server": "codegraph", "command": "codegraph"}
    assert setup_check._mcp_tool_names(lead, server) == [
        "mcp__codegraph__index",
        "mcp__codegraph__search",
    ]
    arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
    assert arrival == "`codegraph` with 2 tools"
    assert wrong is None


def test_codemode_server_is_connected_without_a_tool_count() -> None:
    lead = _lead(
        {
            "messages": [
                {
                    "role": "system",
                    "content": _codemode("- mcp__codegraph: # Codegraph"),
                }
            ]
        }
    )
    arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
    assert arrival == (
        "`codegraph` (its namespace is connected, reachable through codemode)"
    )
    assert wrong is None
    # Pi 1.12.0 does not send the server's tool names under codemode.
    assert setup_check._mcp_tool_names(lead, {"server": "codegraph"}) == []
    assert "with " not in arrival


def test_codemode_namespace_is_read_from_a_top_level_system_field() -> None:
    lead = _lead(
        {
            "system": _codemode("- mcp__codegraph"),
            "messages": [{"role": "user", "content": "hi"}],
        }
    )
    assert setup_check._mcp_namespace_connected(lead, "codegraph") is True
    arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
    assert arrival == (
        "`codegraph` (its namespace is connected, reachable through codemode)"
    )
    assert wrong is None


def test_connecting_namespace_does_not_count_as_connected() -> None:
    lead = _lead(
        {
            "messages": [
                {
                    "role": "system",
                    "content": _codemode(
                        "- mcp__codegraph (connecting: its tools are not listed yet)"
                    ),
                }
            ]
        }
    )
    assert setup_check._mcp_namespace_connected(lead, "codegraph") is False
    arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
    assert arrival is None
    assert wrong == "the MCP server `codegraph` never arrives"


def test_absent_codemode_server_says_it_never_arrives() -> None:
    for lead in (
        _lead({"messages": [{"role": "system", "content": _codemode("- mcp__other")}]}),
        _lead({"messages": []}),
    ):
        arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
        assert arrival is None
        assert wrong == "the MCP server `codegraph` never arrives"
        assert "offers nothing" not in wrong
        assert "never offers tools" not in wrong


def test_a_server_name_with_a_dash_uses_pis_underscored_namespace() -> None:
    assert setup_check._mcp_namespace("code-graph") == "mcp__code_graph"
    lead = _lead(
        {
            "messages": [],
            "tools": [
                {"type": "function", "function": {"name": "mcp__code_graph__search"}},
            ],
        }
    )
    arrival, wrong = setup_check._mcp_arrival(lead, "code-graph", {})
    assert arrival == "`code-graph` with 1 tools"
    assert wrong is None


@pytest.mark.parametrize(
    "lead",
    [
        _lead(
            {
                "messages": [
                    {
                        "role": "system",
                        "content": _codemode("- mcp__codegraph: summary"),
                    },
                    {"role": "user", "content": "hi"},
                ]
            }
        ),
        _lead({"system": _codemode("- mcp__codegraph"), "messages": []}),
    ],
)
def test_codemode_arrival_is_the_same_from_message_or_system_field(lead: str) -> None:
    arrival, wrong = setup_check._mcp_arrival(lead, "codegraph", {})
    assert arrival == (
        "`codegraph` (its namespace is connected, reachable through codemode)"
    )
    assert wrong is None

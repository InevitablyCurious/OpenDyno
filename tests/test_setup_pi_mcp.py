"""The Pi check's MCP arrival: honest about tools and codemode namespaces."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from harness import setup_check
from harness.adapters import docker_worker, pi_harness
from harness.adapters.challenge.bootstrap import BootstrapMixin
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


# ── driving the Pi check with fakes: MCP tools, extensions, the Cell ─────────

_EMPTY_MCP = json.dumps({"servers": [], "errors": []})


class _FakeExec:
    """A fake ``exec_argv`` whose subprocess prints a scripted reply."""

    def __init__(self, replies: list[tuple[str, str, int]] | None = None) -> None:
        self.replies = list(replies or [(_EMPTY_MCP, "", 0)])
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


def _mcp_server(
    name: str, *, tools: tuple[str, ...] = (), state: str = "connected"
) -> dict:
    return {
        "name": name,
        "scope": "global",
        "source": "/home/worker/.pi/agent/mcp.json",
        "enabled": True,
        "exposure": "codemode",
        "state": state,
        "tools": list(tools),
    }


def _mcp_reply(servers: list[dict]) -> tuple[str, str, int]:
    return json.dumps({"servers": servers, "errors": []}), "", 0


class _FakeModel:
    base_url = "http://localhost:9/v1"

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def __enter__(self) -> _FakeModel:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass


class _FakeBox:
    configs: list = []
    replies: list[tuple[str, str, int]] = []

    def __init__(self, config) -> None:
        self.config = config
        _FakeBox.configs.append(config)
        self.exec_argv = _FakeExec(_FakeBox.replies)

    def __enter__(self) -> _FakeBox:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def start_serve(self) -> None:
        pass


class _FakeTransport:
    stderr = ""

    def __init__(self, exec_argv, *, extension_paths=(), model=None) -> None:
        self._exec_argv = exec_argv
        self._extension_paths = list(extension_paths)
        self.extension_path = "/opt/bench/pi-subagent-extension/index.ts"
        self.model = model

    @property
    def stderr_text(self) -> str:
        return _FakeTransport.stderr

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeRpc:
    def __init__(self, transport, window=None, **_kwargs) -> None:
        self._transport = transport
        self._window = window

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeHarness:
    model: _FakeModel | None = None
    lead_request = ""

    def __init__(self, client, *, version=None) -> None:
        self.client = client

    def open(self, title: str) -> str:
        return "ses-1"

    def send(self, session: str, text: str) -> None:
        assert self.model is not None
        if text == "Say ready.":
            if not any(who == "lead" for who, _ in self.model.asked):
                self.model.asked.append(("lead", self.lead_request))
        else:
            self.model.asked.append(("helper-0", json.dumps({"messages": []})))

    def state(self, session: str) -> str:
        return "idle"

    def close(self) -> None:
        pass


def _pi_lead_request(
    *,
    codemode_entries: tuple[str, ...] = (),
    tools: tuple[str, ...] = (),
    text: str = "",
) -> str:
    system = "You are Pi. Write a test first."
    if codemode_entries:
        system += "\n" + _codemode(*codemode_entries)
    request = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "Say ready." + (" " + text if text else "")},
        ],
        "tools": [{"type": "function", "function": {"name": name}} for name in tools],
    }
    return json.dumps(request)


def _drive_pi_check(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    lead_request: str,
    changed: dict[str, str | None] | None = None,
    replies: list[tuple[str, str, int]] | None = None,
    stderr: str = "",
):
    files: dict[str, str | None] = {
        "install.sh": "",
        ".env": "",
        "pi-1.12.0/AGENTS.md": "# Rules\n\nWrite a test first.\n",
        "pi-1.12.0/agents/gather.md": None,
        "pi-1.12.0/settings.json": '{"defaultThinkingLevel": "high"}',
        "pi-1.12.0/mcp.json": "{}",
    }
    files.update(changed or {})
    setup = _pi_setup(tmp_path, **files)

    _FakeBox.configs = []
    _FakeBox.replies = list(replies or [])
    _FakeTransport.stderr = stderr
    model = _FakeModel()
    _FakeHarness.model = model
    _FakeHarness.lead_request = lead_request

    captured: dict = {}
    real_build = BootstrapMixin._build_cell_config

    def spy(self, **kwargs):
        captured["cell"] = self
        captured["kwargs"] = kwargs
        return real_build(self, **kwargs)

    monkeypatch.setattr(setup_check, "PretendModel", lambda: model)
    monkeypatch.setattr(
        setup_check,
        "_pi_agent_bootstrap",
        lambda *_args, **_kwargs: ["/opt/bench/pi-subagent-extension/index.ts"],
    )
    monkeypatch.setattr(setup_check, "_PARTS_S", 0.05)
    monkeypatch.setattr(docker_worker, "DockerCell", _FakeBox)
    monkeypatch.setattr(pi_harness, "DockerPiTransport", _FakeTransport)
    monkeypatch.setattr(pi_harness, "PiRpcClient", _FakeRpc)
    monkeypatch.setattr(pi_harness, "PiHarness", _FakeHarness)
    monkeypatch.setattr(BootstrapMixin, "_build_cell_config", spy)

    lines, arrived = setup_check.try_every_part_pi(setup, "image")
    return lines, arrived, captured, setup


def test_pi_check_cell_carries_the_setup_level_and_opendyno_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines, arrived, captured, _setup_info = _drive_pi_check(
        monkeypatch, tmp_path, lead_request=_pi_lead_request()
    )
    assert lines == []
    assert _FakeBox.configs
    [config] = _FakeBox.configs
    assert config.container_name == f"bench-check-{config.opendyno_run}"
    assert len(config.opendyno_run) == 12
    assert captured["kwargs"]["opendyno_run"] == config.opendyno_run
    assert captured["cell"].setup_reasoning_effort == "high"


def test_a_connected_codemode_server_with_zero_tools_offers_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mcp = json.dumps(
        {"mcpServers": {"codegraph": {"command": "codegraph", "args": ["serve"]}}}
    )
    lines, arrived, _captured, _setup_info = _drive_pi_check(
        monkeypatch,
        tmp_path,
        lead_request=_pi_lead_request(
            codemode_entries=("- mcp__codegraph: # Codegraph",)
        ),
        changed={"pi-1.12.0/mcp.json": mcp},
        replies=[_mcp_reply([_mcp_server("codegraph", tools=())])],
    )
    assert any("starts but offers nothing" in line for line in lines)
    assert (
        "`codegraph` (its namespace is connected, reachable through codemode)"
        not in (arrived)
    )


def test_a_connected_codemode_server_with_tools_still_arrives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mcp = json.dumps(
        {"mcpServers": {"codegraph": {"command": "codegraph", "args": ["serve"]}}}
    )
    lines, arrived, _captured, _setup_info = _drive_pi_check(
        monkeypatch,
        tmp_path,
        lead_request=_pi_lead_request(
            codemode_entries=("- mcp__codegraph: # Codegraph",)
        ),
        changed={"pi-1.12.0/mcp.json": mcp},
        replies=[_mcp_reply([_mcp_server("codegraph", tools=("query", "index"))])],
    )
    assert lines == []
    assert "`codegraph` (its namespace is connected, reachable through codemode)" in (
        arrived
    )


# ── Pi extensions: no silent skip; align to Pi's discovery ───────────────────


def test_pi_extensions_follow_pis_discovery_rules(tmp_path: Path) -> None:
    setup = _pi_setup(
        tmp_path,
        **{
            "pi-1.12.0/extensions/direct.ts": (
                'pi.registerTool({ name: "t1", description: "x" });\n'
            ),
            "pi-1.12.0/extensions/plain.js": "export default function () {}\n",
            "pi-1.12.0/extensions/pkg/index.ts": ('pi.registerTool({ name: "t2" });\n'),
            "pi-1.12.0/extensions/pkg2/package.json": (
                '{"pi": {"extensions": ["custom.ts"]}}'
            ),
            "pi-1.12.0/extensions/pkg2/custom.ts": "export default function () {}\n",
            "pi-1.12.0/extensions/ignored.mjs": "export default function () {}\n",
            "pi-1.12.0/extensions/deep/inner/index.ts": "export default 1\n",
        },
    )
    assert setup_check._pi_extensions(setup) == {
        "direct": ["t1"],
        "plain": [],
        "pkg": ["t2"],
        "pkg2/custom": [],
    }


def test_a_discoverable_extension_without_a_static_tool_is_loaded_not_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines, arrived, _captured, setup = _drive_pi_check(
        monkeypatch,
        tmp_path,
        lead_request=_pi_lead_request(),
        changed={"pi-1.12.0/extensions/bare.ts": "export default function () {}\n"},
    )
    assert setup_check._pi_extensions(setup) == {"bare": []}
    assert "extension `bare`" in arrived
    assert not any("bare" in line for line in lines)


def test_an_extension_that_fails_to_load_is_a_fault(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stderr = (
        "Error: Failed to load extension "
        '"/home/worker/.pi/agent/extensions/broken.ts": boom\n'
    )
    lines, arrived, _captured, _setup_info = _drive_pi_check(
        monkeypatch,
        tmp_path,
        lead_request=_pi_lead_request(),
        changed={"pi-1.12.0/extensions/broken.ts": "export default function () {}\n"},
        stderr=stderr,
    )
    assert "extension `broken`" not in arrived
    assert any(line == "the extension `broken` doesn't load: boom" for line in lines), (
        lines
    )


def test_an_mjs_extension_is_not_listed_as_pi_loadable(tmp_path: Path) -> None:
    setup = _pi_setup(
        tmp_path,
        **{"pi-1.12.0/extensions/legacy.mjs": "export default function () {}\n"},
    )
    assert setup_check._pi_extensions(setup) == {}


def test_an_extension_with_a_static_tool_keeps_the_lead_match_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    changed = {
        "pi-1.12.0/extensions/mine.ts": (
            'pi.registerTool({ name: "my_tool", description: "x" });\n'
        )
    }
    lines, arrived, _captured, _setup_info = _drive_pi_check(
        monkeypatch,
        tmp_path,
        lead_request=_pi_lead_request(text="my_tool"),
        changed=changed,
    )
    assert lines == []
    assert "extension `mine`" in arrived

    lines, arrived, _captured, _setup_info = _drive_pi_check(
        monkeypatch, tmp_path, lead_request=_pi_lead_request(), changed=changed
    )
    assert "extension `mine`" not in arrived
    assert any(
        line == "the extension `mine` never reaches the model" for line in lines
    ), lines

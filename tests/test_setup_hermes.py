"""The Hermes setup check: what arrives, what is overruled, learned skills home.

No docker and no real Hermes: the check's notes and fingerprint are pure over a
setup folder, and ``try_every_part_hermes`` runs against a fake container, a
fake RPC driver and a fake pretend model.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from harness import setup_check
from harness.adapters import docker_worker, hermes_client
from harness.adapters.hermes_client import DEFAULT_TOOLSETS
from harness.adapters.hermes_harness import HERMES_OVERRIDES
from harness.setup import resolve_setup
from harness.setup_check import look, try_every_part_hermes
from harness.setup_image import (
    copy_setup,
    setup_digest,
    setup_files,
    setup_image_name,
)

REPO = Path(__file__).resolve().parents[1]

SOUL = "# House rules\n\n- The longest line of the house rules reaches the model.\n"
CONFIG = """\
mcp_servers:
  codegraph:
    command: sh
    args: ["-c", "exec codegraph serve --mcp"]
plugins:
  enabled: [opening-rule]
delegation:
  max_concurrent_children: 3
"""
SKILL = "---\nname: {name}\ndescription: x\n---\nHow.\n"
PLUGIN_YAML = "name: opening-rule\nprovides_tools: [opening_rule]\n"
PLUGIN_PY = 'def register(ctx):\n    ctx.register_tool(name="opening_rule", handler=lambda: "ok")\n'


def _write_setup(root: Path, *, name: str = "h", **changed: str | None) -> Path:
    files = {
        "install.sh": "",
        ".env": "HELPERS_MODEL=openrouter/helper/model\n",
        "hermes-1.1.2/SOUL.md": SOUL,
        "hermes-1.1.2/config.yaml": CONFIG,
        "hermes-1.1.2/skills/node-tests/SKILL.md": SKILL.format(name="node-tests"),
        "hermes-1.1.2/skills/mine/SKILL.md": SKILL.format(name="mine"),
        "hermes-1.1.2/plugins/opening-rule/plugin.yaml": PLUGIN_YAML,
        "hermes-1.1.2/plugins/opening-rule/__init__.py": PLUGIN_PY,
    }
    files.update(changed)
    folder = root / "setups" / name
    for rel, text in files.items():
        if text is None:
            continue
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def _setup(tmp_path: Path, **changed: str | None):
    _write_setup(tmp_path, **changed)
    return resolve_setup(tmp_path, "h")


# ── notes: overruled settings and learned skills left out ───────────────────


def test_the_check_lists_every_setting_the_run_overrules(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    lines, notes = look(setup)
    assert lines == []
    override_notes = [n for n in notes if "overrules" in n]
    assert len(override_notes) == len(HERMES_OVERRIDES)
    joined = "\n".join(override_notes)
    for setting, decision, default in HERMES_OVERRIDES:
        assert setting in joined
        assert decision in joined
        assert default in joined


def test_the_check_names_each_learned_skill_left_out(tmp_path: Path) -> None:
    usage = {
        "agent-made": {"created_by": "agent"},
        "learned-here": {"created_by": "learn"},
        "mine": {"created_by": "user"},
    }
    setup = _setup(
        tmp_path,
        **{
            "hermes-1.1.2/skills/.usage.json": json.dumps(usage),
            "hermes-1.1.2/skills/agent-made/SKILL.md": SKILL.format(name="agent-made"),
            "hermes-1.1.2/skills/learned-here/SKILL.md": SKILL.format(
                name="learned-here"
            ),
            # Copied in with no .usage.json entry: the person's own, not learned.
            "hermes-1.1.2/skills/copied/SKILL.md": SKILL.format(name="copied"),
        },
    )
    lines, notes = look(setup)
    assert lines == []
    learned_notes = [n for n in notes if "learned skill" in n]
    assert len(learned_notes) == 2
    assert any("`skills/agent-made`" in n for n in learned_notes)
    assert any("`skills/learned-here`" in n for n in learned_notes)
    assert not any("skills/mine" in n for n in learned_notes)
    assert not any("skills/copied" in n for n in learned_notes)
    # A skill copied in without .usage.json is the person's own: the check
    # still expects it to reach the model (try_every_part_hermes).
    assert "copied" in setup_check._skills(setup)
    assert "agent-made" in setup_check._skills(setup)
    assert "agent-made" not in setup_check._skills(
        setup, skip=setup_check._hermes_learned_skills(setup)
    )


def test_an_enabled_plugin_with_no_folder_is_named(tmp_path: Path) -> None:
    setup = _setup(
        tmp_path,
        **{
            "hermes-1.1.2/config.yaml": CONFIG.replace(
                "enabled: [opening-rule]", "enabled: [opening-rule, ghost]"
            )
        },
    )
    lines, _notes = look(setup)
    assert lines == [
        "the plugin `ghost` in config.yaml plugins.enabled has no plugins/ghost folder"
    ]


def test_an_enabled_plugin_matches_a_manifest_name_in_another_folder(
    tmp_path: Path,
) -> None:
    setup = _setup(
        tmp_path,
        **{
            "hermes-1.1.2/plugins/opening-rule/plugin.yaml": None,
            "hermes-1.1.2/plugins/opening-rule/__init__.py": None,
            "hermes-1.1.2/plugins/renamed/plugin.yaml": PLUGIN_YAML,
        },
    )
    lines, _notes = look(setup)
    assert lines == []


def test_the_example_hermes_setup_enables_only_plugins_it_has(tmp_path: Path) -> None:
    shutil.copytree(REPO / "setups" / "examples" / "hermes", tmp_path / "setups" / "ex")
    lines, _notes = look(resolve_setup(tmp_path, "ex"))
    assert not any("plugins.enabled" in line for line in lines)


# ── fingerprint: learned skills stay home, copied-in skills count ───────────


def test_learned_skills_do_not_count_in_the_run_setup(tmp_path: Path) -> None:
    base = _setup(tmp_path / "base")
    before = setup_digest(base)
    image_before = setup_image_name(base)

    # A learned skill and the usage ledger appear: neither the run's setup nor
    # the setup image changes (dropped state never enters the image).
    with_learned = _setup(
        tmp_path / "learned",
        **{
            "hermes-1.1.2/skills/.usage.json": json.dumps(
                {"agent-made": {"created_by": "agent"}}
            ),
            "hermes-1.1.2/skills/agent-made/SKILL.md": SKILL.format(name="agent-made"),
        },
    )
    assert setup_digest(with_learned) == before
    assert setup_image_name(with_learned) == image_before

    # Changing the learned skill's bytes changes neither the run setup nor the
    # image: the learned skill is not baked into either.
    learned_file = with_learned.folder / "skills/agent-made/SKILL.md"
    learned_file.write_text(learned_file.read_text() + "more\n", encoding="utf-8")
    assert setup_digest(with_learned) == before
    assert setup_image_name(with_learned) == image_before


def test_the_setup_image_leaves_dropped_hermes_state_out(tmp_path: Path) -> None:
    base = _setup(tmp_path / "base")
    image_before = setup_image_name(base)
    dropped = _setup(
        tmp_path / "state",
        **{
            "hermes-1.1.2/skills/.usage.json": json.dumps(
                {"agent-made": {"created_by": "agent"}}
            ),
            "hermes-1.1.2/skills/agent-made/SKILL.md": SKILL.format(name="agent-made"),
            "hermes-1.1.2/memories/MEMORY.md": "remember\n",
            "hermes-1.1.2/sessions/s1.jsonl": "{}\n",
            "hermes-1.1.2/cron/jobs.json": "{}\n",
            "hermes-1.1.2/pending_messages/msg.txt": "hi\n",
            "hermes-1.1.2/state.db": "state\n",
            "hermes-1.1.2/kanban.db": "kanban\n",
            "hermes-1.1.2/projects.db": "projects\n",
            "hermes-1.1.2/supermemory.json": "{}\n",
            "hermes-1.1.2/hindsight/config.json": "{}\n",
            "hermes-1.1.2/skins/default.json": "{}\n",
            "hermes-1.1.2/logs/agent.log": "log\n",
            "hermes-1.1.2/response_store.db": "responses\n",
            "hermes-1.1.2/runs_idempotency.db": "runs\n",
            "hermes-1.1.2/cache/blob.bin": "cache\n",
        },
    )
    # Dropped state is not baked, so two Hermes setups differing only in it are
    # the same setup and share one image.
    assert setup_digest(dropped) == setup_digest(base)
    assert setup_image_name(dropped) == image_before

    to = tmp_path / "copy"
    copy_setup(dropped, to, folder="setup")
    copied = {p.relative_to(to).as_posix() for p in to.rglob("*") if p.is_file()}
    assert "install.sh" in copied
    assert {
        "setup/SOUL.md",
        "setup/config.yaml",
        "setup/skills/node-tests/SKILL.md",
        "setup/skills/mine/SKILL.md",
        "setup/plugins/opening-rule/plugin.yaml",
        "setup/plugins/opening-rule/__init__.py",
    } <= copied
    for gone in (
        "memories",
        "sessions",
        "cron",
        "pending_messages",
        "state.db",
        "kanban.db",
        "projects.db",
        "supermemory.json",
        "hindsight",
        "skills/.usage.json",
        "skills/agent-made",
        "skins",
        "logs",
        "response_store.db",
        "runs_idempotency.db",
        "cache",
        ".env",
    ):
        assert not [name for name in copied if gone in name], gone

    rels = {rel for rel, _path in setup_files(dropped.folder, harness="hermes")}
    assert not any(
        gone in rel
        for rel in rels
        for gone in (
            "memories/",
            "sessions/",
            "cron/",
            "pending_messages/",
            "state.db",
            "kanban.db",
            "projects.db",
            "supermemory.json",
            "hindsight/",
            "skills/.usage.json",
            "skills/agent-made/",
        )
    )
    # A harness with no dropped-state entry (opencode/Pi) gets its whole folder.
    full = {rel for rel, _path in setup_files(dropped.folder)}
    assert "memories/MEMORY.md" in full
    assert "state.db" in full
    assert "skills/agent-made/SKILL.md" in full


def test_the_keyless_provider_files_come_along_in_setup_and_image(
    tmp_path: Path,
) -> None:
    base = _setup(tmp_path / "base")
    image_before = setup_image_name(base)
    providers = _setup(
        tmp_path / "providers",
        **{
            "hermes-1.1.2/mem0.json": json.dumps(
                {"host": "https://old.example", "user_id": "hermes-user"}
            ),
            "hermes-1.1.2/honcho.json": json.dumps(
                {"hosts": {"hermes": {"workspace": "old"}}}
            ),
        },
    )
    # The person's keyless provider files are part of the run's setup: they
    # change the digest and the setup image.
    assert setup_digest(providers) != setup_digest(base)
    assert setup_image_name(providers) != image_before

    rels = {rel for rel, _path in setup_files(providers.folder, harness="hermes")}
    assert "mem0.json" in rels
    assert "honcho.json" in rels

    to = tmp_path / "copy"
    copy_setup(providers, to, folder="setup")
    copied = {p.relative_to(to).as_posix() for p in to.rglob("*") if p.is_file()}
    assert {"setup/mem0.json", "setup/honcho.json"} <= copied


def test_a_skill_copied_in_without_usage_json_is_theirs_and_counts(
    tmp_path: Path,
) -> None:
    base = _setup(tmp_path / "base")
    before = setup_digest(base)
    # The person's own skill folder copied in with no .usage.json: it counts.
    copied = _setup(
        tmp_path / "copied",
        **{"hermes-1.1.2/skills/copied/SKILL.md": SKILL.format(name="copied")},
    )
    assert setup_digest(copied) != before
    # The usage ledger is runtime state: marking that skill as a person's own
    # does not change the setup, and neither does its usage counters moving.
    marked = _setup(
        tmp_path / "marked",
        **{
            "hermes-1.1.2/skills/copied/SKILL.md": SKILL.format(name="copied"),
            "hermes-1.1.2/skills/.usage.json": json.dumps(
                {"copied": {"created_by": "user", "uses": 1}}
            ),
        },
    )
    assert setup_digest(marked) == setup_digest(copied)
    mine = copied.folder / "skills/copied/SKILL.md"
    mine.write_text(mine.read_text() + "changed\n", encoding="utf-8")
    assert setup_digest(copied) != setup_digest(marked)


# ── try_every_part_hermes ───────────────────────────────────────────────────


class FakeModel:
    base_url = "http://localhost:9/v1"

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def __enter__(self) -> FakeModel:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass


class FakeBox:
    configs: list[Any] = []

    def __init__(self, config: Any) -> None:
        self.config = config
        FakeBox.configs.append(config)

    def __enter__(self) -> FakeBox:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def start_serve(self) -> None:
        pass

    def exec_argv(self, inner: list[str]) -> list[str]:
        return ["docker", "exec", "fake", *inner]


def _lead_request(
    *,
    soul: bool = True,
    skill: str | None = "node-tests",
    plugin_tool: str | None = "opening_rule",
) -> str:
    request: dict[str, Any] = {
        "model": "lead",
        "messages": [
            {"role": "system", "content": SOUL if soul else "You are Hermes."},
            {
                "role": "user",
                "content": f"Say ready. {skill or ''}",
            },
        ],
        "tools": [],
    }
    if plugin_tool:
        request["tools"].append({"type": "function", "function": {"name": plugin_tool}})
    return json.dumps(request)


def _tool_calls_from_sse(body: bytes) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for line in body.decode().splitlines():
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        piece = json.loads(line[6:])
        for choice in piece.get("choices") or []:
            for call in (choice.get("delta") or {}).get("tool_calls") or []:
                calls.append(call)
    return calls


def _drive_hermes_check(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    lead_request: str,
    spawn_helper: bool = True,
    mcp_servers: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    FakeBox.configs = []
    model = FakeModel()
    seen: dict[str, Any] = {"module": None, "handoff_calls": [], "sends": []}

    class FakeRpc:
        def __init__(self, transport, **kwargs: Any) -> None:
            self.transport = transport
            self.window = kwargs.get("window")
            self.toolsets = kwargs.get("toolsets")
            seen["toolsets"] = self.toolsets
            self._session_id: str | None = None
            self._opened = False
            self.info = {"mcp_servers": mcp_servers or []}

        def open(self, title: str) -> str:
            self._session_id, self._opened = "ses-1", True
            return "ses-1"

        def send(self, session: str, text: str) -> None:
            seen["sends"].append(text)
            if text == "Say ready.":
                # Hermes sends the config's model names verbatim on the wire:
                # the cards' bare ``model`` ids, not their ``provider/model`` keys.
                model.asked.append(("lead", lead_request))
                return
            answer = seen["module"]._answer
            body, kind = answer("lead", streamed=True)
            assert kind == "text/event-stream"
            calls = _tool_calls_from_sse(body)
            assert calls and calls[0]["function"]["name"] == "delegate_task"
            seen["handoff_calls"].append(json.loads(calls[0]["function"]["arguments"]))
            if spawn_helper:
                model.asked.append(
                    (
                        "helper-0",
                        json.dumps({"model": "helper-0", "messages": []}),
                    )
                )

        def request(self, command: str, **fields: Any) -> dict[str, Any]:
            if command == "session.info":
                return self.info
            return {}

        def close(self) -> None:
            pass

    from harness import pretend_model as pretend_model_module

    seen["module"] = pretend_model_module
    monkeypatch.setattr(setup_check, "PretendModel", lambda: model)
    monkeypatch.setattr(docker_worker, "DockerCell", FakeBox)
    monkeypatch.setattr(hermes_client, "HermesRpcClient", FakeRpc)
    monkeypatch.setattr(setup_check, "_PARTS_S", 0.05)
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    setup = _setup(tmp_path)
    lines, arrived = try_every_part_hermes(setup, "image")
    assert "HELPERS_MODEL" not in os.environ
    return lines, arrived, seen


def test_hermes_check_proves_every_part_arrived(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines, arrived, seen = _drive_hermes_check(
        monkeypatch,
        tmp_path,
        lead_request=_lead_request(skill="node-tests mine"),
        mcp_servers=[{"name": "codegraph", "status": "connected", "tools": 4}],
    )
    assert lines == []
    assert "the rules in SOUL.md" in arrived
    assert "skill `node-tests`" in arrived
    assert "plugin `opening-rule`" in arrived
    assert "helper `helpers`" in arrived
    assert "`codegraph` with 4 tools" in arrived
    # The hand-off was Hermes's delegate_task on HELPERS_MODEL.
    assert seen["handoff_calls"] == [
        {"tasks": [{"goal": "Say ready.", "context": "You are a helper. Say ready."}]}
    ]
    [config] = FakeBox.configs
    assert config.harness == "hermes"
    assert config.has_setup is True
    assert config.hermes_helpers_model == "helper-0"
    # Hermes sends the config's model names verbatim on the wire: they are the
    # cards' bare ``model`` ids, not the ``provider/model`` strings.
    assert "default: lead" in config.hermes_config_yaml
    assert "model: helper-0" in config.hermes_config_yaml
    assert "max_concurrent_children: 1" in config.hermes_config_yaml
    # The enabled plugin's toolset is in the session.create allowlist.
    assert list(seen["toolsets"]) == list(DEFAULT_TOOLSETS) + ["opening-rule"]


def test_hermes_check_sees_a_plugin_tool_deferred_behind_tool_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request = json.loads(_lead_request(skill="node-tests mine", plugin_tool=None))
    request["tools"].append(
        {
            "type": "function",
            "function": {
                "name": "tool_search",
                "description": (
                    "Search deferred tools.\n"
                    "- opening_rule: Tells the backgammon rule for the opening roll.\n"
                ),
            },
        }
    )
    lines, arrived, _seen = _drive_hermes_check(
        monkeypatch,
        tmp_path,
        lead_request=json.dumps(request),
        mcp_servers=[{"name": "codegraph", "status": "connected", "tools": 4}],
    )
    assert lines == []
    assert "plugin `opening-rule`" in arrived


def test_hermes_check_names_what_never_arrives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines, arrived, _seen = _drive_hermes_check(
        monkeypatch,
        tmp_path,
        lead_request=_lead_request(soul=False, skill=None, plugin_tool=None),
        spawn_helper=False,
        mcp_servers=[{"name": "dead", "status": "failed", "error": "nope"}],
    )
    assert arrived == []
    joined = "\n".join(lines)
    assert "the rule in SOUL.md never reaches the model" in lines
    assert "the skill `node-tests` never reaches the model" in lines
    assert "the plugin `opening-rule` never reaches the model" in lines
    assert "helper `helpers` never reached its model" in lines
    assert "its tool `dead` doesn't start: nope" in joined


# ── helpers that read the Hermes config / request ───────────────────────────


def test_hermes_plugin_tools_come_from_manifest_and_code(tmp_path: Path) -> None:
    setup = _setup(tmp_path)
    assert setup_check._hermes_plugins(setup) == {"opening-rule": ["opening_rule"]}
    assert setup_check._hermes_tool_names(
        _lead_request(plugin_tool="opening_rule")
    ) == {"opening_rule"}


def test_hermes_mcp_arrival_reads_connected_servers() -> None:
    info = {
        "mcp_servers": [
            {"name": "codegraph", "status": "connected", "tools": 4},
            {"name": "counted", "status": "connected", "tools_count": 2},
            {"name": "dead", "status": "failed", "error": "x"},
            {"name": "off", "status": "disabled", "disabled": True, "tools": 0},
        ]
    }
    assert setup_check._hermes_mcp_arrivals(info) == [
        "`codegraph` with 4 tools",
        "`counted` with 2 tools",
    ]

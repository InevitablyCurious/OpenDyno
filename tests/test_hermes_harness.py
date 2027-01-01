"""Unit tests for the Hermes harness adapter, config text and staging plan.

No docker, no gateway, no real model: ``hermes_config_yaml`` is checked by a
small dependency-free YAML-subset parser (PyYAML is not in the project's
``uv.lock``/``.venv``), the staging plan is a pure function over paths, and
``HermesHarness`` runs against a stub RPC.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge.bootstrap import BootstrapMixin, hermes_resume_plan
from harness.adapters.hermes_client import HermesClient
from harness.adapters.hermes_harness import (
    _PROVIDER_KEY_PLACEHOLDER,
    HERMES_DEFAULT_PUSH_PORT,
    HERMES_DEFAULT_WINDOW,
    HERMES_HELPERS_MODEL_ENV,
    HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT,
    HERMES_OVERRIDES,
    HERMES_PUSH_EVENTS,
    PROVEN_IDENTIFIER_PROVIDERS,
    HermesHarness,
    clean_person_config,
    enabled_plugin_toolsets,
    hermes_config_yaml,
    hermes_lead_base_url,
    hermes_provider_identifier_writes,
    hermes_setup_path_kept,
    hermes_staging_plan,
    learned_skills_from_usage,
    merge_hermes_config,
    person_max_concurrent_children,
    person_memory_provider,
    resolve_hermes_max_children,
)
from harness.harness_contract import (
    HELPER_KIND_LEAD_WAITS,
    SELF_NEVER,
    HarnessClient,
)
from harness.harness_versions import HERMES_VERSION
from harness.model_card import use_cards
from tests._model_card import make_card

READY_VERSION = "Hermes Agent v1.1.2 (2026.9.24) · stable · local d8778557d325"


# ── tiny YAML-subset loader (maps, ``- key: value`` lists, flow lists) ──────


def _parse_scalar(text: str) -> Any:
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [] if not inner else [_parse_scalar(part) for part in inner.split(",")]
    if text.startswith('"') and text.endswith('"'):
        return json.loads(text)
    if text == "true":
        return True
    if text == "false":
        return False
    if text in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _load_yaml_subset(text: str) -> dict:
    """Parse the simple block YAML ``hermes_config_yaml`` emits."""
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append((len(raw) - len(raw.lstrip(" ")), stripped))

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        if lines[index][1].startswith("- "):
            items: list[dict] = []
            while index < len(lines):
                cur_indent, content = lines[index]
                if cur_indent < indent:
                    break
                assert cur_indent == indent and content.startswith("- "), content
                key, _, value = content[2:].partition(":")
                item: dict[str, Any] = {key.strip(): _parse_scalar(value)}
                index += 1
                while index < len(lines) and lines[index][0] > indent:
                    k, _, v = lines[index][1].partition(":")
                    item[k.strip()] = _parse_scalar(v)
                    index += 1
                items.append(item)
            return items, index
        mapping: dict[str, Any] = {}
        while index < len(lines):
            cur_indent, content = lines[index]
            if cur_indent < indent:
                break
            assert cur_indent == indent, f"unexpected indent: {content!r}"
            key, sep, value = content.partition(":")
            assert sep, f"expected key: value, got {content!r}"
            index += 1
            if value.strip():
                mapping[key.strip()] = _parse_scalar(value)
            else:
                child, index = parse_block(index, lines[index][0])
                mapping[key.strip()] = child
        return mapping, index

    parsed, index = parse_block(0, lines[0][0])
    assert isinstance(parsed, dict) and index == len(lines)
    return parsed


# ── config text ─────────────────────────────────────────────────────────────


def test_config_yaml_round_trips_to_the_decided_config() -> None:
    text = hermes_config_yaml(
        base_url="http://127.0.0.1:4546/v1",
        lead_model="lead-model",
        helpers_model="helpers-model",
        max_concurrent_children=3,
    )
    config = _load_yaml_subset(text)

    assert config["providers"] == {
        "opendyno": {
            "base_url": "http://127.0.0.1:4546/v1",
            "api_key": "none",
            "api_mode": "chat_completions",
        }
    }
    assert config["model"] == {
        "provider": "opendyno",
        "default": "lead-model",
        "context_length": HERMES_DEFAULT_WINDOW,
    }
    assert config["delegation"] == {
        "provider": "opendyno",
        "model": "helpers-model",
        "gateway_mode": "inline",
        "max_concurrent_children": 3,
        "max_spawn_depth": 1,
    }
    assert config["auth"]["adopt_external_logins"] is False
    assert config["auxiliary"]["background_review"]["enabled"] is True
    assert config["auxiliary"]["title_generation"]["enabled"] is False
    assert config["memory"] == {
        "memory_enabled": True,
        "user_profile_enabled": False,
    }
    assert config["compression"] == {
        "enabled": False,
        "prepare_ahead": False,
        "idle_compact_after_seconds": 0,
        "proactive_prune_tokens": 0,
    }
    assert config["updates"] == {"check": False}
    assert config["plugins"] == {"auto_apply": False}
    assert config["telemetry"] == {"shared_metrics": {"enabled": False, "send": False}}
    assert config["openrouter"] == {"response_cache": False}
    assert config["agent"] == {"offline_wait_minutes": 0, "auto_recovery_cycles": 0}
    outbound = config["hooks"]["outbound"]
    assert len(outbound) == 1
    assert outbound[0]["name"] == "opendyno"
    assert outbound[0]["url"] == f"http://127.0.0.1:{HERMES_DEFAULT_PUSH_PORT}/hermes"
    assert outbound[0]["events"] == list(HERMES_PUSH_EVENTS)
    assert outbound[0]["events"] == [
        "subagent_start",
        "subagent_stop",
        "post_api_request",
        "post_compaction",
        "on_session_end",
        "post_auxiliary_call",
    ]
    # No test-only key, no real key: the placeholder is the only api_key.
    assert "api_max_retries" not in text
    assert "api_max_retries" not in config["agent"]
    assert "api_key" in text
    assert text.count("api_key") == 1
    assert "api_key: none" in text


def test_config_yaml_takes_a_custom_push_port_context_and_quotes_models() -> None:
    text = hermes_config_yaml(
        base_url="http://meter:4546/v1",
        lead_model="local/lead v1",
        helpers_model='helper "tiny"',
        max_concurrent_children=HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT,
        push_port=5454,
        context_length=131072,
    )
    config = _load_yaml_subset(text)
    assert config["providers"]["opendyno"]["base_url"] == "http://meter:4546/v1"
    assert config["model"]["default"] == "local/lead v1"
    assert config["delegation"]["model"] == 'helper "tiny"'
    assert config["delegation"]["max_concurrent_children"] == 10
    assert config["model"]["context_length"] == 131072
    assert config["hooks"]["outbound"][0]["url"] == "http://127.0.0.1:5454/hermes"


def test_config_yaml_omits_max_concurrent_children_when_helpers_are_off() -> None:
    text = hermes_config_yaml(
        base_url="http://sidecar:4000/v1",
        lead_model="lead-model",
        helpers_model="helpers-model",
        max_concurrent_children=None,
    )
    config = _load_yaml_subset(text)
    assert "max_concurrent_children" not in config["delegation"]
    assert config["delegation"]["gateway_mode"] == "inline"
    assert config["delegation"]["max_spawn_depth"] == 1


def test_config_yaml_routes_helpers_to_their_own_provider() -> None:
    text = hermes_config_yaml(
        base_url="http://sidecar:4545/v1",
        lead_model="big",
        helpers_model="small",
        max_concurrent_children=10,
        helpers_provider="box",
        helpers_base_url="http://sidecar:4546/v1",
    )
    config = _load_yaml_subset(text)

    assert config["providers"] == {
        "opendyno": {
            "base_url": "http://sidecar:4545/v1",
            "api_key": "none",
            "api_mode": "chat_completions",
        },
        "box": {
            "base_url": "http://sidecar:4546/v1",
            "api_key": "none",
            "api_mode": "chat_completions",
        },
    }
    assert config["model"] == {
        "provider": "opendyno",
        "default": "big",
        "context_length": HERMES_DEFAULT_WINDOW,
    }
    assert config["delegation"]["provider"] == "box"
    assert config["delegation"]["model"] == "small"
    assert config["model_overrides"]["custom"] == {
        "_default": {"supports_reasoning": False},
        "big": {"supports_reasoning": False},
    }
    assert config["model_overrides"]["box"] == {
        "_default": {"supports_reasoning": False},
        "small": {"supports_reasoning": False},
    }
    # The placeholder key is the only api_key; the real key never appears.
    assert text.count("api_key") == 2
    assert "api_key: none" in text


def test_config_yaml_without_helpers_provider_keeps_single_provider_shape() -> None:
    text = hermes_config_yaml(
        base_url="http://sidecar:4545/v1",
        lead_model="big",
        helpers_model="small",
        max_concurrent_children=10,
    )
    config = _load_yaml_subset(text)
    assert config["providers"] == {
        "opendyno": {
            "base_url": "http://sidecar:4545/v1",
            "api_key": "none",
            "api_mode": "chat_completions",
        }
    }
    assert config["delegation"]["provider"] == "opendyno"
    assert config["delegation"]["model"] == "small"
    assert config["model_overrides"] == {
        "custom": {
            "_default": {"supports_reasoning": False},
            "big": {"supports_reasoning": False},
        }
    }
    assert text.count("api_key") == 1


def test_config_yaml_helpers_provider_opendyno_adds_no_second_provider() -> None:
    text = hermes_config_yaml(
        base_url="http://sidecar:4545/v1",
        lead_model="big",
        helpers_model="small",
        max_concurrent_children=10,
        helpers_provider="opendyno",
        helpers_base_url="http://sidecar:4546/v1",
    )
    config = _load_yaml_subset(text)
    assert list(config["providers"]) == ["opendyno"]
    assert config["delegation"]["provider"] == "opendyno"
    assert list(config["model_overrides"]) == ["custom"]


# ── helpers at once (decision 4) ────────────────────────────────────────────


def test_resolve_max_children_off_is_none() -> None:
    assert resolve_hermes_max_children(None, person_max=3) is None


def test_resolve_max_children_uses_the_start_number() -> None:
    assert resolve_hermes_max_children(4, person_max=3) == 4
    assert resolve_hermes_max_children(8, person_max=None) == 8


def test_resolve_max_children_unlimited_uses_the_person_number() -> None:
    assert resolve_hermes_max_children("unlimited", person_max=3) == 3
    assert resolve_hermes_max_children("unlimited", person_max=25) == 25


def test_resolve_max_children_unlimited_without_a_person_number_is_10() -> None:
    assert resolve_hermes_max_children("unlimited", person_max=None) == 10


@pytest.mark.parametrize("person_max", [0, -2, True, False, 2.5, "3"])
def test_resolve_max_children_unlimited_bad_person_number_is_10(person_max) -> None:
    assert resolve_hermes_max_children("unlimited", person_max=person_max) == 10


@pytest.mark.parametrize("helpers", [0, 9, -1, True, "3", "nope"])
def test_resolve_max_children_refuses_a_bad_helpers_setting(helpers) -> None:
    with pytest.raises(ValueError):
        resolve_hermes_max_children(helpers, person_max=None)


def test_person_max_children_reads_delegation_from_yaml() -> None:
    text = (
        "mcp_servers:\n"
        "  codegraph:\n"
        "    command: sh\n"
        "delegation:\n"
        "  max_concurrent_children: 3  # the person's own number\n"
        "  max_spawn_depth: 2\n"
    )
    assert person_max_concurrent_children(text) == 3


def test_person_max_children_ignores_nested_and_other_blocks() -> None:
    text = (
        "delegation:\n"
        "  nested:\n"
        "    max_concurrent_children: 99\n"
        "  gateway_mode: inline\n"
        "other:\n"
        "  max_concurrent_children: 7\n"
    )
    assert person_max_concurrent_children(text) is None


def test_person_max_children_flow_mapping_and_bad_values() -> None:
    assert (
        person_max_concurrent_children(
            "delegation: {gateway_mode: inline, max_concurrent_children: 6}\n"
        )
        == 6
    )
    assert (
        person_max_concurrent_children("delegation:\n  max_concurrent_children: 0\n")
        is None
    )
    assert (
        person_max_concurrent_children("delegation:\n  max_concurrent_children: -1\n")
        is None
    )
    assert (
        person_max_concurrent_children("delegation:\n  max_concurrent_children: '3'\n")
        is None
    )
    assert (
        person_max_concurrent_children(
            "delegation:\n  max_concurrent_children: three\n"
        )
        is None
    )
    assert person_max_concurrent_children("model:\n  default: x\n") is None
    assert person_max_concurrent_children(None) is None


def test_person_memory_provider_reads_block_and_flow_memory() -> None:
    assert person_memory_provider("memory:\n  provider: mem0\n") == "mem0"
    assert (
        person_memory_provider(
            "model:\n  default: x\nmemory:\n  provider: honcho  # shared memory\n"
            "  memory_enabled: true\n"
        )
        == "honcho"
    )
    assert person_memory_provider(
        "memory: {memory_enabled: true, provider: mem0}\n"
    ) == ("mem0")
    assert person_memory_provider("memory:\n  provider: 'hindsight'\n") == "hindsight"
    # Absent / no provider / unparseable / not a string.
    assert person_memory_provider("memory:\n  memory_enabled: true\n") is None
    assert person_memory_provider("model:\n  provider: opendyno\n") is None
    assert person_memory_provider("memory: {provider\n") is None
    assert person_memory_provider("") is None
    assert person_memory_provider(None) is None


def test_hermes_provider_identifier_writes_only_proven_providers() -> None:
    assert PROVEN_IDENTIFIER_PROVIDERS == frozenset(("mem0", "honcho"))
    assert _PROVIDER_KEY_PLACEHOLDER == "not-in-this-container"
    mem0 = hermes_provider_identifier_writes("memory:\n  provider: mem0\n")
    assert mem0 and all(isinstance(line, str) for line in mem0)
    mem0_text = "\n".join(mem0)
    assert "mem0.json" in mem0_text
    assert "user_id" in mem0_text
    assert "UPSTREAM" in mem0_text
    assert "OPENDYNO_RUN" in mem0_text
    assert "HERMES_HOME" in mem0_text
    assert _PROVIDER_KEY_PLACEHOLDER in mem0_text
    # The write runs with the install venv's python (the Hermes 1.1.2 image has
    # no `python3` on PATH), resolved like the route re-point does, and warns on
    # stderr instead of exiting when no venv resolves (the launch's marker is
    # `echo 0`).
    assert '"$venv/bin/python"' in mem0_text
    assert "/opt/bench/hermes/.hermes/installs" in mem0_text
    assert "python3" not in mem0_text
    assert "no python venv" in mem0_text
    assert "exit" not in mem0_text
    honcho = hermes_provider_identifier_writes("memory:\n  provider: honcho\n")
    honcho_text = "\n".join(honcho)
    assert "honcho.json" in honcho_text
    assert "baseUrl" in honcho_text
    assert "apiKey" in honcho_text
    assert "workspace" in honcho_text
    assert "UPSTREAM" in honcho_text
    assert "OPENDYNO_RUN" in honcho_text
    assert _PROVIDER_KEY_PLACEHOLDER in honcho_text
    assert '"$venv/bin/python"' in honcho_text
    assert "python3" not in honcho_text
    assert "no python venv" in honcho_text
    assert "exit" not in honcho_text
    for config in (
        "memory:\n  provider: hindsight\n",
        "memory:\n  provider: supermemory\n",
        "memory:\n  provider: openviking\n",
        "memory:\n  provider: holographic\n",
        "memory:\n  memory_enabled: true\n",
        None,
    ):
        assert hermes_provider_identifier_writes(config) == []


def test_hermes_lead_base_url_picks_the_generated_opendyno_provider() -> None:
    config = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=4,
        push_port=HERMES_DEFAULT_PUSH_PORT,
        context_length=262144,
    )
    assert hermes_lead_base_url(config) == "http://bench-egress-x:4545/v1"
    # A person's own provider block (which the merge places BEFORE opendyno)
    # must not shadow the generated lead URL.
    merged = merge_hermes_config(
        "providers:\n  openrouter:\n    api_key: sk-or-1234567890\n"
        "    base_url: https://openrouter.ai/api/v1\n",
        config,
    )
    assert hermes_lead_base_url(merged) == "http://bench-egress-x:4545/v1"
    assert hermes_lead_base_url(None) is None
    assert hermes_lead_base_url("model:\n  default: x\n") is None


def test_overrides_list_the_decided_settings() -> None:
    assert isinstance(HERMES_OVERRIDES, tuple)
    assert len(HERMES_OVERRIDES) >= 12
    for entry in HERMES_OVERRIDES:
        assert len(entry) == 3
        assert all(isinstance(part, str) and part for part in entry)
    settings = {setting for setting, _, _ in HERMES_OVERRIDES}
    assert {
        "auth.adopt_external_logins",
        "auxiliary.background_review.enabled",
        "auxiliary.title_generation.enabled",
        "compression.enabled",
        "agent.offline_wait_minutes",
        "agent.auto_recovery_cycles",
        "updates.check",
        "plugins.auto_apply",
        "telemetry.shared_metrics.enabled",
        "openrouter.response_cache",
        "delegation.max_spawn_depth",
        "delegation.gateway_mode",
    } <= settings
    assert HERMES_HELPERS_MODEL_ENV == "HELPERS_MODEL"


# ── staging plan ────────────────────────────────────────────────────────────


def test_staging_plan_keeps_person_and_drops_state_and_learned_skills() -> None:
    setup = [
        "config.yaml",
        "SOUL.md",
        "mem0.json",
        "honcho.json",
        "supermemory.json",
        "hindsight/config.json",
        "skills/mine/SKILL.md",
        "skills/mine/.usage.json",
        "skills/agent-made/SKILL.md",
        "skills/agent-made/.usage.json",
        "memories/MEMORY.md",
        "state.db",
        ".env",
        "plugins/x/index.ts",
        "hooks/y.mjs",
        "skins/default.json",
        "logs/agent.log",
        "response_store.db",
        "runs_idempotency.db",
        "cache/blob.bin",
        "notes.txt",
    ]
    keep, drop = hermes_staging_plan(setup, learned_skills={"agent-made"})

    assert keep == sorted(
        [
            "config.yaml",
            "SOUL.md",
            "mem0.json",
            "honcho.json",
            "skills/mine/SKILL.md",
            "skills/mine/.usage.json",
            "plugins/x/index.ts",
            "hooks/y.mjs",
        ]
    )
    assert "skills/agent-made (learned skill stays home)" in drop
    for not_allowed in (
        "supermemory.json",
        "hindsight/config.json",
        ".env",
        "memories/MEMORY.md",
        "state.db",
        "skins/default.json",
        "logs/agent.log",
        "response_store.db",
        "runs_idempotency.db",
        "cache/blob.bin",
        "notes.txt",
    ):
        assert not_allowed in drop
    assert not any(path.startswith("skills/agent-made/") for path in keep)
    # The keyless provider files come along; the unproven providers' files and
    # any .env stay home.
    assert hermes_setup_path_kept("mem0.json", set())
    assert hermes_setup_path_kept("honcho.json", set())
    assert not hermes_setup_path_kept("supermemory.json", set())
    assert not hermes_setup_path_kept("hindsight/config.json", set())
    assert not hermes_setup_path_kept(".env", set())


def test_staging_plan_is_an_allowlist_of_only_soul_config_skills_plugins_hooks() -> (
    None
):
    setup = [
        "SOUL.md",
        "config.yaml",
        "mem0.json",
        "honcho.json",
        "skills/mine/SKILL.md",
        "plugins/p/i.ts",
        "hooks/h.mjs",
        # Unlisted files and directories never come along.
        "AGENTS.md",
        "README.md",
        "supermemory.json",
        "hindsight/config.json",
        "skins/default.json",
        "logs/agent.log",
        "response_store.db",
        "runs_idempotency.db",
        "cache/x.bin",
        "backup.zip",
        ".env.local",
    ]
    keep, drop = hermes_staging_plan(setup)
    assert keep == sorted(
        [
            "SOUL.md",
            "config.yaml",
            "mem0.json",
            "honcho.json",
            "skills/mine/SKILL.md",
            "plugins/p/i.ts",
            "hooks/h.mjs",
        ]
    )
    assert set(drop) == {
        "AGENTS.md",
        "README.md",
        "supermemory.json",
        "hindsight/config.json",
        "skins/default.json",
        "logs/agent.log",
        "response_store.db",
        "runs_idempotency.db",
        "cache/x.bin",
        "backup.zip",
        ".env.local",
    }


def test_staging_plan_drops_sessions_cron_databases_and_any_env() -> None:
    setup = [
        "sessions/s1.jsonl",
        "cron/jobs.json",
        "kanban.db",
        "projects.db",
        "pending_messages/msg.txt",
        "plugins/key/.env.local",
        "skills/other/SKILL.md",
    ]
    keep, drop = hermes_staging_plan(setup)
    assert keep == ["skills/other/SKILL.md"]
    assert set(drop) == {
        "sessions/s1.jsonl",
        "cron/jobs.json",
        "kanban.db",
        "projects.db",
        "pending_messages/msg.txt",
        "plugins/key/.env.local",
    }


def test_staging_plan_is_deterministic_regardless_of_input_order() -> None:
    first = ["memories/MEMORY.md", "SOUL.md", "skills/a/x", "plugins/p/i.ts"]
    second = list(reversed(first))
    assert hermes_staging_plan(first) == hermes_staging_plan(second)


def test_staging_plan_normalises_dot_slash_and_leading_slash() -> None:
    keep, drop = hermes_staging_plan(["./SOUL.md", "/memories/MEMORY.md"])
    assert keep == ["SOUL.md"]
    assert drop == ["memories/MEMORY.md"]


# ── learned-skill markers + config cleaning / merge ─────────────────────────


def test_learned_skills_from_usage_reads_agent_and_learn_markers() -> None:
    usage = json.dumps(
        {
            "by-review": {"created_by": "agent"},
            "in-turn": {"created_by": "learn"},
            "mine": {"created_by": "user"},
            "unknown": {},
        }
    )
    assert learned_skills_from_usage(usage) == {"by-review", "in-turn"}
    assert learned_skills_from_usage("") == set()
    assert learned_skills_from_usage("not json") == set()
    assert learned_skills_from_usage("[]") == set()


def test_clean_person_config_drops_keys_and_logins_but_keeps_the_rest() -> None:
    person = """\
mcp_servers:
  codegraph:
    command: sh
    env:
      API_KEY: sk-1234567890abcdefghij
      PATH: /usr/bin
plugins:
  enabled: [opening-rule]
providers:
  openrouter:
    api_key: sk-or-1234567890abcdefghij
    base_url: https://openrouter.ai/api/v1
auth:
  adopt_external_logins: true
  token: abc
hooks:
  my_hook:
    url: https://user:pass@example.com/hook
    events: [post_api_request]
"""
    cleaned = clean_person_config(person)
    assert "sk-or-" not in cleaned
    assert "sk-1234567890" not in cleaned
    assert "API_KEY" not in cleaned
    assert "adopt_external_logins" not in cleaned
    assert "token:" not in cleaned
    assert "user:pass@" not in cleaned
    assert "mcp_servers:" in cleaned
    assert "PATH: /usr/bin" in cleaned
    assert "enabled: [opening-rule]" in cleaned
    assert "base_url: https://openrouter.ai/api/v1" in cleaned
    assert "events: [post_api_request]" in cleaned


def test_clean_person_config_drops_unparseable_text_never_copies_it_raw() -> None:
    assert clean_person_config("this is: not [valid\n\tmapping") == ""
    assert clean_person_config(None) == ""
    assert clean_person_config("api_key: sk-1234567890abcdefghij\n") == ""


def test_merge_hermes_config_keeps_person_sections_and_overrides_win() -> None:
    person = """\
mcp_servers:
  codegraph:
    command: sh
    args: ["-c", "codegraph serve --mcp"]
skills:
  disabled: []
plugins:
  enabled: [opening-rule]
  auto_apply: true
providers:
  openrouter:
    api_key: sk-or-1234567890abcdefghij
    base_url: https://openrouter.ai/api/v1
delegation:
  gateway_mode: background
  oneshot_max_children: 3
hooks:
  outbound:
    - name: mine
      url: http://localhost:9999
  internal:
    enabled: true
"""
    overrides = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=4,
        push_port=HERMES_DEFAULT_PUSH_PORT,
        context_length=HERMES_DEFAULT_WINDOW,
    )
    merged = merge_hermes_config(person, overrides)

    assert "sk-or-" not in merged
    parsed = _load_yaml_subset(merged)
    # Person's own sections survive.
    assert parsed["mcp_servers"]["codegraph"]["command"] == "sh"
    assert parsed["skills"]["disabled"] == []
    assert parsed["plugins"]["enabled"] == ["opening-rule"]
    assert parsed["providers"]["openrouter"]["base_url"] == (
        "https://openrouter.ai/api/v1"
    )
    assert parsed["delegation"]["oneshot_max_children"] == 3
    assert parsed["hooks"]["internal"]["enabled"] is True
    # WO-HERMES overrides win on every key they set.
    assert parsed["plugins"]["auto_apply"] is False
    assert parsed["delegation"]["gateway_mode"] == "inline"
    assert parsed["delegation"]["max_concurrent_children"] == 4
    assert parsed["delegation"]["provider"] == "opendyno"
    assert parsed["providers"]["opendyno"]["base_url"] == (
        "http://bench-egress-x:4545/v1"
    )
    assert parsed["providers"]["opendyno"]["api_key"] == "none"
    outbound = parsed["hooks"]["outbound"]
    assert len(outbound) == 1
    assert outbound[0]["name"] == "opendyno"
    assert outbound[0]["url"] == (f"http://127.0.0.1:{HERMES_DEFAULT_PUSH_PORT}/hermes")
    assert outbound[0]["events"] == list(HERMES_PUSH_EVENTS)


def test_merge_hermes_config_handles_flow_mappings() -> None:
    person = """\
memory: {memory_enabled: false, extra_thing: 2}
plugins: {enabled: [opening-rule], api_key: sk-1234567890abcdefghij}
"""
    overrides = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=None,
    )
    merged = merge_hermes_config(person, overrides)
    parsed = _load_yaml_subset(merged)
    assert parsed["memory"]["memory_enabled"] is True
    assert parsed["memory"]["extra_thing"] == 2
    assert parsed["plugins"]["enabled"] == ["opening-rule"]
    assert parsed["plugins"]["auto_apply"] is False
    assert "sk-1234567890" not in merged


def test_merge_hermes_config_returns_overrides_when_person_config_is_empty() -> None:
    overrides = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=None,
    )
    assert merge_hermes_config("", overrides) == overrides
    assert merge_hermes_config(None, overrides) == overrides
    assert merge_hermes_config("not: [yaml\n\tbroken", overrides) == overrides


# ── enabled plugin toolsets ─────────────────────────────────────────────────


def test_enabled_plugin_toolsets_reads_plugins_enabled_flow_list() -> None:
    assert enabled_plugin_toolsets("plugins:\n  enabled: [opening-rule]\n") == (
        "opening-rule",
    )


def test_enabled_plugin_toolsets_reads_a_block_list_and_quotes() -> None:
    config_yaml = """\
plugins:
  auto_apply: false
  enabled:
    - opening-rule
    - 'other-plugin'
telemetry:
  shared_metrics:
    enabled: false
"""
    assert enabled_plugin_toolsets(config_yaml) == ("opening-rule", "other-plugin")


def test_enabled_plugin_toolsets_is_empty_when_absent() -> None:
    assert enabled_plugin_toolsets("") == ()
    assert enabled_plugin_toolsets("plugins:\n  auto_apply: false\n") == ()
    overrides = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=None,
    )
    assert enabled_plugin_toolsets(overrides) == ()


def test_enabled_plugin_toolsets_reads_the_merged_config() -> None:
    person = "plugins:\n  enabled: [opening-rule]\n"
    overrides = hermes_config_yaml(
        base_url="http://bench-egress-x:4545/v1",
        lead_model="cloud/big",
        helpers_model="cloud/big",
        max_concurrent_children=None,
    )
    merged = merge_hermes_config(person, overrides)
    assert enabled_plugin_toolsets(merged) == ("opening-rule",)


# ── adapter ─────────────────────────────────────────────────────────────────


class FakeRpc:
    """Just the probe surface the harness touches."""

    def __init__(
        self,
        *,
        version_text: str = READY_VERSION,
        window: int | None = 262144,
    ) -> None:
        self.window = window
        self._version_text = version_text
        self.version_calls = 0

    def version(self) -> str:
        self.version_calls += 1
        return self._version_text


class RecordingRpc:
    """A stub that records ``request`` commands."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def request(self, command: str, **fields: Any) -> dict:
        self.calls.append((command, fields))
        return {}


def test_statement_only_has_the_exact_decided_fields() -> None:
    harness = HermesHarness(None, version="1.1.2")
    stmt = harness.statement
    assert stmt.name == "hermes"
    assert stmt.version == "1.1.2"
    assert stmt.reports_size is True
    assert stmt.can_compact is True
    assert stmt.self_compaction == SELF_NEVER == "never"
    assert stmt.self_compacts_at is None
    assert stmt.helpers == "joined"
    assert stmt.helpers_at_once == HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT == 10
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "text"
    assert stmt.helper_kind == HELPER_KIND_LEAD_WAITS
    assert stmt.helper_levels == 1
    assert stmt.allowed_models is None
    assert stmt.session_export == "directory"
    assert stmt.screen == "none"
    assert stmt.stop_one_helper is True
    assert stmt.helper_admission == "gate"
    assert stmt.background_job_accounting is False
    assert stmt.event_stream is True
    assert stmt.usage_reporting == "reported"


def test_statement_allowed_models_are_lead_and_helpers_without_nones() -> None:
    both = HermesHarness(None, version="1.1.2", model="lead", helpers_model="helpers")
    assert both.statement.allowed_models == ("lead", "helpers")
    lead_only = HermesHarness(None, version="1.1.2", model="lead")
    assert lead_only.statement.allowed_models == ("lead",)
    helpers_only = HermesHarness(None, version="1.1.2", helpers_model="helpers")
    assert helpers_only.statement.allowed_models == ("helpers",)


def test_statement_helpers_at_once_reflects_the_resolved_cap_and_is_never_none() -> (
    None
):
    default = HermesHarness(None, version="1.1.2")
    assert default.statement.helpers_at_once == HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT
    resolved = HermesHarness(None, version="1.1.2", max_concurrent_children=3)
    assert resolved.statement.helpers_at_once == 3
    unlimited_without_person = HermesHarness(
        None, version="1.1.2", max_concurrent_children=None
    )
    assert (
        unlimited_without_person.statement.helpers_at_once
        == HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT
    )


def test_statement_reads_and_parses_the_running_version() -> None:
    rpc = FakeRpc()
    harness = HermesHarness(rpc)
    assert harness.statement.version == "1.1.2"
    assert rpc.version_calls == 1


def test_version_probe_and_window_probe_against_a_stub_rpc() -> None:
    rpc = FakeRpc()
    harness = HermesHarness(rpc)
    assert harness.version_probe() == "1.1.2"
    assert harness.window_probe() == 262144


def test_window_probe_falls_back_to_the_run_config_window() -> None:
    rpc = FakeRpc(window=None)
    assert HermesHarness(rpc, context_length=131072).window_probe() == 131072
    assert HermesHarness(None).window_probe() == HERMES_DEFAULT_WINDOW
    assert HermesHarness(FakeRpc()).window_probe() == 262144


def test_probes_return_none_on_failure() -> None:
    class BrokenRpc:
        def version(self) -> str:
            raise RuntimeError("hermes missing")

    assert HermesHarness(BrokenRpc()).version_probe() is None
    assert HermesHarness(None).version_probe() is None
    assert (
        HermesHarness(FakeRpc(version_text="no version here")).version_probe() is None
    )
    assert HermesHarness(None).window_probe() == HERMES_DEFAULT_WINDOW


def test_stop_helper_delegates_to_subagent_interrupt() -> None:
    rpc = RecordingRpc()
    harness = HermesHarness(rpc)
    harness.stop_helper("session-1", "helper-7")
    assert rpc.calls == [
        ("subagent.interrupt", {"session_id": "session-1", "subagent_id": "helper-7"})
    ]


def test_client_builds_lazily_and_statement_only_has_none() -> None:
    assert HermesHarness(None).client() is None
    assert HermesHarness(None).transcript("s1") == []
    assert HermesHarness(None).screen() == "none"
    assert HermesHarness(None).session_record_path() is None
    HermesHarness(None).close()

    rpc = FakeRpc()
    harness = HermesHarness(rpc)
    client = harness.client()
    assert isinstance(client, HermesClient)
    assert harness.client() is client


# ── Hermes session resume plan (saved HERMES_HOME + lead session id) ────────


def test_hermes_resume_plan_none_checkpoint_is_no_plan() -> None:
    assert hermes_resume_plan(None) == (None, None)
    assert hermes_resume_plan({}) == (None, None)
    assert hermes_resume_plan({"dir": ""}) == (None, None)


def test_hermes_resume_plan_reads_saved_home_and_lead_session_id(
    tmp_path: Path,
) -> None:
    source_cell = tmp_path / "cell"
    cp_dir = source_cell / "checkpoints" / "cp-12"
    cp_dir.mkdir(parents=True)
    restore_home = source_cell / "hermes-home"
    restore_home.mkdir()
    (restore_home / "state.db").write_text("", encoding="utf-8")
    (source_cell / "live-view.txt").write_text(
        "session_id=local-abc123\n"
        "attach_cmd=hermes attach local-abc123\n"
        "serve=http://127.0.0.1:4096\n",
        encoding="utf-8",
    )

    assert hermes_resume_plan({"dir": str(cp_dir)}) == (
        restore_home,
        "local-abc123",
    )


def test_hermes_resume_plan_without_state_db_is_no_plan(tmp_path: Path) -> None:
    source_cell = tmp_path / "cell"
    cp_dir = source_cell / "checkpoints" / "cp-12"
    cp_dir.mkdir(parents=True)
    (source_cell / "hermes-home").mkdir()
    (source_cell / "live-view.txt").write_text(
        "session_id=local-abc123\n", encoding="utf-8"
    )

    assert hermes_resume_plan({"dir": str(cp_dir)}) == (None, None)


def test_hermes_resume_plan_without_live_view_is_no_plan(tmp_path: Path) -> None:
    source_cell = tmp_path / "cell"
    cp_dir = source_cell / "checkpoints" / "cp-12"
    cp_dir.mkdir(parents=True)
    restore_home = source_cell / "hermes-home"
    restore_home.mkdir()
    (restore_home / "state.db").write_text("", encoding="utf-8")

    assert hermes_resume_plan({"dir": str(cp_dir)}) == (None, None)


def test_harness_client_protocol_exposes_resume_session() -> None:
    assert hasattr(HarnessClient, "resume_session")
    assert callable(HarnessClient.resume_session)
    assert hasattr(HermesClient, "resume_session")
    assert callable(HermesClient.resume_session)


def _hermes_cell(lead: Any, resume_checkpoint: Any) -> Any:
    class Cell(BootstrapMixin):
        variant = "a"
        model = lead.full_name
        max_output_tokens = None
        _helpers = None
        _setup = None
        _routes: tuple = ()
        _base_urls = None
        _harness_name = "hermes"
        serve_host_port = 8719
        serve_container_port = 4096
        resume_checkpoint = None

        def _progress(self, _message: str) -> None:
            pass

    cell = Cell()
    cell.resume_checkpoint = resume_checkpoint
    return cell


def test_resumed_hermes_cell_config_sets_restore_home_and_reopen_session(
    tmp_path: Path,
) -> None:
    lead = make_card()
    use_cards(lead)
    source_cell = tmp_path / "source" / "cell-0000"
    cp_dir = source_cell / "checkpoints" / "cp-12"
    cp_dir.mkdir(parents=True)
    restore_home = source_cell / "hermes-home"
    restore_home.mkdir()
    (restore_home / "state.db").write_text("", encoding="utf-8")
    (source_cell / "live-view.txt").write_text(
        "session_id=local-abc123\n", encoding="utf-8"
    )

    cell = _hermes_cell(lead, {"dir": str(cp_dir)})
    worktree = tmp_path / "new" / "worktree"
    worktree.mkdir(parents=True)
    config = cell._build_cell_config(worktree=worktree, container_name="c")

    assert config.harness == "hermes"
    assert config.hermes_restore_home == restore_home
    assert config.hermes_version == HERMES_VERSION
    assert cell._hermes_resume_session_id == "local-abc123"


def test_fresh_hermes_cell_config_leaves_restore_home_and_resume_session_unset(
    tmp_path: Path,
) -> None:
    lead = make_card()
    use_cards(lead)
    cell = _hermes_cell(lead, None)
    worktree = tmp_path / "new" / "worktree"
    worktree.mkdir(parents=True)
    config = cell._build_cell_config(worktree=worktree, container_name="c")

    assert config.harness == "hermes"
    assert config.hermes_restore_home is None
    assert cell._hermes_resume_session_id is None

"""The agent's settings for its model: one plain endpoint, whoever serves it."""

from __future__ import annotations

import json

import pytest

from harness.adapters.challenge import build_worker_opencode_config
from harness.model_card import ModelCardError, use_card, use_cards
from tests._model_card import TEST_MODEL, make_card


def _config(model: str, **over):
    return build_worker_opencode_config(
        model=model,
        reasoning_effort=over.pop("reasoning_effort", None),
        model_base_url="http://bench-egress-1:4545/v1",
        gates_dir="/nonexistent-gates",
        golden_dir="/nonexistent-golden",
        **over,
    )


def test_the_model_is_reached_through_the_sidecar_and_no_key_is_in_there() -> None:
    config = _config(TEST_MODEL)
    assert config["model"] == TEST_MODEL
    assert list(config["providers"]) == ["local-llm-proxy"]
    provider = config["providers"]["local-llm-proxy"]
    assert provider["settings"] == {
        "apiKey": "not-in-this-container",
        "baseURL": "http://bench-egress-1:4545/v1",
    }
    assert "openai-compatible" in provider["package"]
    [(model_id, block)] = provider["models"].items()
    assert model_id == "qwen3.6-35b-a3b-bench"
    assert block["limit"] == {"context": 262_144, "output": 32_768}
    assert block["capabilities"]["tools"] is True
    assert block["capabilities"]["reasoning"] == {"supported": True}
    assert "compatibility" not in block


def test_claude_is_told_to_mark_its_cache() -> None:
    """Without the mark nothing is read from the cache, and every call pays the full
    input price for the whole conversation (checked on opencode 2.7.0)."""
    for name in ("openrouter/anthropic/claude-sonnet-5.6", "myproxy/Claude-Opus"):
        use_card(make_card(name))
        provider, _, model = name.partition("/")
        block = _config(name)["providers"][provider]["models"][model]
        assert block["compatibility"] == {"cacheFormat": "anthropic"}


def test_a_model_name_is_passed_on_as_the_endpoint_spells_it() -> None:
    use_card(make_card("ollama/qwen3.6:35b"))
    assert (
        "qwen3.6:35b" in _config("ollama/qwen3.6:35b")["providers"]["ollama"]["models"]
    )


def test_the_key_itself_never_gets_into_the_settings(monkeypatch) -> None:
    monkeypatch.setenv("TEST_MODEL_KEY", "sk-the-real-one")
    monkeypatch.setenv("BENCH_MODEL_API_KEY", "sk-the-real-one")
    assert "sk-the-real-one" not in json.dumps(_config(TEST_MODEL))


def test_settings_for_another_model_than_the_runs_are_refused() -> None:
    with pytest.raises(ModelCardError, match="not for 'openrouter/a/b'"):
        _config("openrouter/a/b")


def test_every_agent_of_a_setup_gets_its_own_model_under_its_own_name() -> None:
    """One block for each provider with all its models: that is the name opencode writes
    into its records, and by it the tokens find their price."""
    lead = make_card("openrouter/anthropic/claude-sonnet-5.6")
    cheap = make_card("openrouter/deepseek/deepseek-v4")
    local = make_card("lm-studio/qwen3.6:35b")
    agents = {
        "doc-master": cheap.full_name,
        "impl/code-writer": local.full_name,
        "manager": lead.full_name,
    }
    use_cards(lead, [cheap, local], agents)
    config = _config(
        lead.full_name,
        base_urls={
            "openrouter": "http://s:4545/api/v1",
            "lm-studio": "http://s:4546/v1",
        },
        has_setup=True,
        reasoning_effort="high",
    )
    assert config["model"] == config["small_model"] == lead.full_name
    assert config["agents"] == {name: {"model": m} for name, m in agents.items()}
    assert {p: b["settings"]["baseURL"] for p, b in config["providers"].items()} == {
        "openrouter": "http://s:4545/api/v1",
        "lm-studio": "http://s:4546/v1",
    }
    models = config["providers"]["openrouter"]["models"]
    assert set(models) == {lead.model, cheap.model}
    lead_block = models[lead.model]
    assert lead_block["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["high"],
    }
    assert lead_block["settings"]["reasoningEffort"] == "high"
    cheap_block = models[cheap.model]
    assert cheap_block["capabilities"]["reasoning"] == {"supported": True}
    assert cheap_block.get("settings", {}).get("reasoningEffort") is None


def test_a_setup_thinking_level_reaches_the_helper_models() -> None:
    lead = make_card("openrouter/anthropic/claude-sonnet-5.6")
    cheap = make_card("openrouter/deepseek/deepseek-v4")
    use_cards(lead, [cheap], {"doc-master": cheap.full_name})
    config = _config(
        lead.full_name,
        base_urls={"openrouter": "http://s:4545/api/v1"},
        has_setup=True,
        setup_reasoning_effort="low",
    )
    models = config["providers"]["openrouter"]["models"]
    assert models[cheap.model]["settings"]["reasoningEffort"] == "low"
    assert models[cheap.model]["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["low"],
    }
    assert models[lead.model]["settings"]["reasoningEffort"] == "low"
    assert models[lead.model]["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["low"],
    }


def test_setup_thinking_level_wins_over_bench_on_the_lead() -> None:
    lead = make_card("openrouter/anthropic/claude-sonnet-5.6")
    cheap = make_card("openrouter/deepseek/deepseek-v4")
    use_cards(lead, [cheap], {"doc-master": cheap.full_name})
    config = _config(
        lead.full_name,
        base_urls={"openrouter": "http://s:4545/api/v1"},
        has_setup=True,
        reasoning_effort="high",
        setup_reasoning_effort="low",
    )
    models = config["providers"]["openrouter"]["models"]
    assert models[lead.model]["settings"]["reasoningEffort"] == "low"
    assert models[lead.model]["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["low"],
    }
    assert models[cheap.model]["settings"]["reasoningEffort"] == "low"
    assert models[cheap.model]["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["low"],
    }


def test_bench_level_still_reaches_lead_when_no_setup_level() -> None:
    lead = make_card("openrouter/anthropic/claude-sonnet-5.6")
    cheap = make_card("openrouter/deepseek/deepseek-v4")
    use_cards(lead, [cheap], {"doc-master": cheap.full_name})
    config = _config(
        lead.full_name,
        base_urls={"openrouter": "http://s:4545/api/v1"},
        has_setup=True,
        reasoning_effort="high",
    )
    models = config["providers"]["openrouter"]["models"]
    assert models[lead.model]["settings"]["reasoningEffort"] == "high"
    assert models[lead.model]["capabilities"]["reasoning"] == {
        "supported": True,
        "effort": ["high"],
    }
    assert models[cheap.model]["capabilities"]["reasoning"] == {"supported": True}
    assert models[cheap.model].get("settings", {}).get("reasoningEffort") is None


def test_an_agent_without_a_card_for_its_model_is_refused() -> None:
    with pytest.raises(ModelCardError, match="the model of gather"):
        use_cards(make_card(), [], {"gather": "a/b"})

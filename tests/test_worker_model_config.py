"""The agent's settings for its model: one plain endpoint, whoever serves it."""

from __future__ import annotations

import json

import pytest

from harness.adapters.challenge import build_worker_opencode_config
from harness.model_card import ModelCardError, use_card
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


def test_the_model_is_reached_through_the_sidecar_with_the_key_by_name() -> None:
    config = _config(TEST_MODEL)
    assert config["model"] == TEST_MODEL
    assert list(config["providers"]) == ["local-llm-proxy"]
    provider = config["providers"]["local-llm-proxy"]
    assert provider["settings"] == {
        "apiKey": "{env:BENCH_MODEL_API_KEY}",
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

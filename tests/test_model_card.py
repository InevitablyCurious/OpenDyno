"""The model card: what a run knows about its model, and what it refuses to guess."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

from harness.context_budget import model_limits
from harness.model_card import (
    ModelCard,
    ModelCardError,
    Price,
    card_for,
    current_card,
    read_card,
    use_card,
)
from tests._model_card import make_card

CARD: dict[str, Any] = {
    "provider": "openrouter",
    "provider_name": "OpenRouter",
    "base_url": "https://openrouter.ai/api/v1/",
    "key": "OPENROUTER_API_KEY",
    "model": "anthropic/claude-sonnet-5.6",
    "context": 1_000_000,
    "output": 64_000,
    "price": {"in": 3, "out": 15, "cache_read": 0.3, "cache_write": 3.75},
}


def test_a_card_says_where_the_model_is_how_big_it_is_and_what_it_costs() -> None:
    card = ModelCard.from_dict(CARD)
    assert card.full_name == "openrouter/anthropic/claude-sonnet-5.6"
    assert card.base_url == "https://openrouter.ai/api/v1"
    assert card.limits == {"context": 1_000_000, "output": 64_000}
    assert card.price == Price(3.0, 15.0, 0.3, 3.75)
    assert ModelCard.from_dict(card.to_dict()) == card


def test_a_server_that_names_little_is_enough() -> None:
    card = ModelCard.from_dict(
        {
            "provider": "ollama",
            "base_url": "http://localhost:11434/v1",
            "model": "qwen3.6:35b",
            "context": 131_072,
        }
    )
    assert (card.provider_name, card.key) == ("ollama", None)
    assert card.output == 32_000
    assert card.price.cost_usd({"input_tokens": 1}) is None


@pytest.mark.parametrize(
    ("over", "says"),
    [
        ({"provider": "Open Router"}, "space"),
        ({"provider": "OpenRouter"}, "small letters"),
        ({"model": ""}, "model is missing"),
        ({"model": "two words"}, "space"),
        ({"context": None}, "context"),
        ({"context": 0}, "above 0"),
        ({"context": "1000"}, "whole number"),
        ({"context": True}, "whole number"),
        ({"base_url": "openrouter.ai/api/v1"}, "not an http"),
        ({"base_url": "ftp://x/v1"}, "not an http"),
        ({"base_url": "https://me:pw@x/v1"}, "only the address"),
        ({"base_url": "https://x/v1?key=1"}, "only the address"),
        ({"key": "sk-or-v1-abc"}, "key"),
        ({"price": {"in": -1}}, "price in"),
        ({"price": {"out": "2"}}, "price out"),
        ({"price": {"out": float("inf")}}, "price out"),
    ],
)
def test_a_card_nobody_could_run_on_is_refused(over: dict, says: str) -> None:
    with pytest.raises(ModelCardError, match=says):
        ModelCard.from_dict({**CARD, **over})


def test_what_tokens_cost() -> None:
    tokens = {
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "reasoning_tokens": 100_000,
        "cache_read_tokens": 10_000_000,
        "cache_write_tokens": 1_000_000,
    }
    # Thinking is billed as output.
    assert Price(3, 15, 0.3, 3.75).cost_usd(tokens) == pytest.approx(3 + 3 + 3 + 3.75)
    # No price for cached text is no discount for it, never "free".
    assert Price(3, 15).cost_usd(tokens) == pytest.approx(3 + 3 + 30 + 3)
    assert Price(0, 0).cost_usd(tokens) == 0
    assert Price(3, None).cost_usd(tokens) is None
    assert Price().cost_usd({}) is None


def test_a_card_comes_from_a_file_or_from_standard_input(tmp_path, monkeypatch) -> None:
    path = tmp_path / "card.json"
    path.write_text(json.dumps(CARD), encoding="utf-8")
    assert read_card(path) == ModelCard.from_dict(CARD)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(CARD)))
    assert read_card("-") == ModelCard.from_dict(CARD)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ModelCardError, match="cannot read the model card"):
        read_card(path)
    with pytest.raises(ModelCardError, match="cannot read the model card"):
        read_card(tmp_path / "missing.json")


def test_one_run_one_model() -> None:
    use_card(make_card("openrouter/a/b", context=100_000))
    assert model_limits("openrouter/a/b")["context"] == 100_000
    with pytest.raises(ModelCardError, match="not for 'openrouter/another'"):
        card_for("openrouter/another")
    use_card(None)
    with pytest.raises(ModelCardError, match="--model-card"):
        current_card()


def test_the_fingerprint_gets_what_decides_a_result_and_not_the_keys_name() -> None:
    identity = ModelCard.from_dict(CARD).identity()
    assert identity["address"] == "https://openrouter.ai/api/v1"
    assert identity["price"]["cache_write"] == 3.75
    assert not {"key", "provider", "provider_name"} & set(identity)

"""The model card a test runs on (harness/model_card.py)."""

from __future__ import annotations

from typing import Any

from harness.model_card import ModelCard

TEST_MODEL = "local-llm-proxy/qwen3.6-35b-a3b-bench"


def make_card(full_name: str = TEST_MODEL, **over: Any) -> ModelCard:
    """A card for ``<provider>/<model>``: a server on this machine, no price known."""
    provider, _, model = full_name.partition("/")
    return ModelCard.from_dict(
        {
            "provider": provider,
            "provider_name": provider,
            "base_url": "http://127.0.0.1:4545/v1",
            "key": "TEST_MODEL_KEY",
            "model": model,
            "context": 262_144,
            "output": 32_768,
            "price": {},
            **over,
        }
    )

"""The pretend model's card: what a run knows about its model (harness/model_card.py)."""

from __future__ import annotations

from harness.model_card import ModelCard

from .pretend_model import OUTPUT_LIMIT


def pretend_card(
    base_url: str,
    model: str = "local-llm-proxy/testmodel",
    *,
    context: int = 262_144,
) -> ModelCard:
    provider, _, model_id = model.partition("/")
    return ModelCard.from_dict(
        {
            "provider": provider,
            "base_url": base_url,
            "key": None,
            "model": model_id,
            "context": context,
            "output": OUTPUT_LIMIT,
        }
    )

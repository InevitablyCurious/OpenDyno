"""Roster composition: model slugs, provider pins, the run's one subject.

Split out of ``scripts/run_cumulative.py`` (LI-14).
"""

from __future__ import annotations

import re

from harness import config
from harness.cumulative.manifest import roster_hash as cumulative_roster_hash
from harness.cumulative.types import RosterEntry
from harness.model_card import ModelCard


def _normalize_model_slug(model: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", model).strip("-")
    return slug or "model"


def _provider_pin_from_model(model: str) -> str:
    parts = [part for part in model.split("/") if part]
    if not parts:
        raise ValueError("model slug must be non-empty")
    if len(parts) >= 2 and parts[0] == "local-llm-proxy":
        return parts[1]
    return parts[0]


def _build_roster(card: ModelCard) -> tuple[list[RosterEntry], str]:
    """The run's one subject: the model its card names."""
    (rung,) = config.scored_ladder_roster()
    model = card.full_name
    roster = [
        RosterEntry(
            model=model,
            role=str(rung.role),
            provider_pin=_provider_pin_from_model(model),
            config_identity={
                "variants": [str(variant) for variant in rung.variants],
                "recorded_class": rung.recorded_class,
            },
        )
    ]
    return roster, cumulative_roster_hash(roster)

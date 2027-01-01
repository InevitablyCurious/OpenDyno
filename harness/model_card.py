"""THE MODEL CARD — everything a run knows about its model.

One standard endpoint (OpenAI-compatible, ``<base_url>/chat/completions``), whoever
serves it: a router, a vendor, or a server on this machine. The control plane
writes the card when a run starts (``control/providers.mjs``), the harness reads
it, and the run folder keeps it (``model-card.json``), so a price that changes
later never rewrites a finished run::

    {
      "provider": "openrouter",
      "provider_name": "OpenRouter",
      "base_url": "https://openrouter.ai/api/v1",
      "key": "OPENROUTER_API_KEY",
      "model": "anthropic/claude-sonnet-5.6",
      "context": 1000000,
      "output": 64000,
      "price": {"in": 2.0, "out": 10.0, "cache_read": 0.1, "cache_write": 2.5}
    }

``key`` is the NAME of the key in ``.env``, never the key itself; ``null`` means
the endpoint needs none. Prices are US dollars per million tokens: ``null`` is
"not known", ``0`` is "free".
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from harness.egress import public_address

#: Where a run keeps its card, beside its ``manifest.json``.
CARD_FILENAME = "model-card.json"
#: With a setup, beside it: which agent runs on which model, and the other cards.
CARDS_FILENAME = "model-cards.json"

#: The answer length to plan with when the endpoint names none.
_DEFAULT_OUTPUT_TOKENS = 32_000

_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_KEY_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ModelCardError(ValueError):
    """The card is missing or not usable; the message says what is wrong with it."""


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens; ``None`` = not known."""

    input: float | None = None
    output: float | None = None
    cache_read: float | None = None
    cache_write: float | None = None

    def cost_usd(self, tokens: Mapping[str, Any]) -> float | None:
        """What these ``*_tokens`` cost, or None while the price isn't known.

        Thinking is billed as output. No price for cached text means no
        discount for it: it costs what input costs.
        """
        if self.input is None or self.output is None:
            return None

        def count(kind: str) -> int:
            return int(tokens.get(f"{kind}_tokens") or 0)

        read = self.input if self.cache_read is None else self.cache_read
        write = self.input if self.cache_write is None else self.cache_write
        return (
            count("input") * self.input
            + (count("output") + count("reasoning")) * self.output
            + count("cache_read") * read
            + count("cache_write") * write
        ) / 1_000_000

    def to_dict(self) -> dict[str, float | None]:
        return {
            "in": self.input,
            "out": self.output,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
        }


@dataclass(frozen=True)
class ModelCard:
    """Everything a run knows about its model.

    ``reasoning`` says whether the model can think: a model that can't has it
    set to False; a card that doesn't say gets True, because every benchmark
    model is a thinking model.
    """

    provider: str
    provider_name: str
    base_url: str
    key: str | None
    model: str
    context: int
    output: int
    price: Price
    reasoning: bool = True

    @property
    def full_name(self) -> str:
        """``<provider>/<model>``: the name the harness and the records use."""
        return f"{self.provider}/{self.model}"

    @property
    def limits(self) -> dict[str, int]:
        return {"context": self.context, "output": self.output}

    @classmethod
    def from_dict(cls, raw: Any) -> ModelCard:
        if not isinstance(raw, Mapping):
            raise ModelCardError("the model card is not a JSON object")
        provider = _text(raw, "provider")
        if not _PROVIDER_RE.fullmatch(provider):
            raise ModelCardError(
                f"provider {provider!r}: use small letters, digits and dashes"
            )
        key = raw.get("key")
        if key is not None and not (
            isinstance(key, str) and _KEY_NAME_RE.fullmatch(key)
        ):
            raise ModelCardError("key is the NAME of a key in .env, or null")
        context = _count(raw, "context")
        if context is None:
            raise ModelCardError(
                "context is missing: how many tokens fit into the model at once"
            )
        output = _count(raw, "output")
        if output is None:
            output = min(_DEFAULT_OUTPUT_TOKENS, max(1, context // 4))
        price = raw.get("price")
        if price is not None and not isinstance(price, Mapping):
            raise ModelCardError("price is not a JSON object")
        price = price or {}
        return cls(
            provider=provider,
            provider_name=str(raw.get("provider_name") or provider),
            base_url=_base_url(_text(raw, "base_url")),
            key=key,
            model=_text(raw, "model"),
            context=context,
            output=output,
            price=Price(
                input=_dollars(price, "in"),
                output=_dollars(price, "out"),
                cache_read=_dollars(price, "cache_read"),
                cache_write=_dollars(price, "cache_write"),
            ),
            reasoning=bool(raw.get("reasoning", True)),
        )

    @property
    def served(self) -> str:
        """The model as anybody would name it, whatever its provider is called here."""
        return f"{self.model} at {public_address(self.base_url)}"

    def identity(self) -> dict[str, Any]:
        """What of it decides a result. Not its key, nor the names somebody gave its
        provider."""
        return {
            "address": public_address(self.base_url),
            "model": self.model,
            "context": self.context,
            "output": self.output,
            "price": self.price.to_dict(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "provider_name": self.provider_name,
            "base_url": self.base_url,
            "key": self.key,
            "model": self.model,
            "context": self.context,
            "output": self.output,
            "price": self.price.to_dict(),
            "reasoning": self.reasoning,
        }


def _text(raw: Mapping[str, Any], name: str) -> str:
    value = raw.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ModelCardError(f"{name} is missing")
    value = value.strip()
    if any(c.isspace() or not c.isprintable() for c in value):
        raise ModelCardError(f"{name} has a space or a line break in it")
    return value


def _count(raw: Mapping[str, Any], name: str) -> int | None:
    value = raw.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ModelCardError(f"{name} is a whole number of tokens above 0")
    return value


def _dollars(price: Mapping[str, Any], name: str) -> float | None:
    value = price.get(name)
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ModelCardError(
            f"price {name}: dollars per million tokens, 0 or more, or null"
        )
    return float(value)


def _base_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        host, _ = parts.hostname, parts.port
    except ValueError:
        host = None
    if not host or parts.scheme not in ("http", "https"):
        raise ModelCardError(f"base_url {value!r} is not an http(s) address")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ModelCardError(
            "base_url holds only the address: no login, no '?', no '#'"
        )
    return value.rstrip("/")


def read_cards(
    path: str | os.PathLike[str] | None,
) -> tuple[list[ModelCard], dict[str, str]]:
    """A run's other cards and which agent runs on which model (``model-cards.json``)."""
    try:
        raw = json.loads(Path(path or "").read_text(encoding="utf-8"))
        cards = [ModelCard.from_dict(entry) for entry in raw["cards"]]
        return cards, {str(k): str(v) for k, v in raw["agents"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ModelCardError(f"cannot read the model cards {path}: {exc}") from exc


def read_card(path: str | os.PathLike[str]) -> ModelCard:
    """The card in a file; ``-`` reads it from standard input."""
    try:
        text = (
            sys.stdin.read()
            if str(path) == "-"
            else Path(path).read_text(encoding="utf-8")
        )
        raw = json.loads(text)
    except (OSError, ValueError) as exc:
        raise ModelCardError(f"cannot read the model card {path}: {exc}") from exc
    return ModelCard.from_dict(raw)


# One run is one process. It works on the lead's model and, with a setup, on a model for
# each helper, so its cards are known process-wide.
_cards: dict[str, ModelCard] = {}
_model_of_agent: dict[str, str] = {}
_lead: str | None = None


def use_cards(
    lead: ModelCard,
    others: Sequence[ModelCard] = (),
    agents: Mapping[str, str] | None = None,
) -> None:
    """Name the models this process works on: the lead's, the others', and which agent
    of the setup runs on which (``{agent: full name}``)."""
    global _lead
    cards = {card.full_name: card for card in [lead, *others]}
    for agent, model in (agents or {}).items():
        if model not in cards:
            raise ModelCardError(f"no model card for {model!r}, the model of {agent}")
    _cards.clear()
    _cards.update(cards)
    _model_of_agent.clear()
    _model_of_agent.update(agents or {})
    _lead = lead.full_name


def use_card(card: ModelCard | None) -> None:
    """Name the one model this process works on."""
    global _lead
    if card is not None:
        return use_cards(card)
    _cards.clear()
    _model_of_agent.clear()
    _lead = None


def current_card() -> ModelCard:
    """The lead's card."""
    if _lead is None:
        raise ModelCardError(
            "no model card: a run names its model with --model-card <file>"
        )
    return _cards[_lead]


def card_for(model: str) -> ModelCard:
    """The card of a model this run works on."""
    current_card()  # says so when there is none at all
    if model not in _cards:
        known = ", ".join(repr(name) for name in _cards)
        raise ModelCardError(f"the model card is for {known}, not for {model!r}")
    return _cards[model]


def all_cards() -> list[ModelCard]:
    """Every card of the run, the lead's first."""
    return list(_cards.values())


def agent_models() -> dict[str, str]:
    """The setup's agents and the model each runs on."""
    return dict(_model_of_agent)

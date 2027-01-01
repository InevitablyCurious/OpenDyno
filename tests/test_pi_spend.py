"""THE PI SPEND PATH: the lead and every helper are billed at their own model's card.

Pi's RPC serves only the lead's transcript, so the spend meter reads the lead's
tokens through ``get_messages`` and each helper's tokens from the usage Pi
reports on its tool-execution events (``PiClient.spend_usage``). The runner's
``_spent_usd`` consumes those lines unchanged for BOTH harnesses.

Pinned here:

* lead-only usage bills at the run's own card;
* two helpers on different models bill at EACH helper's own card price, and Pi's
  helper ``output`` (which already includes reasoning) is never counted twice;
* ``>=`` at the limit is reached;
* a helper model with no card price makes the spend unknown (``None``), never
  ``0``, and a limit is never reached on an unknown bill.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.adapters.pi_client import PiClient
from harness.harness_contract import Helper
from harness.model_card import use_cards
from tests._model_card import TEST_MODEL, make_card
from tests.test_spend_limit import _runner

LEAD_CARD = make_card(
    TEST_MODEL,
    price={"in": 1, "out": 1, "cache_read": 1, "cache_write": 1},
)
CHEAP = make_card("cloud/small", price={"in": 2, "out": 10})
OTHER = make_card("box/other", price={"in": 0.5, "out": 1})


@pytest.fixture
def cards() -> None:
    use_cards(LEAD_CARD, [CHEAP, OTHER])


def _pi_assistant(
    *,
    model: str = TEST_MODEL,
    input: int = 0,
    output: int = 0,
    reasoning: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
) -> dict[str, Any]:
    """One raw Pi assistant message as Pi's ``get_messages`` RPC returns it."""
    provider, _, model_id = model.partition("/")
    usage: dict[str, Any] = {
        "input": input,
        "output": output,
        "cacheRead": cache_read,
        "cacheWrite": cache_write,
    }
    if reasoning:
        usage["reasoning"] = reasoning
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": "ok"}],
        "provider": provider,
        "model": model_id,
        "usage": usage,
        "stopReason": "stop",
        "timestamp": 1,
    }


def _helper(
    helper_id: str,
    model: str | None,
    *,
    input: int | None = 0,
    output: int | None = 0,
    reasoning: int | None = 0,
    cache_read: int | None = 0,
    cache_write: int | None = 0,
) -> Helper:
    return Helper(
        id=helper_id,
        round=1,
        parent=None,
        name=helper_id,
        kind="worker",
        state="finished",
        model=model,
        input=input,
        output=output,
        reasoning=reasoning,
        cache_read=cache_read,
        cache_write=cache_write,
        cost=0.0,
        turns=1,
    )


class _FakePiRpc:
    """Minimal ``PiRpcClient`` stand-in: the lead transcript + tracked helpers."""

    def __init__(self, messages: list[dict[str, Any]], helpers: list[Helper]) -> None:
        self.messages = messages
        self._helpers = list(helpers)
        self.helper_sessions: list[str] = []

    def request(self, command: str, **fields: Any) -> dict[str, Any]:
        _ = fields
        assert command == "get_messages", command
        return {"messages": list(self.messages)}

    def helper_ids(self) -> list[str]:
        return [helper.id for helper in self._helpers]

    def helpers(self, session: str) -> list[Helper]:
        self.helper_sessions.append(session)
        return list(self._helpers)


def _pi_client(
    *, lead: list[dict[str, Any]], helpers: list[Helper] | None = None
) -> PiClient:
    return PiClient(_FakePiRpc(lead, list(helpers or [])))


# ── what a Pi run has cost so far ───────────────────────────────────────────


def test_pi_lead_only_usage_bills_at_the_lead_card(cards, tmp_path: Path) -> None:
    client = _pi_client(lead=[_pi_assistant(input=1_000_000)])
    runner = _runner(tmp_path, 1)
    assert client.spend_usage("ses") == [
        (
            None,
            {
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        )
    ]
    assert runner._spent_usd(client, "ses") == pytest.approx(1.0)


def test_pi_each_helper_bills_at_its_own_models_card(cards, tmp_path: Path) -> None:
    client = _pi_client(
        lead=[_pi_assistant(input=1_000_000)],
        helpers=[
            _helper("call_1#0", CHEAP.full_name, input=1_000_000),
            _helper("call_1#1", OTHER.full_name, output=1_000_000),
        ],
    )
    assert client.spend_usage("ses") == [
        (
            None,
            {
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        ),
        (
            CHEAP.full_name,
            {
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        ),
        (
            OTHER.full_name,
            {
                "input_tokens": 0,
                "output_tokens": 1_000_000,
                "reasoning_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        ),
    ]
    # Lead $1.00 at the run's card + cheap input $2.00 + other output $1.00.
    assert _runner(tmp_path, 100)._spent_usd(client, "ses") == pytest.approx(4.0)


def test_pi_helper_reasoning_is_split_out_of_output(cards, tmp_path: Path) -> None:
    """Pi's helper output includes reasoning; the five kinds split it apart."""
    client = _pi_client(
        lead=[],
        helpers=[
            _helper("call_1#0", OTHER.full_name, output=1_000_000, reasoning=250_000)
        ],
    )
    [(model, tokens)] = client.spend_usage("ses")[1:]
    assert model == OTHER.full_name
    assert tokens["output_tokens"] == 750_000
    assert tokens["reasoning_tokens"] == 250_000
    # thinking is billed as output, so the total spend is unchanged.
    assert _runner(tmp_path, 100)._spent_usd(client, "ses") == pytest.approx(1.0)


def test_pi_a_missing_usage_field_is_zero_not_an_error(cards, tmp_path: Path) -> None:
    client = _pi_client(
        lead=[],
        helpers=[
            _helper(
                "call_1#0",
                CHEAP.full_name,
                input=None,
                output=None,
                cache_read=None,
                cache_write=None,
            )
        ],
    )
    [(model, tokens)] = client.spend_usage("ses")[1:]
    assert model == CHEAP.full_name
    assert tokens == {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    assert _runner(tmp_path, 100)._spent_usd(client, "ses") == pytest.approx(0.0)


def test_pi_at_the_limit_is_reached(cards, tmp_path: Path) -> None:
    client = _pi_client(
        lead=[_pi_assistant(input=1_000_000)],
        helpers=[
            _helper("call_1#0", CHEAP.full_name, input=1_000_000),
            _helper("call_1#1", OTHER.full_name, output=1_000_000),
        ],
    )
    assert _runner(tmp_path, 4)._spend_limit_reached(client, "ses"), (
        "at the limit is reached"
    )
    assert not _runner(tmp_path, 4.01)._spend_limit_reached(client, "ses")


def test_pi_a_helper_without_a_price_is_unknown_not_zero(cards, tmp_path: Path) -> None:
    client = _pi_client(
        lead=[_pi_assistant(input=1_000_000)],
        helpers=[_helper("call_1#0", "nowhere/gone", input=1_000_000)],
    )
    runner = _runner(tmp_path, 0.01)
    assert runner._spent_usd(client, "ses") is None
    assert not runner._spend_limit_reached(client, "ses")

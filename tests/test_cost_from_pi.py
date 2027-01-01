"""The Pi cost reader: Pi's OWN session JSONL -> the same cost shape opencode's gives.

Pi 1.12.0 writes no ``session-db/opencode.db``; its session record is a JSONL
transcript (header line + message entries) that the runner exports to
``run_dir/pi-session/``. These tests pin the billing rule that transcript is
read with: lead assistant messages count as turns on their own model, each
helper result (carried inside the lead's ``subagent`` toolResult) counts its
usage and ``turns`` on its own model, Pi's ``reasoning`` (a SUBSET of
``output``) is split out of ``output`` so answers and thinking are reported
disjointly and neither is added twice, and the same ``_priced`` /
``_cost_record``
seam opencode uses turns those counts into dollars — a missing price stays
``None``, never ``0``.

The transcript fixture is synthetic; every value above is asserted exactly.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from harness.model_card import use_cards
from tests._model_card import make_card

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from run_cumulative import runner as runner_mod
from run_cumulative.cost_from_pi import (
    _usage_counts,
    derive_cost_from_pi,
    derive_cost_meta_pi,
)

LEAD_MODEL = "cloud/big"
SMALL_MODEL = "box/small"
OTHER_MODEL = "box/other"


def _header(**over: Any) -> dict[str, Any]:
    return {
        "type": "session",
        "version": 3,
        "id": "ses_pi_lead",
        "timestamp": "2026-12-30T00:00:00.000Z",
        "cwd": "/work",
        **over,
    }


def _usage(
    *,
    input_: int,
    output: int,
    cache_read: int = 0,
    cache_write: int = 0,
    reasoning: int | None = None,
    total: int | None = None,
) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "input": input_,
        "output": output,
        "cacheRead": cache_read,
        "cacheWrite": cache_write,
        "totalTokens": (
            total if total is not None else input_ + output + cache_read + cache_write
        ),
        "cost": {
            "input": 0.0,
            "output": 0.0,
            "cacheRead": 0.0,
            "cacheWrite": 0.0,
            "total": 0.0,
        },
    }
    if reasoning is not None:
        usage["reasoning"] = reasoning
    return usage


def _entry(
    message: dict[str, Any], entry_id: str, parent: str | None = None
) -> dict[str, Any]:
    return {
        "type": "message",
        "id": entry_id,
        "parentId": parent,
        "timestamp": "2026-12-30T00:00:00.000Z",
        "message": message,
    }


def _assistant(
    *, usage: dict[str, Any], provider: str = "cloud", model: str = "big"
) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [{"type": "text", "text": "ok"}],
        "api": "openai-completions",
        "provider": provider,
        "model": model,
        "usage": usage,
        "stopReason": "stop",
        "timestamp": 1,
    }


def _helper_result(
    *,
    agent: str,
    model: str,
    usage: dict[str, Any],
    turns: int,
    messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "agent": agent,
        "agentSource": "user",
        "task": f"[H1] {agent}",
        "status": "completed",
        "exitCode": 0,
        "messages": messages or [],
        "stderr": "",
        "usage": {**usage, "turns": turns, "contextTokens": usage["totalTokens"]},
        "model": model,
        "stopReason": "stop",
    }


def _subagent_tool_result(
    *,
    call_id: str,
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "role": "toolResult",
        "toolCallId": call_id,
        "toolName": "subagent",
        "content": [{"type": "text", "text": "done"}],
        "details": {"mode": "parallel", "results": results, "isError": False},
        "isError": False,
        "timestamp": 2,
    }


def _compaction(*, usage: dict[str, Any]) -> dict[str, Any]:
    """A ``type:"compaction"`` session entry carrying its provider-call usage."""
    return {
        "type": "compaction",
        "id": "c1",
        "parentId": "a1",
        "timestamp": "2026-12-30T00:00:01.000Z",
        "summary": "compacted",
        "firstKeptEntryId": "u1",
        "tokensBefore": 165,
        "details": {},
        "usage": usage,
        "fromHook": False,
    }


def _lead_entries() -> list[dict[str, Any]]:
    """2 lead assistant messages + 1 subagent toolResult with 2 helper results."""
    return [
        _entry(
            {
                "role": "user",
                "content": [{"type": "text", "text": "go"}],
                "timestamp": 0,
            },
            "u1",
        ),
        _entry(
            _assistant(
                usage=_usage(
                    input_=100, output=50, cache_read=10, cache_write=5, reasoning=20
                )
            ),
            "a1",
            "u1",
        ),
        _entry(
            _subagent_tool_result(
                call_id="call_1",
                results=[
                    _helper_result(
                        agent="gather",
                        model=SMALL_MODEL,
                        usage=_usage(
                            input_=300, output=30, cache_read=40, cache_write=0
                        ),
                        turns=3,
                    ),
                    _helper_result(
                        agent="implement",
                        model=OTHER_MODEL,
                        usage=_usage(
                            input_=500, output=70, cache_read=0, cache_write=10
                        ),
                        turns=4,
                    ),
                ],
            ),
            "t1",
            "a1",
        ),
        _entry(
            _assistant(
                usage=_usage(input_=200, output=100, cache_read=0, cache_write=0)
            ),
            "a2",
            "t1",
        ),
    ]


def _write_session(
    run_dir: Path,
    entries: list[dict[str, Any]],
    *,
    header: dict[str, Any] | None = None,
    relative: str = "sessions/--work--/2026-12-30T00-00-00-000Z_ses_pi_lead.jsonl",
) -> Path:
    path = run_dir / "pi-session" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(header or _header()), *(json.dumps(e) for e in entries)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_live(run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {"v": 1, "ts": 1_000, "kind": "cell.start", "model": LEAD_MODEL},
        {"v": 1, "ts": 3_000, "kind": "pause.start"},
        {"v": 1, "ts": 13_000, "kind": "pause.end"},
        {
            "v": 1,
            "ts": 30_000,
            "kind": "compaction",
            "phase_index": 1,
            "phase_kind": "build",
        },
        {"v": 1, "ts": 61_000, "kind": "cell.end", "terminal_reason": "gates_green"},
    ]
    (run_dir / "live.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
    )


def _register_cards() -> tuple[Any, Any, Any]:
    """The lead's priced card and the two helper models' priced cards."""
    lead = make_card(
        LEAD_MODEL,
        price={"in": 2.0, "out": 10.0, "cache_read": 0.5, "cache_write": 2.5},
    )
    small = make_card(SMALL_MODEL, price={"in": 0.1, "out": 0.4})
    other = make_card(OTHER_MODEL, price={"in": 1.0, "out": 2.0})
    use_cards(lead, [small, other])
    return lead, small, other


def test_pi_transcript_totals_tokens_and_turns(tmp_path: Path) -> None:
    """The five token kinds, turns (lead + helpers), and the per-model split."""
    run_dir = tmp_path / "cell-0000"
    _write_session(run_dir, _lead_entries())

    derived = derive_cost_from_pi(run_dir)
    assert derived["paused_seconds"] is None
    total = derived["phases"]["total"]

    # input 100+200+300+500 | answers 30+100+30+70 | thinking 20
    # cacheRead 10+40 | cacheWrite 5+10
    assert total["input_tokens"] == 1_100
    assert total["output_tokens"] == 230
    # Pi's reasoning (20) is split out of output=50 (a2 has none).
    assert total["reasoning_tokens"] == 20
    assert total["cache_read_tokens"] == 50
    assert total["cache_write_tokens"] == 15
    # 2 lead assistant messages + helper turns 3 + 4.
    assert total["turns"] == 9
    assert total["compactions"] == 0
    # No separate helpers block: its turns would be added on top by the results row.
    assert "helpers" not in total
    # Peak of the lead's own request sizes (totalTokens): max(165, 300).
    assert total["context_peak"] == 300

    assert total["models"] == {
        LEAD_MODEL: {
            "input_tokens": 300,
            "output_tokens": 130,
            "reasoning_tokens": 20,
            "cache_read_tokens": 10,
            "cache_write_tokens": 5,
            "turns": 2,
            "agents": 1,
            "price": None,
        },
        SMALL_MODEL: {
            "input_tokens": 300,
            "output_tokens": 30,
            "reasoning_tokens": 0,
            "cache_read_tokens": 40,
            "cache_write_tokens": 0,
            "turns": 3,
            "agents": 1,
            "price": None,
        },
        OTHER_MODEL: {
            "input_tokens": 500,
            "output_tokens": 70,
            "reasoning_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 10,
            "turns": 4,
            "agents": 1,
            "price": None,
        },
    }

    # Every request is also split by agent, viewing the same counts.
    assert total["agents"]["lead"] == {
        "model": LEAD_MODEL,
        "input_tokens": 300,
        "output_tokens": 130,
        "reasoning_tokens": 20,
        "cache_read_tokens": 10,
        "cache_write_tokens": 5,
        "turns": 2,
    }
    assert total["agents"]["helper:call_1#0"]["model"] == SMALL_MODEL
    assert total["agents"]["helper:call_1#0"]["turns"] == 3
    assert total["agents"]["helper:call_1#1"]["model"] == OTHER_MODEL
    assert total["agents"]["helper:call_1#1"]["turns"] == 4


def test_pi_price_is_per_model_and_missing_price_stays_none(tmp_path: Path) -> None:
    """_priced attaches each model's price and dollars; unknown price -> None."""
    run_dir = tmp_path / "cell-0000"
    _write_session(run_dir, _lead_entries())
    derived = derive_cost_from_pi(run_dir)
    lead_card, _, _ = _register_cards()

    phases = runner_mod._priced(derived["phases"], lead_card)
    models = phases["total"]["models"]

    # cloud/big: 300*2 + 150*10 + 10*0.5 + 5*2.5 = 2117.5 / 1e6
    assert models[LEAD_MODEL]["price"] == {
        "in": 2.0,
        "out": 10.0,
        "cache_read": 0.5,
        "cache_write": 2.5,
    }
    assert models[LEAD_MODEL]["cost_usd"] == pytest.approx(0.0021175, abs=1e-12)
    # box/small: cache prices are None -> billed at the input price:
    # 300*0.1 + 30*0.4 + 40*0.1 + 0*0.1 = 46 / 1e6
    assert models[SMALL_MODEL]["cost_usd"] == pytest.approx(0.000046, abs=1e-12)
    # box/other: 500*1 + 70*2 + 0*1 + 10*1 = 650 / 1e6
    assert models[OTHER_MODEL]["cost_usd"] == pytest.approx(0.00065, abs=1e-12)
    assert phases["total"]["cost_usd"] == pytest.approx(0.0028135, abs=1e-12)

    # A model with no known price leaves the bucket open: None, never 0.
    from harness.model_card import use_card

    use_card(None)
    unpriced = runner_mod._priced(derived["phases"], None)
    assert unpriced["total"]["cost_usd"] is None
    assert all(
        entry["cost_usd"] is None for entry in unpriced["total"]["models"].values()
    )


def test_cost_record_reads_the_pi_session_when_the_harness_exports_jsonl(
    tmp_path: Path,
) -> None:
    """_cost_record selects the Pi reader by session_export; opencode stays the DB reader."""
    run_dir = tmp_path / "cell-0000"
    _write_session(run_dir, _lead_entries())
    _write_live(run_dir)
    lead_card, _, _ = _register_cards()

    record = runner_mod._cost_record(
        outcome="passed",
        run_dir=run_dir,
        void={"is_void": False, "reason": None},
        card=lead_card,
        harness="pi",
    )
    assert record["cost_usd"] == pytest.approx(0.0028135, abs=1e-12)
    assert record["model"] == LEAD_MODEL
    assert record["provider"] == "cloud"
    assert record["terminal_reason"] == "gates_green"
    assert record["cell_wall_seconds"] == 60.0
    assert record["measured_wall_seconds"] == 50.0
    assert record["paused_seconds"] == 10.0
    assert record["phases"]["total"]["turns"] == 9
    assert record["phases"]["total"]["input_tokens"] == 1_100
    assert record["phases"]["total"]["output_tokens"] == 230
    # The results row derives `tokens` as the five-kind sum: output+reasoning
    # equals Pi's output (250), so the sum is unchanged at 1_415.
    assert (
        sum(
            record["phases"]["total"][kind]
            for kind in (
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
            )
        )
        == 1_415
    )
    assert record["compactions"]["count"] == 1
    assert record["compactions"]["positions"][0]["measured_offset_s"] == 19.0

    # The opencode branch (default when no harness is selected) never reads
    # pi-session: this cell has no session DB, so its bill is absent.
    opencode = runner_mod._cost_record(
        outcome="passed",
        run_dir=run_dir,
        void={"is_void": False, "reason": None},
        card=lead_card,
    )
    assert opencode["phases"] == {}
    assert opencode["cost_usd"] is None


def test_pi_compaction_entry_usage_is_billed_and_counts_as_a_compaction(
    tmp_path: Path,
) -> None:
    """A ``type:"compaction"`` entry is a real provider call: bill its usage, no turn."""
    run_dir = tmp_path / "cell-0000"
    _write_session(
        run_dir,
        [
            _entry(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "go"}],
                    "timestamp": 0,
                },
                "u1",
            ),
            _entry(
                _assistant(
                    usage=_usage(input_=100, output=50, cache_read=10, cache_write=5)
                ),
                "a1",
                "u1",
            ),
            _compaction(
                usage=_usage(
                    input_=80, output=20, cache_read=4, cache_write=0, reasoning=12
                )
            ),
        ],
    )

    total = derive_cost_from_pi(run_dir)["phases"]["total"]

    # Lead 100/50/10/5 (no reasoning) + compaction 80/20/4/0 with reasoning=12:
    # the compaction's thinking (12) is split out of its output (20 -> 8).
    assert total["input_tokens"] == 180
    assert total["output_tokens"] == 58
    assert total["reasoning_tokens"] == 12
    assert total["cache_read_tokens"] == 14
    assert total["cache_write_tokens"] == 5
    # The compaction counts as a compaction, NEVER a turn: 1 assistant turn only.
    assert total["turns"] == 1
    assert total["compactions"] == 1
    assert total["agents"]["lead"]["turns"] == 1
    # Billed on the lead's model, so _priced dollars include its tokens.
    assert total["agents"]["lead"]["input_tokens"] == 180
    assert total["models"][LEAD_MODEL] == {
        "input_tokens": 180,
        "output_tokens": 58,
        "reasoning_tokens": 12,
        "cache_read_tokens": 14,
        "cache_write_tokens": 5,
        "turns": 1,
        "agents": 1,
        "price": None,
    }

    lead_card, _, _ = _register_cards()
    priced = runner_mod._priced({"total": total}, lead_card)["total"]
    # 180*2 + 70*10 + 14*0.5 + 5*2.5 = 1079.5 / 1e6
    assert priced["cost_usd"] == pytest.approx(0.0010795, abs=1e-12)


def test_usage_counts_splits_reasoning_out_of_output() -> None:
    """``reasoning`` is disjoint from ``output``; edge cases clamp safely."""
    # Split: output 100 = 60 answers + 40 thinking.
    assert _usage_counts({"input": 1000, "output": 100, "reasoning": 40}) == {
        "input_tokens": 1000,
        "output_tokens": 60,
        "reasoning_tokens": 40,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    # Reasoning absent -> all output is answers, zero thinking.
    assert _usage_counts({"input": 10, "output": 100}) == {
        "input_tokens": 10,
        "output_tokens": 100,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    # reasoning > output: output unchanged, reasoning kept (no negative output).
    assert _usage_counts({"input": 10, "output": 20, "reasoning": 50}) == {
        "input_tokens": 10,
        "output_tokens": 20,
        "reasoning_tokens": 50,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    # Negative reasoning clamps to 0 and leaves output untouched.
    assert _usage_counts({"input": 10, "output": 20, "reasoning": -5}) == {
        "input_tokens": 10,
        "output_tokens": 20,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }


def test_pi_helper_reasoning_is_recovered_from_its_own_messages(
    tmp_path: Path,
) -> None:
    """Regression: Pi's subagent extension drops helper reasoning from aggregate usage.

    Pi's aggregate ``details.results[].usage`` has no ``reasoning`` field, but
    each helper message's own ``usage`` still carries it. The reader recovers
    the helper's thinking from ``messages`` so answers and thinking stay
    disjoint in the five kinds (the helper's output 80 = 40 answers + 40
    thinking from messages 15 + 25).
    """
    run_dir = tmp_path / "cell-0000"
    _write_session(
        run_dir,
        [
            _entry(_assistant(usage=_usage(input_=100, output=50, reasoning=20)), "a1"),
            _entry(
                _subagent_tool_result(
                    call_id="call_1",
                    results=[
                        _helper_result(
                            agent="gather",
                            model=SMALL_MODEL,
                            usage=_usage(
                                input_=300, output=80, cache_read=0, cache_write=0
                            ),
                            turns=2,
                            messages=[
                                {
                                    "role": "assistant",
                                    "content": [{"type": "text", "text": "ok"}],
                                    "usage": {
                                        "input": 150,
                                        "output": 40,
                                        "cacheRead": 0,
                                        "cacheWrite": 0,
                                        "reasoning": 15,
                                    },
                                    "timestamp": 1,
                                },
                                {
                                    "role": "assistant",
                                    "content": [{"type": "text", "text": "ok"}],
                                    "usage": {
                                        "input": 150,
                                        "output": 40,
                                        "cacheRead": 0,
                                        "cacheWrite": 0,
                                        "reasoning": 25,
                                    },
                                    "timestamp": 2,
                                },
                            ],
                        )
                    ],
                ),
                "t1",
                "a1",
            ),
        ],
    )

    total = derive_cost_from_pi(run_dir)["phases"]["total"]
    # input 100+300 | answers (50-20)+(80-40) | thinking 20+(15+25)
    assert total["input_tokens"] == 400
    assert total["output_tokens"] == 70
    assert total["reasoning_tokens"] == 60
    assert total["cache_read_tokens"] == 0
    assert total["cache_write_tokens"] == 0
    assert total["turns"] == 3


def test_the_lead_is_the_parentless_session_not_a_child(tmp_path: Path) -> None:
    """A newer child session (parentSession set) is never billed as the lead."""
    run_dir = tmp_path / "cell-0000"
    _write_session(
        run_dir,
        _lead_entries(),
        relative="sessions/--work--/2026-12-30T00-00-00-000Z_ses_pi_lead.jsonl",
    )
    child = _write_session(
        run_dir,
        [
            _entry(
                _assistant(
                    usage=_usage(input_=1_000_000, output=1_000_000),
                    provider="cloud",
                    model="big",
                ),
                "a1",
            )
        ],
        header=_header(
            id="ses_pi_child",
            parentSession="/sessions/--work--/2026-12-30T00-00-00-000Z_ses_pi_lead.jsonl",
        ),
        relative="sessions/--work--/2026-12-30T00-00-01-000Z_ses_pi_child.jsonl",
    )
    # The child is NEWER: mtime alone must not pick it.
    import os

    lead_path = (
        run_dir
        / "pi-session"
        / "sessions/--work--/2026-12-30T00-00-00-000Z_ses_pi_lead.jsonl"
    )
    os.utime(lead_path, (1_000_000, 1_000_000))
    os.utime(child, (2_000_000, 2_000_000))

    total = derive_cost_from_pi(run_dir)["phases"]["total"]
    assert total["input_tokens"] == 1_100
    assert total["turns"] == 9


def test_absent_export_never_invents_a_bill(tmp_path: Path) -> None:
    """No pi-session tree -> no phases at all (absent, never zero)."""
    run_dir = tmp_path / "cell-0000"
    run_dir.mkdir()
    assert derive_cost_from_pi(run_dir) == {"phases": {}, "paused_seconds": None}
    meta = derive_cost_meta_pi(run_dir)
    assert meta == {
        "model": None,
        "provider": None,
        "terminal_reason": None,
        "cell_wall_seconds": None,
        "measured_wall_seconds": None,
        "compactions": {"count": 0, "positions": []},
    }

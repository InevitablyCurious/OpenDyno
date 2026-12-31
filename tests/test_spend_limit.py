"""THE SPEND LIMIT (harness/adapters/challenge/spend.py): a run that has cost what its
owner allowed is over. A turn that ended by itself is still graded; a turn in which the
limit is reached is stopped; and after that nothing more is sent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import harness.adapters.challenge.runner as runner_mod
from harness.adapters.challenge import ChallengeRunner
from harness.model_card import Price, use_cards
from harness.serve_client import SPEND_LIMIT_WAIT_REASON, ServeClientError
from harness.serve_transport import billed_tokens
from tests._model_card import TEST_MODEL, make_card
from tests._serve_drive_fakes import (
    TASK_DIR,
    _FakeCell,
    _FakeServeClient,
    _one_layer_phase,
    _pack_factory,
)
from tests.test_challenge_cell_loop import _make_runner as _cell_runner
from tests.test_challenge_cell_loop import _patch_fake_docker, _stats
from tests.test_turn_stall_timeout import _FakeClient

#: One dollar a million, whatever the kind: a million tokens is a dollar.
A_DOLLAR = Price(1, 1, 1, 1)


def _call(*, input: int = 0, output: int = 0, kind: str = "assistant") -> dict:
    return {
        "type": kind,
        "finish": "stop",
        "content": [],
        "tokens": {"input": input, "output": output, "cache": {}},
    }


class _Live:
    def __init__(self) -> None:
        self.notices: list[tuple[str, dict[str, Any]]] = []
        self.kinds: list[str] = []

    def notice(self, _source: str, event: str, **fields: Any) -> bool:
        self.notices.append((event, fields))
        return True

    def emit(self, kind: str, **_fields: Any) -> bool:
        self.kinds.append(kind)
        return True


class _Client(_FakeServeClient):
    """The shared fake, whose waits note whether they were given a limit to watch."""

    def __init__(self, spent: int = 0) -> None:
        super().__init__()
        self.watched: list[Any] = []
        self.metrics_result = {"turns": 1, "output_tokens": 5}
        if spent:
            self._messages.append(_call(input=spent))

    def wait_idle_detailed(self, session_id: str, **kwargs: Any) -> tuple[bool, str]:
        self.watched.append(kwargs.get("spend_limit_reached"))
        return super().wait_idle_detailed(session_id, **kwargs)


def _runner(tmp_path: Path, limit: float | None, **over: Any) -> ChallengeRunner:
    runner = ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model=TEST_MODEL,
        variant="a",
        completion_grace_s=2,
        price=A_DOLLAR,
        spend_limit_usd=limit,
        **over,
    )
    runner._live = _Live()
    return runner


def _drive(runner: ChallengeRunner, client: _Client, cell: _FakeCell | None = None):
    return runner._run_serve(
        active_cell=cell or _FakeCell(),
        client=client,
        session_id="ses",
        prompt="build it",
        run_label="cell",
        phase="initial-chunk-1",
        new_phase=True,
    )


# ── what a run has cost so far ───────────────────────────────────────────────


def test_every_call_is_billed_clean_ups_and_all() -> None:
    messages = [
        {"type": "user", "text": "hi"},
        {
            "type": "assistant",
            "tokens": {
                "input": 10,
                "output": 20,
                "reasoning": 30,
                "cache": {"read": 40, "write": 50},
            },
        },
        {"type": "assistant", "tokens": None},
        {
            "type": "compaction",
            "tokens": {"input": 1, "output": 2, "reasoning": 3, "cache": {"read": 4}},
        },
        "not a message",
    ]
    assert billed_tokens(messages) == {
        "input_tokens": 11,
        "output_tokens": 22,
        "reasoning_tokens": 33,
        "cache_read_tokens": 44,
        "cache_write_tokens": 50,
    }
    assert set(billed_tokens([]).values()) == {0}


def test_the_helpers_calls_count_too(tmp_path: Path) -> None:
    runner = _runner(tmp_path, 3)
    client = _Client()
    client.children_ids = ["h1", "h2"]
    client.messages_by_session = {
        "ses": [_call(input=1_000_000)],
        "h1": [_call(output=1_000_000)],
        "h2": [_call(output=999_999)],
    }
    assert runner._spent_usd(client, "ses") == pytest.approx(2.999999)
    assert not runner._spend_limit_reached(client, "ses")
    client.messages_by_session["h2"].append(_call(output=1))
    assert runner._spend_limit_reached(client, "ses"), "at the limit is reached"


def test_no_limit_asks_nothing_and_a_failed_read_decides_nothing(tmp_path) -> None:
    class Down(_Client):
        def get_messages(self, session_id: str) -> list[dict[str, Any]]:
            raise ServeClientError("not now")

    assert not _runner(tmp_path, None)._spend_limit_reached(Down(), "ses")
    assert not _runner(tmp_path, 1)._spend_limit_reached(Down(), "ses")


@pytest.mark.parametrize(
    ("price", "limit", "says"),
    [
        (A_DOLLAR, 0, "above|> 0"),
        (A_DOLLAR, -1, "above|> 0"),
        (None, 5, "needs the price of"),
        (Price(1, None), 5, "needs the price of"),
    ],
)
def test_a_limit_nobody_can_keep_is_refused(tmp_path, price, limit, says) -> None:
    with pytest.raises(ValueError, match=says):
        _cell_runner(tmp_path, price=price, spend_limit_usd=limit)


def test_a_limit_with_an_unpriced_helper_is_refused_by_name(tmp_path) -> None:
    lead = make_card(TEST_MODEL, price={"in": 1, "out": 1})
    helper = make_card("local-llm-proxy/helper-unpriced")
    use_cards(lead, [helper], {"gather": helper.full_name})
    with pytest.raises(
        ValueError, match="needs the price of local-llm-proxy/helper-unpriced"
    ):
        _runner(tmp_path, 5)


def test_a_limit_with_every_helper_priced_is_accepted(tmp_path) -> None:
    lead = make_card(TEST_MODEL, price={"in": 1, "out": 1})
    helper = make_card("local-llm-proxy/helper-priced", price={"in": 1, "out": 1})
    use_cards(lead, [helper], {"gather": helper.full_name})
    _runner(tmp_path, 5)


# ── the drive ────────────────────────────────────────────────────────────────


def test_without_a_limit_a_drive_is_what_it_was(tmp_path: Path) -> None:
    client = _Client(spent=10**12)
    stats = _drive(_runner(tmp_path, None), client)
    assert client.watched == [None]
    assert len(client.sent_prompts) == 1
    assert not stats.spend_limit_reached


def test_a_run_that_has_cost_its_limit_gets_no_new_message(tmp_path: Path) -> None:
    runner = _runner(tmp_path, 1, compact_line=70)
    client = _Client(spent=1_000_000)
    stats = _drive(runner, client)
    assert client.sent_prompts == []
    assert client.compact_calls == [], "a clean-up costs money too"
    assert stats.spend_limit_reached
    assert (stats.exit_code, stats.killed_reason, stats.turns) == (0, None, 0)
    assert "phase.start" not in runner._live.kinds, "no step was opened"
    [(event, fields)] = runner._live.notices
    assert event == "spend_limit"
    assert fields["detail"] == {"phase": "initial-chunk-1", "limit_usd": 1.0}


def test_a_turn_that_ends_by_itself_is_kept_and_only_then_nothing_follows(
    tmp_path: Path,
) -> None:
    runner = _runner(tmp_path, 1)
    client = _Client(spent=999_999)
    client.assistant_terminal_script = [{"tokens": {"input": 5}}]
    first = _drive(runner, client)
    assert not first.spend_limit_reached, "it is graded like any other"
    assert len(client.sent_prompts) == 1
    assert _drive(runner, client).spend_limit_reached
    assert len(client.sent_prompts) == 1


def test_a_turn_in_which_the_limit_is_reached_is_stopped(tmp_path: Path) -> None:
    runner = _runner(tmp_path, 1)
    client = _Client()
    client.children_ids = ["helper"]
    client.messages_by_session["helper"] = []
    client.wait_script = [(False, SPEND_LIMIT_WAIT_REASON)]
    cell = _FakeCell()
    stats = _drive(runner, client, cell)
    assert client.aborted_sessions[-1] == "ses"
    assert "helper" in client.aborted_sessions, "its helpers are stopped with it"
    assert cell.kill_calls == 1
    assert stats.spend_limit_reached
    assert (stats.exit_code, stats.killed_reason) == (0, None)
    assert stats.output_tokens == 5, "what it used is counted"
    assert len(client.sent_prompts) == 1, "and nobody nudges it on"
    assert [event for event, _ in runner._live.notices] == ["spend_limit"]
    # What the wait was given really looks at the bill.
    assert client.watched[0]() is False
    client._messages.append(_call(input=1_000_000))
    assert client.watched[0]() is True


def test_a_stalled_turn_is_not_sent_again_over_the_limit(tmp_path: Path) -> None:
    runner = _runner(tmp_path, 1)
    client = _Client(spent=999_999)
    client.wait_script = [(False, "stalled"), (True, "idle")]
    client.assistant_terminal_script = [{"tokens": {"input": 1}}]
    stats = _drive(runner, client)
    assert len(client.sent_prompts) == 1
    assert stats.spend_limit_reached


def test_a_build_step_hands_the_ending_on_and_is_not_given_again(tmp_path) -> None:
    client = _Client()
    client.wait_script = [(False, SPEND_LIMIT_WAIT_REASON)]
    stats = _runner(tmp_path, 1)._run_serve_chunked(
        active_cell=_FakeCell(),
        client=client,
        session_id="ses",
        prompts=["step 1", "step 2"],
        run_label="cell",
        code_state=lambda: "unchanged",
    )
    assert stats.spend_limit_reached
    assert (stats.exit_code, stats.killed_reason) == (0, None)
    assert [text for _, text in client.sent_prompts] == ["step 1"]


# ── the wait ─────────────────────────────────────────────────────────────────


def test_the_wait_ends_when_the_bill_says_so() -> None:
    asked: list[int] = []

    def reached() -> bool:
        asked.append(1)
        return len(asked) == 3

    client = _FakeClient(advancing=True, streaming=True)
    assert client.wait_idle_detailed(
        "ses", progress_interval_s=0.001, spend_limit_reached=reached
    ) == (False, SPEND_LIMIT_WAIT_REASON)
    assert len(asked) == 3


def test_a_turn_that_is_over_is_over_whatever_it_cost() -> None:
    client = _FakeClient(busy=False)
    assert client.wait_idle_detailed(
        "ses", settle_s=0, spend_limit_reached=lambda: True
    ) == (True, "idle")


# ── the run ──────────────────────────────────────────────────────────────────


def test_a_run_ends_at_its_limit_with_what_it_has_shown(monkeypatch, tmp_path) -> None:
    """In the build: nothing is graded. In a repair: the last grade stands."""
    for in_repair in (False, True):
        runner = _cell_runner(tmp_path / str(in_repair))
        _patch_fake_docker(monkeypatch)
        monkeypatch.setattr(runner_mod, "PromptPack", _pack_factory(_one_layer_phase()))
        grades: list[int] = []

        def _gate(**_kwargs: Any) -> dict[str, Any]:
            grades.append(1)  # noqa: B023
            check = "[F15] REQ-SAME-ORIGIN — the app works on either host name"
            return {
                "verdict": "FAIL",
                "conformed": True,
                "problems": [{"check": check}],
                "failed_gates": [check],
            }

        def _turn(**kwargs: Any):
            building = str(kwargs["phase"]).startswith("initial-chunk-")
            return _stats(spend_limit_reached=building is not in_repair)  # noqa: B023

        monkeypatch.setattr(runner, "_run_gate_report", _gate)
        monkeypatch.setattr(runner, "_run_serve", _turn)
        result = runner._run_cell_impl(
            run_label="limit",
            run_dir=tmp_path / f"run-{in_repair}",
            task_id="backgammon",
        )
        assert result.verdict == "FAIL"
        assert result.termination_reason == "spend_limit"
        assert result.attempts_to_green == "SPEND_LIMIT"
        assert len(grades) == int(in_repair)

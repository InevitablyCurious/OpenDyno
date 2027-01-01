"""Unit tests for the pretend model's usage normalisation."""

from __future__ import annotations

from tests.conformance.shared.pretend_model import _normalise_usage
from tests.conformance.shared.rows import _chat_step, _tool_step, _usage_step


def test_defaults_emit_zero_detail_objects() -> None:
    usage = _normalise_usage({"prompt_tokens": 100, "completion_tokens": 20})
    assert usage == {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 0},
    }


def test_explicit_cached_and_reasoning_go_to_detail_objects() -> None:
    usage = _normalise_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "cached_tokens": 400,
            "reasoning_tokens": 50,
        }
    )
    assert usage["prompt_tokens_details"] == {"cached_tokens": 400}
    assert usage["completion_tokens_details"] == {"reasoning_tokens": 50}
    # The detail counts never alter the total (prompt + completion).
    assert usage["total_tokens"] == 1200


def test_raw_details_pass_through_and_convenience_overrides() -> None:
    passed = _normalise_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "prompt_tokens_details": {"cached_tokens": 10, "audio_tokens": 7},
            "completion_tokens_details": {"reasoning_tokens": 30, "accepted": 2},
        }
    )
    assert passed["prompt_tokens_details"] == {
        "cached_tokens": 10,
        "audio_tokens": 7,
    }
    assert passed["completion_tokens_details"] == {
        "reasoning_tokens": 30,
        "accepted": 2,
    }
    overridden = _normalise_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "cached_tokens": 400,
            "reasoning_tokens": 50,
            "prompt_tokens_details": {"cached_tokens": 10, "audio_tokens": 7},
            "completion_tokens_details": {"reasoning_tokens": 30, "accepted": 2},
        }
    )
    assert overridden["prompt_tokens_details"] == {
        "cached_tokens": 400,
        "audio_tokens": 7,
    }
    assert overridden["completion_tokens_details"] == {
        "reasoning_tokens": 50,
        "accepted": 2,
    }


def test_detail_counts_clamp_to_token_limits() -> None:
    over = _normalise_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "cached_tokens": 500,
            "reasoning_tokens": 99,
        }
    )
    assert over["prompt_tokens_details"] == {"cached_tokens": 100}
    assert over["completion_tokens_details"] == {"reasoning_tokens": 10}

    negative = _normalise_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "cached_tokens": -5,
            "reasoning_tokens": -1,
        }
    )
    assert negative["prompt_tokens_details"] == {"cached_tokens": 0}
    assert negative["completion_tokens_details"] == {"reasoning_tokens": 0}

    zero_completion = _normalise_usage(
        {"prompt_tokens": 100, "completion_tokens": 0, "reasoning_tokens": 25}
    )
    assert zero_completion["completion_tokens_details"] == {"reasoning_tokens": 0}

    # Raw detail counts obey the same clamp.
    raw_over = _normalise_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "completion_tokens_details": {"reasoning_tokens": 50},
        }
    )
    assert raw_over["completion_tokens_details"] == {"reasoning_tokens": 10}


def test_step_builders_include_detail_counts_only_when_given() -> None:
    plain = _usage_step({}, prompt_tokens=10, completion_tokens=5)
    assert plain["usage"] == {"prompt_tokens": 10, "completion_tokens": 5}

    detailed = _usage_step(
        {},
        prompt_tokens=10,
        completion_tokens=5,
        cached_tokens=4,
        reasoning_tokens=2,
    )
    assert detailed["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cached_tokens": 4,
        "reasoning_tokens": 2,
    }

    chat = _chat_step(
        "hi",
        prompt_tokens=10,
        completion_tokens=5,
        cached_tokens=3,
        reasoning_tokens=1,
    )
    assert chat["content"] == "hi"
    assert chat["usage"]["cached_tokens"] == 3
    assert chat["usage"]["reasoning_tokens"] == 1

    tool = _tool_step(
        [],
        prompt_tokens=10,
        completion_tokens=5,
        cached_tokens=3,
        reasoning_tokens=1,
    )
    assert tool["tool_calls"] == []
    assert tool["usage"]["cached_tokens"] == 3
    assert tool["usage"]["reasoning_tokens"] == 1

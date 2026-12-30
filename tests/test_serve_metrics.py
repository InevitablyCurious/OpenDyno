"""Hermetic unit tests for harness.serve_client metrics and classification.

No live server, no docker, no model. Covers build_prompt_body,
classify_step_finish_reason, extract_transcript_metrics,
classify_transport_anomaly, founder_attach_command, the ServeClient.metrics()
window and the _http_json/_http_status error-wrap seam. Never hits the
network.
"""

import urllib.error

import pytest

from harness.serve_client import (
    ServeClient,
    ServeClientError,
    build_prompt_body,
    classify_step_finish_reason,
    classify_transport_anomaly,
    extract_transcript_metrics,
    founder_attach_command,
)
from harness.serve_transport import billed_tokens


# ---------------------------------------------------------------------------
# build_prompt_body
# ---------------------------------------------------------------------------
def test_build_prompt_body_shape():
    assert build_prompt_body("hello world") == {"text": "hello world"}


# ---------------------------------------------------------------------------
# classify_step_finish_reason
# ---------------------------------------------------------------------------
def test_classify_step_finish_reason_stop():
    assert classify_step_finish_reason("stop") == "stop"


def test_classify_step_finish_reason_length():
    assert classify_step_finish_reason("length") == "length"


def test_classify_step_finish_reason_truncation_values():
    assert classify_step_finish_reason("unknown") == "unknown"
    assert classify_step_finish_reason("stream-incomplete") == "stream-incomplete"


def test_classify_step_finish_reason_default():
    assert classify_step_finish_reason(None) == "unknown"
    assert classify_step_finish_reason("unrecognized") == "unknown"


def test_classify_step_finish_reason_tool_calls():
    # opencode's normal tool-call turn close is NOT a truncation signal.
    assert classify_step_finish_reason("tool-calls") == "tool-calls"
    assert classify_step_finish_reason("tool_calls") == "tool-calls"


def test_classify_step_finish_reason_error():
    assert classify_step_finish_reason("error") == "error"


# ---------------------------------------------------------------------------
# extract_transcript_metrics
# ---------------------------------------------------------------------------
def _realistic_transcript():
    return [
        {
            "id": "m0",
            "type": "user",
            "text": "do it",
            "time": {"created": 1},
        },
        {
            "id": "m1",
            "type": "assistant",
            "agent": "build",
            "model": {"id": "m", "providerID": "p"},
            "tokens": {
                "input": 50,
                "output": 30,
                "reasoning": 12,
                "cache": {"read": 1000, "write": 400},
            },
            "finish": "stop",
            "cost": 0.01,
            "content": [
                {"type": "reasoning", "text": "thinking"},
                {"type": "text", "text": "answer"},
            ],
            "time": {"created": 2, "completed": 3},
        },
        {
            "id": "m2",
            "type": "assistant",
            "agent": "build",
            "model": {"id": "m", "providerID": "p"},
            "tokens": {"input": 70, "output": 20, "reasoning": 4},
            "finish": "length",
            "cost": 0.005,
            "content": [],
            "time": {"created": 4, "completed": 5},
        },
        {
            "id": "m3",
            "type": "assistant",
            "agent": "build",
            "model": {"id": "m", "providerID": "p"},
            "tokens": {"input": 100, "output": 5, "reasoning": 0},
            "finish": "error",
            "cost": 0.001,
            "error": {
                "type": "UnknownError",
                "message": "boom",
                "status": 503,
            },
            "content": [],
            "time": {"created": 6, "completed": 7},
        },
    ]


def test_extract_transcript_metrics_realistic():
    m = extract_transcript_metrics(_realistic_transcript())
    # assistant messages: m1(stop), m2(length), m3(error) -> 3 real turns
    assert m["turns"] == 3
    # max input across assistants: 50,70,100 -> 100
    assert m["input_tokens"] == 100
    # sum output: 30+20+5
    assert m["output_tokens"] == 55
    # sum reasoning: 12+4+0
    assert m["reasoning_tokens"] == 16
    # CACHE IS SUMMED, NOT MAXED — every turn is billed for its own cache read,
    # so the cumulative bill is the sum. Only the first assistant carries a
    # cache block; the other two have none and contribute 0 rather than raising.
    assert m["cache_read_tokens"] == 1000
    assert m["cache_write_tokens"] == 400
    # sum cost: 0.01+0.005+0.001
    assert abs(m["cost_usd"] - 0.016) < 1e-9
    # m2's length finish is BELOW the cap (output 20 + reasoning 4 << 32000):
    # a genuine provider truncation. m3's finish is "error", not a truncation.
    assert m["provider_truncations"] == 1
    assert m["cap_cutoffs"] == 0
    # last assistant finish seen is m3's "error"
    assert m["last_finish"] == "error"
    # 2.7.0 has no distinct error content part; the error lives on the message.
    assert m["error_parts"] == 0
    assert m["info_errors"] == 1
    # status 503 is a service refusal (not a request-fault status).
    assert m["service_refusals"] == 1
    assert m["error_texts"] == ["UnknownError boom"]
    assert m["guard_aborted_turns"] == 0
    assert m["finalize_timeouts"] == 0
    assert m["assistant_messages"] == 3
    assert m["user_messages"] == 1


def test_extract_transcript_metrics_ignores_empty_placeholder():
    # One bare assistant placeholder (no tokens/text/tool) + one real assistant
    # message carrying a text content entry -> turns == 1.
    transcript = [
        {
            "id": "p1",
            "type": "assistant",
            "finish": "stop",
            "content": [],
        },
        {
            "id": "p2",
            "type": "assistant",
            "finish": "stop",
            "tokens": {"output": 0, "reasoning": 0},
            "content": [{"type": "text", "text": "real answer"}],
        },
    ]
    m = extract_transcript_metrics(transcript)
    assert m["turns"] == 1
    assert m["assistant_messages"] == 2


def test_extract_transcript_metrics_empty():
    m = extract_transcript_metrics([])
    assert m == {
        "turns": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "billed": billed_tokens([]),
        "cost_usd": 0.0,
        "provider_truncations": 0,
        "cap_cutoffs": 0,
        "last_finish": None,
        "error_parts": 0,
        "info_errors": 0,
        "service_refusals": 0,
        "guard_aborted_turns": 0,
        "finalize_timeouts": 0,
        "error_texts": [],
        "assistant_messages": 0,
        "user_messages": 0,
    }


def test_extract_transcript_metrics_malformed():
    # Non-list / list of non-dicts / missing keys must not raise.
    assert extract_transcript_metrics(None)["turns"] == 0
    m = extract_transcript_metrics([None, "nope", 42, {"type": None}])
    assert m["assistant_messages"] == 0
    assert m["user_messages"] == 0
    assert m["turns"] == 0


def test_extract_transcript_metrics_missing_keys():
    # Bare assistant placeholder: no tokens, no text/tool -> NOT a turn, but
    # the missing keys must not raise and must default to safe zeros.
    msg = {"type": "assistant", "content": []}
    m = extract_transcript_metrics([msg])
    assert m["turns"] == 0
    assert m["input_tokens"] == 0
    assert m["output_tokens"] == 0
    assert m["last_finish"] == "unknown"  # finish None -> classified "unknown"


def test_extract_transcript_metrics_tool_calls_not_truncation():
    # A tool-calls finish is a normal turn close, not a truncation.
    transcript = [
        {
            "type": "assistant",
            "finish": "tool-calls",
            "tokens": {"input": 10, "output": 5},
            "content": [{"type": "tool", "id": "t1"}],
        }
    ]
    m = extract_transcript_metrics(transcript)
    assert m["provider_truncations"] == 0
    assert m["cap_cutoffs"] == 0
    assert m["last_finish"] == "tool-calls"


# ---------------------------------------------------------------------------
# cap-cut-off split: provider_truncations vs cap_cutoffs
# ---------------------------------------------------------------------------
def _finish_transcript(output: int, reasoning: int, reason: str):
    """One assistant message whose ``finish`` carries ``reason``."""
    return [
        {
            "id": "m1",
            "type": "assistant",
            "finish": reason,
            "tokens": {"input": 200, "output": output, "reasoning": reasoning},
            "content": [{"type": "text", "text": "partial work"}],
        }
    ]


def test_length_finish_at_cap_is_cap_cutoff():
    # output+reasoning == 32000 (the built-in cap): opencode cut the turn at
    # its output cap — a cap cut-off, NOT a provider truncation.
    m = extract_transcript_metrics(_finish_transcript(31_990, 10, "length"))
    assert m["provider_truncations"] == 0
    assert m["cap_cutoffs"] == 1
    assert m["last_finish"] == "length"


def test_length_finish_above_cap_is_cap_cutoff():
    m = extract_transcript_metrics(_finish_transcript(32_000, 500, "length"))
    assert m["provider_truncations"] == 0
    assert m["cap_cutoffs"] == 1


def test_length_finish_below_cap_is_provider_truncation():
    # A length finish well BELOW the cap is the provider itself stopping short.
    m = extract_transcript_metrics(_finish_transcript(1_200, 300, "length"))
    assert m["provider_truncations"] == 1
    assert m["cap_cutoffs"] == 0


def test_only_length_finish_is_a_truncation():
    # 2.7.0 finish values are stop/tool-calls/length/error. The old
    # "unknown"/"stream-incomplete" reasons are no longer finish values, and
    # only a `length` finish below the cap counts as a provider truncation.
    m = extract_transcript_metrics(
        _finish_transcript(500, 0, "unknown")
        + _finish_transcript(500, 0, "stream-incomplete")
        + _finish_transcript(500, 0, "stop")
        + _finish_transcript(500, 0, "error")
    )
    assert m["provider_truncations"] == 0
    assert m["cap_cutoffs"] == 0
    assert m["last_finish"] == "error"


def test_explicit_output_cap_parameter_moves_the_boundary():
    # The cap is a parameter: the same 1500-token length finish is a cap
    # cut-off when the run's effective cap is 1500.
    m = extract_transcript_metrics(
        _finish_transcript(1_200, 300, "length"), output_cap=1_500
    )
    assert m["provider_truncations"] == 0
    assert m["cap_cutoffs"] == 1


def test_classify_transport_anomaly_cap_cutoff_is_truncated():
    assert classify_transport_anomaly(
        {"provider_truncations": 0, "cap_cutoffs": 1, "error_parts": 0}
    ) == ("truncated", "stream-incomplete")


# ---------------------------------------------------------------------------
# per-message token helpers (cap-cutoff trigger)
# ---------------------------------------------------------------------------
def test_message_token_helpers():
    from harness.serve_transport import (
        last_assistant_message,
        message_generation_tokens,
        message_has_tool_part,
    )

    msg = {
        "id": "m1",
        "type": "assistant",
        "tokens": {
            "input": 50,
            "output": 30,
            "reasoning": 12,
            "cache": {"read": 1000, "write": 400},
        },
        "content": [{"type": "tool", "id": "t1"}],
    }
    assert message_generation_tokens(msg) == (30, 12)
    assert message_has_tool_part(msg) is True
    assert message_has_tool_part({"type": "assistant", "content": []}) is False

    bare = {"type": "assistant"}
    transcript = [{"type": "user"}, msg, bare]
    assert last_assistant_message(transcript) is bare
    assert last_assistant_message([]) is None
    # Malformed input must not raise.
    assert message_generation_tokens("nope") == (0, 0)
    assert message_has_tool_part(42) is False


# ---------------------------------------------------------------------------
# classify_transport_anomaly
# ---------------------------------------------------------------------------
def test_classify_transport_anomaly_truncated():
    assert classify_transport_anomaly(
        {"provider_truncations": 1, "error_parts": 0}
    ) == (
        "truncated",
        "stream-incomplete",
    )


def test_classify_transport_anomaly_error():
    assert classify_transport_anomaly(
        {"provider_truncations": 0, "info_errors": 1}
    ) == (
        "transport_error",
        "error_event",
    )


def test_classify_transport_anomaly_clean():
    assert classify_transport_anomaly(
        {"provider_truncations": 0, "error_parts": 0}
    ) == (
        None,
        None,
    )


# ---------------------------------------------------------------------------
# WO-LOOPREC-1: error-text capture + loop-guard classification
# ---------------------------------------------------------------------------
def _loop_killed_transcript():
    """The relay StreamLoopGuard kill as 2.7.0 persists it: the assistant
    message carries ``finish:"error"`` and an ``error`` object, NOT an "error"
    content entry."""
    return [
        {"id": "m0", "type": "user", "text": "fix it", "time": {"created": 1}},
        {
            "id": "m1",
            "type": "assistant",
            "tokens": {"input": 500, "output": 300, "reasoning": 50},
            "finish": "error",
            "cost": 0.0,
            "error": {
                "type": "UnknownError",
                "message": "relay: generation loop detected (<request-id>)",
            },
            "content": [
                {"type": "text", "text": "repeated repeated repeated"},
            ],
            "time": {"created": 2, "completed": 3},
        },
    ]


def test_extract_transcript_metrics_captures_info_error_text():
    m = extract_transcript_metrics(_loop_killed_transcript())
    assert m["info_errors"] == 1
    assert m["error_parts"] == 0
    assert len(m["error_texts"]) == 1
    assert "generation loop detected" in m["error_texts"][0]
    # The killed message carries a text part -> it is a real turn, so the
    # turn-aligned exclusion count records it (WO-TURNACCT-1).
    assert m["guard_aborted_turns"] == 1
    assert m["finalize_timeouts"] == 0
    # The looped turn still meters (turn accounting unchanged).
    assert m["turns"] == 1
    assert m["output_tokens"] == 300


def test_extract_transcript_metrics_error_texts_bounded():
    long_msg = "x" * 500 + " relay_loop_detected"
    msgs = [
        {
            "type": "assistant",
            "error": {"type": "UnknownError", "message": long_msg},
            "content": [],
        }
        for _ in range(12)
    ]
    m = extract_transcript_metrics(msgs)
    assert m["info_errors"] == 12  # count is exact
    assert len(m["error_texts"]) == 8  # capture is capped
    assert all(len(t) <= 240 for t in m["error_texts"])  # and truncated
    # Turn-aligned: a killed message with no text/tool content is not a real
    # turn, so it must NOT enter the exclusion count (WO-TURNACCT-1) — the
    # subtraction downstream keys on ``turns``, which never counted these.
    assert m["guard_aborted_turns"] == 0


def test_extract_transcript_metrics_guard_aborted_count_is_exact_and_turn_aligned():
    # 12 guard-killed REAL turns (a text content entry each): the exclusion
    # count is exact even though the error_texts capture caps at 8.
    msgs = [
        {
            "type": "assistant",
            "error": {
                "type": "UnknownError",
                "message": "relay: generation loop detected (<request-id>)",
            },
            "content": [{"type": "text", "text": "repeated"}],
        }
        for _ in range(12)
    ]
    m = extract_transcript_metrics(msgs)
    assert m["guard_aborted_turns"] == 12
    assert m["turns"] == 12
    assert len(m["error_texts"]) == 8


def test_extract_transcript_metrics_finalize_timeout_counted_separately():
    m = extract_transcript_metrics(
        [
            {
                "type": "assistant",
                "error": {
                    "type": "UnknownError",
                    "message": "relay: upstream completed but the stream "
                    "did not finalize within 30000ms (<request-id>)",
                },
                "content": [{"type": "text", "text": "partial work"}],
            }
        ]
    )
    assert m["finalize_timeouts"] == 1
    assert m["guard_aborted_turns"] == 0


def test_extract_transcript_metrics_error_text_still_captured():
    # 2.7.0 has no "error" content part; the assistant's `error` object carries
    # type + message, and the type is prefixed onto the verbatim text.
    m = extract_transcript_metrics(
        [
            {
                "type": "assistant",
                "error": {
                    "type": "UnknownError",
                    "message": "relay_loop_detected n=40 limit=3",
                },
                "content": [],
            }
        ]
    )
    assert m["error_parts"] == 0
    assert m["info_errors"] == 1
    assert m["error_texts"] == ["UnknownError relay_loop_detected n=40 limit=3"]


def test_classify_transport_anomaly_loop_guard_from_info_error_text():
    m = extract_transcript_metrics(_loop_killed_transcript())
    assert classify_transport_anomaly(m) == ("guard_abort", "loop_guard")


def test_classify_transport_anomaly_loop_guard_beats_truncation():
    assert classify_transport_anomaly(
        {
            "provider_truncations": 1,
            "error_parts": 0,
            "info_errors": 1,
            "error_texts": ["relay_loop_detected n=40 limit=3"],
        }
    ) == ("guard_abort", "loop_guard")


def test_classify_transport_anomaly_loop_guard_legacy_shape_still_matches():
    # The older proxy build's literal signature (pinned stdout fixture shape)
    # must keep classifying as the guard terminal alongside the live shape.
    assert classify_transport_anomaly(
        {
            "provider_truncations": 0,
            "error_parts": 0,
            "info_errors": 1,
            "error_texts": ["relay_loop_detected n=40 limit=3"],
        }
    ) == ("guard_abort", "loop_guard")


def test_classify_transport_anomaly_finalize_timeout_is_not_loop_guard():
    # The relay's 30s stream-finalize watchdog (observed 2x in the 2026-08-10
    # run's worker DB) is a transport death, NOT a repetition guard kill: it
    # gets its own reason so recovery picks the resume nudge, never the
    # anti-repetition nudge.
    assert classify_transport_anomaly(
        {
            "provider_truncations": 0,
            "error_parts": 0,
            "info_errors": 1,
            "error_texts": [
                "relay: upstream completed but the stream did not finalize "
                "within 30000ms (<request-id>)"
            ],
        }
    ) == ("transport_error", "stream_finalize_timeout")


def test_classify_transport_anomaly_relay_stream_incomplete_is_named():
    """The relay's OTHER stream death gets its own named reason (2026-09-09).

    It used to fall through to the generic ``error_event``, which is NOT in the
    recoverable set — so a stream that died mid-flight ended the phase
    unretried and climbed the cell ledger as an unrecovered anomaly. It is a
    relay terminal exactly like the finalize watchdog, so it is recovered
    exactly like one.
    """
    assert classify_transport_anomaly(
        {
            "provider_truncations": 0,
            "error_parts": 0,
            "info_errors": 1,
            "error_texts": [
                "relay: stream incomplete (a03b34fe888a4c739dbb0fb2c122ec25)"
            ],
        }
    ) == ("transport_error", "relay_stream_incomplete")


def test_classify_transport_anomaly_keys_on_the_relays_typed_codes():
    """The typed `type`/`code` is the primary match, the prose is the fallback.

    ``extract_transcript_metrics`` prefixes the error's type fields onto its
    message, so a relay build that reworded its prose — or dropped it — is
    still classified correctly.
    """
    for typed, expected in (
        ("relay_loop_detected loop_detected", ("guard_abort", "loop_guard")),
        (
            "relay_stream_finalize_timeout stream_finalize_timeout",
            ("transport_error", "stream_finalize_timeout"),
        ),
        (
            "relay_stream_incomplete stream_incomplete",
            ("transport_error", "relay_stream_incomplete"),
        ),
    ):
        assert (
            classify_transport_anomaly(
                {
                    "provider_truncations": 0,
                    "error_parts": 0,
                    "info_errors": 1,
                    "error_texts": [typed],
                }
            )
            == expected
        ), typed


def test_classify_transport_anomaly_unnamed_info_error_is_generic():
    """An error the relay did not name stays the generic, UNRECOVERABLE class.

    This is the boundary of the closed recoverable set: only the relay's own
    terminals are nudged, so an unrecognised error must not acquire a recovery
    by accident.
    """
    assert classify_transport_anomaly(
        {
            "provider_truncations": 0,
            "error_parts": 0,
            "info_errors": 1,
            "error_texts": ["ProviderModelError something went wrong"],
        }
    ) == ("transport_error", "error_event")


# ---------------------------------------------------------------------------
# founder_attach_command
# ---------------------------------------------------------------------------
def test_founder_attach_command():
    assert founder_attach_command(4096) == "opencode --server http://127.0.0.1:4096"
    assert founder_attach_command(4096, "ses_abc") == (
        "opencode --server http://127.0.0.1:4096 --session ses_abc"
    )


def test_metrics_since_windows_the_classification_surface():
    """A killed turn's info.error persists in the transcript FOREVER: the
    cumulative read keeps matching it (metering never forgets), while the
    windowed read — the anomaly-classification surface — excludes it. This is
    the 2026-08-10 chunk-2 fix: a recovered, marker-landing drive must not be
    reclassified by the stale kill."""
    client = ServeClient(base_url="http://127.0.0.1:1", timeout=0.1, poll_interval=0.01)
    messages = [
        {"id": "m0", "type": "user", "text": "chunk one", "time": {"created": 1}},
        {
            "id": "m1",
            "type": "assistant",
            "finish": "error",
            "error": {
                "type": "UnknownError",
                "message": "relay: generation loop detected (req-1)",
            },
            "content": [],
            "time": {"created": 2},
        },
        {"id": "m2", "type": "user", "text": "nudge", "time": {"created": 3}},
        {
            "id": "m3",
            "type": "assistant",
            "finish": "stop",
            "tokens": {"input": 10, "output": 5, "reasoning": 0},
            "content": [
                {
                    "type": "text",
                    "text": "recovered work, carried on from where I stopped",
                }
            ],
            "time": {"created": 4},
        },
    ]
    client.get_messages = lambda session_id: messages  # type: ignore[method-assign]
    cumulative = client.metrics("ses_x")
    assert cumulative["info_errors"] == 1
    assert classify_transport_anomaly(cumulative) == ("guard_abort", "loop_guard")
    windowed = client.metrics("ses_x", since=2)
    assert windowed["info_errors"] == 0
    assert windowed["output_tokens"] == 5
    assert classify_transport_anomaly(windowed) == (None, None)


def test_http_error_wraps_serve_client_error(monkeypatch):
    from harness import serve_client as sc

    def boom(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(sc.urllib.request, "urlopen", boom)
    with pytest.raises(ServeClientError):
        sc._http_json("GET", "http://127.0.0.1:4096/api/session/active")
    with pytest.raises(ServeClientError):
        sc._http_status("POST", "http://127.0.0.1:4096/api/session")

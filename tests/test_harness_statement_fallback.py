"""The harness statement's fallback for opencode carries its helper capabilities.

``harness_statement("opencode", model=...)`` builds the statement with no live
client. When the model has no registered card, ``model_limits`` raises and the
builder falls back to a statement without the model's self-compaction line —
but the harness's fixed helper capability values are still the adapter's own
(opencode 2.7.0 background helpers), not the dataclass defaults.
"""

from __future__ import annotations

from harness.harness_statement import harness_statement


def test_harness_statement_hermes() -> None:
    stmt = harness_statement("hermes", model="openrouter/x")
    assert stmt.name == "hermes"
    assert stmt.session_export == "directory"
    assert stmt.self_compaction == "never"
    assert stmt.helpers == "joined"
    assert stmt.helpers_at_once == 10
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "text"
    assert stmt.helper_kind == "lead-waits"
    assert stmt.helper_levels == 1
    assert stmt.stop_one_helper is True
    assert stmt.helper_admission == "gate"
    assert stmt.screen == "none"
    assert stmt.can_compact is True
    assert stmt.reports_size is True
    assert stmt.event_stream is True
    assert stmt.usage_reporting == "reported"


def test_harness_statement_hermes_without_a_model() -> None:
    stmt = harness_statement("hermes")
    assert stmt.name == "hermes"
    assert stmt.version == "1.1.2"


def test_opencode_statement_fallback_carries_helper_capabilities() -> None:
    # No card is registered for this model, so model_limits raises and the
    # builder takes its except fallback.
    stmt = harness_statement("opencode", model="shop/not-a-real-model")
    assert stmt.helpers == "detached"
    assert stmt.helpers_at_once is None
    assert stmt.helper_context == "live"
    assert stmt.helper_view == "screen"
    assert stmt.helper_levels == 2
    assert stmt.helper_kind == "background"
    assert stmt.allowed_models == ("shop/not-a-real-model",)
    assert stmt.self_compacts_at is None

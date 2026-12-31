"""The cell-start handshake: the RUNNING harness must match what was confirmed.

`_assert_cell_start_handshake` is the decision the runner makes right after it
builds the serve client and before it creates the cell session (and so before
any brief): ask the running serve for its version and the served model's
window, and refuse a mismatch — or an unreadable probe — loudly, with both
values shown.

These tests drive the decision directly with a fake harness whose
`version_probe`/`window_probe` are monkeypatched: no serve, no session, no
model tokens.
"""

from __future__ import annotations

import pytest

from harness.adapters.challenge.runner import (
    _assert_cell_start_handshake,
    _assert_rule_fits,
)
from harness.harness_contract import SELF_REPORTED, HarnessStatement

CONFIRMED_VERSION = "2.7.0"
CONFIRMED_WINDOW = 262_144


class FakeHarness:
    """Duck-typed stand-in for OpencodeHarness; probes must be scripted."""

    def version_probe(self) -> str | None:
        raise AssertionError("test must monkeypatch version_probe")

    def window_probe(self) -> int | None:
        raise AssertionError("test must monkeypatch window_probe")


def _scripted_harness(
    monkeypatch: pytest.MonkeyPatch,
    *,
    version: str | None,
    window: int | None,
) -> tuple[FakeHarness, dict[str, int]]:
    harness = FakeHarness()
    calls = {"version": 0, "window": 0}

    def version_probe() -> str | None:
        calls["version"] += 1
        return version

    def window_probe() -> int | None:
        calls["window"] += 1
        return window

    monkeypatch.setattr(harness, "version_probe", version_probe)
    monkeypatch.setattr(harness, "window_probe", window_probe)
    return harness, calls


def test_both_match_passes_and_returns_the_running_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, calls = _scripted_harness(
        monkeypatch, version=CONFIRMED_VERSION, window=CONFIRMED_WINDOW
    )
    version = _assert_cell_start_handshake(
        harness,
        harness_name="opencode",
        confirmed_version=CONFIRMED_VERSION,
        confirmed_window=CONFIRMED_WINDOW,
    )
    assert version == CONFIRMED_VERSION
    assert calls == {"version": 1, "window": 1}


def test_version_mismatch_raises_showing_both_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, _ = _scripted_harness(
        monkeypatch, version="1.17.0", window=CONFIRMED_WINDOW
    )
    with pytest.raises(RuntimeError) as excinfo:
        _assert_cell_start_handshake(
            harness,
            harness_name="opencode",
            confirmed_version=CONFIRMED_VERSION,
            confirmed_window=CONFIRMED_WINDOW,
        )
    assert str(excinfo.value) == (
        "harness version mismatch before the first brief: confirmed opencode "
        "2.7.0, running '1.17.0' — stop and rebuild the worker image"
    )


def test_window_mismatch_raises_showing_both_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, _ = _scripted_harness(
        monkeypatch, version=CONFIRMED_VERSION, window=131_072
    )
    with pytest.raises(RuntimeError) as excinfo:
        _assert_cell_start_handshake(
            harness,
            harness_name="opencode",
            confirmed_version=CONFIRMED_VERSION,
            confirmed_window=CONFIRMED_WINDOW,
        )
    assert str(excinfo.value) == (
        "harness window mismatch before the first brief: confirmed opencode "
        "262144 tokens, running 131072 — stop and check the model config"
    )


def test_unreadable_version_probe_is_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, _ = _scripted_harness(monkeypatch, version=None, window=CONFIRMED_WINDOW)
    with pytest.raises(RuntimeError, match="version mismatch"):
        _assert_cell_start_handshake(
            harness,
            harness_name="opencode",
            confirmed_version=CONFIRMED_VERSION,
            confirmed_window=CONFIRMED_WINDOW,
        )


def test_unreadable_window_probe_is_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness, _ = _scripted_harness(monkeypatch, version=CONFIRMED_VERSION, window=None)
    with pytest.raises(RuntimeError, match="window mismatch"):
        _assert_cell_start_handshake(
            harness,
            harness_name="opencode",
            confirmed_version=CONFIRMED_VERSION,
            confirmed_window=CONFIRMED_WINDOW,
        )


def test_a_run_without_a_start_screen_gets_the_same_refusals() -> None:
    opencode = HarnessStatement(
        "opencode", CONFIRMED_VERSION, True, True, SELF_REPORTED, 230_144
    )
    _assert_rule_fits(opencode, pct=70, size=CONFIRMED_WINDOW)
    _assert_rule_fits(opencode, pct=None, size=CONFIRMED_WINDOW)
    with pytest.raises(RuntimeError, match="230,144 tokens"):
        _assert_rule_fits(opencode, pct=88, size=CONFIRMED_WINDOW)
    mute = HarnessStatement("other", "1", True, False, SELF_REPORTED, 230_144)
    with pytest.raises(RuntimeError, match="BENCH_COMPACT_ABOVE=off"):
        _assert_rule_fits(mute, pct=70, size=CONFIRMED_WINDOW)


def test_helpers_on_is_refused_when_the_harness_has_no_helpers() -> None:
    no_helpers = HarnessStatement(
        "opencode", CONFIRMED_VERSION, True, True, SELF_REPORTED, 230_144
    )
    # helpers off (None) runs fine
    _assert_rule_fits(no_helpers, pct=70, size=CONFIRMED_WINDOW, helpers=None)
    # helpers on against a harness with none: refused with the ONE standard sentence
    with pytest.raises(RuntimeError) as excinfo:
        _assert_rule_fits(no_helpers, pct=70, size=CONFIRMED_WINDOW, helpers=2)
    assert str(excinfo.value) == (
        "the compaction rule can't run on this harness: "
        "this harness has no helpers — set BENCH_HELPERS=off to run it"
    )

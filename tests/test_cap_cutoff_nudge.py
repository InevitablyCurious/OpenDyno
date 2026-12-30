"""WO-CUTOFF Part A: the cap cut-off — detection, "stand back", counting.

A turn that ends ``finish_reason=length`` WITH its output+reasoning AT/above
opencode's output cap (32,000) is not a provider truncation: the model ran
into the fixed per-response limit. The serve drive maps it to
``TURN_TERMINAL_CAP_CUTOFF`` and STANDS BACK: opencode 2.7.0 self-continues a
length-at-cap answer by itself (a synthetic message, same turn) and ends the
turn as FAILED after the third cut. The harness never nudges a cap cut-off; it
grades the turn as a normal capability FAIL (not voided, not an outage) and
ends the drive. Every cut-off emits a ``length_cutoff`` notice on the live
stream carrying the turn's ``cap_cutoffs`` count (so the board sees how many
cuts the turn took).

FAIL-BEFORE: against the pre-WO-CUTOFF code every one of these fails — a
``length`` finish was counted as a provider truncation unconditionally, the
drive ended WITHOUT a notice (``truncated_no_signal``), no ``length_cutoff``
notice existed, and ``_OpencodeRunStats`` carried ``truncations`` instead of
``cap_cutoffs``.

Shared fakes: tests/_serve_drive_fakes.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.constants import (
    TURN_TERMINAL_CAP_CUTOFF,
    TURN_TERMINAL_TRUNCATED,
)
from harness.context_budget import OPENCODE_OUTPUT_TOKEN_CAP
from harness.live_stream import LiveStream
from tests._serve_drive_fakes import (
    TASK_DIR,
    _FakeCell,
    _FakeServeClient,
    _ZERO_METRICS,
    _make_runner,
)

_CAP = OPENCODE_OUTPUT_TOKEN_CAP
_PROMPT = "build the thing"


# ── transcript + metrics shapes ─────────────────────────────────────────────


def _cut_tokens(
    *,
    inp: int = 100,
    out: int = _CAP,
    reasoning: int = 0,
    cache_read: int = 0,
    cache_write: int = 0,
) -> dict[str, Any]:
    """tokens as opencode records them on a finished assistant message."""
    return {
        "input": inp,
        "output": out,
        "reasoning": reasoning,
        "cache": {"read": cache_read, "write": cache_write},
    }


def _length_at_cap(**token_kwargs: Any) -> dict[str, Any]:
    """A terminal-script entry: a ``length`` step-finish whose message tokens
    reached the cap — the shape ``extract_transcript_metrics`` counts as a
    ``cap_cutoffs`` hit (and the drive's own detection re-reads off the last
    assistant message)."""
    return {"step_finish": "length", "tokens": _cut_tokens(**token_kwargs)}


def _cum_read(
    *,
    turns: int,
    out: int,
    cap_cutoffs: int,
    inp: int = 100,
    provider_truncations: int = 0,
    last_finish: str | None = "length",
) -> dict[str, Any]:
    """A session-CUMULATIVE metrics read (the canned side of the fake; the
    windowed classification read is derived from the fake transcript through
    the REAL extractor)."""
    return {
        "turns": turns,
        "input_tokens": inp,
        "output_tokens": out,
        "reasoning_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
        "provider_truncations": provider_truncations,
        "cap_cutoffs": cap_cutoffs,
        "last_finish": last_finish,
        "error_parts": 0,
        "info_errors": 0,
        "guard_aborted_turns": 0,
        "finalize_timeouts": 0,
        "error_texts": [],
    }


# ── live-stream capture (the _records idiom from test_live_stream_notices) ──


def _records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _cutoff_notices(path: Path) -> list[dict]:
    return [r for r in _records(path) if r.get("event") == "length_cutoff"]


def _drive(
    runner: ChallengeRunner,
    client: _FakeServeClient,
    tmp_path: Path,
    *,
    phase: str = "feedback-1",
    session_id: str = "ses_cap",
):
    """Attach a live stream, drive ONE phase, return (stats, live_path)."""
    live_path = tmp_path / "live.jsonl"
    runner._live = LiveStream(live_path, run_id="r-cap")
    stats = runner._run_opencode_serve(
        active_cell=_FakeCell(),
        serve_client=client,
        session_id=session_id,
        prompt=_PROMPT,
        run_label="cell-cap",
        phase=phase,
        attempt=1,
    )
    return stats, live_path


def _make_runner_mode(tmp_path: Path, variant: str) -> ChallengeRunner:
    """The shared _make_runner, variant-parameterized: the drive must not branch
    on variant (RC-4), and this constructs both variants identically."""
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work-root",
        model="local-llm-proxy/qwen3.6-35b-a3b-bench",
        variant=variant,
        completion_grace_s=2,
        compact_line=None,
    )


# ── 1. STAND BACK: a cap cut-off is graded, never nudged ────────────────────


def test_cap_cutoff_is_graded_not_nudged(tmp_path: Path) -> None:
    """A length-at-cap turn is a capability FAIL: the harness sends NO nudge
    re-drive, records the unretried cap_cutoff anomaly, and reports the turn's
    cut count on the live notice."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [_length_at_cap()]
    client.metrics_script = [
        dict(_ZERO_METRICS),  # phase baseline
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1),  # the cut turn
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    sent = [text for _, text in client.sent_prompts]
    assert sent == [_PROMPT], "a cap cut-off never re-drives"
    assert stats.cap_cutoffs == 1
    assert stats.cap_cutoffs_nudged == 0
    assert stats.exit_code == 0
    assert stats.killed_reason is None

    # The anomaly carries the cap cut-off terminal and is NOT retried.
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_CAP_CUTOFF
    assert anomaly["finish_reason"] == "length"
    assert anomaly["retried"] is False
    assert anomaly["retry_kind"] is None

    (notice,) = _cutoff_notices(live_path)
    assert notice["kind"] == "notice"
    assert notice["source"] == "harness"
    assert notice["level"] == "error"  # a graded FAIL, nothing recovers
    assert notice["session_id"] == "ses_cap"
    assert notice["detail"] == {
        "phase": "feedback-1",
        "attempt": 1,
        "cut_offs": 1,
        "output_tokens": _CAP,
        "reasoning_tokens": 0,
        "cap": _CAP,
    }


# ── 2. THE MODEL SELF-CONTINUES: count the cuts on the one turn ─────────────


def test_a_turn_that_self_continued_three_times_reports_three_cut_offs(
    tmp_path: Path,
) -> None:
    """opencode 2.7.0 self-continues a length-at-cap answer by itself (synthetic
    messages, same turn) and ends the turn as FAILED after the third cut. The
    board sees the count: the classification window counted THREE length-at-cap
    messages, the notice reports cut_offs=3, and the harness still sends no
    nudge."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    # One send appends three assistant messages, each a length-at-cap cut.
    client.assistant_texts = [["cut one", "cut two", "cut three"]]
    client.assistant_terminal_script = [_length_at_cap()]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=3, out=3 * _CAP, cap_cutoffs=3),
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    assert stats.cap_cutoffs == 3
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_CAP_CUTOFF
    assert anomaly["retried"] is False
    (notice,) = _cutoff_notices(live_path)
    assert notice["detail"]["cut_offs"] == 3
    assert notice["level"] == "error"


# ── 3. NO RE-DRIVE EVEN WHEN THE CUT REPEATS ────────────────────────────────


def test_a_cap_cutoff_ends_the_drive_after_one_turn(tmp_path: Path) -> None:
    """Stand back: if the model keeps returning a length-at-cap turn, the drive
    ends at the first one. There is no nudge budget and no continuation."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [_length_at_cap()] * 3
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1),
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    assert stats.cap_cutoffs == 1
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_CAP_CUTOFF
    assert anomaly["retried"] is False
    (notice,) = _cutoff_notices(live_path)
    assert notice["detail"]["cut_offs"] == 1


# ── 4. NO CONTEXT-ROOM GUARD: there is nothing to nudge ─────────────────────


def test_a_cap_cutoff_in_a_tiny_window_is_still_graded_not_nudged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old "no_context_room" guard is gone with the nudge. Even when the
    window is small enough that a full-cap answer never again fits, the cut is
    graded and reported — never nudged."""
    monkeypatch.setattr(
        "harness.adapters.challenge.serve.model_limits",
        lambda model: {"context": 40_000, "output": _CAP},
    )
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [_length_at_cap(inp=9_000)]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1, inp=9_000),
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    assert stats.cap_cutoffs == 1
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_CAP_CUTOFF
    assert anomaly["retried"] is False
    (notice,) = _cutoff_notices(live_path)
    assert notice["level"] == "error"
    assert notice["detail"]["cut_offs"] == 1
    assert notice["detail"]["cap"] == _CAP


def test_the_room_check_counts_the_cut_output_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cut output is still counted in the phase's context peak, prompt +
    output (20,000 + 32,000 = 52,000), even though the harness no longer nudges
    a cap cut-off. The phase's context peak is the same held size."""
    monkeypatch.setattr(
        "harness.adapters.challenge.serve.model_limits",
        lambda model: {"context": 80_000, "output": _CAP},
    )
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [_length_at_cap(inp=20_000)]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1, inp=20_000),
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    (notice,) = _cutoff_notices(live_path)
    assert notice["detail"]["cut_offs"] == 1
    assert "reason" not in notice["detail"]
    assert stats.context_peak_tokens == 20_000 + _CAP
    assert runner._cell_context_peak == 20_000 + _CAP, (
        "maxed into the cell's peak for cell.end"
    )


# ── 5. BELOW-CAP does NOT fire ──────────────────────────────────────────────


def test_length_below_the_cap_stays_a_provider_truncation(
    tmp_path: Path,
) -> None:
    """A ``length`` finish BELOW the cap is the provider stopping short — a
    genuine provider truncation. It is NOT a cap cut-off: no length_cutoff
    notice, and the terminal stays the provider truncation."""
    runner = _make_runner(tmp_path)
    client = _FakeServeClient()
    client.assistant_terminal_script = [
        {"step_finish": "length", "tokens": _cut_tokens(out=5_000)}
    ]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=5_000, cap_cutoffs=0, provider_truncations=1),
    ]

    stats, live_path = _drive(runner, client, tmp_path)

    assert _cutoff_notices(live_path) == []
    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    assert stats.provider_truncations == 1
    assert stats.cap_cutoffs == 0
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_TRUNCATED
    assert anomaly["finish_reason"] == "length"
    assert anomaly["retried"] is False


# ── 6. VARIANT / BUILD-PATH PARITY ──────────────────────────────────────────


@pytest.mark.parametrize("phase", ["initial-chunk-1", "feedback-1"])
@pytest.mark.parametrize("variant", ["a", "b"])
def test_cap_cutoff_behaviour_is_identical_across_variants_and_paths(
    tmp_path: Path, phase: str, variant: str
) -> None:
    """RC-4: there is NO variant branch and NO build/repair branch. The identical
    cut-off produces the identical stats and notice under the build path
    (initial-chunk-1) and the repair path (feedback-1), under variants a and b.
    This pins the absence."""
    runner = _make_runner_mode(tmp_path, variant)
    client = _FakeServeClient()
    client.assistant_terminal_script = [_length_at_cap()]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1),
    ]

    stats, live_path = _drive(runner, client, tmp_path, phase=phase)

    assert [text for _, text in client.sent_prompts] == [_PROMPT]
    assert stats.cap_cutoffs == 1
    assert stats.cap_cutoffs_nudged == 0
    assert stats.exit_code == 0
    assert stats.killed_reason is None
    (anomaly,) = stats.turn_anomalies
    assert anomaly["terminal"] == TURN_TERMINAL_CAP_CUTOFF
    assert anomaly["retried"] is False
    (notice,) = _cutoff_notices(live_path)
    assert notice["detail"] == {
        "phase": phase,
        "attempt": 1,
        "cut_offs": 1,
        "output_tokens": _CAP,
        "reasoning_tokens": 0,
        "cap": _CAP,
    }


def test_an_unreadable_session_fails_loud_never_scores_the_cut_as_a_provider_truncation(
    tmp_path: Path,
) -> None:
    """The cap check reads the cut message's token counts from the session. If
    that read fails, the cut must not be scored as 0 tokens — that makes it a
    provider truncation and voids the cell over OUR cap. It aborts loudly."""
    from harness.adapters.challenge.exceptions import ServeTransportError
    from harness.serve_transport import ServeClientError

    class _UnreadableAfterSend(_FakeServeClient):
        sent = False

        def send_prompt(self, session_id: str, prompt: str) -> None:
            super().send_prompt(session_id, prompt)
            self.sent = True

        def get_messages(self, session_id: str):  # type: ignore[override]
            if self.sent:
                raise ServeClientError("session read failed")
            return super().get_messages(session_id)

    runner = _make_runner(tmp_path)
    client = _UnreadableAfterSend()
    client.assistant_terminal_script = [_length_at_cap()]
    client.metrics_script = [
        dict(_ZERO_METRICS),
        _cum_read(turns=1, out=_CAP, cap_cutoffs=1),
    ]
    with pytest.raises(ServeTransportError, match="cap cut-off"):
        _drive(runner, client, tmp_path)

"""Per-turn token arithmetic for the live stream (WO-LIVE-02).

Pure functions only -- no IO, no clock, no client -- so the ``turn.tokens``
contract the dashboard draws can be pinned by unit tests without a serve.

THE TWO NUMBERS MEAN DIFFERENT THINGS. ``serve_client.metrics()`` is
session-CUMULATIVE for the whole session. The live bar needs the spend this turn
actually added, which is the delta against the previous completed turn of the SAME
session -- normally the delta since the previous turn's snapshot.

A spend is a SUM over calls: ``metrics()["billed"]``. The ``input_tokens`` beside it
is the largest single call, a measure of size (:mod:`harness.serve_transport`).
"""

from __future__ import annotations

from typing import Any

#: The token categories, in the canonical order every ``turn.tokens`` record
#: writes them. ``total`` is always the sum of exactly these five.
TOKEN_FIELDS: tuple[str, ...] = (
    "input",
    "output",
    "reasoning",
    "cache_read",
    "cache_write",
)

#: Category -> the ``serve_client.metrics()`` key it is read from.
METRIC_KEYS: dict[str, str] = {field: f"{field}_tokens" for field in TOKEN_FIELDS}


def spent(metrics: dict | None) -> dict:
    """What all these calls were billed for, by kind."""
    if not isinstance(metrics, dict):
        return {}
    billed = metrics.get("billed")
    return billed if isinstance(billed, dict) else metrics


def _as_int(value: Any) -> int:
    """Token counts are ints; a missing/None field is 0, never a guess."""
    return int(value or 0)


def has_token_data(metrics: dict | None) -> bool:
    """Whether ``metrics`` actually observed token counts.

    A dict that carries none of the five token keys as a non-None value is an
    unobservable read, not a zero-spend turn: the caller must emit NOTHING
    rather than fabricate a zero bar.
    """
    if not isinstance(metrics, dict):
        return False
    return any(metrics.get(key) is not None for key in METRIC_KEYS.values())


def metrics_to_cumulative(metrics: dict | None) -> dict:
    """Map a ``serve_client.metrics()`` dict onto the five categories + total."""
    counts = spent(metrics)
    out = {field: _as_int(counts.get(METRIC_KEYS[field])) for field in TOKEN_FIELDS}
    out["total"] = sum(out[field] for field in TOKEN_FIELDS)
    return out


def metrics_for_models(
    per_model: dict[str, dict[str, int | None]],
) -> dict[str, dict[str, int | None]]:
    """Given ``{model: {input_tokens/cache_read_tokens/...: int|None}}``, return
    the same with each category defaulted to ``None`` when absent and a
    ``'total'`` = sum of the five (``None`` if all ``None``).

    Unlike :func:`metrics_to_cumulative`, this NEVER zero-fills: an unobserved
    category stays ``None`` so a model that reported nothing is not billed as a
    free model. A model with all five ``None`` (no token data, per
    :func:`has_token_data`) has ``total=None``.
    """
    out: dict[str, dict[str, int | None]] = {}
    for model, metrics in per_model.items():
        values = {
            key: _observed_int(metrics.get(key) if isinstance(metrics, dict) else None)
            for key in METRIC_KEYS.values()
        }
        observed = [value for value in values.values() if value is not None]
        values["total"] = sum(observed) if observed else None
        out[model] = values
    return out


def _observed_int(value: Any) -> int | None:
    """A token count as int; ``None`` when it was never observed."""
    if value is None:
        return None
    return int(value)


def compute_delta(prev: dict | None, cur: dict) -> dict:
    """Per-field ``cur - prev`` clamped at >= 0, plus the sum of the clamps.

    A negative delta is physically meaningless for a spend bill. It means the
    counter went BACKWARDS -- in practice a serve-side reset after a
    compaction -- and the honest reading is "nothing new to bill", not a
    negative bar. ``prev is None`` (the session's first turn) makes the delta
    the cumulative reading itself.
    """
    prev = prev if isinstance(prev, dict) else {}
    out: dict[str, int] = {}
    for field in TOKEN_FIELDS:
        delta = _as_int(cur.get(field)) - _as_int(prev.get(field))
        out[field] = max(0, delta)
    out["total"] = sum(out[field] for field in TOKEN_FIELDS)
    return out

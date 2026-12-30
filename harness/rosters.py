"""Pure roster and catalogue data for the OpenDyno benchmark harness.

These blocks were split out of harness/config.py so the large data literals
live apart from the run-configuration code. Every name here is re-exported by
harness/config.py through a PEP 562 module-level __getattr__, so the public
import surface (`from harness.config import X`, `config.X`) is unchanged.

Import direction: this module imports the dataclasses it needs from
harness.config at top level; harness.config never imports this module at top
level (only lazily, inside __getattr__ and the roster accessor functions).
That one-way top-level dependency is what keeps the split free of a circular
import under either import order.
"""

from __future__ import annotations

from harness.config import BenchmarkWave, BenchmarkSchedule, LadderRung


# ---------------------------------------------------------------------------
# Default schedule: current canon roster (UNKNOWN/UNORDERED)
# ---------------------------------------------------------------------------

# Canonical benchmark schedule — current roster with UNKNOWN/UNORDERED tiers
# (D-BENCH-CONTRACT-2026-07 §10, DECISIONS §22.10).
# Prior step-down/distillation framing and superseded rosters (D-BENCH-CONTRACT-2026-07)
# are HISTORY, not current benchmark truth.
#
# Roster:
#   kimi/kimi-k3   (tier UNKNOWN)
#   kimi/kimi-k2.7-code  (tier UNKNOWN)
#   tencent/hy3    (tier UNKNOWN)
#
# OrcaRouter routes upstreams internally; provider pins are void on this substrate.
#
# Tiers remain UNKNOWN/UNORDERED until registry evidence (D-BENCH-CONTRACT-2026-07 §10).
# Prior scored roster (opus-4.8 / moonshotai/kimi-k2.7-code / opencode/big-pickle)
# → history.
_DEFAULT_SCHEDULE: BenchmarkSchedule = BenchmarkSchedule(
    waves=(
        BenchmarkWave(
            wave_id="baseline",
            models=(
                "kimi/kimi-k3",
                "kimi/kimi-k2.7-code",
                "tencent/hy3",
            ),
            tier="UNKNOWN",
            variants=("a", "b"),
        ),
    ),
    schema_version=1,
)


# Scored-ladder roster — the single source of truth for the ordered rungs.
# CURRENT (2026-08-03, D4): SINGLE SUBJECT. The bench never selects a model —
# it tests whatever is loaded and learns which via API-response observation
# (identity handled separately by the observed-extraction invariant; see D2).
# There is ONE subject = whichever model is resident behind the Local LLM Proxy
# (:4545) at run time, with two self-lift variants a/b. The
# `local-llm-proxy/qwen3.6-35b-a3b-bench` slug is a neutral marker for "whatever
# is loaded" — the worker→proxy opencode provider selector (already the
# default) — NOT a specific model identity.
#
# ── RETIRED (2026-08-14), AND THE RUNG IS DELIBERATELY STILL HERE ────────────
#
# The auto-resident design above is RETIRED. Every run now names its subject with
# its model card (`--model-card`, required), and the roster is made from that card
# (scripts/run_cumulative/roster.py). The rung below only lends it its role and
# variants; its model name is never used.
#
# IT IS NOT DELETED, AND THAT IS NOT AN OVERSIGHT.
# `ladder_roster_fingerprint()` hashes this tuple, and the hash is
# frozen into every campaign manifest. `CumulativeSequencer.__init__` re-computes
# it on EVERY launch (not only on `resume`) and refuses on drift. Editing this
# tuple therefore invalidates runs/cumulative — the live campaign and the A
# baseline inside it — and the only remedy is archive-and-rerun at ~3h a cell.
# Note that the fingerprint covers THIS DEFAULT, not the roster that actually
# ran (the resolved model is recorded separately, in the manifest's `roster` and
# `roster_hash`), which is exactly why a rung nothing can reach still has teeth.
#
# So it stays until a natural archive point, when the campaign is being rebuilt
# anyway. Deleting it then costs nothing; deleting it now costs a re-baseline.
#
# SUPERSEDED history: paid OrcaRouter era 2026-07-24 (kimi-k3 source /
# kimi-k2.7-code BRACKET / tencent-hy3 measure; GLM-5.2 deselected 2026-07-27;
# xiaomi/mimo-v2.5-pro dropped), the local-model pivot 2026-07-31 that
# enumerated THREE LM Studio aliases (qwen3.6-35b-a3b/40b-deckard/27b-fable),
# and the 2026-08-09 provider rename orcarouter -> local-llm-proxy (the paid
# provider was long gone; the slug had become misleading). Both earlier eras
# named models; under the one-subject design the roster names none.
BACKGAMMON_SCORED_LADDER_ROSTER: tuple[LadderRung, ...] = (
    LadderRung(
        model="local-llm-proxy/okp-bench-worker",
        role="measure",
        variants=("a", "b"),
        recorded_class=None,
    ),
)


# Schema version for the frozen ladder run manifest. Bump whenever the manifest
# structure or the roster's interpretation changes, so that resuming a run frozen
# under an older schema fails loudly instead of being silently reinterpreted.
# v2 = roster-A structured rungs (role/variants/recorded_class) replacing the
# v1 (model_id, run_count) 14-cell tuples.
BACKGAMMON_LADDER_SCHEMA_VERSION: int = 2

#!/usr/bin/env python3
"""Resolve the bench helpers flag for the control plane.

Reads only ``BENCH_HELPERS`` — process env first, then the repo ``.env``, then
off — and prints the resolved value. ``--json`` emits the one machine-readable
object the control plane parses; nothing else from ``.env`` or the environment
is ever printed. The same object carries the pinned opencode harness's own
statement and the capability verdict (refusals/warnings) the control plane
renders and refuses a run with.

Exit codes: 0 = resolved, 1 = the flag's value is invalid.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from harness.adapters.opencode_harness import OpencodeHarness
from harness.compact_setting import resolve_compact_above
from harness.context_budget import model_limits
from harness.harness_contract import (
    SELF_REPORTED,
    HarnessStatement,
    check_capabilities,
)
from harness.helpers_setting import HelpersAtOnce, resolve_helpers_setting
from harness.model_card import read_card, use_card
from harness.harness_versions import OPENCODE_VERSION

# What opencode 2.7.0 states about its helpers (RESEARCH-HELPERS B1/D7): the
# helpers run in the background / detached and outlive the lead's turn, their
# context is reported live, and the start screen shows them. The adapter's
# statement lands these in parallel; pinning them here means the control
# plane's verdict reads the canonical statement either way.
_OPENCODE_HELPER_FIELDS = {
    "helpers": "detached",
    "helpers_at_once": None,
    "helper_context": "live",
    "helper_view": "screen",
}


def _context_size(model: str) -> tuple[int | None, str]:
    """The model's context window, or None and why it can't be read."""
    if not model:
        return None, "no model was named"
    try:
        return model_limits(model)["context"], ""
    except Exception as exc:  # noqa: BLE001 — the reason is shown, and refuses a run
        return None, str(exc) or type(exc).__name__


def _harness_statement(model: str) -> HarnessStatement:
    """The pinned opencode harness's own statement, with its helper fields.

    The self-compaction line needs a resolvable context window; when the model is
    unknown the statement still reports the harness's fixed capabilities with
    ``self_compacts_at=None`` so the verdict never crashes the control plane.
    """
    version = OPENCODE_VERSION
    try:
        stmt = OpencodeHarness(None, model=model, version=version).statement
    except Exception:  # noqa: BLE001 — an unresolvable model has no self line
        stmt = HarnessStatement(
            name="opencode",
            version=version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            self_compacts_at=None,
        )
    return replace(stmt, **_OPENCODE_HELPER_FIELDS)


def _capability_fields(
    stmt: HarnessStatement,
    *,
    pct: int | None,
    size: int | None,
    helpers: HelpersAtOnce | None,
    why: str = "",
) -> dict[str, object]:
    """The harness block plus the capability verdict the control plane renders."""
    verdict = check_capabilities(stmt, pct=pct, size=size, helpers=helpers)
    refusals = [asdict(problem) for problem in verdict.refusals]
    if pct is not None and size is None:
        # A percentage of an unknown window is no line at all. Said as itself: the
        # harness's own line is unknown for the same reason, and isn't the fault.
        refusals = [r for r in refusals if r["item"] != "self_compacts_at"]
        refusals.append(
            {
                "item": "window",
                "message": f"the model's context window can't be read: {why}",
            }
        )
    return {
        "harness": asdict(stmt),
        "blocked": bool(refusals),
        "refusals": refusals,
        "warnings": [asdict(problem) for problem in verdict.warnings],
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Resolve BENCH_HELPERS (env, then .env, then off)."
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="emit one JSON object (the control plane parses the last stdout line)",
    )
    ap.add_argument(
        "--model-card",
        default="",
        metavar="FILE",
        help="the run's model card, '-' reads it from standard input (optional)",
    )
    ap.add_argument(
        "--setup-has-helpers",
        action="store_true",
        help="the run's setup brings helpers of its own",
    )
    args = ap.parse_args()

    try:
        model = ""
        if args.model_card:
            card = read_card(args.model_card)
            use_card(card)
            model = card.full_name
        setting = resolve_helpers_setting(setup_has_helpers=args.setup_has_helpers)
        compact = resolve_compact_above()
    except ValueError as exc:
        if args.json:
            print(json.dumps({"ok": False, "reason": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1

    size, why = _context_size(model)

    if args.json:
        capabilities = _capability_fields(
            _harness_statement(model),
            pct=compact.line,
            size=size,
            helpers=setting.value,
            why=why,
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "off": setting.value is None,
                    "value": setting.value,
                    "source": setting.source,
                    **capabilities,
                }
            )
        )
        return 0

    if setting.value is None:
        print(f"helpers: off, set in {setting.source}")
    else:
        print(f"helpers at once: {setting.value}, set in {setting.source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

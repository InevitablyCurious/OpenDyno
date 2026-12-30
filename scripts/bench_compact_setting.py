#!/usr/bin/env python3
"""Resolve the bench compaction flag for the control plane.

Reads only ``BENCH_COMPACT_ABOVE`` — process env first, then the repo ``.env``,
then the default 70 — and prints the resolved line. ``--json`` emits the one
machine-readable object the control plane parses; nothing else from ``.env``
or the environment is ever printed. The same object carries the pinned opencode
harness's own statement and the capability verdict (refusals/warnings) the
control plane renders and refuses a run with.

Exit codes: 0 = resolved, 1 = the flag's value is invalid.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from harness.adapters.opencode_harness import OpencodeHarness
from harness.compact_setting import resolve_compact_above
from harness.compaction_rule import line_text, line_tokens
from harness.context_budget import model_limits
from harness.harness_contract import (
    SELF_REPORTED,
    HarnessStatement,
    check_capabilities,
)
from harness.model_card import read_card, use_card
from harness.worker_image import pinned_opencode_version

_WORKER_DIR = _REPO_ROOT / "images" / "worker"


def _context_size(model: str) -> tuple[int | None, str]:
    """The model's context window, or None and why it can't be read."""
    if not model:
        return None, "no model was named"
    try:
        return model_limits(model)["context"], ""
    except Exception as exc:  # noqa: BLE001 — the reason is shown, and refuses a run
        return None, str(exc) or type(exc).__name__


def _harness_statement(model: str) -> HarnessStatement:
    """The pinned opencode harness's own statement.

    The self-compaction line needs a resolvable context window; when the model is
    unknown the statement still reports the harness's fixed capabilities with
    ``self_compacts_at=None`` so the verdict never crashes the control plane.
    """
    version = pinned_opencode_version(_WORKER_DIR)
    try:
        return OpencodeHarness(None, model=model, version=version).statement
    except Exception:  # noqa: BLE001 — an unresolvable model has no self line
        return HarnessStatement(
            name="opencode",
            version=version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            self_compacts_at=None,
        )


def _capability_fields(
    stmt: HarnessStatement, *, pct: int | None, size: int | None, why: str = ""
) -> dict[str, object]:
    """The harness block plus the capability verdict the control plane renders."""
    verdict = check_capabilities(stmt, pct=pct, size=size)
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
        description="Resolve BENCH_COMPACT_ABOVE (env, then .env, then default 70)."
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
    args = ap.parse_args()

    try:
        model = ""
        if args.model_card:
            card = read_card(args.model_card)
            use_card(card)
            model = card.full_name
        setting = resolve_compact_above()
    except ValueError as exc:
        if args.json:
            print(json.dumps({"ok": False, "reason": str(exc)}))
        else:
            print(str(exc), file=sys.stderr)
        return 1

    size, why = _context_size(model)
    if setting.line is None:
        text = line_text(None, size or 0)
        tokens = None
    elif size is None:
        text = f"new phases, and above {setting.line}%"
        tokens = None
    else:
        text = line_text(setting.line, size)
        tokens = line_tokens(setting.line, size)

    if args.json:
        capabilities = _capability_fields(
            _harness_statement(model), pct=setting.line, size=size, why=why
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "off": setting.line is None,
                    "pct": setting.line,
                    "source": setting.source,
                    "size": size,
                    "line_text": text,
                    "line_tokens": tokens,
                    **capabilities,
                }
            )
        )
        return 0

    if setting.line is None:
        print(f"compaction: off, set in {setting.source}")
    elif size is None:
        print(f"compaction: {text}, set in {setting.source}")
    else:
        print(f"compaction: {text} ({tokens} tokens), set in {setting.source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The harness statement for a proven harness, without a live client.

The control-plane setting scripts need a harness's statement before any
container or process exists. opencode builds its statement from its adapter;
Pi's is fixed by the registry plus the extension's at-once cap (its
``MAX_CONCURRENCY``). Importing the adapters here is lazy so importing this
module never starts a process or touches the network.
"""

from __future__ import annotations

import os
from dataclasses import replace

from harness.harness_contract import (
    HELPER_KIND_BACKGROUND,
    SELF_REPORTED,
    HarnessStatement,
)
from harness.harness_versions import VERSIONS


def _opencode_statement(model, version):
    from harness.adapters.opencode_harness import OpencodeHarness  # noqa: PLC0415

    try:
        return OpencodeHarness(None, model=model, version=version).statement
    except Exception:  # noqa: BLE001 - an unresolvable model has no self line
        # Same capability values as OpencodeHarness.statement; only the
        # model-derived self-compaction line and allowed_models can't be
        # resolved without a model card.
        return HarnessStatement(
            name="opencode",
            version=version,
            reports_size=True,
            can_compact=True,
            self_compaction=SELF_REPORTED,
            self_compacts_at=None,
            helpers="detached",
            helpers_at_once=None,
            helper_context="live",
            helper_view="screen",
            helper_kind=HELPER_KIND_BACKGROUND,
            helper_levels=2,
            allowed_models=(model,) if model else None,
            session_export="database",
            screen="screen",
            stop_one_helper=True,
            helper_admission="gate",
            background_job_accounting=True,
            event_stream=True,
            usage_reporting="reported",
        )


def _pi_statement(model, version):
    from harness.adapters.pi_harness import PiHarness  # noqa: PLC0415

    stmt = PiHarness(None, version=version).statement
    return replace(stmt, allowed_models=(model,) if model else None)


def _hermes_statement(model, version):
    from harness.adapters.hermes_harness import HermesHarness  # noqa: PLC0415

    # HermesHarness.statement carries its own helper capabilities and sets
    # allowed_models from the lead + helpers models; no live client is needed.
    return HermesHarness(
        None,
        version=version,
        model=model,
        helpers_model=os.environ.get("HELPERS_MODEL"),
    ).statement


_STATEMENTS = {
    "opencode": _opencode_statement,
    "pi": _pi_statement,
    "hermes": _hermes_statement,
}


def harness_statement(harness, *, model=None, version=None):
    """The canonical statement for a proven ``harness``.

    ``model`` is the lead's ``provider/model`` (or None); ``version`` defaults
    to the registry's proven version for ``harness``. Raises ``ValueError`` for
    an unproven harness or one with no builder.
    """
    entry = next((e for e in VERSIONS.values() if e.harness == harness), None)
    if entry is None:
        raise ValueError(f"harness {harness!r} is not proven")
    version = version or entry.version
    builder = _STATEMENTS.get(harness)
    if builder is None:
        raise ValueError(f"harness {harness!r} has no statement builder")
    return builder(model, version)


__all__ = ["harness_statement"]

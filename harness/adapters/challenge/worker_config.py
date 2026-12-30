"""Worker-config and session-title leaves for the challenge adapter.

Extracted verbatim from harness/adapters/challenge/__init__.py
(WO-LI15-I1C STAGE 1C) and re-exported there, so every name stays
resolvable as harness.adapters.challenge.<name>. None of the names
these functions read (CLOUD_ORCAROUTER_PROVIDER, the proxy model catalog)
is monkeypatched anywhere — tests and scripts read them from
harness.config directly — so importing them here is correct and no
late-binding seam is needed. worker_image_fingerprint is NOT called
here; that call lives in the runner methods left in __init__.py.
"""

from __future__ import annotations

from typing import Any

from harness.config import CLOUD_ORCAROUTER_PROVIDER
from harness.model_catalog import worker_model_registry


def build_worker_opencode_config(
    *,
    model: str,
    reasoning_effort: str | None,
    proxy_base_url: str | None,
    gates_dir: str,
    golden_dir: str,
    session_id: str | None = None,
    plugin_entry: str | None = None,
    helpers: int | None = None,
) -> dict[str, Any]:
    helpers_on = helpers is not None
    config: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "model": model,
        "small_model": model,
        "shell": "/opt/bench/supervised-shell.js",
    }
    # The variant plugin is listed ONLY in a variant B cell, by the entry file the
    # image baked (docker_worker.baked_plugin): listing it is what turns the variant
    # on, and an opencode.json pointing at a file the image never baked kills the
    # worker at boot.
    if plugin_entry:
        config["plugin"] = [plugin_entry]
    # AUTO-COMPACTION IS LEFT ON (opencode's default). In troubleshooting, a full
    # context compacts and the session continues; the harness does not force it
    # off. Build compaction is fired by the harness itself, after each chunk, via
    # POST /session/{id}/summarize — no worker plugin is involved.
    config["permission"] = {
        "*": "allow",
        "external_directory": {"*": "deny"},
        "bash": {
            "*": "allow",
            f"*{gates_dir}*": "deny",
            f"*{golden_dir}*": "deny",
            "*report.mjs*": "deny",
            "*run.mjs*": "deny",
        },
        "edit": {"*": "allow", "*opencode.json": "deny"},
        "doom_loop": "deny",
        "question": "deny",
        # The switch: helpers off = the task tool is denied (as today). Helpers
        # on = the lead may ask for helpers, and every ask waits in opencode's
        # permission queue until the harness's HelperGate admits it while a
        # helper place is free (permission.task="ask", never "allow" — opencode
        # has no limit of its own, so "allow" would start them all at once).
        # Helpers may start helpers of their own: `subagent_depth` is left
        # unset, so opencode's default (no depth cap) applies and HelperGate,
        # which counts helpers at every level, is the concurrency authority.
        # No `model` is set on any agent: a helper uses the model its setup
        # gives it, defaulting to the lead's. Every other ban above stays in
        # force.
        "task": "ask" if helpers_on else "deny",
    }
    # NOTE: OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS and OPENCODE_EXPERIMENTAL
    # must never be set while helpers are on — they make opencode start
    # detached/background helpers, which a lead does not wait for.
    provider_id, _, model_id = model.partition("/")
    if not provider_id or not model_id:
        return config

    if provider_id != "local-llm-proxy":
        # Cloud (OrcaRouter) branch: write the full provider block from the contract.
        # The ONLY deviation from the operator's daily block is apiKey = {env:ORCAROUTER_API_KEY}.
        options = dict(CLOUD_ORCAROUTER_PROVIDER["options"])
        if proxy_base_url is not None:
            options["baseURL"] = proxy_base_url
        config["provider"] = {
            provider_id: {
                "npm": CLOUD_ORCAROUTER_PROVIDER["npm"],
                "name": CLOUD_ORCAROUTER_PROVIDER["name"],
                "options": options,
                "models": CLOUD_ORCAROUTER_PROVIDER["models"],
            }
        }
        return config

    model_registry = worker_model_registry().get(model_id)
    if model_registry is None:
        raise ValueError(
            f"unsupported worker model_id for opencode config: {model_id!r}"
        )

    provider_options: dict[str, Any] = {
        "apiKey": "{env:LOCAL_LLM_PROXY_API_KEY}",
    }
    if proxy_base_url is not None:
        provider_options["baseURL"] = proxy_base_url

    model_block: dict[str, Any] = dict(model_registry)
    # NOTE: Never force tool_choice="required" here. Moonshot/kimi rejects it (hard 400),
    # and harness policy is to allow normal tool autonomy.
    model_block["interleaved"] = {"field": "reasoning_content"}
    # With helpers on, the fixed lead session header is never sent: opencode
    # then sends each session's own id (a helper's request gets its own).
    if session_id and not helpers_on:
        model_block["headers"] = {"X-Session-Id": session_id}
    if reasoning_effort is not None:
        options = model_block.setdefault("options", {})
        options["reasoning"] = {"effort": reasoning_effort}

    provider_config: dict[str, Any] = {
        provider_id: {
            "options": provider_options,
            "models": {
                model_id: model_block,
            },
        }
    }

    if provider_config:
        config["provider"] = provider_config
    return config


def bench_session_title(variant: str, cell_ts: int) -> str:
    """Deterministic, identifiable OpenCode session title for a bench cell.

    Format: ``bench-<variant a|b>-<cell_ts>``. ``cell_ts`` is
    the epoch second captured ONCE at cell start, so the title is stable
    across every attempt and resume of that cell and lands verbatim in the
    exported session DB (``session.title``) for the prod dashboard.
    """
    return f"bench-{variant}-{int(cell_ts)}"

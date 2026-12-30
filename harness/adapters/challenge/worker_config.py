"""The worker's opencode settings, and its session title.

The settings have the opencode 2.7.0 shape: `permissions` is a list of
{action, resource, effect} rules, `providers` holds one block (`package`, `env`,
`settings`, model `capabilities` / `compatibility`), `plugins` is a list, and
`compaction.background` is off. The model is whatever the run's card says
(harness/model_card.py): one standard endpoint, whoever serves it.
"""

from __future__ import annotations

from typing import Any

from harness.model_card import ModelCard, card_for
from harness.model_key import WORKER_KEY_ENV

# The opencode 2.7.0 provider package for an OpenAI-compatible endpoint.
OPENAI_COMPATIBLE_PACKAGE = "@opencode/ai/providers/openai-compatible"


def _model_block(card: ModelCard) -> dict[str, Any]:
    """The card's model as opencode 2.7.0 wants it described.

    Text only, for every model: the task gives the worker no images, and one input
    contract keeps runs comparable. No reasoning field is named: opencode hands a
    model's own thinking back in the field it came in (`reasoning`,
    `reasoning_content` or `reasoning_details`, checked on 2.7.0).
    """
    block: dict[str, Any] = {
        "name": card.model,
        "capabilities": {
            "tools": True,
            "temperature": True,
            "reasoning": {"supported": True},
            "input": ["text"],
            "output": ["text"],
        },
        "limit": card.limits,
    }
    # Claude only reads its cache where the request marks the text, and opencode
    # marks it only when told. It tells itself for the routers it knows, by this
    # same rule; behind a plain endpoint we have to. Without it, every call pays
    # the full input price for the whole conversation.
    if "claude" in card.model.lower():
        block["compatibility"] = {"cacheFormat": "anthropic"}
    return block


def _set_reasoning_effort(block: dict[str, Any], effort: str) -> None:
    """Put a reasoning effort into the 2.7.0 field: `capabilities.reasoning.effort`
    (a list of the effort values the model offers)."""
    capabilities = block.setdefault("capabilities", {})
    reasoning = capabilities.setdefault("reasoning", {"supported": True})
    reasoning["supported"] = True
    reasoning["effort"] = [effort]


def build_worker_opencode_config(
    *,
    model: str,
    reasoning_effort: str | None,
    model_base_url: str | None,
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
        "shell": "/opt/bench/supervised-shell.js",
        # 2.7.0 prepares its own compaction in the background by default; the
        # harness drives compaction itself (POST /api/session/<id>/compact), so
        # the engine's background pass is switched off. Auto-compaction stays at
        # its default (on).
        "compaction": {"background": False},
    }
    # The variant plugin is listed ONLY in a variant B cell, by the entry file the
    # image baked (docker_worker.baked_plugin): listing it is what turns the variant
    # on, and an opencode.json pointing at a file the image never baked kills the
    # worker at boot.
    if plugin_entry:
        config["plugins"] = [plugin_entry]
    # 2.7.0 permissions are an ordered list of {action, resource, effect}; a
    # later matching rule wins over an earlier wildcard allow. The shell bans
    # (gates_dir, golden_dir, report.mjs, run.mjs) replace the old `bash` rules;
    # `subagent` replaces the old `task` tool; `websearch` is denied as well.
    config["permissions"] = [
        {"action": "*", "resource": "*", "effect": "allow"},
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "shell", "resource": "*", "effect": "allow"},
        {"action": "shell", "resource": f"*{gates_dir}*", "effect": "deny"},
        {"action": "shell", "resource": f"*{golden_dir}*", "effect": "deny"},
        {"action": "shell", "resource": "*report.mjs*", "effect": "deny"},
        {"action": "shell", "resource": "*run.mjs*", "effect": "deny"},
        {"action": "edit", "resource": "*", "effect": "allow"},
        {"action": "edit", "resource": "*opencode.json", "effect": "deny"},
        {"action": "doom_loop", "resource": "*", "effect": "deny"},
        {"action": "question", "resource": "*", "effect": "deny"},
        {"action": "websearch", "resource": "*", "effect": "deny"},
        # The switch: helpers off = the subagent tool is denied. Helpers on =
        # the lead may ask for helpers, and every ask waits in opencode's
        # permission queue until the harness's HelperGate admits it while a
        # helper place is free (subagent="ask", never "allow" — opencode has no
        # limit of its own, so "allow" would start them all at once). Helpers
        # may start helpers of their own: `subagent_depth` is left unset, so
        # opencode's default applies and HelperGate, which counts helpers at
        # every level, is the concurrency authority. No `model` is set on any
        # agent: a helper uses the model its setup gives it, defaulting to the
        # lead's. Every other ban above stays in force.
        {
            "action": "subagent",
            "resource": "*",
            "effect": "ask" if helpers_on else "deny",
        },
    ]
    # NOTE: OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS and OPENCODE_EXPERIMENTAL
    # must never be set while helpers are on — they make opencode start
    # detached/background helpers, which a lead does not wait for.
    # NOTE: no X-Session-Id header is sent: 2.7.0 sends its own per-session
    # x-session-id (helpers too). `session_id` is kept in the signature for the
    # caller's progress line and is not written into the config.
    _ = session_id

    card = card_for(model)
    settings: dict[str, Any] = {"apiKey": f"{{env:{WORKER_KEY_ENV}}}"}
    if model_base_url is not None:
        settings["baseURL"] = model_base_url
    # NOTE: Never force tool_choice="required" here. Moonshot/kimi rejects it (hard 400),
    # and harness policy is to allow normal tool autonomy.
    model_block = _model_block(card)
    if reasoning_effort is not None:
        _set_reasoning_effort(model_block, reasoning_effort)
    config["providers"] = {
        card.provider: {
            "name": card.provider_name,
            "package": OPENAI_COMPATIBLE_PACKAGE,
            "env": [WORKER_KEY_ENV],
            "settings": settings,
            "models": {card.model: model_block},
        }
    }
    return config


def bench_session_title(variant: str, cell_ts: int) -> str:
    """Deterministic, identifiable OpenCode session title for a bench cell.

    Format: ``bench-<variant a|b>-<cell_ts>``. ``cell_ts`` is
    the epoch second captured ONCE at cell start, so the title is stable
    across every attempt and resume of that cell and lands verbatim in the
    exported session DB (``session.title``) for the prod dashboard.
    """
    return f"bench-{variant}-{int(cell_ts)}"

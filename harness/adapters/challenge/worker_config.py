"""The worker's opencode settings, and its session title.

The settings have the opencode 2.7.0 shape. ``permissions`` is a list of rules where the
last match wins. ``providers`` has one block for each provider the run's models come
from, at the sidecar's address and without a key: the sidecar puts it in
(harness/egress.py). ``agents`` gives every agent of a setup the model of its card.

A setup's own settings are read by opencode itself, from its folder; these come on top
of them (OPENCODE_CONFIG_CONTENT, docker_worker.py).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from harness.helpers_setting import HelpersAtOnce
from harness.model_card import ModelCard, agent_models, all_cards, card_for

# The opencode 2.7.0 provider package for an OpenAI-compatible endpoint.
OPENAI_COMPATIBLE_PACKAGE = "@opencode/ai/providers/openai-compatible"
#: Stands where a key would: the container never has one, the sidecar puts it in.
NO_KEY_HERE = "not-in-this-container"


def _model_block(card: ModelCard) -> dict[str, Any]:
    """The card's model as opencode 2.7.0 wants it described.

    Text only, for every model: the task gives the worker no images, and one input
    contract keeps runs comparable. No reasoning field is named unless a level is
    set (``_set_reasoning_effort`` then writes the model's native
    ``settings.reasoningEffort``, the field opencode sends on the wire): opencode
    hands a model's own thinking back in the field it came in (`reasoning`,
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
    """Put a reasoning effort on the model block: the native
    ``settings.reasoningEffort`` (what opencode 2.7.0 sends on the wire) and the
    declarative ``capabilities.reasoning.effort`` (the effort values it offers)."""
    settings = block.setdefault("settings", {})
    settings["reasoningEffort"] = effort
    capabilities = block.setdefault("capabilities", {})
    reasoning = capabilities.setdefault("reasoning", {"supported": True})
    reasoning["supported"] = True
    reasoning["effort"] = [effort]


def build_worker_opencode_config(
    *,
    model: str,
    reasoning_effort: str | None,
    setup_reasoning_effort: str | None = None,
    model_base_url: str | None,
    gates_dir: str,
    golden_dir: str,
    session_id: str | None = None,
    helpers: HelpersAtOnce | None = None,
    base_urls: Mapping[str, str] | None = None,
    has_setup: bool = False,
) -> dict[str, Any]:
    """The settings of a run whose lead works on ``model``.

    ``base_urls`` says where each provider is reached from the container. With one
    provider ``model_base_url`` is enough.
    """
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
        # every level, is the concurrency authority. Every other ban above
        # stays in force, for a setup's agents too.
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

    lead = card_for(model)
    cards = {card.full_name: card for card in [lead, *all_cards()]}
    providers: dict[str, Any] = {}
    # NOTE: Never force tool_choice="required" here. Moonshot/kimi rejects it (hard 400),
    # and harness policy is to allow normal tool autonomy.
    for card in cards.values():
        # One block for each provider, under its own name, with all its models: that is
        # how opencode names a model in its records, and so how its tokens find the
        # card with their price.
        if card.provider not in providers:
            url = (base_urls or {}).get(card.provider)
            if url is None and card.provider == lead.provider:
                url = model_base_url
            settings: dict[str, Any] = {"apiKey": NO_KEY_HERE}
            if url is not None:
                settings["baseURL"] = url
            providers[card.provider] = {
                "name": card.provider_name,
                "package": OPENAI_COMPATIBLE_PACKAGE,
                "settings": settings,
                "models": {},
            }
        block = _model_block(card)
        # Setup's own level wins over BENCH on the lead and reaches helpers; BENCH
        # stays lead-only. Somebody set one → it is sent; nobody set one → omitted.
        if card is lead:
            effort = (
                setup_reasoning_effort
                if setup_reasoning_effort is not None
                else reasoning_effort
            )
            if effort is not None:
                _set_reasoning_effort(block, effort)
        elif setup_reasoning_effort is not None:
            _set_reasoning_effort(block, setup_reasoning_effort)
        providers[card.provider]["models"][card.model] = block
    config["providers"] = providers
    if has_setup:
        # Whatever model the setup's own files name for an agent or a side job: the
        # run's cards decide, and only their providers exist in here.
        config["small_model"] = model
        config["agents"] = {
            agent: {"model": name} for agent, name in agent_models().items()
        }
    return config


def bench_session_title(variant: str, cell_ts: int) -> str:
    """Deterministic, identifiable OpenCode session title for a bench cell.

    Format: ``bench-<variant>-<cell_ts>``. ``cell_ts`` is
    the epoch second captured ONCE at cell start, so the title is stable
    across every attempt and resume of that cell and lands verbatim in the
    exported session DB (``session.title``) for the prod dashboard.
    """
    return f"bench-{variant}-{int(cell_ts)}"

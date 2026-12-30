"""Worker-config and session-title leaves for the challenge adapter.

Extracted verbatim from harness/adapters/challenge/__init__.py
(WO-LI15-I1C STAGE 1C) and re-exported there, so every name stays
resolvable as harness.adapters.challenge.<name>. None of the names
these functions read (CLOUD_ORCAROUTER_PROVIDER, the proxy model catalog)
is monkeypatched anywhere — tests and scripts read them from
harness.config directly — so importing them here is correct and no
late-binding seam is needed. worker_image_fingerprint is NOT called
here; that call lives in the runner methods left in __init__.py.

The config it writes is the opencode 2.7.0 settings shape: `permissions` is
a list of {action, resource, effect} rules, `providers` uses the encoded
provider block (`package`, `env`, `settings`, model `capabilities` /
`compatibility`), `plugins` is a list, and `compaction.background` is off.
"""

from __future__ import annotations

from typing import Any

from harness.config import CLOUD_ORCAROUTER_PROVIDER
from harness.model_catalog import worker_model_registry

# The opencode 2.7.0 provider package for an OpenAI-compatible endpoint (the
# old `npm` key carried "@ai-sdk/openai-compatible").
OPENAI_COMPATIBLE_PACKAGE = "@opencode/ai/providers/openai-compatible"


def _translate_model_block(entry: dict[str, Any]) -> dict[str, Any]:
    """Translate an old opencode model block to the 2.7.0 encoded shape.

    - `tool_call` / `temperature` / `reasoning` / `modalities` -> `capabilities`
      (`tools`, `temperature`, `reasoning.supported`, `input`/`output`).
    - `limit` -> `limit` (unchanged).
    - `interleaved: {field}` -> `compatibility.reasoningField`.
    - `attachment` is dropped: 2.7.0 has no equivalent field and the task
      gives the worker no images.
    """
    block: dict[str, Any] = {}
    if "name" in entry:
        block["name"] = entry["name"]

    capabilities: dict[str, Any] = {}
    if entry.get("tool_call"):
        capabilities["tools"] = True
    if entry.get("temperature"):
        capabilities["temperature"] = True
    if "reasoning" in entry:
        capabilities["reasoning"] = {"supported": bool(entry["reasoning"])}
    modalities = entry.get("modalities")
    if isinstance(modalities, dict):
        if "input" in modalities:
            capabilities["input"] = list(modalities["input"])
        if "output" in modalities:
            capabilities["output"] = list(modalities["output"])
    if capabilities:
        block["capabilities"] = capabilities

    if "limit" in entry:
        block["limit"] = dict(entry["limit"])

    interleaved = entry.get("interleaved")
    if isinstance(interleaved, dict) and interleaved.get("field"):
        block["compatibility"] = {"reasoningField": interleaved["field"]}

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
    provider_id, _, model_id = model.partition("/")
    if not provider_id or not model_id:
        return config

    if provider_id != "local-llm-proxy":
        # Cloud (OrcaRouter) branch: write the full provider block from the contract.
        # The ONLY deviation from the operator's daily block is apiKey = {env:ORCAROUTER_API_KEY}.
        options = dict(CLOUD_ORCAROUTER_PROVIDER["options"])
        if proxy_base_url is not None:
            options["baseURL"] = proxy_base_url
        models: dict[str, Any] = {}
        for model_key, entry in CLOUD_ORCAROUTER_PROVIDER["models"].items():
            block = _translate_model_block(entry)
            old_options = entry.get("options")
            if isinstance(old_options, dict) and old_options.get("reasoningEffort"):
                _set_reasoning_effort(block, str(old_options["reasoningEffort"]))
            models[model_key] = block
        config["providers"] = {
            provider_id: {
                "name": CLOUD_ORCAROUTER_PROVIDER["name"],
                "package": OPENAI_COMPATIBLE_PACKAGE,
                "env": ["ORCAROUTER_API_KEY"],
                "settings": options,
                "models": models,
            }
        }
        return config

    model_registry = worker_model_registry().get(model_id)
    if model_registry is None:
        raise ValueError(
            f"unsupported worker model_id for opencode config: {model_id!r}"
        )

    provider_settings: dict[str, Any] = {
        "apiKey": "{env:LOCAL_LLM_PROXY_API_KEY}",
    }
    if proxy_base_url is not None:
        provider_settings["baseURL"] = proxy_base_url

    model_block = _translate_model_block(model_registry)
    # NOTE: Never force tool_choice="required" here. Moonshot/kimi rejects it (hard 400),
    # and harness policy is to allow normal tool autonomy.
    # The local reasoning models stream their thinking in `reasoning_content`
    # (the task's old `interleaved` field); 2.7.0 names that in compatibility.
    model_block["compatibility"] = {"reasoningField": "reasoning_content"}
    if reasoning_effort is not None:
        _set_reasoning_effort(model_block, reasoning_effort)

    config["providers"] = {
        provider_id: {
            "name": "Local LLM Proxy",
            "package": OPENAI_COMPATIBLE_PACKAGE,
            "env": ["LOCAL_LLM_PROXY_API_KEY"],
            "settings": provider_settings,
            "models": {
                model_id: model_block,
            },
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

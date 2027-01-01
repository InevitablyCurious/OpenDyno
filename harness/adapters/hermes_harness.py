"""Hermes 1.1.2 harness adapter, run-config text and home-staging plan.

:class:`HermesHarness` wraps :class:`harness.adapters.hermes_client.HermesRpcClient`
behind the harness-agnostic contract, mirroring
:class:`harness.adapters.pi_harness.PiHarness`. It also owns the two non-drive
pieces the factory and setup check need:

* :func:`hermes_config_yaml` — the complete ``config.yaml`` text for a run: the
  proven named-provider shape from the WO-HERMES stage-1 kit plus the decided
  overrides (:data:`HERMES_OVERRIDES`). Emitted as a plain text template because
  PyYAML is not a project dependency; the ``api_key: none`` placeholder stays
  here and the real key never leaves the sidecar.
* :func:`hermes_staging_plan` — what of the person's Hermes home comes along:
  only SOUL.md, cleaned config, the keyless provider files (mem0.json,
  honcho.json) and their own skills/plugins/hooks; memory starts empty and
  learned (``agent``/``learn``) skills, runtime state and any unlisted entry
  stay home.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from harness.adapters.hermes_client import (
    HermesClient,
    HermesRpcClient,
    HermesRpcError,
)
from harness.harness_contract import (
    HELPER_KIND_LEAD_WAITS,
    SELF_NEVER,
    CompactResult,
    Context,
    Ended,
    HarnessClient,
    HarnessStatement,
    Helper,
    SelfCompaction,
    SessionMetrics,
    SessionUsage,
)
from harness.helpers_setting import MAX_HELPERS, MIN_HELPERS, HelpersAtOnce

#: Hermes's declared context window for an OpenDyno run (262144 tokens).
HERMES_DEFAULT_WINDOW = 262144
#: Loopback port the Hermes ``hooks.outbound`` pushes reach (the board's push).
HERMES_DEFAULT_PUSH_PORT = 4547
#: Env var carrying the helpers model name (the lead uses the run's lead model).
HERMES_HELPERS_MODEL_ENV = "HELPERS_MODEL"
#: Hermes's own concurrent-helper cap the run config may ask for.
HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT = 10

#: WO-HERMES decisions that override a Hermes default, as
#: ``(setting, decision, hermes_default)`` so a check can list them without
#: re-deriving the config.
#:
#: Also OFF without any config key (not in the run's tool list / no outbound
#: network): web/browser/images/speech/chat-apps/timers/cron/kanban/projects/
#: pending_messages; the google/phone/QQ/Weixin plugins.
#:
#: One rule is emitted as ``model_overrides`` rather than a plain setting:
#: ``supports_reasoning: false`` on the custom provider (``_default`` plus the
#: lead model) makes Hermes omit the wire ``reasoning_effort`` field when
#: nobody set a level; an explicit setup ``agent.reasoning_effort`` still
#: passes because the resolved config is non-None and skips the unset default.
HERMES_OVERRIDES: tuple[tuple[str, str, str], ...] = (
    ("auth.adopt_external_logins", "never borrow logins", "true"),
    (
        "auxiliary.background_review.enabled",
        "review stays on (learn during run)",
        "false",
    ),
    ("auxiliary.title_generation.enabled", "titles off", "true"),
    (
        "compression.enabled",
        "own clean-up off; OpenDyno compacts via session.mutate",
        "true",
    ),
    ("agent.offline_wait_minutes", "no 6h service wait", "360"),
    ("agent.auto_recovery_cycles", "no auto-recovery ladder", "5"),
    ("updates.check", "no update check", "true"),
    ("plugins.auto_apply", "plugins do not self-update", "true"),
    ("telemetry.shared_metrics.enabled", "no usage data", "false/opt-in"),
    ("openrouter.response_cache", "no 5-min answer reuse", "true"),
    ("delegation.max_spawn_depth", "one helper level", "2"),
    ("delegation.gateway_mode", "lead waits for helpers", "background"),
)

#: The ``hooks.outbound`` events the board is pushed (stage-1 proven list).
HERMES_PUSH_EVENTS: tuple[str, ...] = (
    "subagent_start",
    "subagent_stop",
    "post_api_request",
    "post_compaction",
    "on_session_end",
    "post_auxiliary_call",
)

# A bare YAML scalar: starts alnum or underscore, then URL/model-safe chars.
_PLAIN_SCALAR = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./:@+\-]*$")
# Reserved words that must be quoted if meant as strings.
_YAML_RESERVED = frozenset(("true", "false", "null", "yes", "no", "on", "off", "~"))
# ``Hermes Agent v1.1.2 (2026.9.24) · stable · local d8778557d325`` -> ``1.1.2``.
_VERSION_RE = re.compile(r"v(\d+\.\d+\.\d+)")

# The decided Hermes staging rule is an allowlist: only these come along.
# ``mem0.json``/``honcho.json`` are keyless per-provider settings files (host,
# workspace, identifier); the adapter rewrites the ACTIVE provider's file for
# the run (sidecar address, placeholder key, run id). Everything else (memory,
# sessions, cron, pending messages, the databases, learned skills, ``.env``,
# skins, logs, caches, the unproven providers' files and any unlisted entry)
# stays home.
_KEEP_TOP_FILES = frozenset(("SOUL.md", "config.yaml", "mem0.json", "honcho.json"))
_KEEP_TOP_DIRS = frozenset(("skills", "plugins", "hooks"))


def _yaml_scalar(value: str) -> str:
    """A YAML scalar: bare when plainly safe, else a JSON double-quoted string."""
    if _PLAIN_SCALAR.match(value) and value.lower() not in _YAML_RESERVED:
        return value
    return json.dumps(value, ensure_ascii=False)


def hermes_config_yaml(
    *,
    base_url: str,
    lead_model: str,
    helpers_model: str,
    max_concurrent_children: int | None,
    push_port: int = HERMES_DEFAULT_PUSH_PORT,
    context_length: int = HERMES_DEFAULT_WINDOW,
    helpers_provider: str | None = None,
    helpers_base_url: str | None = None,
) -> str:
    """The complete ``config.yaml`` text for one Hermes run.

    The proven named-provider shape (stage-1 kit + ``start-hermes.sh``) with
    the WO-HERMES overrides applied. No ``agent.api_max_retries`` (test-only)
    and no key: ``api_key: none`` is a placeholder, the real key stays in the
    sidecar. ``max_concurrent_children`` is omitted when None (helpers off;
    Hermes's own default holds).

    When the helpers run on a DIFFERENT provider than the lead
    (``helpers_provider`` set and not ``"opendyno"``), a second provider block
    (``base_url`` = ``helpers_base_url``, the sidecar URL for that provider),
    ``delegation.provider: <helpers_provider>`` and a
    ``model_overrides.<helpers_provider>`` section are emitted, so the
    delegation child's provider id is its configured name (not ``custom``).

    No ``reasoning_effort`` is set here: ``model_overrides.custom`` marks the
    models ``supports_reasoning: false`` (``_default`` for every model under
    the custom provider, plus the lead model explicitly), which is what makes
    Hermes omit the wire ``reasoning_effort`` field when nobody set a level.
    An explicit setup ``agent.reasoning_effort`` is preserved by the config
    merge and still sends (the resolved config is non-None, so the unset
    default never applies).
    """
    second_provider = (
        helpers_provider
        if helpers_provider and helpers_provider != "opendyno"
        else None
    )
    if second_provider is not None and helpers_base_url is None:
        raise ValueError(
            "helpers_base_url is required when helpers_provider names a second provider"
        )
    delegation_provider = second_provider or "opendyno"
    events = ", ".join(HERMES_PUSH_EVENTS)
    lines = [
        "# OpenDyno run config for Hermes 1.1.2 (WO-HERMES overrides;",
        "# see harness.adapters.hermes_harness.HERMES_OVERRIDES).",
        "providers:",
        "  opendyno:",
        f"    base_url: {_yaml_scalar(base_url)}",
        "    api_key: none",
        "    api_mode: chat_completions",
    ]
    if second_provider is not None:
        lines += [
            f"  {_yaml_scalar(second_provider)}:",
            f"    base_url: {_yaml_scalar(helpers_base_url)}",
            "    api_key: none",
            "    api_mode: chat_completions",
        ]
    lines += [
        "model:",
        "  provider: opendyno",
        f"  default: {_yaml_scalar(lead_model)}",
        f"  context_length: {int(context_length)}",
        "delegation:",
        f"  provider: {_yaml_scalar(delegation_provider)}",
        f"  model: {_yaml_scalar(helpers_model)}",
        "  gateway_mode: inline",
    ]
    if max_concurrent_children is not None:
        lines.append(f"  max_concurrent_children: {int(max_concurrent_children)}")
    lines += [
        "  max_spawn_depth: 1",
        "auth:",
        "  adopt_external_logins: false",
        "auxiliary:",
        "  title_generation:",
        "    enabled: false",
        "  background_review:",
        "    enabled: true",
        "memory:",
        "  memory_enabled: true",
        "  user_profile_enabled: false",
        "compression:",
        "  enabled: false",
        "  prepare_ahead: false",
        "  idle_compact_after_seconds: 0",
        "  proactive_prune_tokens: 0",
        "updates:",
        "  check: false",
        "plugins:",
        "  auto_apply: false",
        "telemetry:",
        "  shared_metrics:",
        "    enabled: false",
        "    send: false",
        "openrouter:",
        "  response_cache: false",
        "model_overrides:",
        "  custom:",
        "    _default:",
        "      supports_reasoning: false",
        f"    {_yaml_scalar(lead_model)}:",
        "      supports_reasoning: false",
    ]
    if second_provider is not None:
        lines += [
            f"  {_yaml_scalar(second_provider)}:",
            "    _default:",
            "      supports_reasoning: false",
            f"    {_yaml_scalar(helpers_model)}:",
            "      supports_reasoning: false",
        ]
    lines += [
        "agent:",
        "  offline_wait_minutes: 0",
        "  auto_recovery_cycles: 0",
        "hooks:",
        "  outbound:",
        "    - name: opendyno",
        f"      url: http://127.0.0.1:{int(push_port)}/hermes",
        f"      events: [{events}]",
    ]
    return "\n".join(lines) + "\n"


# A plain YAML integer scalar (not quoted, not a float).
_YAML_INT_RE = re.compile(r"[+-]?\d+")


def _yaml_strip_comment(raw: str) -> str:
    """Drop a YAML `` #`` comment from a plain scalar line."""
    text = raw.strip()
    if text.startswith("#"):
        return ""
    return re.split(r"\s+#", text, maxsplit=1)[0].strip()


def _yaml_plain_int(raw: str) -> int | None:
    """A plain (unquoted) YAML integer scalar, or None."""
    value = _yaml_strip_comment(raw)
    if not value or value[0] in ("'", '"'):
        return None
    if not _YAML_INT_RE.fullmatch(value):
        return None
    return int(value)


def _positive_int(value: object) -> int | None:
    """``value`` when it is a positive whole number (never a bool), else None."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _flow_max_children(inner: str) -> int | None:
    """``max_concurrent_children`` inside a YAML flow mapping ``{...}``."""
    for part in inner.split(","):
        key, sep, rest = part.partition(":")
        if sep and key.strip().strip("'\"") == "max_concurrent_children":
            return _positive_int(_yaml_plain_int(rest))
    return None


def person_max_concurrent_children(config_yaml: str | None) -> int | None:
    """The person's own ``delegation.max_concurrent_children`` in config.yaml text.

    Dependency-free (PyYAML is not a project dependency): reads only the
    top-level ``delegation:`` mapping (block or flow) and the plain whole
    number under ``max_concurrent_children``. None when the key is absent or
    not a positive whole number.
    """
    if not isinstance(config_yaml, str):
        return None
    in_delegation = False
    delegation_indent: int | None = None
    for raw in config_yaml.lstrip("\ufeff").splitlines():
        line = raw.rstrip("\r\n")
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0:
            in_delegation = False
            delegation_indent = None
            key, sep, rest = stripped.partition(":")
            if not sep or key.strip() != "delegation":
                continue
            rest = _yaml_strip_comment(rest)
            if rest.startswith("{") and rest.endswith("}"):
                return _flow_max_children(rest[1:-1])
            if rest:
                continue
            in_delegation = True
            continue
        if not in_delegation:
            continue
        if delegation_indent is None:
            delegation_indent = indent
        if indent != delegation_indent:
            continue
        key, sep, rest = stripped.partition(":")
        if sep and key.strip() == "max_concurrent_children":
            return _positive_int(_yaml_plain_int(rest))
    return None


def _plugin_toolset_entries(raw: str) -> tuple[str, ...]:
    """Plugin toolset names from an ``enabled`` YAML list (flow or scalar)."""
    text = _yaml_strip_comment(raw)
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    names: list[str] = []
    for part in text.split(","):
        name = part.strip().strip("'\"").strip()
        if name and name not in names:
            names.append(name)
    return tuple(names)


def enabled_plugin_toolsets(config_yaml: str) -> tuple[str, ...]:
    """The plugin toolset keys the merged config enables, in config order.

    Hermes's ``session.create`` treats an explicit ``toolsets`` list as the
    session's whole toolset selection and strips every plugin toolset not named
    in it. A plugin's toolset key equals its manifest ``name``, which is exactly
    the entry in ``plugins.enabled`` — so these are the toolsets to add to the
    allowlist.

    Dependency-free (PyYAML is not a project dependency), mirroring
    :func:`person_max_concurrent_children`: reads only the top-level
    ``plugins:`` mapping (block or single-line flow ``{enabled: [...]}``) and
    its ``enabled`` list (flow ``[a, b]``, block ``- a`` lines, or one scalar).
    Returns ``()`` when absent.
    """
    if not isinstance(config_yaml, str):
        return ()
    in_plugins = False
    plugins_indent: int | None = None
    collecting = False
    names: list[str] = []
    for raw in config_yaml.lstrip("\ufeff").splitlines():
        line = raw.rstrip("\r\n")
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0:
            in_plugins = False
            plugins_indent = None
            collecting = False
            key, sep, rest = stripped.partition(":")
            if not sep or _yaml_key_name(key) != "plugins":
                continue
            rest = _yaml_strip_comment(rest)
            if rest.startswith("{") and rest.endswith("}"):
                entries = _parse_flow_mapping(rest)
                if entries is None:
                    return ()
                for entry in entries:
                    if _yaml_key_name(entry.key) == "enabled":
                        return _plugin_toolset_entries(entry.inline)
                return ()
            if rest:
                continue
            in_plugins = True
            continue
        if not in_plugins:
            continue
        if plugins_indent is None:
            plugins_indent = indent
        if indent == plugins_indent:
            collecting = False
            key, sep, rest = stripped.partition(":")
            if not sep or _yaml_key_name(key) != "enabled":
                continue
            rest = _yaml_strip_comment(rest)
            if rest.startswith("[") and rest.endswith("]"):
                return _plugin_toolset_entries(rest)
            if rest:
                return _plugin_toolset_entries(rest)
            collecting = True
            continue
        if collecting and stripped.startswith("- "):
            name = stripped[2:].strip().strip("'\"").strip()
            if name and name not in names:
                names.append(name)
        elif collecting and stripped == "-":
            continue
        elif collecting and indent < (plugins_indent or 0):
            collecting = False
    return tuple(names)


#: Hermes memory providers whose own settings file the adapter rewrites for a
#: run (proven from the stage-1 provider source: mem0 run-proven, honcho
#: source-read): the sidecar address, the placeholder key and the run
#: identifier. Others (hindsight/supermemory/openviking) are docs-only — never
#: guessed; holographic is local (no external identifier).
PROVEN_IDENTIFIER_PROVIDERS = frozenset(("mem0", "honcho"))

#: Placeholder written into the active memory provider's key field; the real key
#: never leaves the sidecar (the same value as ``worker_config.NO_KEY_HERE``,
#: kept local to avoid a layering import).
_PROVIDER_KEY_PLACEHOLDER = "not-in-this-container"
#: Where the Hermes cell image keeps its install venvs. Mirrors
#: ``docker_worker.HERMES_INSTALLS_DIR``; the image has no ``python3`` on PATH,
#: so the interpreter is resolved from ``installs/*/facts.json``.
_HERMES_INSTALLS_DIR = "/opt/bench/hermes/.hermes/installs"
#: The install-venv resolver the image's launcher (and the route re-point) uses.
_HERMES_VENV_RESOLVE = (
    'venv=$(sed -n \'s/.*"environment": *"\\([^"]*\\)".*/\\1/p\' '
    f'"{_HERMES_INSTALLS_DIR}"/*/facts.json | head -n 1)'
)


def _provider_write_snippet(python_body: str, *, warning: str) -> str:
    """Shell snippet that runs ``python_body`` with the install venv's python.

    The Hermes 1.1.2 cell image has no ``python3`` on PATH, so the interpreter
    is resolved from ``installs/*/facts.json`` exactly as the route re-point
    does. An unresolved venv warns on stderr and is not fatal: the launch
    script's success marker is ``echo 0``.
    """
    return "\n".join(
        [
            _HERMES_VENV_RESOLVE,
            'if [ -n "$venv" ] && [ -x "$venv/bin/python" ]; then',
            "  \"$venv/bin/python\" - <<'PY'",
            python_body.rstrip("\n"),
            "PY",
            "else",
            f'  echo "{warning}" >&2',
            "fi",
        ]
    )


_MEM0_WRITE = _provider_write_snippet(
    """import json, os
p = os.path.join(os.environ["HERMES_HOME"], "mem0.json")
try:
    d = json.load(open(p))
except (OSError, ValueError):
    d = {}
if not isinstance(d, dict):
    d = {}
d["host"] = os.environ.get("UPSTREAM", d.get("host", ""))
d["api_key"] = "__PROVIDER_KEY_PLACEHOLDER__"
d["user_id"] = os.environ.get("OPENDYNO_RUN", d.get("user_id", ""))
json.dump(d, open(p, "w"))""".replace(
        "__PROVIDER_KEY_PLACEHOLDER__", _PROVIDER_KEY_PLACEHOLDER
    ),
    warning="hermes memory-provider write: no python venv",
)

_HONCHO_WRITE = _provider_write_snippet(
    """import json, os
p = os.path.join(os.environ["HERMES_HOME"], "honcho.json")
try:
    d = json.load(open(p))
except (OSError, ValueError):
    d = {}
if not isinstance(d, dict):
    d = {}
hosts = d.setdefault("hosts", {})
if not isinstance(hosts, dict):
    hosts = {}
    d["hosts"] = hosts
host = hosts.setdefault("hermes", {})
if not isinstance(host, dict):
    host = {}
    hosts["hermes"] = host
host["baseUrl"] = os.environ.get("UPSTREAM", "")
host["apiKey"] = "__PROVIDER_KEY_PLACEHOLDER__"
host["workspace"] = os.environ.get("OPENDYNO_RUN", "")
json.dump(d, open(p, "w"))""".replace(
        "__PROVIDER_KEY_PLACEHOLDER__", _PROVIDER_KEY_PLACEHOLDER
    ),
    warning="hermes memory-provider write: no python venv",
)


def _yaml_provider_scalar(raw: str) -> str | None:
    """The bare provider name from a YAML scalar (quotes/comments stripped)."""
    value = _yaml_strip_comment(raw)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    if not value or value in ("~", "null"):
        return None
    return value


def person_memory_provider(config_yaml: str | None) -> str | None:
    """The person's ``memory.provider`` in config.yaml text, or None.

    Dependency-free (PyYAML is not a project dependency), mirroring
    :func:`person_max_concurrent_children`: reads only the top-level
    ``memory:`` mapping (block or single-line flow ``{provider: x}``) and the
    scalar under ``provider``.
    """
    if not isinstance(config_yaml, str):
        return None
    in_memory = False
    memory_indent: int | None = None
    for raw in config_yaml.lstrip("\ufeff").splitlines():
        line = raw.rstrip("\r\n")
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0:
            in_memory = False
            memory_indent = None
            key, sep, rest = stripped.partition(":")
            if not sep or _yaml_key_name(key) != "memory":
                continue
            rest = _yaml_strip_comment(rest)
            if rest.startswith("{") and rest.endswith("}"):
                entries = _parse_flow_mapping(rest)
                if entries is None:
                    return None
                for entry in entries:
                    if _yaml_key_name(entry.key) == "provider":
                        return _yaml_provider_scalar(entry.inline)
                return None
            if rest:
                continue
            in_memory = True
            continue
        if not in_memory:
            continue
        if memory_indent is None:
            memory_indent = indent
        if indent != memory_indent:
            continue
        key, sep, rest = stripped.partition(":")
        if sep and _yaml_key_name(key) == "provider":
            return _yaml_provider_scalar(rest)
    return None


def hermes_lead_base_url(config_yaml: str | None) -> str | None:
    """The lead provider's ``base_url`` (the sidecar URL) in config.yaml text.

    Dependency-free (PyYAML is not a project dependency). The lead is the
    generated ``providers.opendyno`` block (always emitted in block form), so
    this reads only block form: a top-level ``providers:`` whose child
    ``opendyno:`` has a ``base_url:`` child. A person's own provider blocks name
    other keys and never match ``opendyno``. None when absent or not a string.
    """
    if not isinstance(config_yaml, str):
        return None
    in_providers = False
    in_opendyno = False
    opendyno_indent = -1
    for raw in config_yaml.lstrip("\ufeff").splitlines():
        line = raw.rstrip("\r\n")
        stripped = line.lstrip(" ")
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        key, sep, rest = stripped.partition(":")
        if indent == 0:
            in_providers = (
                bool(sep)
                and key.strip() == "providers"
                and _yaml_strip_comment(rest) == ""
            )
            in_opendyno = False
            continue
        if in_opendyno:
            if indent <= opendyno_indent:
                in_opendyno = False
            elif key.strip() == "base_url":
                value = _yaml_provider_scalar(rest)
                if value:
                    return value
            continue
        if (
            in_providers
            and sep
            and key.strip() == "opendyno"
            and _yaml_strip_comment(rest) == ""
        ):
            in_opendyno = True
            opendyno_indent = indent
    return None


def hermes_provider_identifier_writes(config_yaml: str | None) -> list[str]:
    """Shell lines that prepare the proven memory provider's own settings file
    under ``$HERMES_HOME`` for this run: the sidecar address (``$UPSTREAM``),
    the placeholder key (the real key stays in the sidecar) and the run
    identifier (``$OPENDYNO_RUN``), preserving any other fields the person's
    file carries. Empty for any provider whose identifier was not proven (or no
    provider)."""
    provider = person_memory_provider(config_yaml)
    if provider == "mem0":
        return [_MEM0_WRITE]
    if provider == "honcho":
        return [_HONCHO_WRITE]
    return []


def resolve_hermes_max_children(
    helpers: HelpersAtOnce | None, *, person_max: int | None
) -> int | None:
    """The run config's ``delegation.max_concurrent_children`` for one run.

    ``helpers`` is the run's resolved ``BENCH_HELPERS`` setting: None = helpers
    off (the config key is omitted), a whole number 1–8 = the start's own
    number, and ``"unlimited"`` = the person's own
    ``delegation.max_concurrent_children`` when it is a positive whole number,
    else Hermes's own default 10.
    """
    if helpers is None:
        return None
    if helpers == "unlimited":
        return _positive_int(person_max) or HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT
    if (
        isinstance(helpers, int)
        and not isinstance(helpers, bool)
        and MIN_HELPERS <= helpers <= MAX_HELPERS
    ):
        return helpers
    raise ValueError(
        "helpers must be None (off), a whole number 1–8, or 'unlimited'; "
        f"got {helpers!r}"
    )


def _normalize_setup_path(raw: object) -> str:
    """A ``/``-separated setup-relative path with no ``./`` or leading ``/``."""
    path = str(raw).replace("\\", "/").strip()
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/").rstrip("/")


def hermes_setup_path_kept(raw: str, learned_skills: set[str]) -> bool:
    """Whether one setup path comes along under the decided Hermes staging rule.

    The rule is an allowlist: top-level ``SOUL.md``, ``config.yaml`` and the
    keyless provider files ``mem0.json``/``honcho.json``, any path under the
    person's own ``skills/`` (a learned skill folder never counts),
    ``plugins/`` or ``hooks/``. ``.env`` anywhere and every other path (memory,
    sessions, cron, pending messages, the databases, skins, logs, caches, the
    unproven providers' files and any unlisted entry) stays home.
    ``learned_skills`` names the skill folders whose ``.usage.json`` says
    ``created_by: agent``/``learn``.
    """
    path = _normalize_setup_path(raw)
    if not path or ".env" in path.lower():
        return False
    parts = path.split("/")
    if len(parts) == 1:
        # A top-level file must be SOUL.md/config.yaml; a top-level directory
        # name is kept so a walker descends into it (its files are checked).
        return parts[0] in _KEEP_TOP_FILES or parts[0] in _KEEP_TOP_DIRS
    if parts[0] not in _KEEP_TOP_DIRS:
        return False
    return not (parts[0] == "skills" and parts[1] in learned_skills)


def hermes_staging_plan(
    setup_files: Iterable[str],
    *,
    learned_skills: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Split the person's setup files into ``(keep, drop)``.

    ``setup_files`` are repo-root-relative (``/``-separated) paths of the setup
    folder's files. ``learned_skills`` names the skill folders whose
    ``.usage.json`` says ``created_by: agent``/``learn`` (the caller passes the
    already-read markers, so this stays a pure function): any path whose first
    two segments are ``skills/<name>`` for a learned name is dropped, and the
    matched skill is named once in ``drop`` with a human note.

    The decided staging rule is an allowlist (see
    :func:`hermes_setup_path_kept`): only SOUL.md, config.yaml (cleaned
    separately), the keyless provider files mem0.json/honcho.json and the
    person's own skills/plugins/hooks come along; everything else is dropped.
    Hermes's shipped skills live in the image, not the setup, so they never
    appear here.
    """
    learned = {
        name.strip("/")
        for name in (learned_skills or set())
        if isinstance(name, str) and name.strip("/")
    }
    keep: list[str] = []
    drop: list[str] = []
    learned_present: set[str] = set()
    for raw in setup_files:
        path = _normalize_setup_path(raw)
        if not path:
            continue
        parts = path.split("/")
        if ".env" in path.lower():
            drop.append(path)
        elif len(parts) >= 2 and parts[0] == "skills" and parts[1] in learned:
            learned_present.add(parts[1])
        elif hermes_setup_path_kept(path, learned):
            keep.append(path)
        else:
            drop.append(path)
    for name in sorted(learned_present):
        drop.append(f"skills/{name} (learned skill stays home)")
    return sorted(keep), sorted(drop)


# ── dependency-free config cleaning + merge ────────────────────────────────
#
# PyYAML is not a project dependency (see hermes_config_yaml). A person's own
# config.yaml comes along cleaned (no keys/logins) and merged under the run's
# generated overrides. This handles a small YAML subset: mappings by
# indentation, flow mappings ``{...}``, and scalars/sequences kept verbatim.
# Text it cannot parse is dropped, never copied raw.


@dataclass
class _YamlEntry:
    """One mapping entry of the config.yaml subset (key: inline [+ block])."""

    key: str
    inline: str = ""
    mapping: list[_YamlEntry] | None = None
    block: list[str] | None = None
    extra: list[str] | None = None


_BLOCK_SCALARS = frozenset(("|", ">", "|-", ">-", "|+", ">+"))

# Key names that hold a key or a login, never copied from the person's config.
_SENSITIVE_KEY_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "token",
        "access_token",
        "refresh_token",
        "auth",
        "authorization",
        "secret",
        "password",
        "passwd",
        "pwd",
        "credential",
        "credentials",
        "cookie",
        "cookies",
        "login",
        "logins",
        "bearer",
        "oauth",
        "client_secret",
        "private_key",
        "access_key",
        "session_key",
    }
)
_SENSITIVE_KEY_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_token",
    "_secret",
    "_password",
    "_passwd",
    "_credential",
    "_credentials",
    "_cookie",
    "_cookies",
    "_login",
    "_logins",
    "_key",
)
_SECRET_VALUE_RE = re.compile(
    r"\b(?:sk|pk|ghp|gho|ghs|ghu|glpat|xox[abprs]|tvly|hf)[-_][A-Za-z0-9_\-]{12,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bBearer\s+[A-Za-z0-9._\-]{16,}"
)
_CREDENTIAL_URL_RE = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_SENSITIVE_INLINE_KEY_RE = re.compile(
    r"(?:^|[{,\s\"'])(?:api_?key|apikey|token|secret|password|passwd"
    r"|credentials?|authorization|login|logins)\s*:",
    re.IGNORECASE,
)
_BLOCK_SENSITIVE_RE = re.compile(
    r"(?:^|[\s\-{\[,])(?:api_?key|apikey|token|secret|password|passwd"
    r"|credentials?|authorization|login|logins)\s*[:=]",
    re.IGNORECASE,
)
_LEARNED_BY = frozenset(("agent", "learn"))


def _yaml_key_name(key: str) -> str:
    """A key's comparison name (quotes stripped, case kept)."""
    return key.strip().strip("\"'").strip()


def _line_indent(text: str) -> int:
    return len(text) - len(text.lstrip(" "))


def _is_yaml_content(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and not stripped.startswith("#")


def _split_yaml_key(content: str) -> tuple[str, str] | None:
    """``key: value`` split at the first top-level colon (quotes/brackets aware)."""
    quote = ""
    depth = 0
    for index, char in enumerate(content):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth = max(0, depth - 1)
        elif char == ":" and depth == 0:
            key = content[:index].strip()
            if not key or key.startswith(("-", "?", "&", "*", "!")):
                return None
            return key, content[index + 1 :].strip()
    return None


def _dedent_block(lines: list[str]) -> list[str]:
    """Strip the block's common indentation, keeping relative indentation."""
    content = [line for line in lines if _is_yaml_content(line)]
    if not content:
        return []
    base = min(_line_indent(line) for line in content)
    return [line[base:] if line.strip() else "" for line in lines]


def _split_flow_items(inner: str) -> list[str] | None:
    """Top-level comma split of a flow mapping/sequence body."""
    items: list[str] = []
    depth = 0
    quote = ""
    start = 0
    for index, char in enumerate(inner):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth < 0:
                return None
        elif char == "," and depth == 0:
            items.append(inner[start:index])
            start = index + 1
    if quote or depth != 0:
        return None
    items.append(inner[start:])
    return items


def _parse_flow_mapping(text: str) -> list[_YamlEntry] | None:
    """Parse a single-line flow mapping ``{a: 1, b: {c: 2}}`` into entries."""
    body = text.strip()
    if not (body.startswith("{") and body.endswith("}")):
        return None
    inner = body[1:-1].strip()
    if not inner:
        return []
    items = _split_flow_items(inner)
    if items is None:
        return None
    entries: list[_YamlEntry] = []
    for item in items:
        part = item.strip()
        if not part:
            continue
        pair = _split_yaml_key(part)
        if pair is None:
            return None
        key, value = pair
        if value.startswith("{") and value.endswith("}"):
            nested = _parse_flow_mapping(value)
            if nested is not None:
                entries.append(_YamlEntry(key=key, mapping=nested))
                continue
        entries.append(_YamlEntry(key=key, inline=value))
    return entries


def _build_yaml_entry(key: str, rest: str, child_raw: list[str]) -> _YamlEntry:
    inline = rest.strip()
    value = _yaml_strip_comment(inline)
    if child_raw:
        if value in _BLOCK_SCALARS:
            return _YamlEntry(key=key, block=_dedent_block(child_raw))
        first = next((line for line in child_raw if _is_yaml_content(line)), "")
        first_content = first.lstrip(" ")
        if first_content == "-" or first_content.startswith("- "):
            return _YamlEntry(key=key, block=_dedent_block(child_raw))
        if value == "":
            nested = _parse_yaml_mapping(child_raw)
            if nested is not None:
                return _YamlEntry(key=key, mapping=nested)
            return _YamlEntry(key=key, block=_dedent_block(child_raw))
        return _YamlEntry(key=key, inline=inline, extra=_dedent_block(child_raw))
    if value.startswith("{") and value.endswith("}"):
        nested = _parse_flow_mapping(value)
        if nested is not None:
            return _YamlEntry(key=key, mapping=nested)
    return _YamlEntry(key=key, inline=inline)


def _parse_yaml_mapping(lines: list[str]) -> list[_YamlEntry] | None:
    """Parse a block mapping from raw lines; None when it is not one."""
    for line in lines:
        if not _is_yaml_content(line):
            continue
        leading = line[: len(line) - len(line.lstrip(" \t"))]
        if "\t" in leading:
            return None
        break
    content = [
        (index, _line_indent(line))
        for index, line in enumerate(lines)
        if _is_yaml_content(line)
    ]
    if not content:
        return []
    base = content[0][1]
    entries: list[_YamlEntry] = []
    pos = 0
    total = len(lines)
    while pos < total:
        line = lines[pos]
        if not _is_yaml_content(line):
            pos += 1
            continue
        indent = _line_indent(line)
        if indent != base:
            return None
        body = line[indent:]
        if body == "-" or body.startswith("- "):
            return None
        pair = _split_yaml_key(body)
        if pair is None:
            return None
        key, rest = pair
        pos += 1
        child_raw: list[str] = []
        while pos < total:
            nxt = lines[pos]
            if _is_yaml_content(nxt) and _line_indent(nxt) <= base:
                break
            child_raw.append(nxt)
            pos += 1
        while child_raw and not _is_yaml_content(child_raw[-1]):
            child_raw.pop()
        entries.append(_build_yaml_entry(key, rest, child_raw))
    return entries


def _render_yaml_entry(entry: _YamlEntry, indent: int) -> list[str]:
    pad = " " * indent
    header = f"{pad}{entry.key}:"
    if entry.inline:
        header += f" {entry.inline}"
    lines = [header]
    if entry.mapping is not None:
        for child in entry.mapping:
            lines.extend(_render_yaml_entry(child, indent + 2))
    child_pad = " " * (indent + 2)
    if entry.block is not None:
        lines.extend(f"{child_pad}{line}" if line else "" for line in entry.block)
    if entry.extra is not None:
        lines.extend(f"{child_pad}{line}" for line in entry.extra)
    return lines


def _render_yaml_mapping(entries: list[_YamlEntry]) -> list[str]:
    lines: list[str] = []
    for entry in entries:
        lines.extend(_render_yaml_entry(entry, 0))
    return lines


def _is_sensitive_key(key: str) -> bool:
    name = _yaml_key_name(key).lower().replace("-", "_").replace(" ", "_")
    if not name:
        return False
    return name in _SENSITIVE_KEY_NAMES or name.endswith(_SENSITIVE_KEY_SUFFIXES)


def _value_looks_sensitive(value: str, *, flow_like: bool = False) -> bool:
    if not value:
        return False
    if _SECRET_VALUE_RE.search(value) or _CREDENTIAL_URL_RE.search(value):
        return True
    return flow_like and bool(_SENSITIVE_INLINE_KEY_RE.search(value))


def _block_looks_sensitive(lines: list[str]) -> bool:
    for line in lines:
        if _SECRET_VALUE_RE.search(line) or _CREDENTIAL_URL_RE.search(line):
            return True
        if _BLOCK_SENSITIVE_RE.search(line):
            return True
    return False


def _entry_has_secret(entry: _YamlEntry) -> bool:
    value = _yaml_strip_comment(entry.inline)
    flow_like = value.startswith(("{", "["))
    if _value_looks_sensitive(value, flow_like=flow_like):
        return True
    if entry.block is not None and _block_looks_sensitive(entry.block):
        return True
    return entry.extra is not None and _block_looks_sensitive(entry.extra)


def _clean_yaml_entries(entries: list[_YamlEntry]) -> list[_YamlEntry]:
    cleaned: list[_YamlEntry] = []
    for entry in entries:
        if _is_sensitive_key(entry.key) or _entry_has_secret(entry):
            continue
        if entry.mapping is not None:
            nested = _clean_yaml_entries(entry.mapping)
            if not nested and not _yaml_strip_comment(entry.inline):
                continue
            cleaned.append(
                _YamlEntry(key=entry.key, inline=entry.inline, mapping=nested)
            )
        else:
            cleaned.append(entry)
    return cleaned


def _merge_yaml_entries(
    person: list[_YamlEntry], overrides: list[_YamlEntry]
) -> list[_YamlEntry]:
    override_by = {_yaml_key_name(entry.key): entry for entry in overrides}
    person_names = {_yaml_key_name(entry.key) for entry in person}
    merged: list[_YamlEntry] = []
    for entry in person:
        over = override_by.get(_yaml_key_name(entry.key))
        if over is None:
            merged.append(entry)
        elif entry.mapping is not None and over.mapping is not None:
            merged.append(
                _YamlEntry(
                    key=entry.key,
                    mapping=_merge_yaml_entries(entry.mapping, over.mapping),
                )
            )
        else:
            merged.append(over)
    for entry in overrides:
        if _yaml_key_name(entry.key) not in person_names:
            merged.append(entry)
    return merged


def learned_skills_from_usage(usage_json: str | None) -> set[str]:
    """Skill names whose ``skills/.usage.json`` says ``created_by`` agent/learn.

    The caller reads the setup's ``skills/.usage.json`` text first, so
    :func:`hermes_staging_plan` stays pure. Malformed or empty JSON means no
    learned skills.
    """
    if not isinstance(usage_json, str) or not usage_json.strip():
        return set()
    try:
        data = json.loads(usage_json)
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    learned: set[str] = set()
    for name, meta in data.items():
        if not isinstance(name, str) or not name.strip("/"):
            continue
        if not isinstance(meta, dict):
            continue
        created = meta.get("created_by")
        if isinstance(created, str) and created.strip().lower() in _LEARNED_BY:
            learned.add(name.strip("/"))
    return learned


_MERGED_CONFIG_HEADER = (
    "# OpenDyno run config for Hermes: the person's cleaned config.yaml merged\n"
    "# with the WO-HERMES overrides (overrides win; see\n"
    "# harness.adapters.hermes_harness.HERMES_OVERRIDES)."
)


def clean_person_config(config_yaml: str | None) -> str:
    """The person's config.yaml with keys and logins removed.

    Dependency-free over the block/flow YAML subset. Unparseable text yields
    ``""`` (dropped, never copied raw).
    """
    if not isinstance(config_yaml, str) or not config_yaml.strip():
        return ""
    entries = _parse_yaml_mapping(config_yaml.lstrip("\ufeff").splitlines())
    if entries is None:
        return ""
    cleaned = _clean_yaml_entries(entries)
    if not cleaned:
        return ""
    return "\n".join(_render_yaml_mapping(cleaned)) + "\n"


def merge_hermes_config(person_config_yaml: str | None, overrides_yaml: str) -> str:
    """Merge the person's cleaned config.yaml under the generated overrides.

    Deep merge on mapping entries: the overrides win at every key they set and
    every person setting not overridden survives (``mcp_servers``, ``skills``,
    ``plugins.enabled``, hooks other than ``outbound``, ...). An empty,
    unparseable or fully cleaned-away person config leaves ``overrides_yaml``
    unchanged.
    """
    overrides_entries = _parse_yaml_mapping((overrides_yaml or "").splitlines())
    person_entries: list[_YamlEntry] = []
    if isinstance(person_config_yaml, str) and person_config_yaml.strip():
        parsed = _parse_yaml_mapping(person_config_yaml.lstrip("\ufeff").splitlines())
        if parsed is not None:
            person_entries = _clean_yaml_entries(parsed)
    if overrides_entries is None:
        text = (overrides_yaml or "").strip()
        return f"{text}\n" if text else "{}\n"
    if not person_entries:
        return (
            overrides_yaml if overrides_yaml.endswith("\n") else f"{overrides_yaml}\n"
        )
    merged = _merge_yaml_entries(person_entries, overrides_entries)
    body = "\n".join(_render_yaml_mapping(merged)) + "\n"
    return f"{_MERGED_CONFIG_HEADER}\n{body}"


def _parse_hermes_version(text: object) -> str | None:
    """The bare ``X.Y.Z`` from a ``hermes --version`` line, or None."""
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.search(text)
    return match.group(1) if match else None


class HermesHarness:
    """The Hermes 1.1.2 harness behind the harness-agnostic contract."""

    def __init__(
        self,
        client: HermesRpcClient | None,
        *,
        version: str | None = None,
        model: str | None = None,
        helpers_model: str | None = None,
        base_url: str | None = None,
        push_port: int = HERMES_DEFAULT_PUSH_PORT,
        context_length: int = HERMES_DEFAULT_WINDOW,
        max_concurrent_children: int | None = HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT,
    ) -> None:
        self._client = client
        self._version = version
        # Config inputs stored for the statement, the factory's config
        # generation (hermes_config_yaml) and window_probe.
        self.model = model
        self.helpers_model = helpers_model
        self.base_url = base_url
        self.push_port = push_port
        self.context_length = context_length
        # The statement's helpers_at_once: the resolved run cap when known, else
        # Hermes's own default (never None — unlimited means the default too).
        self.max_concurrent_children = (
            _positive_int(max_concurrent_children)
            or HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT
        )
        # The drive client (HermesClient over the same RPC client), built lazily.
        self._drive_client: HarnessClient | None = None

    def _running(self) -> HermesRpcClient:
        if self._client is None:
            raise HermesRpcError(
                "HermesHarness has no client; statement-only use cannot run"
            )
        return self._client

    @property
    def statement(self) -> HarnessStatement:
        version = self._version
        if version is None:
            raw = self._running().version()
            version = _parse_hermes_version(raw) or raw.strip()
        allowed = tuple(m for m in (self.model, self.helpers_model) if m)
        return HarnessStatement(
            name="hermes",
            version=version,
            reports_size=True,  # session.stats.context_tokens
            can_compact=True,  # session.mutate compress (in place)
            self_compaction=SELF_NEVER,  # compression.enabled: false
            self_compacts_at=None,
            helpers="joined",  # delegation.gateway_mode: inline (lead waits)
            helpers_at_once=self.max_concurrent_children,
            helper_context="live",  # session.context live for the lead
            helper_view="text",  # board mirrors helpers over WS + push
            helper_kind=HELPER_KIND_LEAD_WAITS,
            helper_levels=1,  # delegation.max_spawn_depth: 1
            allowed_models=allowed or None,
            # HERMES_HOME (state.db + sessions) is exported as a directory.
            session_export="directory",
            screen="none",  # Hermes has no attachable TUI screen
            stop_one_helper=True,  # subagent.interrupt
            helper_admission="gate",
            background_job_accounting=False,  # helpers run inside the lead's turn
            event_stream=True,  # gateway WS events + hooks.outbound push
            usage_reporting="reported",  # push post_api_request usage
        )

    def version_probe(self) -> str | None:
        """The running Hermes's bare ``X.Y.Z`` version, or None."""
        try:
            return _parse_hermes_version(self._running().version())
        except Exception:  # noqa: BLE001 - probe failure is None, never a crash
            return None

    def window_probe(self) -> int | None:
        """The run's context window: the client's, else the run config's."""
        try:
            client = self._running()
        except HermesRpcError:
            client = None
        if client is not None:
            for attr in ("window", "_window", "_window_cache"):
                value = getattr(client, attr, None)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    return value
        value = self.context_length
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return None

    # ── contract methods ────────────────────────────────────────────────────

    def open(self, title: str) -> str:
        return self._running().open(title)

    def send(self, session: str, text: str) -> None:
        self._running().send(session, text)

    def state(self, session: str) -> str:
        return self._running().state(session)

    def ended(self, session: str) -> Ended:
        return self._running().ended(session)

    def context(self, session: str) -> Context:
        return self._running().context(session)

    def compact(self, session: str) -> CompactResult:
        return self._running().compact(session)

    def self_compactions(self, session: str) -> list[SelfCompaction]:
        """Always empty: Hermes's own clean-up is off for OpenDyno runs."""
        return self._running().self_compactions(session)

    def helpers(self, session: str) -> list[Helper]:
        return self._running().helpers(session)

    def stop_helper(self, session: str, id: str) -> None:
        """Stop one helper; the lead is told and goes on (``subagent.interrupt``)."""
        self._running().request(
            "subagent.interrupt", session_id=session, subagent_id=id
        )

    def abort(self, session: str) -> None:
        self._running().abort(session)

    # ── billing / live-drive passthroughs (contract metadata) ───────────────

    def usage(self, session: str) -> SessionUsage:
        """LEAD-ONLY cumulative usage from push ``post_api_request`` events."""
        return self._running().usage(session)

    def session_metrics(self, session: str) -> SessionMetrics:
        """LEAD-ONLY current metrics from push ``post_api_request`` events."""
        return self._running().session_metrics(session)

    def transcript(self, session: str) -> list:
        """Raw opencode-shaped messages; empty when there is no client."""
        client = self.client()
        if client is None:
            return []
        return client.get_messages(session)

    def session_record_path(self) -> Path | None:
        """None: the worker exports ``HERMES_HOME`` as a directory."""
        return None

    def screen(self) -> str:
        """Hermes has no screen surface; ``"none"``."""
        return "none"

    def client(self) -> HarnessClient | None:
        """The drive client over the same RPC, or None when statement-only."""
        if self._client is None:
            return None
        if self._drive_client is None:
            self._drive_client = HermesClient(self._client)
        return self._drive_client

    # ── orderly shutdown ────────────────────────────────────────────────────

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


__all__ = [
    "HERMES_DEFAULT_PUSH_PORT",
    "HERMES_DEFAULT_WINDOW",
    "HERMES_HELPERS_MODEL_ENV",
    "HERMES_MAX_CONCURRENT_CHILDREN_DEFAULT",
    "HERMES_OVERRIDES",
    "HERMES_PUSH_EVENTS",
    "PROVEN_IDENTIFIER_PROVIDERS",
    "HermesHarness",
    "clean_person_config",
    "enabled_plugin_toolsets",
    "hermes_config_yaml",
    "hermes_lead_base_url",
    "hermes_provider_identifier_writes",
    "hermes_setup_path_kept",
    "hermes_staging_plan",
    "learned_skills_from_usage",
    "merge_hermes_config",
    "person_max_concurrent_children",
    "person_memory_provider",
    "resolve_hermes_max_children",
]

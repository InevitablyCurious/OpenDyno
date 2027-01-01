"""The runner's harness factory: name -> live ``(client, harness)``.

A run selects its harness by name (opencode or pi) and the runner asks this
module for the proven version and a constructed client + harness pair. The
builder dict maps names to functions so the runner carries no harness string
branches. Imports of the heavy adapters are lazy so importing this module never
starts a process, touches the network, or pulls the adapters in.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from harness.harness_versions import harness_version

#: The no-setup default harness.
DEFAULT_HARNESS = "opencode"

#: Loopback port Hermes's ``hooks.outbound`` pushes reach (the board's push).
HERMES_PUSH_PORT = 4547


def resolve_harness(
    harness_name: str | None, *, setup_harness: str | None = None
) -> str:
    """The harness a run drives, refusing one that is not proven.

    A setup's harness wins over the requested name; with neither, the run uses
    the no-setup default. Raises ``ValueError`` when the resolved name has no
    proven version in the registry.
    """
    name = setup_harness or harness_name or DEFAULT_HARNESS
    if harness_version(name) is None:
        raise ValueError(f"harness {name!r} is not proven")
    return name


def _build_opencode(
    serve_base,
    password,
    exec_argv,
    model,
    version,
    extension_paths,
    agent_events_path=None,
    live_stream=None,
    plugin_toolsets=(),
    helpers_model="",
    aux_usage_path=None,
):
    # opencode's agent-event rows come from the control plane's SSE
    # subscription (control/cell-feeds.mjs -> control/events.mjs); the harness
    # never writes agent-events.jsonl itself. The seam is accepted and ignored.
    _ = agent_events_path
    # The live stream is telemetry the harness client does not write on this path.
    _ = live_stream
    # Only the Hermes session allowlist takes plugin toolsets; ignored here.
    _ = plugin_toolsets
    # Only Hermes needs the qualified helpers model; ignored here.
    _ = helpers_model
    # Only Hermes pushes post_auxiliary_call and persists aux-usage.jsonl.
    _ = aux_usage_path
    # The challenge package is where tests patch ServeClient; read it at call
    # time so the package seam stays honored (the same name re-exports the real
    # class normally).
    import harness.adapters.challenge as _pkg  # noqa: PLC0415

    client = _pkg.ServeClient(serve_base, password=password)
    from harness.adapters.opencode_harness import OpencodeHarness  # noqa: PLC0415

    harness = OpencodeHarness(client, model=model, version=version)
    return client, harness


def _build_pi(
    serve_base,
    password,
    exec_argv,
    model,
    version,
    extension_paths,
    agent_events_path=None,
    live_stream=None,
    plugin_toolsets=(),
    helpers_model="",
    aux_usage_path=None,
):
    _ = live_stream
    _ = plugin_toolsets
    _ = helpers_model
    _ = aux_usage_path
    from harness.adapters.pi_harness import (  # noqa: PLC0415
        DockerPiTransport,
        PiHarness,
        PiRpcClient,
    )
    from harness.adapters.pi_client import PiClient  # noqa: PLC0415

    transport = DockerPiTransport(
        exec_argv,
        extension_paths=list(extension_paths),
        model=model,
    )
    # The served model's declared context window, from its model card, so the
    # cell-start handshake has the window before the first RPC request.
    window: int | None = None
    try:
        from harness.context_budget import model_limits  # noqa: PLC0415

        window = int(model_limits(model)["context"])
    except Exception:  # noqa: BLE001 - no card for the model: handshake proceeds window-less
        window = None
    rpc = PiRpcClient(transport, window=window, agent_events_path=agent_events_path)
    client = PiClient(rpc, exec_argv=exec_argv)
    harness = PiHarness(rpc, version=version)
    return client, harness


def _build_hermes(
    serve_base,
    password,
    exec_argv,
    model,
    version,
    extension_paths,
    agent_events_path=None,
    live_stream=None,
    plugin_toolsets=(),
    helpers_model="",
    aux_usage_path=None,
):
    # The gateway speaks WS over the stdio relay driven inside the container:
    # no HTTP serve base or password is used, and extension_paths is empty.
    _ = (serve_base, password, extension_paths)
    from harness.adapters.hermes_client import (  # noqa: PLC0415
        DEFAULT_TOOLSETS,
        DockerHermesTransport,
        HermesClient,
        HermesRpcClient,
    )
    from harness.adapters.hermes_harness import (  # noqa: PLC0415
        HERMES_DEFAULT_WINDOW,
        HermesHarness,
    )

    transport = DockerHermesTransport(exec_argv)
    # The served model's declared context window, from its model card, so the
    # run config and the cell-start handshake have the window before the first
    # RPC request.
    window: int | None = None
    try:
        from harness.context_budget import model_limits  # noqa: PLC0415

        window = int(model_limits(model)["context"])
    except Exception:  # noqa: BLE001 - no card for the model: handshake proceeds window-less
        window = None
    qualified_helpers = helpers_model or os.environ.get("HELPERS_MODEL") or None
    rpc = HermesRpcClient(
        transport,
        window=window,
        agent_events_path=agent_events_path,
        live_stream=live_stream,
        # Hermes strips every plugin toolset not named in this allowlist; the
        # setup's enabled plugins ride on the proven default set.
        toolsets=DEFAULT_TOOLSETS + tuple(plugin_toolsets),
        helpers_model=qualified_helpers,
        aux_usage_path=aux_usage_path,
    )
    client = HermesClient(rpc)
    harness = HermesHarness(
        rpc,
        version=version,
        model=model,
        helpers_model=qualified_helpers,
        context_length=window or HERMES_DEFAULT_WINDOW,
    )
    return client, harness


_BUILDERS = {
    "opencode": _build_opencode,
    "pi": _build_pi,
    "hermes": _build_hermes,
}


def _refresh_opencode(client, *, model, version):
    from harness.adapters.opencode_harness import OpencodeHarness  # noqa: PLC0415

    return OpencodeHarness(client, model=model, version=version)


def _refresh_pi(client, *, model, version):
    from harness.adapters.pi_harness import PiHarness  # noqa: PLC0415

    # A moment snapshot is a fresh PiClient over the same RPC process; the Pi
    # adapter speaks the RPC client directly.
    rpc = getattr(client, "_rpc", client)
    return PiHarness(rpc, version=version)


def _refresh_hermes(client, *, model, version):
    from harness.adapters.hermes_harness import HermesHarness  # noqa: PLC0415

    # A moment snapshot is a fresh HermesClient over the same RPC process; the
    # Hermes adapter speaks the RPC client directly.
    rpc = getattr(client, "_rpc", client)
    return HermesHarness(
        rpc,
        version=version,
        model=model,
        helpers_model=(
            getattr(rpc, "_helpers_model", None)
            or os.environ.get("HELPERS_MODEL")
            or None
        ),
    )


_REFRESHERS = {
    "opencode": _refresh_opencode,
    "pi": _refresh_pi,
    "hermes": _refresh_hermes,
}


def harness_factory_for(harness_name: str, *, model: str, version: str | None = None):
    """Return ``client -> adapter`` for one harness and drive client.

    The serve drive takes a moment snapshot of its drive client
    (``client.at_this_moment()``) so a tick reads each transcript once; the
    adapter over that snapshot is rebuilt through this callable. The mapping
    keeps the per-harness constructor knowledge in this factory so the runner
    carries no harness string branches.
    """
    version = version or harness_version(harness_name)
    refresher = _REFRESHERS.get(harness_name)
    if refresher is None:
        raise ValueError(f"harness {harness_name!r} has no runner driver")
    return lambda client: refresher(client, model=model, version=version)


def build_harness(
    harness_name: str,
    *,
    serve_base: str | None = None,
    password: str | None = None,
    exec_argv=None,
    model: str,
    version: str | None = None,
    extension_paths: tuple = (),
    agent_events_path=None,
    live_stream=None,
    hermes_config_yaml: str = "",
    hermes_helpers_model: str = "",
    aux_usage_path=None,
) -> tuple[object, object]:
    """Build ``(client, harness)`` for ``harness_name``.

    ``version`` defaults to the registry's proven version. Raises ``ValueError``
    when the name has no builder. ``agent_events_path`` is the run-level
    ``agent-events.jsonl`` a harness with its own event stream writes its
    neutral rows to; a harness whose rows come from the control plane
    (opencode) ignores it. ``live_stream`` is the cell's live event stream; the
    Hermes client emits its background-review rows to it, other harnesses
    ignore it. ``hermes_config_yaml`` is the merged Hermes config.yaml text:
    its ``plugins.enabled`` entries are added to the session toolset allowlist
    (Hermes would otherwise strip the plugin toolsets). ``hermes_helpers_model``
    is the run's qualified helpers model card key (e.g. ``box/small``), from
    the enriched cell config; Hermes's bare wire id is qualified to it.
    ``aux_usage_path`` is the per-cell ``aux-usage.jsonl`` the Hermes client
    appends each ``post_auxiliary_call`` record to; other harnesses ignore it.
    """
    version = version or harness_version(harness_name)
    builder = _BUILDERS.get(harness_name)
    if builder is None:
        raise ValueError(f"harness {harness_name!r} has no runner driver")
    plugin_toolsets: tuple[str, ...] = ()
    if hermes_config_yaml:
        from harness.adapters.hermes_harness import (  # noqa: PLC0415
            enabled_plugin_toolsets,
        )

        plugin_toolsets = enabled_plugin_toolsets(hermes_config_yaml)
    return builder(
        serve_base,
        password,
        exec_argv,
        model,
        version,
        extension_paths,
        agent_events_path=agent_events_path,
        live_stream=live_stream,
        plugin_toolsets=plugin_toolsets,
        helpers_model=hermes_helpers_model,
        aux_usage_path=aux_usage_path,
    )


def _enrich_pi_cell(cell_config, *, runner) -> None:
    """Pi's cell needs its models.json and agent models staged host-side."""
    from harness.model_card import agent_models  # noqa: PLC0415

    cell_config.model = runner.model
    cell_config.pi_models_json = runner._pi_models_json()
    cell_config.pi_agent_models = tuple(agent_models().items())


def _hermes_setup_info(runner: Any):
    """The runner's resolved setup, or None when it has none (or can't be read).

    The runner holds the resolved setup as ``_setup`` (a ``SetupInUse`` whose
    ``name`` is the setup folder) and the repo root as ``_repo_root``;
    ``harness.setup`` is the one reader of a setup folder, so its
    ``config.yaml`` and ``.env`` are read through it.
    """
    setup = getattr(runner, "_setup", None)
    name = getattr(setup, "name", None)
    repo_root = getattr(runner, "_repo_root", None)
    if not isinstance(name, str) or not name or repo_root is None:
        return None
    from harness.setup import SetupError, resolve_setup  # noqa: PLC0415

    try:
        return resolve_setup(Path(repo_root), name)
    except (SetupError, OSError):
        return None


def _hermes_person_config(runner: Any) -> str:
    """The person's own Hermes ``config.yaml`` text (``""`` when absent)."""
    info = _hermes_setup_info(runner)
    if info is None:
        return ""
    try:
        return (info.folder / "config.yaml").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return ""


def _hermes_setup_helpers_model(runner: Any) -> str:
    """The setup ``.env``'s ``HELPERS_MODEL`` line, or ``""`` when absent."""
    info = _hermes_setup_info(runner)
    if info is None:
        return ""
    return info.env.get("HELPERS_MODEL") or ""


def _enrich_hermes_cell(cell_config, *, runner) -> None:
    """Hermes's cell needs its config.yaml (provider URL, models, push) staged host-side."""
    from harness.adapters.hermes_harness import (  # noqa: PLC0415
        HERMES_DEFAULT_WINDOW,
        hermes_config_yaml,
        merge_hermes_config,
        person_max_concurrent_children,
        resolve_hermes_max_children,
    )
    from harness.model_card import ModelCardError, card_for  # noqa: PLC0415

    lead = card_for(runner.model)
    base_urls = getattr(runner, "_base_urls", None) or {}
    base_url = (
        base_urls.get(lead.provider)
        or getattr(runner, "model_base_url", None)
        or lead.base_url
    )
    # A card's key is ``provider/model``; Hermes sends the config's model names
    # verbatim on the wire, so the generated config must name the card's bare
    # ``model`` id (as opencode/Pi do). Unknown helpers fall back to the string
    # as given. The setup's own ``.env`` is where the run subprocess finds
    # ``HELPERS_MODEL`` (its environment doesn't carry it), then the process
    # environment, then the lead's model.
    qualified_helpers = (
        _hermes_setup_helpers_model(runner)
        or os.environ.get("HELPERS_MODEL")
        or runner.model
    )
    # When the helpers run on a different provider than the lead, Hermes needs
    # a second provider block pointing at that provider's sidecar URL; the
    # helper's card origin (``base_url``) is unreachable from the isolated cell,
    # so only a sidecar URL from ``_base_urls`` counts.
    helpers_provider: str | None = None
    helpers_base_url: str | None = None
    try:
        helpers_card = card_for(qualified_helpers)
    except ModelCardError:
        helpers_model = qualified_helpers
    else:
        helpers_model = helpers_card.model
        if helpers_card.provider != lead.provider:
            helpers_base_url = base_urls.get(helpers_card.provider)
            if helpers_base_url is not None:
                helpers_provider = helpers_card.provider
    person_config = _hermes_person_config(runner)
    max_children = resolve_hermes_max_children(
        getattr(runner, "_helpers", None),
        person_max=person_max_concurrent_children(person_config),
    )
    cell_config.model = runner.model
    cell_config.hermes_helpers_model = qualified_helpers
    cell_config.hermes_push_port = HERMES_PUSH_PORT
    cell_config.hermes_max_concurrent_children = max_children
    # The proven Hermes version this cell's image runs; the restore/route
    # re-point seam refuses any other version at launch.
    cell_config.hermes_version = harness_version("hermes")
    generated = hermes_config_yaml(
        base_url=base_url,
        lead_model=lead.model,
        helpers_model=helpers_model,
        max_concurrent_children=max_children,
        push_port=HERMES_PUSH_PORT,
        context_length=lead.context or HERMES_DEFAULT_WINDOW,
        helpers_provider=helpers_provider,
        helpers_base_url=helpers_base_url,
    )
    # The merged config (person's own settings, overrides win) is what the
    # client reads its enabled plugin toolsets from.
    cell_config.hermes_config_yaml = merge_hermes_config(person_config, generated)


_CELL_CONFIG_ENRICHERS = {
    "pi": _enrich_pi_cell,
    "hermes": _enrich_hermes_cell,
}


def enrich_cell_config(cell_config, harness_name: str, *, runner) -> None:
    """Apply one harness's own cell-config fields; a no-op for harnesses with none."""
    enricher = _CELL_CONFIG_ENRICHERS.get(harness_name)
    if enricher is not None:
        enricher(cell_config, runner=runner)


@dataclass(frozen=True)
class DockerCellSpec:
    """Per-harness facts a ``DockerCell`` needs, owned by this factory.

    ``docker_worker`` reads these off the spec (via :func:`docker_cell_spec`)
    and never branches on the harness name; a new harness adds ONE entry to
    ``_CELL_SPECS`` and docker_worker needs no new name branch. The values are
    the *decisions* the worker used to re-derive from ``config.harness``.

    ``session_export`` mirrors ``HarnessStatement.session_export``
    (harness/harness_contract.py) — the same per-harness fact, expressed for the
    cell's teardown.
    """

    # "http" -> the launched serve publishes a host port ``start_serve`` waits
    # on; "stdio" -> the serve is an RPC process over stdio with no door to probe.
    serve_transport: str
    # Which launch-script builder docker_worker runs ("opencode" | "pi" | ...).
    launch: str
    # "database" | "jsonl" | "directory" | "none": the session record the cell
    # exports.
    session_export: str
    # Extra ``docker run`` env args (["-e", "KEY=VALUE", ...]) as a function of
    # the cell config.
    container_env: Callable[[Any], list[str]]
    # A resumed cell of this harness restores a saved Hermes home + lead
    # session id when the runner carries a resume checkpoint.
    hermes_home_restore: bool = False


def _opencode_container_env(config: Any) -> list[str]:
    # opencode's serve reads its config from the mounted per-cell file; nothing
    # extra is needed in the container env.
    return []


def _pi_container_env(config: Any) -> list[str]:
    # The lead `pi --mode rpc` and the serve-launch script both inherit these.
    # The agent dir must stay in sync with docker_worker.pi_agent_dir
    # (PI_AGENT_SUBDIR = ".pi/agent"): ``$HOME/.pi/agent``.
    return [
        "-e",
        f"PI_CODING_AGENT_DIR={config.home_dir}/.pi/agent",
        "-e",
        "PI_OFFLINE=1",
    ]


def _hermes_container_env(config: Any) -> list[str]:
    # Hermes's on-demand driver (`node /opt/bench/hermes-driver.mjs`) is spawned
    # via `docker exec` with no `-e` flags, so the isolated home/runtime env
    # MUST live in the container env (set at `docker run`) or the driver falls
    # back to `$HOME/.hermes`. HOME is already set
    # to `config.home_dir` by `_build_run_argv`. HERMES_INSTALL_STATE_DIR
    # points at a writable folder in the tmpfs home (the install tree at
    # `/opt/bench/hermes` is read-only in the cell); HERMES_RUNTIME_DIR points
    # at the image's shared tools at the non-tmpfs install home
    # `/opt/bench/hermes` (the cell's `--tmpfs /home/worker` would mask
    # anything baked there). HERMES_BIN is the image's launcher, which starts
    # Hermes on its prepared dependency environment with that writable state.
    home = config.home_dir  # /home/worker (tmpfs)
    return [
        "-e",
        f"HERMES_HOME={home}/hermes",
        "-e",
        f"HERMES_GATEWAY_LOCK_DIR={home}/locks",
        "-e",
        f"HERMES_INSTALL_STATE_DIR={home}/install-state",
        "-e",
        "HERMES_RUNTIME_DIR=/opt/bench/hermes/.hermes/tools",
        "-e",
        "HERMES_DISABLE_LAZY_INSTALLS=1",
        "-e",
        "HERMES_YOLO_MODE=1",
        "-e",
        f"HERMES_PUSH_PORT={getattr(config, 'hermes_push_port', HERMES_PUSH_PORT)}",
        "-e",
        "HERMES_BIN=/opt/bench/hermes/bin/hermes",
    ]


_CELL_SPECS = {
    "opencode": DockerCellSpec(
        serve_transport="http",
        launch="opencode",
        session_export="database",
        container_env=_opencode_container_env,
    ),
    "pi": DockerCellSpec(
        serve_transport="stdio",
        launch="pi",
        session_export="jsonl",
        container_env=_pi_container_env,
    ),
    "hermes": DockerCellSpec(
        serve_transport="stdio",  # the gateway is driven over the stdio relay, like Pi
        launch="hermes",  # docker_worker runs _hermes_serve_launch
        session_export="directory",  # Hermes exports its HERMES_HOME directory
        container_env=_hermes_container_env,
        hermes_home_restore=True,
    ),
}


def docker_cell_spec(harness_name: str) -> DockerCellSpec:
    """The docker-cell capability spec for ``harness_name`` (its factory entry).

    Raises ``ValueError`` when the name has no spec, so a harness without a
    proven cell spec fails loudly instead of silently mis-launching.
    """
    spec = _CELL_SPECS.get(harness_name)
    if spec is None:
        raise ValueError(f"harness {harness_name!r} has no docker cell spec")
    return spec


__all__ = [
    "DEFAULT_HARNESS",
    "HERMES_PUSH_PORT",
    "DockerCellSpec",
    "build_harness",
    "docker_cell_spec",
    "enrich_cell_config",
    "harness_factory_for",
    "resolve_harness",
]

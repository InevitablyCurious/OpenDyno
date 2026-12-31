"""The runner's harness factory: name -> live ``(client, harness)``.

A run selects its harness by name (opencode or pi) and the runner asks this
module for the proven version and a constructed client + harness pair. The
builder dict maps names to functions so the runner carries no harness string
branches. Imports of the heavy adapters are lazy so importing this module never
starts a process, touches the network, or pulls the adapters in.
"""

from __future__ import annotations

from harness.harness_versions import harness_version

#: The no-setup default harness.
DEFAULT_HARNESS = "opencode"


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
):
    # opencode's agent-event rows come from the control plane's SSE
    # subscription (control/cell-feeds.mjs -> control/events.mjs); the harness
    # never writes agent-events.jsonl itself. The seam is accepted and ignored.
    _ = agent_events_path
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
):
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


_BUILDERS = {
    "opencode": _build_opencode,
    "pi": _build_pi,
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


_REFRESHERS = {
    "opencode": _refresh_opencode,
    "pi": _refresh_pi,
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
) -> tuple[object, object]:
    """Build ``(client, harness)`` for ``harness_name``.

    ``version`` defaults to the registry's proven version. Raises ``ValueError``
    when the name has no builder. ``agent_events_path`` is the run-level
    ``agent-events.jsonl`` a harness with its own event stream writes its
    neutral rows to; a harness whose rows come from the control plane
    (opencode) ignores it.
    """
    version = version or harness_version(harness_name)
    builder = _BUILDERS.get(harness_name)
    if builder is None:
        raise ValueError(f"harness {harness_name!r} has no runner driver")
    return builder(
        serve_base,
        password,
        exec_argv,
        model,
        version,
        extension_paths,
        agent_events_path=agent_events_path,
    )


def _enrich_pi_cell(cell_config, *, runner) -> None:
    """Pi's cell needs its models.json and agent models staged host-side."""
    from harness.model_card import agent_models  # noqa: PLC0415

    cell_config.model = runner.model
    cell_config.pi_models_json = runner._pi_models_json()
    cell_config.pi_agent_models = tuple(agent_models().items())


_CELL_CONFIG_ENRICHERS = {
    "pi": _enrich_pi_cell,
}


def enrich_cell_config(cell_config, harness_name: str, *, runner) -> None:
    """Apply one harness's own cell-config fields; a no-op for harnesses with none."""
    enricher = _CELL_CONFIG_ENRICHERS.get(harness_name)
    if enricher is not None:
        enricher(cell_config, runner=runner)


__all__ = [
    "DEFAULT_HARNESS",
    "build_harness",
    "enrich_cell_config",
    "harness_factory_for",
    "resolve_harness",
]

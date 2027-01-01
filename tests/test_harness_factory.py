"""The runner's harness factory builds a ready ``(client, harness)`` pair.

The Pi builder gives the RPC client the served model's declared context window
from its model card, so the cell-start handshake has it before the first RPC
request. No card for the model leaves the window unset and the build intact.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from harness.adapters.docker_worker import DockerCellConfig
from harness.adapters.harness_factory import (
    HERMES_PUSH_PORT,
    build_harness,
    docker_cell_spec,
    enrich_cell_config,
    harness_factory_for,
    resolve_harness,
)
from harness.adapters.hermes_client import (
    DEFAULT_TOOLSETS,
    HermesClient,
    HermesRpcClient,
)
from harness.adapters.hermes_harness import HermesHarness
from harness.adapters.pi_client import PiClient
from harness.adapters.pi_harness import PiHarness, PiRpcClient
from harness.harness_versions import harness_version
from harness.model_card import use_card, use_cards
from tests._model_card import TEST_MODEL, make_card


def _exec_argv():
    """A docker-exec prefix, as the docker worker hands the Pi builder."""
    return lambda inner: ["docker", "exec", "-i", "-w", "/work", "cell", *inner]


def test_build_pi_gives_the_rpc_client_the_model_card_window():
    use_card(make_card(context=131_072))

    client, harness = build_harness(
        "pi", exec_argv=_exec_argv(), model=TEST_MODEL, extension_paths=()
    )

    rpc = client._rpc
    assert isinstance(client, PiClient)
    assert isinstance(rpc, PiRpcClient)
    assert isinstance(harness, PiHarness)
    assert rpc._window == 131_072
    assert harness.window_probe() == 131_072


def test_build_pi_without_a_card_for_the_model_leaves_the_window_unset():
    use_card(make_card())  # only TEST_MODEL's card is registered

    client, harness = build_harness(
        "pi", exec_argv=_exec_argv(), model="other/model", extension_paths=()
    )

    assert isinstance(harness, PiHarness)
    assert client._rpc._window is None
    assert harness.window_probe() is None


def _cell_config():
    return DockerCellConfig(
        worktree=Path("/work"),
        variant="test",
        container_name="cell",
    )


def _fake_runner():
    return types.SimpleNamespace(
        model="shop/maker",
        _pi_models_json=lambda: '{"providers": {}}',
    )


def test_enrich_cell_config_stages_pi_models(monkeypatch):
    monkeypatch.setattr(
        "harness.model_card.agent_models",
        lambda: {"impl": "shop/tiny"},
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "pi", runner=_fake_runner())

    assert cfg.model == "shop/maker"
    assert cfg.pi_models_json == '{"providers": {}}'
    assert cfg.pi_agent_models == (("impl", "shop/tiny"),)


def test_enrich_cell_config_leaves_opencode_cell_untouched():
    cfg = _cell_config()

    enrich_cell_config(cfg, "opencode", runner=_fake_runner())

    assert cfg.model == ""
    assert cfg.pi_models_json == ""
    assert cfg.pi_agent_models == ()


def test_docker_cell_spec_opencode():
    spec = docker_cell_spec("opencode")
    assert spec.serve_transport == "http"
    assert spec.launch == "opencode"
    assert spec.session_export == "database"
    assert spec.container_env(_cell_config()) == []


def test_docker_cell_spec_pi():
    spec = docker_cell_spec("pi")
    assert spec.serve_transport == "stdio"
    assert spec.launch == "pi"
    assert spec.session_export == "jsonl"
    assert spec.container_env(_cell_config()) == [
        "-e",
        "PI_CODING_AGENT_DIR=/home/worker/.pi/agent",
        "-e",
        "PI_OFFLINE=1",
    ]


def test_docker_cell_spec_hermes():
    spec = docker_cell_spec("hermes")
    assert spec.serve_transport == "stdio"
    assert spec.launch == "hermes"
    assert spec.session_export == "directory"
    assert spec.container_env(_cell_config()) == [
        "-e",
        "HERMES_HOME=/home/worker/hermes",
        "-e",
        "HERMES_GATEWAY_LOCK_DIR=/home/worker/locks",
        "-e",
        "HERMES_INSTALL_STATE_DIR=/home/worker/install-state",
        "-e",
        "HERMES_RUNTIME_DIR=/opt/bench/hermes/.hermes/tools",
        "-e",
        "HERMES_DISABLE_LAZY_INSTALLS=1",
        "-e",
        "HERMES_YOLO_MODE=1",
        "-e",
        f"HERMES_PUSH_PORT={HERMES_PUSH_PORT}",
        "-e",
        "HERMES_BIN=/opt/bench/hermes/bin/hermes",
    ]
    # neither the runtime dir nor the binary may sit under the cell's
    # `--tmpfs /home/worker` (which masks anything baked there)
    assert "HERMES_RUNTIME_DIR=/opt/bench/hermes/.hermes/tools" in spec.container_env(
        _cell_config()
    )
    assert not any(
        token.startswith("/home/worker/.hermes")
        for token in spec.container_env(_cell_config())
    )
    assert not any(
        "/home/worker/.local/bin" in token
        for token in spec.container_env(_cell_config())
    )


def test_docker_cell_spec_rejects_an_unproven_harness():
    with pytest.raises(ValueError):
        docker_cell_spec("codex")


def test_hermes_is_registered_across_the_factory():
    import harness.adapters.harness_factory as factory

    assert resolve_harness("hermes") == "hermes"
    assert harness_version("hermes") == "1.1.2"
    assert "hermes" in factory._BUILDERS
    assert "hermes" in factory._REFRESHERS
    assert "hermes" in factory._CELL_SPECS
    assert "hermes" in factory._CELL_CONFIG_ENRICHERS


def test_build_hermes_gives_the_rpc_client_the_model_card_window():
    use_card(make_card(context=131_072))

    client, harness = build_harness(
        "hermes", exec_argv=_exec_argv(), model=TEST_MODEL, extension_paths=()
    )

    rpc = client._rpc
    assert isinstance(client, HermesClient)
    assert isinstance(rpc, HermesRpcClient)
    assert isinstance(harness, HermesHarness)
    assert rpc._window == 131_072
    assert harness.context_length == 131_072
    assert harness.window_probe() == 131_072
    assert harness.model == TEST_MODEL


def test_build_hermes_without_a_card_for_the_model_leaves_the_window_unset():
    use_card(make_card())  # only TEST_MODEL's card is registered

    client, harness = build_harness(
        "hermes", exec_argv=_exec_argv(), model="other/model", extension_paths=()
    )

    assert isinstance(harness, HermesHarness)
    assert client._rpc._window is None
    assert harness.window_probe() == harness.context_length


def test_build_hermes_adds_the_configs_enabled_plugin_toolsets():
    use_card(make_card(context=131_072))

    client, _ = build_harness(
        "hermes",
        exec_argv=_exec_argv(),
        model=TEST_MODEL,
        extension_paths=(),
        hermes_config_yaml="plugins:\n  enabled: [opening-rule]\n",
    )

    rpc = client._rpc
    assert isinstance(rpc, HermesRpcClient)
    assert rpc._toolsets == list(DEFAULT_TOOLSETS) + ["opening-rule"]


def test_build_hermes_keeps_only_the_default_allowlist_without_plugins():
    use_card(make_card(context=131_072))

    client, _ = build_harness(
        "hermes", exec_argv=_exec_argv(), model=TEST_MODEL, extension_paths=()
    )

    assert client._rpc._toolsets == list(DEFAULT_TOOLSETS)


def test_harness_factory_for_hermes_refreshes_over_the_rpc_client():
    use_card(make_card(context=131_072))
    client, _ = build_harness(
        "hermes", exec_argv=_exec_argv(), model=TEST_MODEL, extension_paths=()
    )

    refresh = harness_factory_for("hermes", model=TEST_MODEL, version="1.1.2")
    refreshed = refresh(client.at_this_moment())

    assert isinstance(refreshed, HermesHarness)
    assert refreshed._client is client._rpc
    assert refreshed.model == TEST_MODEL


def _fake_hermes_runner(**over):
    values = {
        "model": TEST_MODEL,
        "_helpers": 4,
        "_base_urls": {},
        "model_base_url": "http://sidecar:4000/v1",
    }
    values.update(over)
    return types.SimpleNamespace(**values)


def test_enrich_cell_config_stages_hermes_config_yaml(monkeypatch):
    monkeypatch.setenv("HELPERS_MODEL", "shop/helper")
    use_card(make_card(context=131_072))
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=_fake_hermes_runner())

    assert cfg.model == TEST_MODEL
    assert cfg.hermes_helpers_model == "shop/helper"
    assert cfg.hermes_push_port == HERMES_PUSH_PORT
    assert cfg.hermes_max_concurrent_children == 4
    text = cfg.hermes_config_yaml
    assert "base_url: http://sidecar:4000/v1" in text
    # The config names the lead card's bare model id, not its provider/id key.
    assert f"default: {make_card().model}" in text
    assert "model: shop/helper" in text
    assert "max_concurrent_children: 4" in text
    assert f"url: http://127.0.0.1:{HERMES_PUSH_PORT}/hermes" in text
    assert "context_length: 131072" in text


def test_enrich_cell_config_hermes_uses_unqualified_model_names(monkeypatch):
    # The card names the model the provider serves (``big``/``small``); the
    # provider/id form (``cloud/big``) is only the run's card key. Hermes sends
    # the config's model names on the wire, so the generated config must carry
    # the bare ids, never the qualified names.
    monkeypatch.setenv("HELPERS_MODEL", "box/small")
    use_cards(
        make_card("cloud/big", context=131_072),
        [make_card("box/small")],
        {},
    )
    runner = _fake_hermes_runner(model="cloud/big")
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    text = cfg.hermes_config_yaml
    assert "  default: big\n" in text
    assert "  model: small\n" in text
    assert "    big:\n" in text  # model_overrides names the lead's bare id
    assert "cloud/big" not in text
    assert "box/small" not in text


def _write_hermes_setup(root: Path, config_yaml: str, *, name: str = "mine") -> Path:
    setup_dir = root / "setups" / name
    folder = setup_dir / "hermes-1.1.2"
    folder.mkdir(parents=True)
    (setup_dir / "install.sh").write_text("", encoding="utf-8")
    (folder / "config.yaml").write_text(config_yaml, encoding="utf-8")
    return setup_dir


def test_enrich_hermes_cell_reads_the_helpers_model_from_the_setup_env(
    monkeypatch, tmp_path
):
    # The run subprocess has no HELPERS_MODEL in os.environ; the setup's .env
    # carries it. The generated config must name the setup's helpers model (the
    # bare card id), not fall back to the lead's model.
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_cards(
        make_card("cloud/big", context=131_072),
        [make_card("box/small")],
        {},
    )
    setup_dir = _write_hermes_setup(tmp_path, "model:\n  default: lead\n")
    (setup_dir / ".env").write_text("HELPERS_MODEL=box/small\n", encoding="utf-8")
    runner = _fake_hermes_runner(
        model="cloud/big",
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    text = cfg.hermes_config_yaml
    assert "  default: big\n" in text
    assert "  model: small\n" in text
    assert "  model: big\n" not in text
    assert "box/small" not in text


def test_enrich_hermes_cell_routes_helpers_to_their_own_provider(monkeypatch):
    from tests.test_hermes_harness import _load_yaml_subset

    monkeypatch.setenv("HELPERS_MODEL", "box/small")
    use_cards(
        make_card("cloud/big", context=131_072),
        [make_card("box/small")],
        {},
    )
    runner = _fake_hermes_runner(
        model="cloud/big",
        _base_urls={
            "cloud": "http://sidecar:4545/v1",
            "box": "http://sidecar:4546/v1",
        },
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    config = _load_yaml_subset(cfg.hermes_config_yaml)
    assert config["providers"]["opendyno"]["base_url"] == "http://sidecar:4545/v1"
    assert config["providers"]["box"] == {
        "base_url": "http://sidecar:4546/v1",
        "api_key": "none",
        "api_mode": "chat_completions",
    }
    assert config["model"]["provider"] == "opendyno"
    assert config["model"]["default"] == "big"
    assert config["delegation"]["provider"] == "box"
    assert config["delegation"]["model"] == "small"
    assert config["model_overrides"]["box"] == {
        "_default": {"supports_reasoning": False},
        "small": {"supports_reasoning": False},
    }


def test_enrich_hermes_cell_without_a_helpers_sidecar_url_keeps_single_provider(
    monkeypatch,
):
    # A helpers provider with no sidecar entry must NOT fall back to the card's
    # host origin (unreachable from the isolated cell); the single-provider
    # shape stays.
    from tests.test_hermes_harness import _load_yaml_subset

    monkeypatch.setenv("HELPERS_MODEL", "box/small")
    use_cards(
        make_card("cloud/big", context=131_072),
        [make_card("box/small")],
        {},
    )
    runner = _fake_hermes_runner(
        model="cloud/big",
        _base_urls={"cloud": "http://sidecar:4545/v1"},
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    text = cfg.hermes_config_yaml
    config = _load_yaml_subset(text)
    assert list(config["providers"]) == ["opendyno"]
    assert config["providers"]["opendyno"]["base_url"] == "http://sidecar:4545/v1"
    assert config["delegation"]["provider"] == "opendyno"
    # The helpers card's own origin (127.0.0.1:4545) never lands in the config.
    assert "127.0.0.1:4545" not in text


def test_enrich_hermes_cell_merges_the_persons_enabled_plugins(monkeypatch, tmp_path):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    _write_hermes_setup(tmp_path, "plugins:\n  enabled: [opening-rule]\n")
    runner = _fake_hermes_runner(
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    assert "enabled: [opening-rule]" in cfg.hermes_config_yaml


def test_hermes_plugin_toolsets_flow_from_the_cell_config_to_the_rpc_client(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    _write_hermes_setup(tmp_path, "plugins:\n  enabled: [opening-rule]\n")
    runner = _fake_hermes_runner(
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()
    enrich_cell_config(cfg, "hermes", runner=runner)

    client, _ = build_harness(
        "hermes",
        exec_argv=_exec_argv(),
        model=TEST_MODEL,
        extension_paths=(),
        hermes_config_yaml=cfg.hermes_config_yaml,
    )

    assert client._rpc._toolsets == list(DEFAULT_TOOLSETS) + ["opening-rule"]


def test_enrich_hermes_cell_unlimited_takes_the_persons_number(monkeypatch, tmp_path):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    _write_hermes_setup(tmp_path, "delegation:\n  max_concurrent_children: 3\n")
    runner = _fake_hermes_runner(
        _helpers="unlimited",
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    assert cfg.hermes_max_concurrent_children == 3
    assert "max_concurrent_children: 3" in cfg.hermes_config_yaml


def test_enrich_hermes_cell_unlimited_without_a_person_number_uses_hermes_default(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    runner = _fake_hermes_runner(
        _helpers="unlimited",
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    assert cfg.hermes_max_concurrent_children == 10
    assert "max_concurrent_children: 10" in cfg.hermes_config_yaml


def test_enrich_hermes_cell_unlimited_setup_without_a_number_uses_hermes_default(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    _write_hermes_setup(tmp_path, "model:\n  default: lead\n")
    runner = _fake_hermes_runner(
        _helpers="unlimited",
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    assert cfg.hermes_max_concurrent_children == 10
    assert "max_concurrent_children: 10" in cfg.hermes_config_yaml


def test_enrich_hermes_cell_start_number_wins_over_the_persons_number(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    _write_hermes_setup(tmp_path, "delegation:\n  max_concurrent_children: 3\n")
    runner = _fake_hermes_runner(
        _helpers=5,
        _setup=types.SimpleNamespace(name="mine"),
        _repo_root=tmp_path,
    )
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=runner)

    assert cfg.hermes_max_concurrent_children == 5
    assert "max_concurrent_children: 5" in cfg.hermes_config_yaml
    assert "max_concurrent_children: 3" not in cfg.hermes_config_yaml


def test_enrich_hermes_cell_helpers_off_omits_the_cap(monkeypatch):
    monkeypatch.delenv("HELPERS_MODEL", raising=False)
    use_card(make_card(context=131_072))
    cfg = _cell_config()

    enrich_cell_config(cfg, "hermes", runner=_fake_hermes_runner(_helpers=None))

    assert cfg.hermes_max_concurrent_children is None
    assert "max_concurrent_children" not in cfg.hermes_config_yaml


def test_every_builder_harness_has_a_cell_spec():
    # Architecture invariant: every harness the factory can build/refresh must
    # also have a docker-cell spec, so a new harness can't silently fall back
    # to a missing spec at runtime.
    import harness.adapters.harness_factory as factory

    assert set(factory._CELL_SPECS) == set(factory._BUILDERS)

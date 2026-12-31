"""The runner's harness factory builds a ready ``(client, harness)`` pair.

The Pi builder gives the RPC client the served model's declared context window
from its model card, so the cell-start handshake has it before the first RPC
request. No card for the model leaves the window unset and the build intact.
"""

from __future__ import annotations

import types
from pathlib import Path

from harness.adapters.docker_worker import DockerCellConfig
from harness.adapters.harness_factory import build_harness, enrich_cell_config
from harness.adapters.pi_client import PiClient
from harness.adapters.pi_harness import PiHarness, PiRpcClient
from harness.model_card import use_card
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

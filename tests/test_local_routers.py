"""A model service of one's own, beside the pinned cloud router (harness/local_routers.py)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import local_routers as lr
from harness.adapters import docker_worker as dw
from harness.adapters.challenge.worker_config import build_worker_opencode_config
from harness.context_budget import model_limits
from harness.spend_key import SpendKeyError, resolve_cloud_api_key
from scripts.run_cumulative import roster

REPO = Path(__file__).resolve().parents[1]
MODEL = {
    "id": "big-one",
    "name": "Big One",
    "tool_call": True,
    "limit": {"context": 262144, "output": 32768},
}
GOOD = {
    "mine": {
        "label": "Mine",
        "base_url": "https://models.example.com/v1",
        "env_var": "MINE_API_KEY",
        "models": {"acme/big-one": MODEL},
    }
}


@pytest.fixture
def mine(tmp_path, monkeypatch):
    path = tmp_path / "routers.local.json"
    path.write_text(json.dumps(GOOD))
    monkeypatch.setenv("BENCH_ROUTERS_FILE", str(path))
    return path


def test_without_the_file_there_is_the_pinned_router_alone() -> None:
    assert lr.router_ids() == ["orcarouter"]
    assert lr.cloud_provider("orcarouter")["name"] == "OrcaRouter"
    assert lr.router_key_env("orcarouter") == "ORCAROUTER_API_KEY"
    assert lr.router_origin("orcarouter") == ""


def test_the_block_is_opencodes_own_format_and_never_holds_the_key(mine) -> None:
    block = lr.cloud_provider("mine")
    assert block["npm"] == "@ai-sdk/openai-compatible"
    assert block["options"]["baseURL"] == "https://models.example.com/v1"
    assert block["options"]["apiKey"] == "{env:MINE_API_KEY}"
    assert block["models"]["acme/big-one"]["id"] == "big-one"
    assert lr.router_origin("mine") == "https://models.example.com"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"base_url": "http://models.example.com/v1"}, "https"),
        ({"base_url": "https://models.example.com/api"}, "/v1"),
        ({"base_url": "https://me:pw@models.example.com/v1"}, "https"),
        ({"env_var": "mine key"}, "env_var"),
        ({"models": {"acme/big-one": {"name": "x"}}}, "limit"),
        ({"models": {"big-one": MODEL}}, "vendor/model"),
    ],
)
def test_a_file_that_cannot_be_used_is_said(mine, change, says) -> None:
    mine.write_text(json.dumps({"mine": {**GOOD["mine"], **change}}))
    with pytest.raises(lr.LocalRouterError, match=re.escape(says)):
        lr.router_ids()


@pytest.mark.parametrize("rid", ["orcarouter", "local-llm-proxy", "Mine", "a/b"])
def test_an_id_that_would_be_taken_for_another_is_refused(mine, rid) -> None:
    mine.write_text(json.dumps({rid: GOOD["mine"]}))
    with pytest.raises(lr.LocalRouterError, match="router id"):
        lr.router_ids()


def test_the_slug_is_checked_against_its_own_router(mine, capsys) -> None:
    args = SimpleNamespace(cloud=True, router="mine", provider="acme", model="big-one")
    assert roster._compose_cloud_slug(args) == "mine/acme/big-one"
    for bad in ({"router": "nobody"}, {"router": None}, {"model": "small-one"}):
        with pytest.raises(SystemExit):
            roster._compose_cloud_slug(SimpleNamespace(**{**vars(args), **bad}))
    assert "Mine provider block" in capsys.readouterr().err


def test_the_worker_is_told_its_limits_and_goes_through_the_sidecar(mine) -> None:
    assert model_limits("mine/acme/big-one") == {"context": 262144, "output": 32768}
    config = build_worker_opencode_config(
        model="mine/acme/big-one",
        reasoning_effort=None,
        proxy_base_url="http://sidecar:8443/v1",
        gates_dir="gates",
        golden_dir="golden",
    )
    provider = config["provider"]["mine"]
    assert provider["options"]["baseURL"] == "http://sidecar:8443/v1"
    assert provider["options"]["apiKey"] == "{env:MINE_API_KEY}"
    assert list(provider["models"]) == ["acme/big-one"]


def test_the_key_is_found_under_its_own_name(mine, tmp_path) -> None:
    keys = tmp_path / "cloud.env"
    keys.write_text("ORCAROUTER_API_KEY=theirs\nMINE_API_KEY=ours\n")
    assert (
        resolve_cloud_api_key(env={}, key_file=keys, key_env="MINE_API_KEY") == "ours"
    )
    assert resolve_cloud_api_key(env={}, key_file=keys) == "theirs"
    keys.write_text("ORCAROUTER_API_KEY=theirs\n")
    with pytest.raises(SpendKeyError, match="MINE_API_KEY"):
        resolve_cloud_api_key(env={}, key_file=keys, key_env="MINE_API_KEY")


def _cell(tmp_path, router: str) -> dw.DockerCellConfig:
    return dw.DockerCellConfig(
        worktree=tmp_path / "wt",
        variant="a",
        container_name="cell",
        egress_host="side",
        cloud=True,
        cloud_router=router,
    )


def test_the_sidecar_is_pointed_at_the_service_and_the_cell_gets_the_name_only(
    mine, tmp_path
) -> None:
    side = dw._build_sidecar_argv(
        config=_cell(tmp_path, "mine"), loop_kill_marker_dir=tmp_path
    )
    assert "BENCH_CLOUD_UPSTREAM=https://models.example.com" in side
    script = next(a for a in side if a.endswith("/opt/bench/egress-sidecar.js:ro"))
    assert Path(script.split(":")[0]).is_file()
    pinned = dw._build_sidecar_argv(
        config=_cell(tmp_path, "orcarouter"), loop_kill_marker_dir=tmp_path
    )
    assert not [a for a in pinned if a.startswith("BENCH_CLOUD_UPSTREAM")]
    cell = dw._build_run_argv(
        config=_cell(tmp_path, "mine"),
        worktree=tmp_path / "wt",
        uid=1,
        gid=1,
        variant="a",
    )
    assert "MINE_API_KEY" in cell
    assert "ORCAROUTER_API_KEY" not in cell


@pytest.mark.parametrize(
    ("upstream", "host"),
    [("", "api.orcarouter.ai"), ("https://models.example.com", "models.example.com")],
)
def test_the_sidecar_forwards_the_cloud_port_there(upstream, host) -> None:
    js = REPO / "images" / "sidecar" / "egress-sidecar.js"
    out = subprocess.run(
        [
            "node",
            "-e",
            f"console.log(require({json.dumps(str(js))}).UPSTREAMS[8443].host)",
        ],
        env={
            "PATH": __import__("os").environ["PATH"],
            "BENCH_CLOUD_UPSTREAM": upstream,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == host

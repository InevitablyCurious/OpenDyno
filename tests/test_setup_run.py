"""A run with somebody's tools: whose model, whose key, whose price, whose files."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge.piece_git import (
    capture_good_snapshot,
    git_commit_all,
    git_init_worktree,
    git_reset_hard,
    mend_git,
    restore_worktree_from_snapshot,
    run_git,
)
from harness.adapters.challenge.telemetry import _snapshot_state_hash
from harness.adapters.docker_worker import _build_run_argv, _serve_launch_script
from harness.checkpoint import record_checkpoint, seed_worktree_from_checkpoint
from harness.egress import ModelRoute
from harness.model_card import ModelCardError, Price, read_cards, use_cards
from harness.serve_client import (
    ServeClient,
    ServeClientError,
    the_setup_isnt_ready,
    tool_server_wrong,
)
from harness.setup import SetupInUse, what_changed
from harness.snapshot import capture_snapshot
from harness.tool_dirs import note_tool_dirs, tool_dirs, top_dirs
from scripts.run_cumulative import runner as run_mod
from tests._model_card import make_card
from tests.test_resume_from_checkpoint import _resumed_runner, _scaffold_checkpoint
from tests.test_spend_limit import _call, _Client

TASK_DIR = Path(__file__).resolve().parents[1] / "task" / "backgammon"
LEAD = make_card("cloud/big", key="CLOUD_KEY", price={"in": 2, "out": 10})
CHEAP = make_card("cloud/small", key="CLOUD_KEY", price={"in": 0.1, "out": 0.4})
LOCAL = make_card("box/tiny", key=None, base_url="http://localhost:1234/v1")
AGENTS = {"gather": "cloud/small", "doc-master": "box/tiny", "manager": "cloud/big"}
MINE = SetupInUse("my-loop", "d1", "opendyno-setup:x", "http://localhost:8000/mcp")


@pytest.fixture
def cards() -> None:
    use_cards(LEAD, [CHEAP, LOCAL], AGENTS)


def _runner(tmp_path: Path, **over: Any) -> ChallengeRunner:
    return ChallengeRunner(
        task_dir=TASK_DIR,
        work_root=tmp_path / "work",
        model=LEAD.full_name,
        price=LEAD.price,
        **over,
    )


# ── models, keys, prices ─────────────────────────────────────────────────────


def test_one_way_out_for_each_provider_with_its_own_key(cards, monkeypatch) -> None:
    monkeypatch.setenv("CLOUD_KEY", "from-opendyno")
    urls, routes = run_mod._ways_out("id", [LEAD, CHEAP, LOCAL], None)
    assert [(r.port, r.origin, r.key) for r in routes] == [
        (4545, "http://host.docker.internal:4545", "from-opendyno"),
        (4546, "http://host.docker.internal:1234", None),
    ]
    assert set(urls) == {"cloud", "box"}
    assert urls["box"].endswith(":4546/v1")
    # A key in the setup's own .env goes first: it is the one its author meant.
    setup = SimpleNamespace(env={"CLOUD_KEY": "from-the-setup"})
    assert run_mod._ways_out("id", [LEAD], setup)[1][0].key == "from-the-setup"


def test_every_helper_costs_what_its_own_model_costs(cards, tmp_path: Path) -> None:
    runner = _runner(tmp_path, setup=MINE)
    client = _Client()
    client.children_ids = ["h1"]

    def answered(model: str) -> list[dict[str, Any]]:
        provider, _, name = model.partition("/")
        said = _call(input=1_000_000)
        return [{**said, "model": {"providerID": provider, "id": name}}]

    client.messages_by_session = {"ses": answered("cloud/big")}
    client.messages_by_session["h1"] = answered("cloud/small")
    assert runner._spent_usd(client, "ses") == pytest.approx(2.1)
    # One model without a price: what the run costs can't be told, and isn't guessed.
    client.messages_by_session["h1"] = answered("box/tiny")
    assert runner._spent_usd(client, "ses") is None


def test_the_bill_has_each_model_at_its_price(cards) -> None:
    used = {"input_tokens": 1_000_000, "output_tokens": 0}
    phases = {"total": {"models": {"cloud/big": used, "cloud/small": used}}}
    total = run_mod._priced(phases, LEAD)["total"]
    assert total["cost_usd"] == pytest.approx(2.1)
    phases["total"]["models"]["box/tiny"] = used
    assert run_mod._priced(phases, LEAD)["total"]["cost_usd"] is None


def test_the_cards_come_from_the_run_folder(tmp_path: Path) -> None:
    path = tmp_path / "model-cards.json"
    path.write_text(json.dumps({"agents": AGENTS, "cards": [CHEAP.to_dict()]}))
    assert read_cards(path) == ([CHEAP], AGENTS)
    with pytest.raises(ModelCardError, match="cannot read the model cards"):
        read_cards(tmp_path / "nothing.json")


# ── the container ────────────────────────────────────────────────────────────


def test_the_container_of_a_run_with_a_setup(cards, tmp_path: Path) -> None:
    routes = [ModelRoute(4545, "http://host.docker.internal:4545", "sk-x")]
    runner = _runner(tmp_path, setup=MINE, routes=routes, base_urls={"cloud": "u"})
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True)
    config = runner._build_cell_config(
        worktree=worktree, container_name="c", egress_host="bench-egress-1"
    )
    assert (config.image, config.has_setup) == (MINE.image, True)
    # The server outside: the sidecar knows the way, the tools know the sidecar.
    assert config.tools_upstream == "http://host.docker.internal:8000"
    assert config.tools_url == "http://bench-egress-1:4560/mcp"
    argv = _build_run_argv(config=config, worktree=worktree, uid=1, gid=1, variant="a")
    assert "UPSTREAM=http://bench-egress-1:4560/mcp" in argv
    assert not any("sk-x" in part for part in argv)


def test_the_tools_key_and_header_stay_out_of_the_worker_argv(
    cards, tmp_path: Path
) -> None:
    setup = SetupInUse(
        "my-loop",
        "d1",
        "opendyno-setup:x",
        "http://localhost:8000/mcp",
        "sk-tools-secret",
        "Authorization: Token {key}",
    )
    routes = [ModelRoute(4545, "http://host.docker.internal:4545", "sk-x")]
    runner = _runner(tmp_path, setup=setup, routes=routes, base_urls={"cloud": "u"})
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True)
    config = runner._build_cell_config(
        worktree=worktree, container_name="c", egress_host="bench-egress-1"
    )
    assert config.tools_upstream_key == "sk-tools-secret"
    assert config.tools_upstream_header == "Authorization: Token {key}"
    argv = _build_run_argv(config=config, worktree=worktree, uid=1, gid=1, variant="a")
    assert not any("sk-tools-secret" in part for part in argv)
    assert not any("Authorization: Token" in part for part in argv)
    # Neither the setup nor the cell config carries the key in its repr.
    assert "sk-tools-secret" not in repr(setup)
    assert "Authorization: Token {key}" not in repr(setup)
    assert "sk-tools-secret" not in repr(config)
    assert "Authorization: Token {key}" not in repr(config)


def test_a_setup_that_cant_be_put_in_its_place_ends_the_start() -> None:
    with_setup = _serve_launch_script(4096, has_setup=True)
    assert "/opt/bench/setup/." in with_setup and "exit 97" in with_setup
    assert "/opt/bench/setup" not in _serve_launch_script(4096, has_setup=False)


# ── the tools' servers ───────────────────────────────────────────────────────


def _server(name: str, status: str, error: str | None = None) -> dict[str, Any]:
    return {"name": name, "status": {"status": status, "error": error}}


@pytest.mark.parametrize(
    ("listed", "log", "said"),
    [
        ([], "", []),
        ([_server("x", "disabled")], "", []),
        ([_server("x", "connected")], 'mcp connected" server=x tools=3', []),
        ([_server("x", "connected")], "", ["starts but offers nothing"]),
        (
            [_server("x", "failed", "ENOENT nope\nat y")],
            "",
            ["doesn't start: ENOENT nope"],
        ),
        ([_server("x", "pending")], "", ["isn't up after 1 seconds"]),
    ],
)
def test_what_is_wrong_with_a_tool_server(monkeypatch, listed, log, said) -> None:
    client = ServeClient("http://127.0.0.1:1")
    monkeypatch.setattr(client, "get_json", lambda _path: {"data": listed})
    ask: dict[str, Any] = {
        "location_directory": "/work",
        "log_reader": lambda: log,
        "timeout_s": 1,
        "settle_s": 0.0,
    }
    offered, wrong = client.tool_servers(**ask)
    assert len(wrong) == len(said) and all(a in b for a, b in zip(said, wrong))
    if said:
        with pytest.raises(
            ServeClientError, match="the setup isn't ready: its tool `x`"
        ):
            client.wait_for_mcp(**ask)
    elif log:
        assert offered == {"x": 3}


def test_what_is_wrong_with_one_tool_server() -> None:
    ask: dict[str, Any] = {"timeout_s": 1, "location_directory": "/work"}
    assert tool_server_wrong("x", status="disabled", offered=0, **ask) is None
    assert tool_server_wrong("x", status="connected", offered=3, **ask) is None
    assert (
        tool_server_wrong("x", status="connected", offered=0, **ask)
        == "its tool `x` starts but offers nothing. Does it look at /work?"
    )
    assert (
        tool_server_wrong("x", status="pending", offered=0, **ask)
        == "its tool `x` isn't up after 1 seconds"
    )
    assert (
        tool_server_wrong(
            "x", status="failed", offered=0, error="ENOENT nope\nat y", **ask
        )
        == "its tool `x` doesn't start: ENOENT nope"
    )


def test_the_setup_isnt_ready_names_every_wrong_tool() -> None:
    assert the_setup_isnt_ready([]) is None
    with pytest.raises(ServeClientError) as caught:
        the_setup_isnt_ready(["one", "two"])
    assert str(caught.value) == "the setup isn't ready: one; two"


def test_one_that_comes_up_late_is_waited_for(monkeypatch) -> None:
    client = ServeClient("http://127.0.0.1:1")
    states = iter(["pending", "pending", "connected"])
    monkeypatch.setattr(
        client, "get_json", lambda _path: {"data": [_server("x", next(states))]}
    )
    offered, wrong = client.tool_servers(
        location_directory="/work",
        log_reader=lambda: 'mcp connected" server=x tools=1',
        settle_s=0.0,
        poll_interval_s=0.0,
    )
    assert (offered, wrong) == ({"x": 1}, [])


# ── what tools write for themselves ──────────────────────────────────────────


def test_a_tools_own_folder_is_no_part_of_the_work(tmp_path: Path) -> None:
    """Not saved, not in the code's identity, and no change when only it changes."""
    worktree = tmp_path / "cell" / "worktree"
    (worktree / ".git").mkdir(parents=True)
    (worktree / ".github").mkdir()
    (worktree / "a.js").write_text("1")
    before = top_dirs(worktree)
    clean = _snapshot_state_hash(worktree)

    index = worktree / ".codegraph"
    index.mkdir()
    (index / ".gitignore").write_text("*")
    (index / "db").write_text("1")
    assert note_tool_dirs(worktree, before=before) == {".codegraph"}
    assert tool_dirs(worktree) == {".codegraph"}
    assert _snapshot_state_hash(worktree) == clean
    (index / "db").write_text("2")
    assert _snapshot_state_hash(worktree) == clean

    # Whatever the agent makes itself is its work, a dot in front or not.
    (worktree / ".mine").mkdir()
    (worktree / ".mine" / "x").write_text("x")
    changed = _snapshot_state_hash(worktree)
    assert changed != clean
    saved = capture_snapshot(
        worktree=worktree,
        snapshot_root=tmp_path / "saves",
        snapshot_id="s",
        state_hash=changed,
        state_alg="walk-v1",
        provenance={},
        excluded=tool_dirs(worktree),
    )
    assert saved is not None
    assert {p.name for p in (saved / "tree").iterdir()} == {".github", ".mine", "a.js"}


def _project_with_notes(tmp_path: Path) -> Path:
    """A project whose setup made a folder of notes before the first message."""
    worktree = tmp_path / "cell" / "worktree"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "game.ts").write_text("v1")
    assert git_init_worktree(worktree)
    before = top_dirs(worktree)
    (worktree / "notes" / "reports").mkdir(parents=True)
    (worktree / "notes" / "state.md").write_text("first")
    (worktree / ".cache").mkdir()
    (worktree / ".cache" / "db").write_text("x")
    assert note_tool_dirs(worktree, before=before) == {"notes", ".cache"}
    return worktree


def test_a_folder_of_notes_is_the_setups_whatever_its_name(tmp_path: Path) -> None:
    worktree = _project_with_notes(tmp_path)
    code = _snapshot_state_hash(worktree)
    (worktree / "notes" / "state.md").write_text("second")
    assert _snapshot_state_hash(worktree) == code
    (worktree / "src" / "game.ts").write_text("v2")
    assert _snapshot_state_hash(worktree) != code
    # A folder the agent makes later is its work.
    (worktree / "tools").mkdir()
    assert tool_dirs(worktree) == {"notes", ".cache"}


def test_going_back_to_a_good_build_leaves_the_notes_alone(tmp_path: Path) -> None:
    worktree = _project_with_notes(tmp_path)
    good = git_commit_all(worktree, "good")
    saved = capture_good_snapshot(
        run_dir=tmp_path / "cell",
        worktree=worktree,
        label="piece-1",
        state_hash=_snapshot_state_hash(worktree),
    )
    assert good and saved
    snapshot = tmp_path / "cell" / saved["snapshot"]
    assert {p.name for p in (snapshot / "tree").iterdir()} == {"src"}

    (worktree / "src" / "game.ts").write_text("broken")
    (worktree / "notes" / "state.md").write_text("what broke")
    assert git_commit_all(worktree, "broken")
    for go_back in (
        lambda: git_reset_hard(worktree, good),  # the agent's way
        lambda: restore_worktree_from_snapshot(worktree, snapshot),  # ours
    ):
        (worktree / "src" / "game.ts").write_text("broken")
        go_back()
        assert (worktree / "src" / "game.ts").read_text() == "v1"
        assert (worktree / "notes" / "state.md").read_text() == "what broke"
    # A repository that had to start afresh still doesn't see them.
    shutil.rmtree(worktree / ".git")
    assert mend_git(worktree)
    shown = run_git(worktree, "status", "--porcelain")
    assert shown is not None and shown.stdout.split() == ["??", "src/"]


def test_a_resume_has_the_notes_back_and_still_knows_whose_they_are(
    tmp_path: Path,
) -> None:
    worktree = _project_with_notes(tmp_path)
    entry = record_checkpoint(
        run_dir=tmp_path / "cell",
        worktree=worktree,
        attempt=1,
        phase="initial",
        state_hash=_snapshot_state_hash(worktree),
        run_id="r",
        excluded=tool_dirs(worktree),
    )
    assert entry is not None
    save = tmp_path / "cell" / "checkpoints" / "cp-01"
    assert {p.name for p in (save / "tree").iterdir()} == {"src"}
    assert [p.name for p in (save / "setup").iterdir()] == ["notes"]

    fresh = tmp_path / "next" / "worktree"
    (fresh / "src").mkdir(parents=True)
    (fresh / "src" / "game.ts").write_text("stub")
    seed_worktree_from_checkpoint(worktree=fresh, cp_dir=save)
    assert (fresh / "src" / "game.ts").read_text() == "v1"
    assert (fresh / "notes" / "state.md").read_text() == "first"
    assert not (fresh / ".cache").exists()
    # They are there before the tools start this time, and still the tools'.
    before = top_dirs(fresh)
    (fresh / ".cache").mkdir()
    assert note_tool_dirs(fresh, before=before) == {"notes", ".cache"}
    assert _snapshot_state_hash(fresh) == _snapshot_state_hash(worktree)


# ── the same setup after a stop ──────────────────────────────────────────────


def _identity(**over: Any) -> dict[str, Any]:
    use_cards(LEAD, [CHEAP], {"gather": "cloud/small"})
    said = MINE.identity(
        agents={"gather": "cloud/small"}, cards=[LEAD.identity(), CHEAP.identity()]
    )
    return {**said, **over}


@pytest.mark.parametrize(
    ("then", "now", "said"),
    [
        (None, None, None),
        ({}, {}, None),
        (None, {}, "the save was made without a setup"),
        ({}, None, "the save was made with the setup my-loop"),
        ({}, {"digest": "d2"}, "my-loop has changed since: its folder or install.sh"),
        ({}, {"server": None}, "the server of UPSTREAM= is another one since"),
        ({}, {"agents": {"gather": "a/b"}}, "another model since then for gather"),
        ({}, {"cards": []}, "the address, size or price of a model has changed"),
    ],
)
def test_what_has_changed_since_a_save(then, now, said) -> None:
    before = None if then is None else _identity(**then)
    after = None if now is None else _identity(**now)
    found = what_changed(before, after, then_name="my-loop", now_name="my-loop")
    assert found is None if said is None else said in found


def test_another_folder_with_the_same_tools_is_the_same_setup() -> None:
    names = {"then_name": "my-loop", "now_name": "other"}
    assert what_changed(_identity(), _identity(), **names) is None
    said = what_changed(_identity(), _identity(digest="d2"), **names)
    assert said == "the save was made with the setup my-loop, not with other"


def test_a_save_goes_on_only_with_the_setup_it_was_made_with(
    tmp_path: Path, monkeypatch
) -> None:
    cp = _scaffold_checkpoint(tmp_path, build_phase=1)
    path = cp.parent.parent / "fingerprint.json"
    recorded = json.loads(path.read_text())
    use_cards(make_card(), [], {"gather": make_card().full_name})
    same = MINE.identity(
        agents={"gather": make_card().served}, cards=[make_card().identity()]
    )
    recorded["values"]["setup"] = same
    recorded["noted"] = {"setup": "my-loop"}
    path.write_text(json.dumps(recorded))
    _resumed_runner(tmp_path, monkeypatch, cp, setup=MINE)
    other = SetupInUse("my-loop", "d2", "opendyno-setup:y")
    for setup, why in ((other, "has changed since"), (None, "with the setup my-loop")):
        with pytest.raises(ValueError, match=f"can't be resumed: .*{why}"):
            _resumed_runner(tmp_path, monkeypatch, cp, setup=setup)


def test_a_price_is_optional() -> None:
    assert Price().cost_usd({"input_tokens": 1}) is None

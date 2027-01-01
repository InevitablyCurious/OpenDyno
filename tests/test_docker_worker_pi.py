"""Pi cells: the Docker worker boots Pi (staging + `pi --mode rpc`) and exports its session."""

from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.challenge.bootstrap import BootstrapMixin
from harness.adapters.challenge.runner import _cell_start_fields
from harness.adapters.docker_worker import (
    PI_SUBAGENT_EXTENSION_DIR,
    DockerCell,
    DockerCellConfig,
    _build_run_argv,
    _pi_serve_launch,
    pi_agent_dir,
    pi_model_line_patch,
)
from harness.adapters.pi_harness import PiHarness, build_pi_argv
from harness.container_images import harness_image_name
from harness.model_card import use_cards
from tests._model_card import make_card

AGENT_DIR = "/home/worker/.pi/agent"
EXTENSION = f"{AGENT_DIR}/extensions/pi-subagent-extension/index.ts"
#: A harness identifier compared to a quoted string literal, in either order and
#: with any operator/quote form (``==``/``!=``/``===``/``!==``, ``"`` or ``'``).
HARNESS_NAME_COMPARE = re.compile(
    r"(?<![A-Za-z0-9])harness(?:_name|Name)?\s*(?:===|!==|==|!=)\s*(?:\"[^\"\n]*\"|'[^'\n]*')"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:===|!==|==|!=)\s*(?<![A-Za-z0-9])harness(?:_name|Name)?(?![A-Za-z0-9])"
)


def _config(tmp_path: Path, **over: Any) -> DockerCellConfig:
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True, exist_ok=True)
    models = {
        "providers": {
            "cloud": {
                "baseUrl": "http://bench-egress-x:4545/v1",
                "api": "openai-completions",
                "apiKey": "bench-placeholder",
                "models": [
                    {"id": "big", "contextWindow": 262_144, "maxTokens": 32_768}
                ],
            }
        }
    }
    defaults: dict[str, Any] = {
        "worktree": worktree,
        "variant": "a",
        "container_name": "bench-cell-x",
        "harness": "pi",
        "model": "cloud/big",
        "pi_models_json": json.dumps(models, indent=2) + "\n",
        "pi_agent_models": (("gather", "box/small"), ("implement", "box/small")),
    }
    defaults.update(over)
    return DockerCellConfig(**defaults)


# ── the Pi serve-launch script ───────────────────────────────────────────────


def test_pi_launch_stages_setup_models_extension_and_disables_auto_compaction(
    tmp_path: Path,
) -> None:
    script = _pi_serve_launch(_config(tmp_path, has_setup=True))

    # 1. The setup is staged into $PI_CODING_AGENT_DIR the way
    #    setup_check._pi_agent_bootstrap does it (the setup image bakes the
    #    harness-version folder's contents at /opt/bench/setup/).
    assert "cp -R /opt/bench/setup/. /home/worker/.pi/agent/" in script
    assert "exit 97" in script
    # The extension's bundled agents first, then the setup copy.
    assert "cp /opt/bench/pi-subagent-extension/agents/*.md" in script

    # 2. settings.json: compaction disabled + analytics off, merged with setup's.
    assert "s.compaction=Object.assign({},s.compaction||{},{enabled:false})" in script
    assert "s.enableAnalytics=false" in script
    # Nobody set a thinking level → off (Pi sends no reasoning field); a
    # setup-set defaultThinkingLevel/modelThinkingLevels is left untouched.
    assert (
        "if(s.defaultThinkingLevel==null&&(s.modelThinkingLevels==null"
        "||Object.keys(s.modelThinkingLevels).length===0))"
        '{s.defaultThinkingLevel="off";}' in script
    )
    assert "/home/worker/.pi/agent/settings.json" in script

    # 3. models.json: the run's model at the sidecar base URL, placeholder key.
    assert "cat > /home/worker/.pi/agent/models.json" in script
    assert "http://bench-egress-x:4545/v1" in script
    assert '"apiKey": "bench-placeholder"' in script
    assert "/home/worker/.pi/agent/models.json" in script

    # 4. The makers' extension is installed where Pi discovers it and named by -e.
    assert (
        f"cp -R {PI_SUBAGENT_EXTENSION_DIR} {AGENT_DIR}/extensions/pi-subagent-extension"
        in script
    )

    # Helper agent files get their own model line (same frontmatter patch).
    assert "model: box/small" in script
    assert "/home/worker/.pi/agent/agents/gather.md" in script

    # 5. Env the transport/script need.
    assert f"PI_CODING_AGENT_DIR={AGENT_DIR}" in script
    assert "PI_OFFLINE=1" in script
    assert "HOME=/home/worker" in script

    # 6. It launches `pi --mode rpc` (build_pi_argv(setup_run=True)), not opencode.
    expected = build_pi_argv(
        extension_paths=[EXTENSION], model="cloud/big", setup_run=True
    )
    assert "nohup pi " + " ".join(expected) in script
    assert "--no-approve" in script
    assert "--model cloud/big" in script
    assert "--mode rpc" in script
    assert "opencode serve" not in script
    # setup_run=True: no suppression flags.
    assert " -ne" not in script
    assert "--no-mcp" not in script


def test_pi_launch_without_a_setup_does_not_copy_the_setup_stage(
    tmp_path: Path,
) -> None:
    script = _pi_serve_launch(_config(tmp_path, has_setup=False))
    assert "/opt/bench/setup" not in script
    assert "exit 97" not in script
    # Still creates the agent dir, writes models/settings and launches Pi.
    assert f"mkdir -p {AGENT_DIR}/agents {AGENT_DIR}/extensions" in script
    assert "nohup pi --mode rpc" in script


def test_pi_launch_uses_the_run_model_and_sidecar_base_url(tmp_path: Path) -> None:
    config = _config(tmp_path)
    script = _pi_serve_launch(config)
    assert config.model in script
    assert "--model cloud/big" in script
    assert json.dumps("http://bench-egress-x:4545/v1")[1:-1] in script
    # No real key is ever in the script.
    assert "sk-" not in script


def test_default_config_harness_is_opencode(tmp_path: Path) -> None:
    worktree = tmp_path / "w"
    worktree.mkdir()
    config = DockerCellConfig(worktree=worktree, variant="a", container_name="c")
    assert config.harness == "opencode"


# ── start_serve dispatch ─────────────────────────────────────────────────────


class _Completed:
    def __init__(self, argv: list[str], stdout: str = "", rc: int = 0) -> None:
        self.args = argv
        self.stdout = stdout
        self.stderr = ""
        self.returncode = rc


def test_start_serve_runs_the_pi_launch_script_and_skips_http_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, has_setup=True)
    cell = DockerCell(config)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "-c" in argv and any("pi --mode rpc" in str(part) for part in argv):
            return _Completed(list(argv), stdout="4321\n")
        # _discover_serve_pids walks the pid tree.
        return _Completed(list(argv), stdout="4321\n")

    def reachable_should_not_be_called(port: int) -> str:
        raise AssertionError("a Pi cell has no HTTP serve to probe")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)
    monkeypatch.setattr(
        DockerCell,
        "_serve_reachable",
        lambda self, port: reachable_should_not_be_called(port),
    )

    cell.start_serve()

    assert cell.serve_pid == 4321
    assert calls, "start_serve must run the launch script"
    script = next(str(part) for part in calls[0] if "pi --mode rpc" in str(part))
    assert "opencode serve" not in script
    assert "nohup pi --mode rpc" in script
    assert "cp -R /opt/bench/setup/." in script


def test_start_serve_still_uses_opencode_launch_for_the_default_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, harness="opencode", has_setup=False)
    cell = DockerCell(config)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if any("opencode serve" in str(part) for part in argv):
            return _Completed(list(argv), stdout="99\n")
        return _Completed(list(argv), stdout="99\n")

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)
    monkeypatch.setattr(DockerCell, "_serve_reachable", lambda self, port: "ok")

    cell.start_serve()

    assert any("opencode serve" in str(part) for part in calls[0])
    assert not any("pi --mode rpc" in str(part) for part in calls[0])


# ── teardown export of Pi's session tree ─────────────────────────────────────


def test_pi_teardown_exports_the_session_tree_to_pi_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    cell = DockerCell(config)
    calls: list[list[str]] = []
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        data = b'{"type": "session"}\n'
        info = tarfile.TarInfo("sessions/--work--/lead.jsonl")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return _Completed(list(argv), stdout=payload.getvalue())

    monkeypatch.setattr("harness.adapters.docker_worker.subprocess.run", fake_run)

    cell._export_pi_session_pre_teardown()

    assert len(calls) == 1
    argv = calls[0]
    assert argv[:6] == ["docker", "exec", "-i", "-w", "/work", config.container_name]
    # The sessions live on the tmpfs home, which docker cp cannot read; the tree
    # is streamed out through `docker exec tar` instead.
    assert argv[6:] == ["tar", "-C", AGENT_DIR, "-cf", "-", "sessions"]
    exported = tmp_path / "cell" / "pi-session" / "sessions" / "--work--" / "lead.jsonl"
    assert exported.read_text(encoding="utf-8") == '{"type": "session"}\n'


def test_the_opencode_db_export_is_skipped_for_a_pi_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, session_db_host_path=tmp_path / "cell" / "session-db")
    cell = DockerCell(config)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "harness.adapters.docker_worker.subprocess.run",
        lambda argv, **kwargs: calls.append(list(argv)) or _Completed(list(argv)),
    )
    cell._export_session_db_pre_teardown()
    assert calls == []


# ── container env for Pi ─────────────────────────────────────────────────────


def test_pi_run_argv_carries_pi_env_and_no_key(tmp_path: Path) -> None:
    config = _config(tmp_path)
    argv = _build_run_argv(
        config=config, worktree=config.worktree, uid=1, gid=1, variant="a"
    )
    assert f"PI_CODING_AGENT_DIR={AGENT_DIR}" in argv
    assert "PI_OFFLINE=1" in argv
    assert not any("sk-" in str(part) for part in argv)


def test_opencode_run_argv_does_not_carry_pi_env(tmp_path: Path) -> None:
    config = _config(tmp_path, harness="opencode")
    argv = _build_run_argv(
        config=config, worktree=config.worktree, uid=1, gid=1, variant="a"
    )
    assert not any(str(part).startswith("PI_CODING_AGENT_DIR=") for part in argv)


# ── bootstrap builds the Pi agent dir inputs ─────────────────────────────────


def test_cell_config_for_a_pi_run_carries_models_and_harness(tmp_path: Path) -> None:
    lead = make_card("cloud/big")
    use_cards(lead, [make_card("box/small")], {"gather": "box/small"})

    class Cell(BootstrapMixin):
        variant = "a"
        model = lead.full_name
        max_output_tokens = None
        _helpers = 1
        _setup = None
        _routes: tuple = ()
        _harness_name = "pi"
        serve_host_port = 8719
        serve_container_port = 4096

        def __init__(self) -> None:
            self._base_urls = {
                "cloud": "http://bench-egress-x:4545/v1",
                "box": "http://bench-egress-x:4546/v1",
            }

        def _progress(self, _message: str) -> None:
            pass

    run = Cell()
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True)
    config = run._build_cell_config(worktree=worktree, container_name="c")

    assert config.harness == "pi"
    assert config.image == harness_image_name("pi", "1.12.0")
    assert config.model == "cloud/big"
    assert config.pi_agent_models == (("gather", "box/small"),)
    models = json.loads(config.pi_models_json)["providers"]
    assert models["cloud"]["baseUrl"] == "http://bench-egress-x:4545/v1"
    assert models["cloud"]["apiKey"] == "bench-placeholder"
    assert models["box"]["baseUrl"] == "http://bench-egress-x:4546/v1"
    assert {m["id"] for m in models["cloud"]["models"]} == {"big"}
    assert {m["id"] for m in models["box"]["models"]} == {"small"}


def test_opencode_cell_config_stays_opencode(tmp_path: Path) -> None:
    lead = make_card()
    use_cards(lead)
    worktree = tmp_path / "cell" / "worktree"
    worktree.mkdir(parents=True)

    class Cell(BootstrapMixin):
        variant = "a"
        model = lead.full_name
        max_output_tokens = None
        _helpers = None
        _setup = None
        _routes: tuple = ()
        _base_urls = None
        serve_host_port = 8719
        serve_container_port = 4096

        def _progress(self, _message: str) -> None:
            pass

    config = Cell()._build_cell_config(worktree=worktree, container_name="c")
    assert config.harness == "opencode"
    assert config.image == harness_image_name("opencode", "2.7.0")
    assert config.pi_models_json == ""


# ── cell.start fields: a Pi cell has no serve and helper_view="none" ──────────


def test_cell_start_fields_for_pi_omit_serve_fields_and_say_helper_view_none() -> None:
    harness = PiHarness(None, version="1.12.0")
    fields = _cell_start_fields(
        harness, serve_host_port=8719, serve_url="http://127.0.0.1:8719"
    )
    assert fields["helper_view"] == "none"
    assert "serve_host_port" not in fields
    assert "serve_url" not in fields


def test_cell_start_fields_for_a_screen_harness_keep_serve_fields() -> None:
    class ScreenHarness:
        statement = type("S", (), {"helper_view": "screen"})()

        def screen(self) -> str:
            return "screen"

    fields = _cell_start_fields(
        ScreenHarness(), serve_host_port=8719, serve_url="http://127.0.0.1:8719"
    )
    assert fields["helper_view"] == "screen"
    assert fields["serve_host_port"] == 8719
    assert fields["serve_url"] == "http://127.0.0.1:8719"


def test_pi_agent_dir_is_under_the_tmpfs_home(tmp_path: Path) -> None:
    assert pi_agent_dir(_config(tmp_path)) == AGENT_DIR


def test_pi_model_line_patch_overwrites_existing_model_and_inserts_when_absent(
    tmp_path: Path,
) -> None:
    # The run's resolved model must replace a model: line the setup's own agent
    # file carried (that line never counts; the .env line or the lead's model does).
    agent = tmp_path / "gather.md"
    agent.write_text(
        "---\nname: gather\nmodel: cloud/big\ndescription: gather\n---\nbody\n"
    )
    done = subprocess.run(
        ["sh", "-c", pi_model_line_patch(str(agent), "box/small")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    text = agent.read_text()
    assert "model: box/small" in text
    assert "model: cloud/big" not in text
    assert text == (
        "---\nname: gather\nmodel: box/small\ndescription: gather\n---\nbody\n"
    )

    # A file with no model: line still gets one inside the frontmatter block.
    bare = tmp_path / "implement.md"
    bare.write_text("---\nname: implement\n---\nbody\n")
    done = subprocess.run(
        ["sh", "-c", pi_model_line_patch(str(bare), "box/small")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert bare.read_text() == "---\nname: implement\nmodel: box/small\n---\nbody\n"


def test_docker_worker_dispatches_on_spec_not_harness_name() -> None:
    """docker_worker asks the factory for its spec, never branches on the name.

    The four per-harness decisions (serve launch/transport, the two session
    exports, the container env) moved into harness_factory's per-harness spec.
    Guard the source: no harness identifier may be compared against a quoted
    string literal (any operator or quote form), and the factory lookup must
    still be present.
    """
    repo_root = Path(__file__).resolve().parents[1]
    payload = (repo_root / "harness" / "adapters" / "docker_worker.py").read_text(
        encoding="utf-8"
    )
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/adapters/docker_worker.py"
    )
    assert "docker_cell_spec(" in payload


def test_pi_run_argv_env_comes_from_the_factory_spec(tmp_path: Path) -> None:
    """The container-env contribution flows from the spec, not a name branch."""
    from harness.adapters.harness_factory import docker_cell_spec

    config = _config(tmp_path)
    argv = _build_run_argv(
        config=config, worktree=config.worktree, uid=1, gid=1, variant="a"
    )
    for token in docker_cell_spec("pi").container_env(config):
        assert token in argv
    # opencode's spec contributes nothing, so its env tokens are absent.
    assert docker_cell_spec("opencode").container_env(config) == []

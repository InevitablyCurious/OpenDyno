"""A setup folder: read, looked over, and turned into a container (docs/setups.md)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness import setup_check, setup_image
from harness.adapters import docker_worker
from harness.adapters.challenge.bootstrap import BootstrapMixin
from harness.adapters.docker_worker import worker_config_host_dir
from harness.container_images import harness_image_name
from harness.setup import (
    SetupError,
    SetupInUse,
    list_setups,
    read_settings,
    resolve_setup,
)
from harness.setup_check import about, look, run_check
from harness.setup_image import copy_setup, setup_digest, setup_files, setup_image_name

REPO = Path(__file__).resolve().parents[1]
#: A harness identifier compared to a quoted string literal, in either order and
#: with any operator/quote form (``==``/``!=``/``===``/``!==``, ``"`` or ``'``).
HARNESS_NAME_COMPARE = re.compile(
    r"(?<![A-Za-z0-9])harness(?:_name|Name)?\s*(?:===|!==|==|!=)\s*(?:\"[^\"\n]*\"|'[^'\n]*')"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:===|!==|==|!=)\s*(?<![A-Za-z0-9])harness(?:_name|Name)?(?![A-Za-z0-9])"
)
FILES = {
    "install.sh": "npm install -g @x/graph@1.0.1\n",
    ".env": "GATHER_MODEL=openrouter/a/b\nDOC_MASTER_MODEL=lm-studio/q:35b\n",
    "opencode-2.7.0/AGENTS.md": "# Rules\n\nWrite a test first.\n",
    "opencode-2.7.0/opencode.json": """{
      // who leads
      "default_agent": "manager",
      "agent": {"title": {"model": "x/y"}, "reviewer": {"mode": "subagent"},
                "old": {"disable": true},},
      "mcp": {"graph": {"type": "local", "command": ["x-graph", "serve"]}},
    }""",
    "opencode-2.7.0/agent/manager.md": "---\nmode: primary\n---\nLead.\n",
    "opencode-2.7.0/agent/gather.md": "---\nmode: subagent\nmodel: a/b\n---\nRead.\n",
    "opencode-2.7.0/agent/doc-master.md": "Write it down.\n",
    "opencode-2.7.0/agents/impl/code-writer.md": "---\nmode: 'subagent'\n---\nCode.\n",
    "opencode-2.7.0/skills/tests/SKILL.md": "---\nname: node-tests\n---\nHow.\n",
}


@pytest.fixture
def make(tmp_path: Path):
    """Write a setup, with files changed, added (text) or left out (None)."""

    def write(name: str = "my-loop", **changed: str | None) -> Path:
        folder = tmp_path / "setups" / name
        for rel, text in {**FILES, **changed}.items():
            if text is not None:
                path = folder / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        return folder

    return write


def _setup(tmp_path: Path, name: str = "my-loop"):
    return resolve_setup(tmp_path, name)


# ── reading ──────────────────────────────────────────────────────────────────


def test_who_helps_who_leads_and_who_runs_on_what(make, tmp_path: Path) -> None:
    make()
    setup = _setup(tmp_path)
    assert (setup.harness, setup.version) == ("opencode", "2.7.0")
    # opencode's own names, and the line each has in .env.
    assert {h.id: h.key for h in setup.helpers} == {
        "gather": "GATHER_MODEL",
        "doc-master": "DOC_MASTER_MODEL",
        "impl/code-writer": "IMPL_CODE_WRITER_MODEL",
        "reviewer": "REVIEWER_MODEL",
    }
    assert setup.others == ("manager", "title")
    assert setup.models == {"gather": "openrouter/a/b", "doc-master": "lm-studio/q:35b"}


def test_of_the_env_file_only_models_and_key_names_are_shown(
    make, tmp_path: Path
) -> None:
    make(**{".env": "GATHER_MODEL=a/b\nMY_API_KEY=sk-secret\nUPSTREAM=http://h:1\n"})
    setup = _setup(tmp_path)
    said = str(setup.describe())
    assert "a/b" in said and "MY_API_KEY" in said
    assert setup.upstream == "http://h:1" and setup.describe()["outside_server"] is True
    for shown in (said, repr(setup), str(about(tmp_path, "my-loop"))):
        assert "sk-secret" not in shown and "http://h:1" not in shown


def test_the_tools_upstream_key_and_header_stay_host_side(make, tmp_path: Path) -> None:
    make(
        **{
            ".env": "UPSTREAM=http://h:1\nUPSTREAM_KEY=sk-tools-secret\n"
            "UPSTREAM_HEADER=Authorization: Token {key}\n"
        }
    )
    setup = _setup(tmp_path)
    assert setup.upstream_key == "sk-tools-secret"
    assert setup.upstream_header == "Authorization: Token {key}"
    # The key is listed by name only; the header template is not a secret.
    assert "UPSTREAM_KEY" in setup.describe()["keys"]
    assert "UPSTREAM_HEADER" not in setup.describe()["keys"]
    for shown in (str(setup.describe()), repr(setup), str(about(tmp_path, "my-loop"))):
        assert "sk-tools-secret" not in shown
    # identity() (defined on SetupInUse) keeps its exact shape and no secret.
    setup_in_use = SetupInUse(
        setup.name,
        setup_digest(setup),
        setup_image_name(setup),
        setup.upstream,
        upstream_key="sk-tools-secret",
        upstream_header="Authorization: Token {key}",
    )
    identity = setup_in_use.identity(agents={}, cards=[])
    assert set(identity) == {"digest", "server", "agents", "cards"}
    assert "sk-tools-secret" not in str(identity)
    # The dataclass repr never carries the key or the auth-header template.
    assert "sk-tools-secret" not in repr(setup_in_use)
    assert "Authorization: Token {key}" not in repr(setup_in_use)


def test_setup_module_reads_per_harness_data_not_harness_name_branches() -> None:
    """harness/setup.py looks up per-harness readers, never branches on the name.

    reasoning_effort and _agents moved into module-level per-harness reader tables,
    so no harness identifier may be compared against a quoted string literal (any
    operator or quote form), and the reader table must still be present.
    """
    repo_root = Path(__file__).resolve().parents[1]
    payload = (repo_root / "harness" / "setup.py").read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/setup.py"
    )
    assert "_AGENT_READERS" in payload


def test_setup_image_module_uses_per_harness_data_not_harness_name_branches() -> None:
    """harness/setup_image.py looks up per-harness data, never the name.

    The learned-skill runtime-state exclusion moved into a module-level
    per-harness table, so no harness identifier may be compared against a quoted
    string literal (any operator or quote form), and the table must still be
    present.
    """
    repo_root = Path(__file__).resolve().parents[1]
    payload = (repo_root / "harness" / "setup_image.py").read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/setup_image.py"
    )
    assert "_LEARNED_STATE_HARNESSES" in payload


def test_setup_check_module_uses_per_harness_data_not_harness_name_branches() -> None:
    """harness/setup_check.py looks up per-harness tables, never the name.

    The Hermes notes, the proven-identifier reader and the part-dispatch runners
    moved into module-level per-harness tables, so no harness identifier may be
    compared against a quoted string literal (any operator or quote form), and
    the reads table must still be present.
    """
    repo_root = Path(__file__).resolve().parents[1]
    payload = (repo_root / "harness" / "setup_check.py").read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/setup_check.py"
    )
    assert "_READS" in payload


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"install.sh": None}, "install.sh is missing"),
        (
            {
                "opencode-2.6.0/x": "",
            },
            "there are 2",
        ),
        ({"opencode-2.7.0/opencode.json": "{oops"}, "opencode.json can't be read"),
    ],
)
def test_a_setup_that_cant_be_read_says_why(make, tmp_path, changed, said) -> None:
    make(**changed)
    with pytest.raises(SetupError, match=said):
        _setup(tmp_path)
    # The screen lists it all the same: the reason stands beside its name.
    assert list_setups(tmp_path) == ["my-loop"]
    assert said in about(tmp_path, "my-loop")["problem"]


def test_other_folders_beside_it_are_the_persons_own(make, tmp_path: Path) -> None:
    make(**{"my-notes/x.md": "", "old-stuff/y": ""})
    assert _setup(tmp_path).version == "2.7.0"


def test_a_version_nobody_validated_and_names_that_are_no_setup(tmp_path: Path) -> None:
    (tmp_path / "setups" / "new" / "opencode-3.0.0").mkdir(parents=True)
    with pytest.raises(SetupError, match="opencode 3.0.0, which OpenDyno hasn't"):
        _setup(tmp_path, "new")
    for name in ("", "..", "a/b", ".hidden", "examples", "nobody"):
        with pytest.raises(SetupError):
            _setup(tmp_path, name)


def test_settings_may_hold_comments_but_not_inside_strings(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    path.write_text('{"a": "http://x/*no*/", /* c */ "b": [1, 2,], // d\n}')
    assert read_settings(path) == {"a": "http://x/*no*/", "b": [1, 2]}


# ── the container ────────────────────────────────────────────────────────────


def test_one_changed_byte_is_another_setup(make, tmp_path: Path) -> None:
    folder = make()
    first = setup_digest(_setup(tmp_path))
    assert setup_digest(_setup(tmp_path)) == first
    seen = {first}
    skill = folder / "opencode-2.7.0/skills/tests/SKILL.md"
    skill.write_text(skill.read_text() + " ")
    seen.add(setup_digest(_setup(tmp_path)))
    (folder / "install.sh").write_text("")
    seen.add(setup_digest(_setup(tmp_path)))
    skill.chmod(0o755)
    seen.add(setup_digest(_setup(tmp_path)))
    assert len(seen) == 4
    # The models are no part of the files: they are on their cards.
    (folder / ".env").write_text("")
    assert setup_digest(_setup(tmp_path)) in seen


def test_another_harness_image_is_another_container(
    make, tmp_path, monkeypatch
) -> None:
    """Whatever OpenDyno changes in its own layers, no setup keeps the old ones."""
    make()
    before = setup_image_name(_setup(tmp_path))
    monkeypatch.setattr(setup_image, "harness_source_digest", lambda *_a: "changed")
    assert setup_image_name(_setup(tmp_path)) != before


def test_the_earlier_container_of_a_folder_goes_when_a_new_one_is_built(
    make, tmp_path, monkeypatch
) -> None:
    make()
    setup = _setup(tmp_path)
    image = setup_image_name(setup)
    asked: list[tuple[str, ...]] = []

    def docker(*argv: str):
        asked.append(argv)
        there = argv[:2] != ("image", "inspect")
        listed = f"{image}\nopendyno-setup:older\n" if argv[0] == "images" else ""
        return subprocess.CompletedProcess(argv, 0 if there else 1, listed, "")

    monkeypatch.setattr(setup_image, "_docker", docker)
    assert setup_image.ensure_setup_image(setup) == image
    assert [a for a in asked if a[:2] == ("image", "rm")] == [
        ("image", "rm", "opendyno-setup:older")
    ]
    # Only this folder's: the label names it, and nothing is ever forced.
    [label] = {a[a.index("--label") + 1] for a in asked if "--label" in a}
    assert ("images", "--filter", f"label={label}") == asked[-2][:3]
    assert not any("-f" in a for a in asked if a[0] in ("image", "images"))


#: The lines docker really wrote, for each way a build can stop.
_STOPPED = (
    '#8 ERROR: process "/bin/sh -c mkdir -p" did not complete successfully: exit code: '
)
_BASE = harness_image_name("opencode", "2.7.0")


@pytest.mark.parametrize(
    ("log", "said"),
    [
        (
            f"#8 0.112 first\n#8 0.113 the disk is full\n{_STOPPED}3\n",
            "install.sh stopped with exit code 3:\nfirst\nthe disk is full",
        ),
        (
            f"#5 transferring context: 2B done\n{_STOPPED}4\n",
            "install.sh stopped with exit code 4 and said nothing",
        ),
        (
            (
                f"#8 0.1 added nothing\n#8 0.2 {setup_image._PACKAGES}\n"
                "#8 1.3 npm error code E404\n#8 1.3 npm error 404 Not Found - GET x\n"
                f"#8 1.3 npm error 404\n#8 1.3 npm error 404  'x' is not there\n"
                f"#8 1.3 npm error A complete log: y\n{_STOPPED}1\n"
            ),
            (
                "the packages of package.json couldn't be installed:\nnpm error code E404\n"
                "npm error 404 Not Found - GET x\nnpm error 404\n"
                "npm error 404  'x' is not there"
            ),
        ),
        (
            (
                f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
                f"ERROR: failed to build: failed to solve: {_BASE}: failed to resolve\n"
            ),
            (
                "the opencode-2.7.0 container isn't built on this computer yet: "
                "make start builds it"
            ),
        ),
        (
            (
                f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
                "ERROR: failed to build: no space left on device\n"
            ),
            (
                "docker couldn't build the container:\n"
                f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
                "ERROR: failed to build: no space left on device"
            ),
        ),
    ],
)
def test_a_container_that_cant_be_built_says_what_stopped_it(
    make, tmp_path: Path, log: str, said: str
) -> None:
    make()
    assert setup_image._why_not_built(_setup(tmp_path), log) == said


def test_links_count_as_what_they_lead_to(make, tmp_path: Path) -> None:
    """Many people keep their tools somewhere else and link them in."""
    folder = make() / "opencode-2.7.0"
    elsewhere = tmp_path / "dotfiles" / "review"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text("one")
    (folder / "skills" / "review").symlink_to(elsewhere)
    first = setup_digest(_setup(tmp_path))
    assert "skills/review/SKILL.md" in dict(setup_files(folder))
    (elsewhere / "SKILL.md").write_text("two")
    assert setup_digest(_setup(tmp_path)) != first

    (folder / "skills" / "gone").symlink_to(tmp_path / "nowhere")
    with pytest.raises(
        SetupError, match="skills/gone is a link to something that isn't"
    ):
        setup_digest(_setup(tmp_path))
    (folder / "skills" / "gone").unlink()
    (folder / "skills" / "loop").symlink_to(folder)
    with pytest.raises(SetupError, match="a link to a folder it is in"):
        setup_digest(_setup(tmp_path))


def test_no_key_and_no_mac_build_is_ever_copied(make, tmp_path: Path) -> None:
    make(
        **{
            "opencode-2.7.0/.env": "KEY=sk-secret",
            "opencode-2.7.0/plugin/node_modules/x/index.js": "",
            ".env.backup": "KEY=sk-secret",
            "notes.txt": "mine",
        }
    )
    to = tmp_path / "copy"
    copy_setup(_setup(tmp_path), to, folder="setup")
    copied = {p.relative_to(to).as_posix() for p in to.rglob("*") if p.is_file()}
    assert "install.sh" in copied and "setup/agent/gather.md" in copied
    assert not [c for c in copied if ".env" in c or "node_modules" in c or "notes" in c]


def test_a_harness_without_dropped_state_bakes_its_whole_folder(
    make, tmp_path: Path
) -> None:
    """opencode and Pi have no dropped-state entry: their folder is copied whole."""
    make(
        **{
            "opencode-2.7.0/memories/MEMORY.md": "remember\n",
            "opencode-2.7.0/sessions/s1.jsonl": "{}\n",
            "opencode-2.7.0/state.db": "state\n",
            "opencode-2.7.0/skills/.usage.json": '{"tests": {"created_by": "agent"}}',
            "opencode-2.7.0/skins/default.json": "{}\n",
        }
    )
    setup = _setup(tmp_path)
    to = tmp_path / "copy"
    copy_setup(setup, to, folder="setup")
    copied = {p.relative_to(to).as_posix() for p in to.rglob("*") if p.is_file()}
    full = {rel for rel, _path in setup_files(setup.folder)}
    assert full == {rel for rel, _path in setup_files(setup.folder, harness="opencode")}
    assert {
        "setup/memories/MEMORY.md",
        "setup/sessions/s1.jsonl",
        "setup/state.db",
        "setup/skills/.usage.json",
        "setup/skins/default.json",
    } <= copied
    assert {
        "memories/MEMORY.md",
        "sessions/s1.jsonl",
        "state.db",
        "skills/.usage.json",
        "skins/default.json",
    } <= full

    shutil.copytree(
        REPO / "setups" / "examples" / "pi", tmp_path / "pi" / "setups" / "p"
    )
    pi = resolve_setup(tmp_path / "pi", "p")
    for rel in (
        "memories/MEMORY.md",
        "sessions/s1.jsonl",
        "state.db",
        "skills/.usage.json",
    ):
        path = pi.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("state\n", encoding="utf-8")
    assert {rel for rel, _ in setup_files(pi.folder, harness="pi")} == {
        rel for rel, _ in setup_files(pi.folder)
    }
    pi_to = tmp_path / "pi-copy"
    copy_setup(pi, pi_to, folder="setup")
    pi_copied = {
        p.relative_to(pi_to).as_posix() for p in pi_to.rglob("*") if p.is_file()
    }
    assert {
        "setup/memories/MEMORY.md",
        "setup/sessions/s1.jsonl",
        "setup/state.db",
        "setup/skills/.usage.json",
    } <= pi_copied


# ── looking at the files ─────────────────────────────────────────────────────


def test_a_good_setup_has_nothing_wrong_and_says_who_has_no_line(
    make, tmp_path
) -> None:
    make()
    lines, notes = look(_setup(tmp_path))
    assert lines == []
    assert notes == [
        f"`{name}` has no line {key}= in .env, so it runs on the lead's model"
        for name, key in [
            ("impl/code-writer", "IMPL_CODE_WRITER_MODEL"),
            ("reviewer", "REVIEWER_MODEL"),
        ]
    ]


def test_the_note_names_the_model_a_helpers_own_file_asks_for(make, tmp_path) -> None:
    make(**{".env": "DOC_MASTER_MODEL=lm-studio/q:35b\n"})
    _, notes = look(_setup(tmp_path))
    assert notes[0] == (
        "`gather` has no line GATHER_MODEL= in .env, so it runs on the lead's model "
        "and not on a/b, which its own file names"
    )


CONFIG = "opencode-2.7.0/opencode.json"
SECRET = "sk-" + "a1B2c3D4" * 4


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"install.sh": "npm i -g a@1.2.3 b\n"}, "`b` has no fixed version"),
        ({"install.sh": "npm i -g a@latest\n"}, "`a@latest` has no fixed version"),
        (
            {"install.sh": "true && pip3 install uv==1.2 x\n"},
            "`x` has no fixed version",
        ),
        (
            {CONFIG: '{\n "x": {"apiKey": "' + SECRET + '"}}'},
            (
                "there is a key in opencode-2.7.0/opencode.json line 2 (apiKey); "
                "it belongs in .env as UPSTREAM_KEY"
            ),
        ),
        (
            {CONFIG: '{\n\n "x": "/opt/homebrew/bin/graph"}'},
            "opencode.json line 3 points at your own computer: /opt/homebrew/bin/graph",
        ),
        (
            {"opencode-2.7.0/rules/a.md": "x"},
            "opencode-2.7.0/rules is never read: opencode doesn't know it",
        ),
        ({".env": "TESTER_MODEL=a/b"}, "TESTER_MODEL is in .env, but there is no such"),
        (
            {".env": "MANAGER_MODEL=a/b"},
            "`manager` leads: it runs on the model you choose",
        ),
    ],
)
def test_each_fault_is_found_and_nothing_else(make, tmp_path, changed, said) -> None:
    make(**changed)
    lines, _ = look(_setup(tmp_path))
    assert len(lines) == 1, lines
    assert said in lines[0]
    assert SECRET not in lines[0]


@pytest.mark.parametrize(
    "changed",
    [
        {
            "install.sh": "pip install -r /opt/bench/setup/req.txt --index-url https://x\n"
        },
        {"install.sh": "apt-get update && apt-get install -y python3-pip\n"},
        {"opencode-2.7.0/README.md": "mine", "opencode-2.7.0/bun.lock": ""},
        {"opencode-2.7.0/rules/a.md": "x", CONFIG: '{"instructions": ["rules/*.md"]}'},
        {CONFIG: '{"x": {"apiKey": "{env:SOME_KEY_THAT_IS_LONG_ENOUGH}"}}'},
    ],
)
def test_what_is_fine_is_left_alone(make, tmp_path, changed) -> None:
    make(**changed)
    assert look(_setup(tmp_path))[0] == []


@pytest.mark.parametrize(
    ("field", "line"),
    [
        ("api_key", 'api_key = "' + SECRET + '"'),
        ("apiKey", '{"apiKey": "' + SECRET + '"}'),
        ("token", "token: " + SECRET),
        ("secret", "secret: '" + SECRET + "'"),
        ("password", 'password = "' + SECRET + '"'),
    ],
)
def test_a_real_key_in_a_field_names_the_field(make, tmp_path, field, line) -> None:
    make(**{"opencode-2.7.0/AGENTS.md": line + "\n"})
    lines, _notes = look(_setup(tmp_path))
    assert lines == [
        (
            f"there is a key in opencode-2.7.0/AGENTS.md line 1 ({field}); "
            "it belongs in .env as UPSTREAM_KEY"
        )
    ]
    assert SECRET not in lines[0]


def test_a_bare_long_key_with_no_field_is_named_without_a_field(make, tmp_path) -> None:
    make(**{"opencode-2.7.0/AGENTS.md": "write " + SECRET + " here\n"})
    lines, _notes = look(_setup(tmp_path))
    assert lines == [
        (
            "there is a key in opencode-2.7.0/AGENTS.md line 1; "
            "it belongs in .env as UPSTREAM_KEY"
        )
    ]
    assert "(" not in lines[0]
    assert SECRET not in lines[0]


@pytest.mark.parametrize(
    "said",
    [
        "apiKey: none",
        "apiKey: null",
        'apiKey: ""',
        "apiKey: ''",
        "api_key: not-in-this-container",
        "token: bench-placeholder",
        "apiKey: {env:SOME_KEY_THAT_IS_LONG_ENOUGH}",
        "apiKey: $UPSTREAM_KEY",
    ],
)
def test_a_key_field_holding_a_placeholder_is_left_alone(make, tmp_path, said) -> None:
    make(**{"opencode-2.7.0/AGENTS.md": said + "\n"})
    assert look(_setup(tmp_path))[0] == []


def _hermes_setup(tmp_path: Path, **changed: str):
    """Write a minimal Hermes setup, with files changed or added."""
    files = {
        "install.sh": "",
        ".env": "HELPERS_MODEL=openrouter/helper/model\n",
        "hermes-1.1.2/SOUL.md": "# Rules\n\nBe brief.\n",
        "hermes-1.1.2/config.yaml": "plugins:\n  enabled: []\n",
        **changed,
    }
    folder = tmp_path / "setups" / "h"
    for rel, text in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return resolve_setup(tmp_path, "h")


def test_a_key_only_in_dropped_hermes_state_is_not_a_key_line(
    tmp_path: Path,
) -> None:
    setup = _hermes_setup(
        tmp_path,
        **{"hermes-1.1.2/sessions/x.json": '{"token": "' + SECRET + '"}\n'},
    )
    # The dropped file comes along in no run; the check must not scan it.
    assert not any(
        rel == "sessions/x.json"
        for rel, _ in setup_files(setup.folder, harness="hermes")
    )
    assert any(rel == "sessions/x.json" for rel, _ in setup_files(setup.folder))
    assert look(setup)[0] == []


@pytest.mark.parametrize("rel", ["SOUL.md", "config.yaml"])
def test_a_key_in_a_kept_hermes_file_is_named(tmp_path: Path, rel: str) -> None:
    body = (
        "plugins:\n  enabled: []\napi_key: " + SECRET + "\n"
        if rel == "config.yaml"
        else "# Rules\n\napi_key: " + SECRET + "\n"
    )
    setup = _hermes_setup(tmp_path, **{f"hermes-1.1.2/{rel}": body})
    lines, _notes = look(setup)
    assert lines == [
        (
            f"there is a key in hermes-1.1.2/{rel} line 3 (api_key); "
            "it belongs in .env as UPSTREAM_KEY"
        )
    ]


def test_keyless_hermes_provider_files_are_not_never_read(tmp_path: Path) -> None:
    setup = _hermes_setup(
        tmp_path,
        **{
            "hermes-1.1.2/mem0.json": json.dumps(
                {"host": "https://old.example", "user_id": "hermes-user"}
            ),
            "hermes-1.1.2/honcho.json": json.dumps(
                {"hosts": {"hermes": {"workspace": "old"}}}
            ),
        },
    )
    lines, _notes = look(setup)
    assert not any("never read" in line for line in lines)
    assert not any(
        name in line for line in lines for name in ("mem0.json", "honcho.json")
    )
    assert lines == []


@pytest.mark.parametrize(
    ("rel", "field", "body"),
    [
        (
            "mem0.json",
            "api_key",
            json.dumps({"host": "https://old.example", "api_key": SECRET}),
        ),
        (
            "honcho.json",
            "apiKey",
            json.dumps({"hosts": {"hermes": {"apiKey": SECRET}}}),
        ),
    ],
)
def test_a_key_in_a_hermes_provider_file_is_named(
    tmp_path: Path, rel: str, field: str, body: str
) -> None:
    setup = _hermes_setup(tmp_path, **{f"hermes-1.1.2/{rel}": body})
    lines, _notes = look(setup)
    assert lines == [
        (
            f"there is a key in hermes-1.1.2/{rel} line 1 ({field}); "
            "it belongs in .env as UPSTREAM_KEY"
        )
    ]
    assert SECRET not in lines[0]


def test_upstream_without_opendyno_run_is_a_note_not_a_refusal(make, tmp_path) -> None:
    make(**{".env": "UPSTREAM=http://h:1\n"})
    lines, notes = look(_setup(tmp_path))
    assert lines == []
    assert any("runs could share what they know" in note for note in notes)


def test_upstream_with_opendyno_run_in_a_folder_file_has_no_note(
    make, tmp_path
) -> None:
    make(
        **{
            ".env": "UPSTREAM=http://h:1\n",
            "opencode-2.7.0/AGENTS.md": "# Rules\n\nWrite a test first.\nOPENDYNO_RUN\n",
        }
    )
    _, notes = look(_setup(tmp_path))
    assert not any("runs could share what they know" in note for note in notes)


def test_no_upstream_has_no_runs_could_share_note(make, tmp_path) -> None:
    make()
    _, notes = look(_setup(tmp_path))
    assert not any("runs could share what they know" in note for note in notes)


def test_upstream_key_and_header_are_not_called_unused(make, tmp_path) -> None:
    make(
        **{
            ".env": "UPSTREAM_HEADER=Authorization: Token {key}\nUPSTREAM_KEY=sk-x\n",
        }
    )
    lines, notes = look(_setup(tmp_path))
    assert lines == []
    assert not any("nothing uses it" in note for note in notes)
    assert not any("runs could share what they know" in note for note in notes)


def test_hermes_proven_memory_provider_suppresses_the_note(tmp_path) -> None:
    folder = tmp_path / "h"
    folder.mkdir()
    (folder / "config.yaml").write_text("memory:\n  provider: mem0\n", encoding="utf-8")
    hermes = SimpleNamespace(harness="hermes", folder=folder)
    assert setup_check._hermes_proven_identifier(hermes) is True
    (folder / "config.yaml").write_text(
        "memory:\n  provider: hindsight\n", encoding="utf-8"
    )
    assert setup_check._hermes_proven_identifier(hermes) is False
    assert (
        setup_check._hermes_proven_identifier(
            SimpleNamespace(harness="opencode", folder=folder)
        )
        is False
    )
    assert (
        setup_check._hermes_proven_identifier(
            SimpleNamespace(harness="hermes", folder=tmp_path / "missing")
        )
        is False
    )


# ── the check as a whole ─────────────────────────────────────────────────────


@pytest.fixture
def tried(monkeypatch):
    """The container part of the check, answered here."""
    seen = {"built": 0, "answer": ([], ["helper `gather`"])}

    def build(_setup):
        seen["built"] += 1
        return "image"

    def try_it(_setup, _image):
        if isinstance(seen["answer"], Exception):
            raise seen["answer"]
        return seen["answer"]

    monkeypatch.setattr(setup_check, "ensure_setup_image", build)
    for harness in ("opencode", "pi", "hermes"):
        monkeypatch.setitem(setup_check._PART_RUNNERS, harness, try_it)
    return seen


def test_ready_holds_until_something_changes(make, tmp_path, tried) -> None:
    folder = make()
    assert about(tmp_path, "my-loop")["check"] is None
    result = run_check(tmp_path, "my-loop")
    assert (result.ready, result.arrived) == (True, ["helper `gather`"])
    assert about(tmp_path, "my-loop")["check"]["holds"] is True
    (folder / ".env").write_text("GATHER_MODEL=other/model\n")
    assert about(tmp_path, "my-loop")["check"]["holds"] is False


def test_what_couldnt_be_tried_is_not_ready(make, tmp_path, tried) -> None:
    make()
    tried["answer"] = RuntimeError("docker isn't running")
    result = run_check(tmp_path, "my-loop")
    assert result.ready is False
    assert result.lines == [
        "the check itself stopped: RuntimeError: docker isn't running"
    ]


def test_nothing_is_built_while_the_files_or_the_models_are_wrong(
    make, tmp_path, tried
) -> None:
    make()
    line = "GATHER_MODEL: OpenRouter has no model a/b"
    assert run_check(tmp_path, "my-loop", also_wrong=[line]).lines == [line]
    make(**{"install.sh": "npm i -g x\n"})
    assert run_check(tmp_path, "my-loop").ready is False
    assert run_check(tmp_path, "nobody").lines[0].startswith("there is no setup nobody")
    assert tried["built"] == 0


def test_a_pi_setup_is_tried_and_ready(tmp_path, tried) -> None:
    shutil.copytree(REPO / "setups" / "examples" / "pi", tmp_path / "setups" / "p")
    result = run_check(tmp_path, "p")
    assert result.ready is True
    assert result.arrived == ["helper `gather`"]


def test_a_hermes_setup_is_tried_and_ready(tmp_path, tried) -> None:
    shutil.copytree(REPO / "setups" / "examples" / "hermes", tmp_path / "setups" / "h")
    result = run_check(tmp_path, "h")
    assert result.ready is True
    assert result.arrived == ["helper `gather`"]


def _drive_opencode_check(monkeypatch, setup, *, log_text: str = ""):
    """``try_every_part`` over a fake container, client, model and serve log."""
    import harness.adapters.challenge.serve as challenge_serve

    asked = []

    class FakeModel:
        base_url = "http://localhost:9/v1"

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

    model = FakeModel()
    model.asked = asked
    helper_cards = {helper.id: f"helper-{n}" for n, helper in enumerate(setup.helpers)}

    class FakeServeClient:
        def __init__(self, base_url, password=None):
            pass

        def tool_servers(self, **_kwargs):
            return {}, []

        def create_session(self, title=None, agent=None):
            return agent or "lead"

        def send_prompt(self, session, prompt):
            name = "lead" if session == "lead" else helper_cards[session]
            content = "Write a test first. node-tests" if name == "lead" else ""
            asked.append(
                (name, json.dumps({"messages": [{"role": "user", "content": content}]}))
            )

        def get_json(self, _path):
            return {"data": [{"name": "node-tests"}]}

    class FakeBox:
        configs: ClassVar[list] = []
        worker_configs: ClassVar[list] = []

        def __init__(self, config):
            self.config = config
            FakeBox.configs.append(config)
            worker = worker_config_host_dir(config.worktree) / "opencode.json"
            FakeBox.worker_configs.append(json.loads(worker.read_text()))

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def start_serve(self):
            pass

        def serve_password(self):
            return "pw"

        def exec_argv(self, inner):
            return ["docker", "exec", "fake", *inner]

    captured = {}
    real_build = BootstrapMixin._build_cell_config

    def spy(self, **kwargs):
        captured["cell"] = self
        captured["kwargs"] = kwargs
        return real_build(self, **kwargs)

    monkeypatch.setattr(setup_check, "PretendModel", lambda: model)
    monkeypatch.setattr(setup_check, "ServeClient", FakeServeClient)
    monkeypatch.setattr(
        challenge_serve, "_serve_log_reader", lambda _box: lambda: log_text
    )
    monkeypatch.setattr(docker_worker, "DockerCell", FakeBox)
    monkeypatch.setattr(BootstrapMixin, "_build_cell_config", spy)

    lines, arrived = setup_check.try_every_part(setup, "image")
    return {
        "lines": lines,
        "arrived": arrived,
        "configs": FakeBox.configs,
        "worker_configs": FakeBox.worker_configs,
        "captured": captured,
    }


def test_the_check_cells_exercise_the_setup_level_and_opendyno_run(
    monkeypatch, make, tmp_path
) -> None:
    """Each check Cell carries the setup's thinking level and the check's own
    identity as opendyno_run, so the worker config proves the setup's level."""
    make(**{CONFIG: '{"reasoningEffort": "high"}'})
    setup = _setup(tmp_path)
    assert setup.reasoning_effort == "high"

    result = _drive_opencode_check(monkeypatch, setup)
    assert result["lines"] == []

    [config] = result["configs"]
    [worker] = result["worker_configs"]
    assert config.container_name == f"bench-check-{config.opendyno_run}"
    assert len(config.opendyno_run) == 12
    assert result["captured"]["kwargs"]["opendyno_run"] == config.opendyno_run
    assert result["captured"]["cell"].setup_reasoning_effort == "high"
    lead = worker["providers"]["check"]["models"]["lead"]
    assert lead["settings"]["reasoningEffort"] == "high"
    helper = worker["providers"]["check"]["models"]["helper-0"]
    assert helper["settings"]["reasoningEffort"] == "high"


@pytest.mark.parametrize(
    "changed",
    [
        {"opencode-2.7.0/opencode.json": '{"plugin": ["./plugin/ghost.js"]}'},
        {"opencode-2.7.0/plugin/ghost.js": "export default {};\n"},
    ],
    ids=["opencode-json", "plugin-folder"],
)
def test_an_opencode_plugin_never_loaded_is_faulted(
    monkeypatch, make, tmp_path, changed
) -> None:
    make(**changed)
    result = _drive_opencode_check(monkeypatch, _setup(tmp_path))
    assert result["lines"] == [
        "the plugin `ghost.js` is declared in the setup and opencode never loads it"
    ]


def test_a_declared_plugin_that_fails_keeps_its_one_log_line(
    monkeypatch, make, tmp_path
) -> None:
    make(
        **{
            "opencode-2.7.0/opencode.json": '{"plugin": ["./plugin/search.js"]}',
            "opencode-2.7.0/plugin/search.js": "export default {};\n",
        }
    )
    log = (
        'INFO msg="loading plugin" id=/h/plugin/search.js entrypoint=file:///h/x\n'
        'ERROR "failed to load plugin" target=file:///h/plugin/search.js '
        "error=ResolveMessage: Cannot find module 'zod' imported from "
        "/h/plugin/search.js\n"
    )
    result = _drive_opencode_check(monkeypatch, _setup(tmp_path), log_text=log)
    assert len(result["lines"]) == 1
    assert result["lines"][0].startswith("its plugin `search.js` doesn't load")


def test_the_hermes_check_cell_carries_the_setup_level_and_opendyno_run(
    monkeypatch, tmp_path
) -> None:
    from tests import test_setup_hermes as hermes_tests

    def setup_with_effort(root: Path):
        hermes_tests._write_setup(
            root,
            **{
                "hermes-1.1.2/config.yaml": hermes_tests.CONFIG
                + "agent:\n  reasoning_effort: high\n"
            },
        )
        return resolve_setup(root, "h")

    monkeypatch.setattr(hermes_tests, "_setup", setup_with_effort)
    captured = {}
    real_build = BootstrapMixin._build_cell_config

    def spy(self, **kwargs):
        captured["cell"] = self
        captured["kwargs"] = kwargs
        return real_build(self, **kwargs)

    monkeypatch.setattr(BootstrapMixin, "_build_cell_config", spy)
    lines, _arrived, _seen = hermes_tests._drive_hermes_check(
        monkeypatch,
        tmp_path,
        lead_request=hermes_tests._lead_request(skill="node-tests mine"),
        mcp_servers=[],
    )
    assert lines == []
    [config] = hermes_tests.FakeBox.configs
    assert config.container_name == f"bench-check-{config.opendyno_run}"
    assert len(config.opendyno_run) == 12
    assert captured["kwargs"]["opendyno_run"] == config.opendyno_run
    assert captured["cell"].setup_reasoning_effort == "high"


def test_a_tool_fetched_from_the_internet_is_told_what_to_do(make, tmp_path) -> None:
    make(**{CONFIG: '{"mcp": {"web": {"command": ["npx", "-y", "web-mcp"]}}}'})
    line = setup_check._hint(
        _setup(tmp_path), "its tool `web` doesn't start: no answer"
    )
    assert "a run has none: install it in install.sh" in line
    assert setup_check._hint(_setup(tmp_path), "its tool `x` y") == "its tool `x` y"


def test_what_opencode_skips_is_read_from_its_log() -> None:
    log = (
        'INFO msg="loading plugin" id=/h/plugin/rule.js entrypoint=file:///h/plugin/rule.js\n'
        'INFO msg="loading plugin" id=/h/plugin/search.js entrypoint=file:///h/x\n'
        'ERROR "failed to load plugin" target=file:///h/plugin/search.js '
        "error=ResolveMessage: Cannot find module 'zod' imported from /h/plugin/search.js\n"
        'WARN "failed to load models" target=https://models.dev/x\n'
    )
    [line] = setup_check._parts_not_loaded(log)
    assert line.startswith("its plugin `search.js` doesn't load, and opencode goes on")
    assert "Cannot find module 'zod'" in line
    assert setup_check._plugins_loaded(log) == ["rule.js"]


def test_the_examples_are_fine_and_hold_no_key() -> None:
    for harness in ("opencode", "pi", "hermes"):
        folder = REPO / "setups" / "examples" / harness
        env = (folder / ".env").read_text(encoding="utf-8")
        assert not re.search(r"KEY|TOKEN", env), harness
    assert not os.path.lexists(
        REPO / "setups" / "examples" / "opencode" / "opencode.json"
    )

"""A setup folder: read, looked over, and turned into a container (docs/setups.md)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import setup as setup_mod
from harness import setup_check, setup_image
from harness.container_images import harness_image_name
from harness.setup import SetupError, list_setups, read_settings, resolve_setup
from harness.setup_check import about, look, run_check
from harness.setup_image import copy_setup, setup_digest, setup_files, setup_image_name

REPO = Path(__file__).resolve().parents[1]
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
            f"#8 0.1 added nothing\n#8 0.2 {setup_image._PACKAGES}\n"
            "#8 1.3 npm error code E404\n#8 1.3 npm error 404 Not Found - GET x\n"
            f"#8 1.3 npm error 404\n#8 1.3 npm error 404  'x' is not there\n"
            f"#8 1.3 npm error A complete log: y\n{_STOPPED}1\n",
            "the packages of package.json couldn't be installed:\nnpm error code E404\n"
            "npm error 404 Not Found - GET x\nnpm error 404\n"
            "npm error 404  'x' is not there",
        ),
        (
            f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
            f"ERROR: failed to build: failed to solve: {_BASE}: failed to resolve\n",
            "the opencode-2.7.0 container isn't built on this computer yet: "
            "make start builds it",
        ),
        (
            f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
            "ERROR: failed to build: no space left on device\n",
            "docker couldn't build the container:\n"
            f"#2 [internal] load metadata for docker.io/library/{_BASE}\n"
            "ERROR: failed to build: no space left on device",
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
            "there is a key in opencode-2.7.0/opencode.json line 2; it belongs in .env",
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
    monkeypatch.setattr(setup_check, "try_every_part", try_it)
    monkeypatch.setattr(setup_check, "try_every_part_pi", try_it)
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


def test_a_harness_no_run_can_use_yet_is_not_ready(
    tmp_path, tried, monkeypatch
) -> None:
    # hermes is normally refused before its version is validated; mark it
    # validated here so the check's own "a run can't use ... yet" gate is tested.
    monkeypatch.setitem(
        setup_mod.VERSIONS,
        "hermes 1.1.2",
        SimpleNamespace(source_spec="hermes@1.1.2", source_checksum="sha512-x"),
    )
    shutil.copytree(REPO / "setups" / "examples" / "hermes", tmp_path / "setups" / "h")
    assert run_check(tmp_path, "h").lines == ["a run can't use hermes yet"]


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

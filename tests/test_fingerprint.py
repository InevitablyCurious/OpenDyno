"""harness/fingerprint.py — a cell records what it ran on, before it runs.

The short code people see is worked out from that file alone (control/fingerprint.mjs),
so the names here must be the ones that file reads.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from harness import container_images
from harness.adapters import challenge
from harness.adapters.challenge import ChallengeRunner
from harness.adapters.challenge import runner as runner_mod
from harness.adapters.docker_worker import ImageFingerprint
from harness.fingerprint import (
    FILENAME,
    GRADER_EXCLUDED,
    PYCACHE_EXCLUDED,
    dir_hash,
    git_status_dirty,
    write_cell_fingerprint,
)
from harness.grader_image import source_digest
from harness.model_card import ModelCard, use_cards
from harness.setup import SetupInUse

REPO = Path(__file__).resolve().parents[1]


def _expected(root: Path, files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(rel.encode("utf-8"))
        digest.update(files[rel])
    return digest.hexdigest()


def test_dir_hash_is_sorted_relative_paths_then_bytes(tmp_path: Path) -> None:
    files = {"b.txt": b"two", "a/z.txt": b"one", "a/b.txt": b"three"}
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    assert dir_hash(tmp_path) == _expected(tmp_path, files)


def test_excluded_segments_and_symlinks_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "gate.ts").write_bytes(b"g")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "y.js").write_bytes(b"debris")
    (tmp_path / "link.ts").symlink_to(tmp_path / "gate.ts")
    assert dir_hash(tmp_path, GRADER_EXCLUDED) == _expected(tmp_path, {"gate.ts": b"g"})


def test_somebodys_own_notes_are_not_the_grader_or_the_harness(tmp_path: Path) -> None:
    """git ignores INFO.md: with it, no two checkouts would have the same grader."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "gate.ts").write_bytes(b"g")
    dockerfile = tmp_path.parent / "Dockerfile"
    dockerfile.write_text("FROM node")

    def seen() -> list[str]:
        return [
            dir_hash(tmp_path, GRADER_EXCLUDED),
            dir_hash(tmp_path, PYCACHE_EXCLUDED),
            source_digest(tmp_path, dockerfile),
        ]

    before = seen()
    (tmp_path / "INFO.md").write_text("my notes")
    (tmp_path / "lib" / "INFO.md").write_text("more notes")
    assert seen() == before


def test_a_missing_directory_fails_loud(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        dir_hash(tmp_path / "absent")


# ── the list: one change, another code ─────────────────────────────────────────────


class Place:
    """A small project and what a run in it is started with, all of it changeable."""

    FILES = (
        *("task/backgammon/prompts/step.md", "task/backgammon/scaffold/server.ts"),
        *("task/backgammon/golden/game.ts", "grader/gate.ts", "grader/INFO.md"),
        *("images/grader/Dockerfile", "images/box/Dockerfile", "README.md"),
        *("images/harness/Dockerfile", "images/sidecar/supervised-shell.js"),
        *("harness/loop.py", "harness/INFO.md", "harness/__pycache__/loop.pyc"),
        *("scripts/run_cumulative/runner.py", "scripts/run_cumulative.py"),
        *("scripts/start.py", "dashboard/board.js"),
    )
    CARD = {
        **{"provider": "shop", "provider_name": "The Shop", "key": "SHOP_KEY"},
        **{"base_url": "https://shop.example/v1", "model": "maker/flash"},
        **{"context": 1000, "output": 100},
        "price": {"in": 1.0, "out": 2.0, "cache_read": 0.1, "cache_write": 1.5},
    }

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self._patch = root, monkeypatch
        for rel in self.FILES:
            self.write(rel, rel)
        monkeypatch.setattr(container_images, "REPO_ROOT", root)
        monkeypatch.setattr(runner_mod, "_GRADER_DIR", root / "grader")
        self.lead: dict[str, Any] = {**self.CARD}
        self.helper: dict[str, Any] = {
            **self.CARD,
            **{"model": "maker/tiny", "provider": "mine", "key": None},
            "base_url": "http://localhost:1234/v1",
        }
        self.tools: SetupInUse | None = SetupInUse(
            "my-loop", "d1", "image", "http://localhost:8000/mcp"
        )
        self.agent, self.grader = ["node 22", "npm a 1"], ["node 22", "npm b 1"]
        self.built = {"image_id": "sha256:1", "created": "monday"}
        self.said: dict[str, Any] = {
            **{"reasoning_effort": None, "_compact_line": 70, "_helpers": 3},
            **{"max_steps_per_attempt": None, "_source_commit": "c1"},
            **{"spend_limit_usd": None, "pause_after_grade": False},
            **{"_harness_name": "opencode"},
        }
        self.run: Any = None
        self.asked_images: list[str] = []

    def write(self, rel: str, text: str) -> None:
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text)

    def set(self, name: str, value: Any) -> None:
        self._patch.setattr(runner_mod, name, value)

    def another_version(self, version: str) -> None:
        recipe = container_images.harness_source_digest("opencode", "2.7.0")
        self.set("harness_source_digest", lambda *_: recipe)
        self.set("harness_version", lambda _harness: version)

    def record(self) -> dict[str, Any]:
        """What the runner itself writes down when a run starts."""
        lead, helper = ModelCard.from_dict(self.lead), ModelCard.from_dict(self.helper)
        use_cards(lead, [helper], {"gather": helper.full_name})
        if self.tools:
            agent_image = self.tools.image
        else:
            harness_name = self.said.get("_harness_name", "opencode")
            agent_image = runner_mod.harness_image_name(
                harness_name, runner_mod.harness_version(harness_name)
            )
        programs = {agent_image: self.agent}
        self.asked_images = []

        def _programs_of(image: str) -> list[str]:
            self.asked_images.append(image)
            return programs.get(image, self.grader)

        self._patch.setattr(challenge, "programs_of", _programs_of)
        built = ImageFingerprint(**self.built)
        self._patch.setattr(challenge, "worker_image_fingerprint", lambda _image: built)
        run = object.__new__(ChallengeRunner)
        run.__dict__.update(self.said, model=lead.full_name, _setup=self.tools)
        run.__dict__.update(_repo_root=self.root)
        run.task_dir = self.root / "task" / "backgammon"
        self.run = run
        run._record_what_it_runs_on(self.root, built)
        return json.loads((self.root / FILENAME).read_text())


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Place:
    return Place(tmp_path, monkeypatch)


def _file(rel: str) -> Callable[[Place], None]:
    return lambda p: p.write(rel, "another")


def _said(**new: Any) -> Callable[[Place], None]:
    return lambda p: p.said.update(new)


def _price(**new: float) -> Callable[[Place], None]:
    return lambda p: p.lead.update(price={**p.CARD["price"], **new})


def _tools(**new: Any) -> Callable[[Place], None]:
    return lambda p: setattr(p, "tools", replace(p.tools, **new))


#: docs/comparing.md has this list in words. One change is another fingerprint.
COUNTS: dict[str, Callable[[Place], None]] = {
    "the job: what the agent is told": _file("task/backgammon/prompts/step.md"),
    "the job: the starter files": _file("task/backgammon/scaffold/server.ts"),
    "the job: the example solution": _file("task/backgammon/golden/game.ts"),
    "the grader: a file": _file("grader/gate.ts"),
    "the grader's container: how it is built": _file("images/grader/Dockerfile"),
    "the grader's container: a program": lambda p: p.grader.append("npm c 1"),
    "the harness's version": lambda p: p.another_version("2.7.1"),
    "the agent's container: the box": _file("images/box/Dockerfile"),
    "the agent's container: the harness in it": _file("images/harness/Dockerfile"),
    "the agent's container: a program's version": lambda p: p.agent.__setitem__(
        1, "npm a 2"
    ),
    "OpenDyno's code: the harness": _file("harness/loop.py"),
    "OpenDyno's code: the run": _file("scripts/run_cumulative/runner.py"),
    "OpenDyno's code: its start": _file("scripts/run_cumulative.py"),
    "the model: its name": lambda p: p.lead.update(model="maker/pro"),
    "the model: its address": lambda p: p.lead.update(base_url="https://b.example/v1"),
    "the model: its context size": lambda p: p.lead.update(context=2000),
    "the model: its longest answer": lambda p: p.lead.update(output=200),
    "the model: price in": _price(**{"in": 3.0}),
    "the model: price out": _price(out=3.0),
    "the model: price of cached text": _price(cache_read=0.2),
    "the model: price of writing the cache": _price(cache_write=3.0),
    "thinking effort": _said(reasoning_effort="high"),
    "when the context is cleaned up": _said(_compact_line=80),
    "never cleaned up": _said(_compact_line=None),
    "helpers at once": _said(_helpers=4),
    "helpers at once: no limit": _said(_helpers="unlimited"),
    "no helpers": _said(_helpers=None),
    "the tools: a file or install.sh": _tools(digest="d2"),
    "the tools: their server is gone": _tools(upstream=None),
    "the tools: a helper's model": lambda p: p.helper.update(model="maker/small"),
    "the tools: a helper's price": lambda p: p.helper.update(price={"in": 9.0}),
    "no tools": lambda p: setattr(p, "tools", None),
    "limits: steps in one try": _said(max_steps_per_attempt=50),
    "limits: time for one command": _file("images/sidecar/supervised-shell.js"),
    "limits: how long it may be silent": lambda p: p.set(
        "DEFAULT_TURN_STALL_TIMEOUT_S", 60.0
    ),
    "size: processors": lambda p: p.set("WORKER_CPUS", "4"),
    "size: memory": lambda p: p.set("WORKER_MEMORY", "8g"),
    "size: processes": lambda p: p.set("WORKER_PIDS_LIMIT", 100),
}

ONLY_NOTED: dict[str, Callable[[Place], None]] = {
    "nothing at all": lambda p: None,
    "when and where a container was built": lambda p: p.built.update(
        image_id="sha256:2", created="friday"
    ),
    "the commit": _said(_source_commit="c2"),
    "a line in the README": _file("README.md"),
    "the board, and how it is started": lambda p: [
        p.write(rel, "another") for rel in ("dashboard/board.js", "scripts/start.py")
    ],
    "somebody's own notes": lambda p: [
        p.write(rel, "another") for rel in ("grader/INFO.md", "harness/INFO.md")
    ],
    "what Python leaves behind": _file("harness/__pycache__/loop.pyc"),
    "what the Mac's Finder leaves behind": lambda p: [
        p.write(f"{folder}/.DS_Store", "seen")
        for folder in ("harness", "grader", "task/backgammon/prompts")
    ],
    "the name of the provider": lambda p: p.lead.update(
        provider="other", provider_name="Another name"
    ),
    "the name of a helper's provider": lambda p: p.helper.update(provider="other"),
    "the name of the folder": _tools(name="renamed"),
    "the port of a model on this computer": lambda p: p.helper.update(
        base_url="http://127.0.0.1:4545/v1"
    ),
    "the port of the tools' server on this computer": _tools(
        upstream="http://localhost:9000/mcp"
    ),
    "the name of the key": lambda p: p.lead.update(key="ANOTHER_KEY"),
    "a spend limit": _said(spend_limit_usd=5.0),
    "dev mode": _said(pause_after_grade=True),
    "the computer": lambda p: p.set("this_computer", lambda: {"chip": "x86_64"}),
}


@pytest.mark.parametrize("what", COUNTS)
def test_one_change_is_another_fingerprint(place: Place, what: str) -> None:
    before = place.record()["values"]
    COUNTS[what](place)
    assert place.record()["values"] != before


@pytest.mark.parametrize("what", ONLY_NOTED)
def test_what_decides_nothing_is_only_noted(place: Place, what: str) -> None:
    before = place.record()["values"]
    ONLY_NOTED[what](place)
    assert place.record()["values"] == before


def test_the_notes_say_what_doesnt_count(place: Place) -> None:
    place.set("this_computer", lambda: {"system": "Linux 6", "chip": "arm64"})
    noted = place.record()["noted"]
    assert noted == {
        "model": "shop/maker/flash",
        "model_address": "https://shop.example/v1",
        "setup": "my-loop",
        "agent_container": {"image_id": "sha256:1", "created": "monday"},
        "grader_container": {"image_id": "sha256:1", "created": "monday"},
        "commit": "c1",
        "uncommitted_changes": None,  # no git here, and a run starts all the same
        "spend_limit_usd": None,
        "dev_mode": False,
        "computer": {"system": "Linux 6", "chip": "arm64"},
    }
    assert "SHOP_KEY" not in (place.root / FILENAME).read_text()
    # Which program differs, for whoever wants to know.
    assert (place.root / "programs-agent.txt").read_text() == "node 22\nnpm a 1\n"
    assert (place.root / "programs-grader.txt").read_text() == "node 22\nnpm b 1\n"


def test_a_pi_run_records_its_own_harness_version_and_programs_image(
    place: Place,
) -> None:
    place.said["_harness_name"] = "pi"
    place.tools = None
    values = place.record()["values"]
    assert values["harness"] == "pi@1.12.0"
    assert values["worker_source_digest"] == container_images.harness_source_digest(
        "pi", "1.12.0"
    )
    assert values["helpers"] == {"at_once": 3, "levels": 1}
    assert place.asked_images[0] == container_images.harness_image_name("pi", "1.12.0")


def test_opencode_records_its_two_helper_levels(place: Place) -> None:
    values = place.record()["values"]
    assert values["harness"] == "opencode@2.7.0"
    assert values["helpers"]["levels"] == 2


def test_pi_unlimited_helpers_record_the_at_once_cap(place: Place) -> None:
    place.said["_harness_name"] = "pi"
    place.said["_helpers"] = "unlimited"
    values = place.record()["values"]
    assert values["helpers"] == {"at_once": 3, "levels": 1}
    assert place.run._helpers == "unlimited", "the runner's own setting is unchanged"


def test_opencode_unlimited_helpers_stay_unlimited(place: Place) -> None:
    place.said["_helpers"] = "unlimited"
    values = place.record()["values"]
    assert values["helpers"] == {"at_once": "unlimited", "levels": 2}


def test_the_code_is_made_of_exactly_these_names(place: Place) -> None:
    """control/fingerprint.mjs makes the code. A name only one side knows is a mistake."""
    ask = (
        "import('./control/fingerprint.mjs').then((f) => console.log(JSON.stringify("
        "[f.FINGERPRINT_INPUTS.map((i) => i.name), f.computeFingerprint(JSON.parse("
        "process.argv[1]))])))"
    )
    codes = []
    for prices in ({}, {"in": 3.0}):
        _price(**prices)(place)
        values = place.record()["values"]
        done = subprocess.run(
            ["node", "-e", ask, json.dumps(values)],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        )
        names, code = json.loads(done.stdout)
        assert sorted(names) == sorted(values)
        assert re.fullmatch(r"[0-9a-f]{64}", code)
        codes.append(code)
    assert codes[0] != codes[1]


def test_git_status_dirty_reads_the_tree_and_says_when_it_cant(tmp_path: Path) -> None:
    assert git_status_dirty(tmp_path) is None  # not a repository
    (tmp_path / "tracked.txt").write_bytes(b"one")
    subprocess.run(["git", "init", "-q"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=t",
            "commit",
            "-qm",
            "seed",
        ],
        cwd=str(tmp_path),
        check=True,
    )
    assert git_status_dirty(tmp_path) is False
    (tmp_path / "tracked.txt").write_bytes(b"two")
    assert git_status_dirty(tmp_path) is True


def test_the_record_is_written_beside_the_cell(tmp_path: Path) -> None:
    path = write_cell_fingerprint(tmp_path / "cell-0000", {"a": 1}, {"b": 2})
    assert path.name == FILENAME
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["schema_version"] == 2
    assert (record["values"], record["noted"]) == ({"a": 1}, {"b": 2})
    assert "recorded_at" in record


def test_the_run_name_never_reaches_the_fingerprint(place: Place) -> None:
    """OPENDYNO_RUN is unique per run and resume-stable, and decides no result:
    the fingerprint neither hashes nor notes it."""
    name = runner_mod.opendyno_run_name(
        Path("/runs/1798748422/variantA/cell-0000"), "cumulative-0000-a-model"
    )
    assert name == "1798748422-cumulative-0000-a-model"
    # The runner holds it while the cell runs...
    place.said["_opendyno_run"] = name
    record = place.record()
    # ...and the production fingerprint has the setup identity, but never the name.
    assert "setup" in record["values"]
    written = (place.root / FILENAME).read_text(encoding="utf-8")
    assert name not in written
    assert "OPENDYNO_RUN" not in written
    assert "_opendyno_run" not in written

"""Every program in a container with its version, and nothing about when it was built."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness import programs

SCRIPT = Path(programs.__file__).with_name("programs.cjs")
DPKG = """Package: libexpat1
Status: install ok installed
Version: 2.5.0-1+deb12u6

Package: libdrm-intel1
Status: install ok installed
Version: 2.4.114-1+b1

Package: gone
Status: deinstall ok config-files
Version: 1.0
"""


def _put(root: Path, rel: str, text: str = "x", *, runs: bool = False) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755 if runs else 0o644)


def _package(root: Path, rel: str, **about: object) -> None:
    _put(root, f"{rel}/package.json", json.dumps(about))


def _list(root: Path) -> list[str]:
    done = subprocess.run(
        ["node", str(SCRIPT), str(root)], capture_output=True, text=True, check=True
    )
    return [p for p in done.stdout.splitlines() if not p.startswith("node ")]


@pytest.fixture
def box(tmp_path: Path) -> Path:
    _put(tmp_path, "var/lib/dpkg/status", DPKG)
    modules = "usr/local/lib/node_modules"
    _package(tmp_path, f"{modules}/playwright", name="playwright", version="1.64.1")
    _package(tmp_path, f"{modules}/@opencode/cli", name="@opencode/cli", version="2.7")
    _package(
        tmp_path,
        f"{modules}/@opencode/cli/node_modules/@opencode/cli-linux-arm64",
        **{"name": "@opencode/cli-linux-arm64", "version": "2.7", "cpu": ["arm64"]},
    )
    _package(tmp_path, f"{modules}/playwright/lib/not-a-package", name="n", version="1")
    _put(
        tmp_path, "usr/lib/python3/dist-packages/mcp_server_git-2026.12.25.dist-info/M"
    )
    _put(tmp_path, "opt/ms-playwright/chromium-1248/chrome", runs=True)
    _put(tmp_path, "opt/bench/programs/.cargo/bin/tool", "built", runs=True)
    _put(tmp_path, "usr/local/bin/node", "the chip's own", runs=True)
    return tmp_path


def test_every_kind_of_program_is_named_with_its_version(box: Path) -> None:
    listed = _list(box)
    assert [p.rsplit(" ", 1)[0] if p.startswith("file") else p for p in listed] == [
        "browser chromium 1248",
        "file /opt/bench/programs/.cargo/bin/tool",
        "npm @opencode/cli 2.7",
        "npm playwright 1.64.1",
        "python mcp-server-git 2026.12.25",
        "system libexpat1 2.5.0-1+deb12u6",
    ]


def test_what_a_build_leaves_behind_is_no_program(box: Path) -> None:
    before = _list(box)
    for rel in ("root/.npm/_logs/1.log", "tmp/cache/x", "var/log/dpkg.log", "etc/x"):
        _put(box, rel, "another day", runs=True)
    assert _list(box) == before


@pytest.mark.parametrize(
    ("rel", "text", "runs"),
    [
        ("var/lib/dpkg/status", DPKG.replace("deb12u6", "deb12u7"), False),
        ("opt/bench/programs/.cargo/bin/tool", "built anew", True),
        (
            "opt/bench/setup/node_modules/zod/package.json",
            '{"name":"zod","version":"4"}',
            False,
        ),
    ],
)
def test_one_new_version_is_another_list(box: Path, rel, text, runs) -> None:
    before = programs.programs_hash(_list(box))
    _put(box, rel, text, runs=runs)
    assert programs.programs_hash(_list(box)) != before


def test_it_reads_in_a_closed_container_and_never_guesses(monkeypatch) -> None:
    asked: list[list[str]] = []

    def run(argv, **_):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, *answer)

    monkeypatch.setattr(programs.subprocess, "run", run)
    answer = (0, "node 22\nnpm a 1\n", "")
    assert programs.programs_of("an-image") == ["node 22", "npm a 1"]
    [argv] = asked
    assert argv[argv.index("--network") + 1] == "none" and "--read-only" in argv
    for answer in ((1, "", "docker: no such image\n"), (0, "", "")):
        with pytest.raises(RuntimeError, match="can't list the programs in an-image"):
            programs.programs_of("an-image")

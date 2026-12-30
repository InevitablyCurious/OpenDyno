"""``make start``: says what is missing in plain words, touches nothing that isn't its own."""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import start  # noqa: E402

FINE = {
    ("docker", "--version"): "Docker version 29",
    ("docker", "info"): "29.0",
    ("node", "--version"): "v22.23.4",
    ("npm", "--version"): "11",
    ("git", "--version"): "git version 2",
}


def _machine(**changes: str | None):
    """A machine where every program answers, but for the ones named."""
    answers = {**FINE}
    for name, answer in changes.items():
        program, _, what = name.partition("_")
        answers[(program, what if what == "info" else "--version")] = answer
    return lambda argv: answers.get((argv[0], argv[1]))


def test_a_machine_that_has_everything_needs_nothing() -> None:
    assert start.missing(_machine()) == []


@pytest.mark.parametrize(
    ("machine", "words"),
    [
        (_machine(docker=None), "Docker. Get it at"),
        (_machine(docker_info=None), "Docker is installed but isn't running."),
        (_machine(node=None), "Node 22 or newer. Get it at"),
        (_machine(node="v20.1.0"), "Node 22 or newer. This is 20."),
        (_machine(npm=None), "npm, which comes with Node."),
        (_machine(git=None), "Git. Get it at"),
    ],
)
def test_what_is_missing_is_said_with_what_to_do(machine, words: str) -> None:
    needs = start.missing(machine)
    assert len(needs) == 1 and needs[0].startswith(words)


@pytest.fixture
def program():
    """Some program on some port, with a page of its own."""

    class Page(http.server.BaseHTTPRequestHandler):
        text = b"hello"

        def do_GET(self) -> None:  # noqa: N802 - the name http.server wants
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.text)

        def log_message(self, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], Page
    server.shutdown()
    server.server_close()


def test_a_service_that_runs_is_not_started_again(program, capsys) -> None:
    port, page = program
    page.text = b"<title>OpenDyno</title>"
    assert start.serve("board", port, "no/such.mjs", "/", "OpenDyno", "X") is False
    assert "already running" in capsys.readouterr().out


def test_an_opendyno_in_another_folder_is_named_before_anything_is_built(
    program, monkeypatch
) -> None:
    """Its service answers here too, and would look for this folder's setups in its own."""
    port, page = program
    ask = partial(start.another_one, port)
    monkeypatch.setattr(start, "another_one", ask)
    built: list[str] = []
    monkeypatch.setattr(start, "missing", lambda: built.append("asked") or ["x"])
    page.text = json.dumps({"bench_root": "/somewhere/OpenDyno"}).encode()
    with pytest.raises(start.Stop) as said:
        start.start(browser=False)
    assert "in /somewhere/OpenDyno. Use that one." in str(said.value) and not built
    for own in (json.dumps({"bench_root": str(start.REPO)}), "hello", "{}"):
        page.text = own.encode()
        assert ask() is None


def test_a_port_somebody_else_uses_is_named_with_the_way_out(program) -> None:
    port, _page = program
    with pytest.raises(start.Stop) as said:
        start.serve("board", port, "no/such.mjs", "/", "OpenDyno", "BENCH_DASH_PORT")
    assert f"Another program uses port {port}" in str(said.value)
    assert f"BENCH_DASH_PORT={port + 10} make start" in str(said.value)


def test_stop_never_ends_a_process_that_is_not_its_own(tmp_path, monkeypatch) -> None:
    """The number it wrote down may belong to another program by now."""
    monkeypatch.setattr(start, "STATE", tmp_path)
    other = subprocess.Popen(["sleep", "30"])
    try:
        (tmp_path / "board.pid").write_text(str(other.pid), encoding="utf-8")
        assert start.stop() == 0
        assert other.poll() is None, "it ended somebody else's program"
        assert not (tmp_path / "board.pid").exists()
    finally:
        other.kill()
        other.wait()


def test_a_step_that_fails_shows_its_last_words(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(start, "STATE", start.REPO / "runs" / ".start-test")
    try:
        with pytest.raises(start.Stop) as said:
            start.make(
                "Building it", "it", ["sh", "-c", "echo first; echo why; exit 3"]
            )
        assert "Building it didn't work" in str(said.value)
        assert "    why" in str(said.value)
    finally:
        import shutil

        shutil.rmtree(start.STATE, ignore_errors=True)

"""``make run`` and its friends: the board's START, typed (scripts/run.py, docs/run.md)."""

from __future__ import annotations

import http.server
import importlib.util
import json
import threading
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run.py"
NO_PRICE = {"in": None, "out": None, "cache_read": None, "cache_write": None}


@pytest.fixture
def command(monkeypatch):
    """The script, and a control plane that notes what it is asked."""
    spec = importlib.util.spec_from_file_location("run_command", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self) -> None:
            size = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            if self.path != "/api/capabilities":
                self.server.asked.append((self.path, body))
            status, answer = self.server.answers[self.path.split("?")[0]]
            out = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = _answer

        def log_message(self, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.asked = []
    server.answers = {
        "/api/capabilities": (200, {"bench_root": str(SCRIPT.parents[1])}),
        "/api/run/preview": (200, {"token": "t1", "restatement": "what it will do"}),
        "/api/preflight": (200, {"verdict": "go", "checks": []}),
        "/api/run/start": (200, {"run": "1/openrouter/m/run-1::0", "log_path": "l"}),
    }
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(module, "CONTROL", f"http://127.0.0.1:{server.server_port}")
    module.server = server
    yield module
    server.shutdown()
    server.server_close()


def test_it_asks_checks_and_starts_exactly_what_was_shown(command, capsys) -> None:
    typed = ["run", "MODEL=openrouter/a/m", "HELPERS=3", "LIMIT=20"]
    assert command.main(typed) == 0
    wanted = {
        "model": {"provider": "openrouter", "id": "a/m"},
        "harness": "opencode",
        "helpers": "3",
        "tools": None,
        "spend_limit": 20,
    }
    assert command.server.asked == [
        ("/api/run/preview", wanted),
        ("/api/preflight", {"model": wanted["model"]}),
        ("/api/run/start", {**wanted, "confirm": "t1"}),
    ]
    said = capsys.readouterr().out
    assert "what it will do" in said
    assert "Started: 1/openrouter/m/run-1::0" in said
    assert "make run-stop RUN=1/openrouter/m/run-1::0" in said


def test_an_opendyno_in_another_folder_is_never_asked_for_this_one(
    command, capsys
) -> None:
    elsewhere = {"bench_root": "/somewhere/OpenDyno"}
    command.server.answers["/api/capabilities"] = (200, elsewhere)
    for argv in (["check", "TOOLS=x"], ["run", "MODEL=openrouter/a/m"], ["runs"]):
        assert command.main(argv) == 1
    assert command.server.asked == []
    assert "works in /somewhere/OpenDyno" in capsys.readouterr().err


def test_an_address_of_your_own_brings_its_size_and_prices(command) -> None:
    argv = ["URL=http://localhost:11434/v1", "MODEL=qwen3.6:35b", "CONTEXT=131072"]
    assert command.main(["run", *argv, "PRICE_IN=0", "PRICE_OUT=1.5"]) == 0
    assert command.server.asked[0][1]["model"] == {
        "base_url": "http://localhost:11434/v1",
        "id": "qwen3.6:35b",
        "key": None,
        "context": 131072,
        "output": None,
        "price": {**NO_PRICE, "in": 0, "out": 1.5},
    }


def test_preview_and_a_check_that_fails_start_nothing(command, capsys) -> None:
    assert command.main(["run", "MODEL=openrouter/a/m", "PREVIEW=1"]) == 0
    assert [path for path, _ in command.server.asked] == ["/api/run/preview"]
    checks = [
        {"name": "worker image", "status": "fail", "detail": "it is outdated"},
        {"name": "disk", "status": "ok", "detail": "fine"},
    ]
    command.server.answers["/api/preflight"] = (
        200,
        {"verdict": "no-go", "checks": checks},
    )
    assert command.main(["run", "MODEL=openrouter/a/m"]) == 1
    assert "/api/run/start" not in [path for path, _ in command.server.asked]
    said = capsys.readouterr().err
    assert "worker image: it is outdated" in said
    assert "disk" not in said


def test_only_a_ready_folder_starts_without_another_check(command) -> None:
    """What was wrong may be put right outside the folder, like a key."""
    ready = {**{"holds": True, "ready": True, "lines": []}, "arrived": []}
    answers = command.server.answers
    for last, asked in (
        (ready, False),
        ({**ready, "ready": False}, True),
        (None, True),
    ):
        command.server.asked.clear()
        seen = {**answers["/api/run/preview"][1], "setup": {"name": "x", "check": last}}
        answers["/api/run/preview"] = (200, seen)
        answers["/api/setups/check"] = (200, {"ok": True})
        now = {"name": "x", "checking": None, "check": ready}
        answers["/api/setups"] = (200, {"setups": [now]})
        assert command.main(["run", "MODEL=openrouter/a/m", "TOOLS=x"]) == 0
        paths = [path for path, _ in command.server.asked]
        assert ("/api/setups/check" in paths) is asked
        assert paths[-1] == "/api/run/start"


@pytest.mark.parametrize(
    ("argv", "code", "says"),
    [
        (["run"], 1, "MODEL is missing"),
        (["run", "MODEL=just-a-name"], 1, "openrouter/just-a-name"),
        (["run", "MODEL=a/b", "LIMIT=lots"], 1, "LIMIT=lots is not a number"),
        (["run", "MODEL=a/b", "LIMIT=nan"], 1, "LIMIT=nan is not a number"),
        (["run", "MODEL=a/b", "CONTEXT=5"], 1, "only go with URL"),
        (["run", "MODEL=a/b", "PRICE=1"], 2, "doesn't know PRICE"),
        (["run-stop"], 1, "RUN is missing"),
        (["models"], 1, "PROVIDER is missing"),
    ],
)
def test_what_it_cannot_do_it_says_before_asking(command, capsys, argv, code, says):
    assert command.main(argv) == code
    assert says in capsys.readouterr().err
    assert command.server.asked == []


def test_a_refusal_comes_through_in_the_services_own_words(command, capsys) -> None:
    refusal = {"ok": False, "reason": "OpenRouter needs a key: X is not set yet"}
    command.server.answers["/api/run/preview"] = (400, refusal)
    assert command.main(["run", "MODEL=openrouter/a/m"]) == 1
    assert refusal["reason"] in capsys.readouterr().err
    assert command.main(["run", "MODEL=openrouter/a/m", "JSON=1"]) == 1
    assert json.loads(capsys.readouterr().out) == refusal
    command.server.answers["/api/run/preview"] = (502, b"<html>")
    assert command.main(["run", "MODEL=openrouter/a/m"]) == 1
    assert "HTTP 502" in capsys.readouterr().err


def test_without_opendyno_running_it_says_how_to_start_it(
    command, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(command, "CONTROL", "http://127.0.0.1:9")
    assert command.main(["runs"]) == 1
    assert "make start" in capsys.readouterr().err


def _row(**over: Any) -> dict[str, Any]:
    return {
        "run": "1/openrouter/m/run-1::0",
        "model": "a/m",
        "harness": "opencode@2.7.0",
        "setup": None,
        "running": False,
        "passed": False,
        "ending": None,
        "why_not": None,
        "step": 3,
        "steps": 14,
        "cost_usd": 1.234,
        "tokens": 28_500_000,
        "turns": 1289,
        "seconds": 3661,
        "fingerprint": "abc",
        **over,
    }


@pytest.mark.parametrize(
    ("over", "says"),
    [
        ({}, "step 3 of 14 passed\n"),
        ({"passed": True, "step": 14}, ": finished\n"),
        ({"running": True}, "running step 3 of 14 passed\n"),
        (
            {"ending": "spend limit reached"},
            "step 3 of 14 passed, spend limit reached\n",
        ),
        (
            {"step": None, "ending": "spend limit reached"},
            "no step passed, spend limit reached\n",
        ),
        ({"why_not": "it was stopped"}, "it was stopped, step 3 of 14 passed\n"),
        ({}, "$1.23, 28,500,000 tokens, 1,289 turns, 61 min\n"),
        ({"cost_usd": None, "tokens": None}, "  cost not known, 1,289 turns, 61 min\n"),
        (
            {"cost_usd": None, "tokens": None, "running": True},
            "\n  1,289 turns, 61 min\n",
        ),
    ],
)
def test_runs_says_how_each_came_out_and_what_it_cost(command, capsys, over, says):
    command.server.answers["/api/results"] = (200, {"results": [_row(**over)]})
    assert command.main(["runs"]) == 0
    assert says in capsys.readouterr().out


def test_stop_confirms_what_it_was_shown(command, capsys) -> None:
    command.server.answers["/api/run/stop/preview"] = (200, {"token": "s1"})
    command.server.answers["/api/run/stop"] = (200, {"note": "stopped"})
    assert command.main(["run-stop", "RUN=1/x::0"]) == 0
    assert command.server.asked[-1][1] == {"cell": "1/x::0", "confirm": "s1"}
    assert capsys.readouterr().out == "stopped\n"


def test_the_lists_say_what_is_not_known(command, capsys) -> None:
    rows = [
        {
            "id": "openrouter",
            "base_url": "https://o/v1",
            "key": "O_KEY",
            "key_source": None,
        },
        {"id": "mine", "base_url": "http://m/v1", "key": None, "key_source": None},
    ]
    command.server.answers["/api/providers"] = (200, {"providers": rows})
    assert command.main(["providers"]) == 0
    said = capsys.readouterr().out
    assert "O_KEY is NOT set" in said
    assert "http://m/v1, no key needed" in said
    models = [
        {
            "id": "a/big",
            "context": 1_000_000,
            "price": {**NO_PRICE, "in": 2, "out": 10},
        },
        {"id": "a/odd", "context": None, "price": NO_PRICE},
    ]
    command.server.answers["/api/models"] = (200, {"models": models, "error": None})
    assert command.main(["models", "PROVIDER=openrouter", "FIND=A big"]) == 0
    assert capsys.readouterr().out == (
        "openrouter/a/big: 1,000,000 tokens, $2 in, $10 out per million\n"
    )
    assert command.main(["models", "PROVIDER=openrouter", "FIND=odd"]) == 0
    assert "size not known, price not known" in capsys.readouterr().out

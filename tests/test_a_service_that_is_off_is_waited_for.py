"""A model service that is off is waited for, and nothing is graded meanwhile.

Run 1798364976, 2026-12-27: Qwen 4 sped the computer's moves up to play test games
quickly. The service it runs on went off for the night before its next step, which was
to put them back, and answered 401 with the body "login". No outage signature knows that
word, so the turn read as finished and the half-made edit was graded as its work.

The rule under test: any refusal is the service's, except the four that are about the
request itself. The parts are cut where that rule cuts them.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from harness.adapters import docker_worker
from harness.adapters.challenge import (
    _PROVIDER_RECOVERY_NUDGE,
    PROVIDER_BACKOFF_SCHEDULE_S,
)
from harness.adapters.challenge.constants import SERVICE_WAIT_LIMIT_S
from harness.adapters.challenge.exceptions import (
    CompactionFailureError,
    ServeTransportError,
)
from harness.adapters.docker_worker import DockerCell
from harness.serve_client import (
    REASON_PROVIDER_UNAVAILABLE,
    ServeClientError,
    classify_transport_anomaly,
    extract_transcript_metrics,
)
from harness.serve_transport import REQUEST_FAULT_STATUSES, is_service_refusal
from tests._serve_drive_fakes import (
    _FakeCell,
    _FakeServeClient,
    _make_runner,
    _ZERO_METRICS,
)

# The service's side: off (401 as it came that night, 403, 404 from a closed tunnel),
# busy (408, 425, 429), broken (500 to 504), and a tunnel with nobody behind it (530).
REFUSED = (401, 403, 404, 407, 408, 409, 425, 429, 451, 500, 502, 503, 504, 521, 530)
ABOUT_THE_REQUEST = (400, 402, 413, 422)
ANSWERED = (200, 201, 204, 302, 399)
LOGIN = {"info_error": 'Unauthorized: "login"', "error_name": "APIError", "status": 401}


def _refused(status, message='Unauthorized: "login"'):
    error = {"type": "APIError", "message": message}
    if status is not None:
        error["status"] = status
    return [
        {"type": "user"},
        {"type": "assistant", "finish": "error", "error": error, "content": []},
    ]


@pytest.mark.parametrize("status", REFUSED)
def test_every_refusal_is_the_services_whatever_it_says(status) -> None:
    for words in ('Unauthorized: "login"', "", "nope"):
        found = classify_transport_anomaly(
            extract_transcript_metrics(_refused(status, words))
        )
        assert found == ("transport_error", REASON_PROVIDER_UNAVAILABLE), words


@pytest.mark.parametrize("status", (*ABOUT_THE_REQUEST, None, True, "401"))
def test_an_answer_about_the_request_is_not_an_outage(status) -> None:
    found = classify_transport_anomaly(extract_transcript_metrics(_refused(status)))
    assert found == ("transport_error", "error_event")


def test_the_parts_meet_at_the_four_and_nowhere_else() -> None:
    assert set(ABOUT_THE_REQUEST) == REQUEST_FAULT_STATUSES
    assert [s for s in range(100, 600) if not is_service_refusal(s) and s >= 400] == [
        *ABOUT_THE_REQUEST
    ]
    assert not any(is_service_refusal(s) for s in ANSWERED)


def test_a_loop_the_guard_stopped_stays_the_models() -> None:
    found = classify_transport_anomaly(
        extract_transcript_metrics(_refused(502, "relay_loop_detected"))
    )
    assert found == ("guard_abort", "loop_guard")


class _Cell(_FakeCell):
    """A cell whose model answers as scripted, then keeps on as the last one."""

    def __init__(self, *answers: bool) -> None:
        super().__init__()
        self.answers, self.asked = list(answers), 0

    def model_answers(self) -> bool:
        self.asked += 1
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class _Live:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emit(self, kind, **fields) -> None:
        self.events.append((kind, fields))

    def __getattr__(self, _name):
        return lambda *a, **k: None


def _drive(tmp_path: Path, cell, client=None):
    runner = _make_runner(tmp_path)
    runner.slept = []
    runner._provider_backoff = runner.slept.append
    runner._live = _Live()
    if client is None:
        client = _FakeServeClient()
        client.assistant_terminal_script = [dict(LOGIN)]
        client.metrics_script = [
            dict(_ZERO_METRICS),
            dict(_ZERO_METRICS, turns=2, output_tokens=60),
            dict(_ZERO_METRICS, turns=5, output_tokens=120),
        ]

    def go():
        return runner._run_opencode_serve(
            active_cell=cell,
            serve_client=client,
            session_id="ses_off",
            prompt="wire it up",
            run_label="cell-off",
            phase="initial-chunk-14",
            phase_label={"phase_index": 14},
        )

    return runner, client, go


def _pauses(runner):
    return [(k, f["pause_kind"]) for k, f in runner._live.events if "pause" in k]


def test_the_agent_is_told_once_and_only_when_the_service_is_back(tmp_path) -> None:
    cell = _Cell(False, False, False, False, False, False, True)
    runner, client, go = _drive(tmp_path, cell)
    stats = go()
    assert [text for _, text in client.sent_prompts] == [
        "wire it up",
        _PROVIDER_RECOVERY_NUDGE,
    ]
    assert cell.asked == 7
    assert runner.slept == [15.0, 30.0, 60.0, 120.0, 120.0, 120.0, 120.0]
    assert _pauses(runner) == [("pause.start", "service"), ("pause.end", "service")]
    assert runner._live.events[-1][1].get("phase_index") == 14 or any(
        f.get("phase_index") == 14 for k, f in runner._live.events if k == "pause.start"
    )
    assert runner._paused_seconds > 0
    (anomaly,) = stats.turn_anomalies
    assert (anomaly["reason"], anomaly["retried"]) == ("provider_unavailable", True)
    assert stats.exit_code == 0 and cell.kill_calls == 0


def test_a_blip_is_no_pause(tmp_path) -> None:
    runner, client, go = _drive(tmp_path, _Cell(True))
    go()
    assert runner.slept == [15.0]
    assert _pauses(runner) == []
    assert len(client.sent_prompts) == 2


def test_a_service_that_never_comes_back_ends_the_cell_ungraded(tmp_path) -> None:
    runner, client, go = _drive(tmp_path, _Cell(False))
    with pytest.raises(ServeTransportError, match="24 hours"):
        go()
    assert len(client.sent_prompts) == 1, "nothing is said to the agent meanwhile"
    assert _pauses(runner) == [("pause.start", "service"), ("pause.end", "service")]
    waited = sum(runner.slept[1:])
    assert 0 <= waited - SERVICE_WAIT_LIMIT_S < PROVIDER_BACKOFF_SCHEDULE_S[-1]


def _compacting(tmp_path, cell, failures):
    client = _FakeServeClient()
    client.compact_failures = [ServeClientError("refused")] * failures
    client.metrics_script = [
        dict(_ZERO_METRICS),
        dict(_ZERO_METRICS, turns=5, output_tokens=120),
    ]
    client._messages.append(
        {
            "type": "assistant",
            "finish": "stop",
            "tokens": {"input": 200_000, "output": 10_000},
            "content": [{"type": "text", "text": "done"}],
        }
    )
    runner, client, go = _drive(tmp_path, cell, client)
    runner._compact_line = 70
    return runner, client, go


def test_a_compaction_the_service_refused_is_asked_for_again(tmp_path) -> None:
    runner, client, go = _compacting(tmp_path, _Cell(False, False, True), 2)
    go()
    assert len(client.compact_calls) == 3
    assert [text for _, text in client.sent_prompts] == ["wire it up"]
    assert _pauses(runner) == [("pause.start", "service"), ("pause.end", "service")]
    (done,) = [f for k, f in runner._live.events if k == "compaction"]
    assert done["status"] == "done"


def test_a_compaction_that_fails_with_the_service_on_still_ends_the_run(
    tmp_path,
) -> None:
    runner, client, go = _compacting(tmp_path, _Cell(True), 2)
    with pytest.raises(CompactionFailureError):
        go()
    assert client.sent_prompts == [] and _pauses(runner) == []


# ── the question itself ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("code", "out", "running", "answers"),
    [
        *((0, str(s), True, False) for s in REFUSED),
        *((0, str(s), True, True) for s in (*ABOUT_THE_REQUEST, *ANSWERED)),
        (0, "0", True, False),  # nobody at the address
        (0, "", True, False),
        (0, "what", True, False),
        (1, "", True, False),
        (1, "", False, True),  # the worker is gone: the drive says so, no wait
    ],
)
def test_what_counts_as_an_answer(monkeypatch, code, out, running, answers) -> None:
    cell = object.__new__(DockerCell)
    cell.container_name = "bench-cell-x"
    monkeypatch.setattr(
        docker_worker.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=code, stdout=out, stderr=""),
    )
    monkeypatch.setattr(
        DockerCell, "worker_state", lambda self: {"running": running}, raising=True
    )
    assert cell.model_answers() is answers


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("status", [200, 401, 503])
def test_the_worker_asks_for_one_token_with_its_own_settings(tmp_path, status) -> None:
    seen = []

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            seen.append((self.path, self.headers["authorization"], json.loads(body)))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b'"login"')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = tmp_path / "opencode.json"
    options = {
        "apiKey": "{env:SOME_KEY}",
        "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
    }
    config.write_text(
        json.dumps(
            {"model": "p/maker/model-1", "providers": {"p": {"settings": options}}}
        )
    )
    env = {"OPENCODE_CONFIG": str(config), "SOME_KEY": "k1"}
    ask = [shutil.which("node"), "-e", docker_worker._MODEL_ANSWERS_JS]
    try:
        done = subprocess.run(
            ask, env=env, capture_output=True, text=True, timeout=30, check=False
        )
    finally:
        server.shutdown()
        server.server_close()
    assert done.stdout.strip() == str(status), done.stderr
    ((path, auth, body),) = seen
    assert (path, auth) == ("/v1/chat/completions", "Bearer k1")
    assert (body["model"], body["max_tokens"]) == ("maker/model-1", 1)
    gone = subprocess.run(
        ask, env=env, capture_output=True, text=True, timeout=30, check=False
    )
    assert gone.stdout.strip() == "0", "nobody at the address"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_worker_probe_fails_against_the_old_config_shape(tmp_path) -> None:
    """The old `provider.<id>.options` config must NOT produce a status.

    2.7.0's config writes `providers.<id>.settings`. A probe that still read the
    old name printed nothing, which the drive read as "model is off" and waited
    24h for a service that was on. Against old-shaped config the probe must fail
    loudly: stdout empty and a non-zero return code.
    """
    config = tmp_path / "opencode.json"
    options = {
        "apiKey": "{env:SOME_KEY}",
        "baseURL": "http://127.0.0.1:9/v1",
    }
    config.write_text(
        json.dumps(
            {"model": "p/maker/model-1", "provider": {"p": {"options": options}}}
        )
    )
    env = {"OPENCODE_CONFIG": str(config), "SOME_KEY": "k1"}
    ask = [shutil.which("node"), "-e", docker_worker._MODEL_ANSWERS_JS]
    done = subprocess.run(
        ask, env=env, capture_output=True, text=True, timeout=30, check=False
    )
    assert done.stdout.strip() == "", done.stdout
    assert done.returncode != 0, "old-format config must fail, not print a status"

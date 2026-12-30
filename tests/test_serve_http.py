"""Hermetic unit tests for the harness.serve_client HTTP surface.

No live server, no docker, no model. All HTTP IO is made injectable via the
module-level ``_http_json`` / ``_http_status`` helpers, which these tests
monkeypatch. Covers create_session, send_prompt, abort, session_busy,
get_messages, wait_idle, metrics() composition, Basic password auth, HTML-200
rejection, {data} unwrapping, message cursor pagination and the
D-SERVE-MESSAGE-500 transient observation-read retry contract. Never hits the
network.
"""

import base64
import subprocess
import sys
import urllib.error

import pytest

from harness.serve_client import (
    NonJsonResponse,
    ServeClient,
    ServeClientError,
    build_prompt_body,
    unwrap_data,
)


# ---------------------------------------------------------------------------
# ServeClient (IO injected via monkeypatched module helpers)
# ---------------------------------------------------------------------------
def _fake_json(monkeypatch, responses):
    """Pop a (payload) from ``responses`` per call to ``_http_json``."""
    calls = []

    def fake(method, url, body=None, timeout=5.0, *, password=None):
        calls.append((method, url, body))
        if isinstance(responses, Exception):
            raise responses
        return responses.pop(0)

    monkeypatch.setattr("harness.serve_client._http_json", fake)
    return calls


def test_create_session_parses_id(monkeypatch):
    calls = _fake_json(monkeypatch, [{"data": {"id": "ses_abc"}}])
    client = ServeClient("http://127.0.0.1:4096")
    assert client.create_session() == "ses_abc"
    method, url, body = calls[0]
    assert method == "POST"
    assert url == "http://127.0.0.1:4096/api/session"
    assert body == {}


def test_create_session_sends_title_in_body_when_provided(monkeypatch):
    """WO-STRIP-2b: a titled create seeds session DB ``session.title``."""
    calls = _fake_json(monkeypatch, [{"data": {"id": "ses_titled"}}])
    client = ServeClient("http://127.0.0.1:4096")
    title = "bench-a-1786777435"
    assert client.create_session(title=title) == "ses_titled"
    method, url, body = calls[0]
    assert method == "POST"
    assert url == "http://127.0.0.1:4096/api/session"
    assert body == {"title": title}


def test_create_session_missing_id(monkeypatch):
    _fake_json(monkeypatch, [{"data": {}}])
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").create_session()


def test_send_prompt_accepts_200(monkeypatch):
    seen = {}

    def fake(method, url, body=None, timeout=5.0, *, password=None):
        seen.update(method=method, url=url, body=body)
        return 200

    monkeypatch.setattr("harness.serve_client._http_status", fake)
    client = ServeClient("http://127.0.0.1:4096")
    client.send_prompt("ses_1", "run it")
    assert seen["method"] == "POST"
    assert seen["url"] == "http://127.0.0.1:4096/api/session/ses_1/prompt"
    assert seen["body"] == {"text": "run it"}
    assert seen["body"] == build_prompt_body("run it")


def test_send_prompt_rejects_non_200(monkeypatch):
    monkeypatch.setattr(
        "harness.serve_client._http_status",
        lambda method, url, body=None, timeout=5.0, *, password=None: 500,
    )
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").send_prompt("ses_1", "x")


def test_abort_accepts_2xx(monkeypatch):
    seen = {}
    json_urls = []

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        seen.update(method=method, url=url, body=body)
        return 200

    def fake_json(method, url, body=None, timeout=5.0, *, password=None):
        json_urls.append(url)
        return {"data": []}

    monkeypatch.setattr("harness.serve_client._http_status", fake_status)
    monkeypatch.setattr("harness.serve_client._http_json", fake_json)
    client = ServeClient("http://127.0.0.1:4096")
    assert client.abort("ses_1") is None
    assert seen["method"] == "POST"
    assert seen["body"] is None
    assert seen["url"] == "http://127.0.0.1:4096/api/session/ses_1/interrupt"
    assert (
        "http://127.0.0.1:4096/api/experimental/job?sessionID=ses_1&descendants=true"
    ) in json_urls


def _a_session_with_a_running_command(monkeypatch, pid: int) -> list[tuple[str, str]]:
    """A serve whose session left one background command running, as process ``pid``."""
    inbox = [{"id": "in_1"}]
    calls: list[tuple[str, str]] = []

    def fake_json(method, url, body=None, timeout=5.0, *, password=None):
        calls.append((method, url))
        if "/api/experimental/job" in url:
            return {
                "data": [
                    {
                        "kind": "shell",
                        "id": "job_sh_1",
                        "shellID": "sh_1",
                        "status": "running",
                    }
                ]
            }
        if url.endswith("/api/shell/sh_1"):
            return {"data": {"id": "sh_1", "pid": pid}}
        if url.endswith("/api/session/ses_1/inbox"):
            return {"data": list(inbox)}
        if url.endswith("/api/session/active"):
            return {"data": {}}
        return {"data": []}

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        calls.append((method, url))
        if method == "DELETE" and "/inbox/" in url:
            inbox.clear()
            return 204
        return 204 if method == "POST" else 200

    monkeypatch.setattr("harness.serve_client._http_json", fake_json)
    monkeypatch.setattr("harness.serve_client._http_status", fake_status)
    return calls


def test_abort_ends_a_running_command_only_through_the_kill_it_was_given(monkeypatch):
    """2.7.0 interrupt + quiet cancel leave the shell PROCESS alive: read its pid
    before the cancels, cancel the job, then end the process."""
    calls = _a_session_with_a_running_command(monkeypatch, 4242)
    base = "http://127.0.0.1:4096/api"
    cancel = ("POST", f"{base}/experimental/job/job_sh_1/cancel?quiet=true")
    ended = []

    def kill(pid: int) -> None:
        ended.append((pid, cancel in calls))

    assert ServeClient("http://127.0.0.1:4096", kill_pid=kill).abort("ses_1") is None
    assert ended == [(4242, True)]
    assert calls.index(("GET", f"{base}/shell/sh_1")) < calls.index(cancel)
    assert ("DELETE", f"{base}/session/ses_1/inbox/in_1") in calls


def test_a_process_number_from_a_container_never_ends_a_program_here(monkeypatch):
    """In a run opencode sits in a container, and its process numbers are other
    programs' on this machine. This one stands for somebody's browser."""
    with subprocess.Popen(
        [sys.executable, "-c", "input()"], stdin=subprocess.PIPE
    ) as p:
        calls = _a_session_with_a_running_command(monkeypatch, p.pid)
        ServeClient("http://127.0.0.1:4096").abort("ses_1")
        assert any(url.endswith("/cancel?quiet=true") for _, url in calls)
        assert not any("/api/shell/" in url for _, url in calls)
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(timeout=0.5)
        p.communicate(b"\n")
    assert p.returncode == 0, "it ended by itself, nobody ended it"


def test_cancel_inbox_deletes_each_item_and_skips_a_consumed_one(monkeypatch):
    calls = []

    def fake_json(method, url, body=None, timeout=5.0, *, password=None):
        return {"data": [{"id": "in_1"}, {"id": "in_2"}]}

    def fake_status(method, url, body=None, timeout=5.0, *, password=None):
        calls.append((method, url))
        return 204 if url.endswith("/in_1") else 404

    monkeypatch.setattr("harness.serve_client._http_json", fake_json)
    monkeypatch.setattr("harness.serve_client._http_status", fake_status)
    client = ServeClient("http://127.0.0.1:4096")
    assert client.cancel_inbox("ses_1") == 1
    assert calls == [
        (
            "DELETE",
            "http://127.0.0.1:4096/api/session/ses_1/inbox/in_1",
        ),
        (
            "DELETE",
            "http://127.0.0.1:4096/api/session/ses_1/inbox/in_2",
        ),
    ]


def test_abort_rejects_non_2xx(monkeypatch):
    monkeypatch.setattr(
        "harness.serve_client._http_status",
        lambda method, url, body=None, timeout=5.0, *, password=None: 500,
    )
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").abort("ses_1")


def test_abort_wraps_transport_error(monkeypatch):
    from harness import serve_client as sc

    def boom(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(sc.urllib.request, "urlopen", boom)
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").abort("ses_1")


def test_session_busy_active_is_busy(monkeypatch):
    _fake_json(monkeypatch, [{"data": []}, {"data": {"ses_1": {"type": "busy"}}}])
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is True


def test_session_busy_idle(monkeypatch):
    _fake_json(monkeypatch, [{"data": []}, {"data": {}}])
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is False


def test_get_messages(monkeypatch):
    _fake_json(
        monkeypatch,
        [{"data": [{"type": "assistant", "id": "m1"}], "cursor": {"next": None}}],
    )
    msgs = ServeClient("http://127.0.0.1:4096").get_messages("ses_1")
    assert msgs[0]["type"] == "assistant"


def test_wait_idle_returns_true(monkeypatch):
    # First poll busy, second poll idle, settle re-check confirms idle -> True.
    busy = iter([True, False, False])
    monkeypatch.setattr(
        "harness.serve_client.ServeClient.session_busy",
        lambda self, sid: next(busy),
    )
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.0)
    assert client.wait_idle("ses_1", timeout_s=5) is True


def test_wait_idle_times_out(monkeypatch):
    monkeypatch.setattr(
        "harness.serve_client.ServeClient.session_busy",
        lambda self, sid: True,
    )
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.0)
    assert client.wait_idle("ses_1", timeout_s=0.05) is False


def test_metrics_composition(monkeypatch):
    transcript = [
        {
            "id": "m1",
            "type": "assistant",
            "finish": "stop",
            "content": [],
        }
    ]
    _fake_json(monkeypatch, [{"data": transcript, "cursor": {"next": None}}])
    m = ServeClient("http://127.0.0.1:4096").metrics("ses_1")
    # A bare assistant message with no tokens/text/tool is not a real turn.
    assert m["turns"] == 0
    assert m["last_finish"] == "stop"


# ---------------------------------------------------------------------------
# 2.7.0 transport seams: Basic auth, HTML-200 rejection, {data} unwrap and
# cursor pagination.
# ---------------------------------------------------------------------------
class _FakeResp:
    def __init__(self, body: bytes, content_type: str) -> None:
        self._body = body
        self.headers = {"content-type": content_type}
        self.status = 200

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


def test_password_sends_http_basic_authorization(monkeypatch):
    from harness import serve_client as sc

    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["req"] = req
        return _FakeResp(b'{"data": {"id": "x"}}', "application/json")

    monkeypatch.setattr(sc.urllib.request, "urlopen", fake_urlopen)
    client = ServeClient("http://127.0.0.1:4096", password="pw")
    assert client.create_session() == "x"
    expected = "Basic " + base64.b64encode(b"opencode:pw").decode()
    headers = {k.lower(): v for k, v in captured["req"].headers.items()}
    assert headers["authorization"] == expected


def test_html_200_is_rejected_by_name(monkeypatch):
    from harness import serve_client as sc

    def fake_urlopen(req, timeout=None):
        return _FakeResp(b"<html>old door</html>", "text/html; charset=utf-8")

    monkeypatch.setattr(sc.urllib.request, "urlopen", fake_urlopen)
    client = ServeClient("http://127.0.0.1:4096")
    with pytest.raises(NonJsonResponse) as excinfo:
        client.create_session()
    assert "http://127.0.0.1:4096/api/session" in excinfo.value.reason
    assert "text/html" in excinfo.value.reason


def test_unwrap_data():
    assert unwrap_data({"data": 1}) == 1
    assert unwrap_data({"no": "wrap"}) == {"no": "wrap"}
    assert unwrap_data([1, 2]) == [1, 2]
    assert unwrap_data(None) is None


def test_get_messages_rebuilds_from_cursor_pages(monkeypatch):
    calls = _fake_json(
        monkeypatch,
        [
            {"data": [1, 2, 3], "cursor": {"next": "c1"}},
            {"data": [4, 5], "cursor": {"next": None}},
        ],
    )
    msgs = ServeClient("http://127.0.0.1:4096").get_messages("s")
    assert msgs == [1, 2, 3, 4, 5]
    assert len(calls) == 2
    first_url = calls[0][1]
    second_url = calls[1][1]
    assert "order=asc" in first_url
    assert "cursor=c1" in second_url
    # 2.7.0 rejects cursor combined with order (400 InvalidCursorError).
    assert "order=asc" not in second_url


# ---------------------------------------------------------------------------
# D-SERVE-MESSAGE-500 — transient observation-read retry (2026-08-11)
#
# A single HTTP 500 from GET /api/session/{id}/message killed a 32-minute cell.
# The session was alive; only the harness's ability to OBSERVE it failed, and
# recovery could not fire because the nudge decision reads that same endpoint.
# These tests pin the retry contract that closes it.
# ---------------------------------------------------------------------------
def _http_error(code):
    return urllib.error.HTTPError(
        url="http://127.0.0.1:4096/api/session/ses_1/message",
        code=code,
        msg="Internal Server Error",
        hdrs=None,
        fp=None,
    )


def _flaky_json(monkeypatch, outcomes, sleeps=None):
    """Pop an outcome per _http_json call; Exceptions are raised, else returned."""
    calls = []

    def fake(method, url, body=None, timeout=5.0, *, password=None):
        calls.append(url)
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise ServeClientError(f"{method} {url} failed: {item}") from item
        return item

    monkeypatch.setattr("harness.serve_client._http_json", fake)
    monkeypatch.setattr(
        "harness.serve_client.time.sleep",
        lambda s: sleeps.append(s) if sleeps is not None else None,
    )
    return calls


def test_get_messages_retries_through_the_exact_500_that_voided_the_cell(monkeypatch):
    """Two consecutive 500s then success -> the read succeeds, cell survives."""
    messages = [{"type": "assistant", "id": "m1"}]
    page = {"data": messages, "cursor": {"next": None}}
    sleeps = []
    calls = _flaky_json(monkeypatch, [_http_error(500), _http_error(500), page], sleeps)
    msgs = ServeClient("http://127.0.0.1:4096").get_messages("ses_1")
    assert msgs == messages
    assert len(calls) == 3, "must retry until the read lands"
    assert sleeps == [0.5, 1.0], "linear backoff between attempts"


def test_get_messages_raises_after_exhausting_retries(monkeypatch):
    """A genuinely dead serve still fails LOUDLY — retry is not a hang."""
    _flaky_json(monkeypatch, [_http_error(500)] * 4)
    with pytest.raises(ServeClientError) as excinfo:
        ServeClient("http://127.0.0.1:4096").get_messages("ses_1")
    assert "4 consecutive transient failures" in str(excinfo.value)


def test_get_messages_never_retries_a_real_answer(monkeypatch):
    """A 404 is the serve ANSWERING (unknown session); retrying would be a lie."""
    calls = _flaky_json(monkeypatch, [_http_error(404)])
    with pytest.raises(ServeClientError):
        ServeClient("http://127.0.0.1:4096").get_messages("ses_1")
    assert len(calls) == 1, "4xx must not be retried"


def test_session_busy_retries_transient_faults(monkeypatch):
    """The completion signal must not read 'idle' because of a transient 500."""
    calls = _flaky_json(
        monkeypatch,
        [_http_error(503), {"data": [{"id": "queued-entry"}]}],
    )
    assert ServeClient("http://127.0.0.1:4096").session_busy("ses_1") is True
    assert len(calls) == 2


def test_a_turn_that_is_over_before_it_is_looked_at_was_picked_up(monkeypatch):
    """A service that is off refuses at once, and 2.7.0 ends the turn on a 401. It is
    never seen at work: its answer in the transcript is the proof."""
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.001)
    said = [{"type": "user"}, {"type": "assistant"}, {"type": "idle"}]
    monkeypatch.setattr(client, "session_busy", lambda _sid: False)
    monkeypatch.setattr(client, "get_messages", lambda _sid: said)
    assert client.wait_busy("ses_1", timeout_s=0.02, since=3) is False, "an old answer"
    said += [{"type": "user"}]
    assert client.wait_busy("ses_1", timeout_s=0.02, since=3) is False, "not yet"
    said += [{"type": "assistant", "error": {"status": 401}}, {"type": "idle"}]
    assert client.wait_busy("ses_1", timeout_s=5, since=3) is True


def test_wait_idle_treats_a_dead_probe_as_busy_never_idle(monkeypatch):
    """Fail-safe direction: an unreadable probe must never release the gates.

    Reading 'idle' from a failed probe lets the harness gate a worktree the
    worker is still writing (the 2026-08-09 turns=0/gates-race void).
    """

    def always_fails(self, sid):
        raise ServeClientError("probe down")

    monkeypatch.setattr("harness.serve_client.ServeClient.session_busy", always_fails)
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.0)
    assert client.wait_idle("ses_1", timeout_s=0.05) is False


def test_wait_idle_returns_true_once_a_probe_recovers(monkeypatch):
    """A transient probe outage mid-wait resolves to a real idle reading."""
    results = iter([ServeClientError("down"), True, False, False])

    def flaky(self, sid):
        item = next(results)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr("harness.serve_client.ServeClient.session_busy", flaky)
    client = ServeClient("http://127.0.0.1:4096", poll_interval=0.0)
    assert client.wait_idle("ses_1", timeout_s=5) is True

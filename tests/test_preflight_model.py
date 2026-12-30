"""Before a run: does the endpoint answer, and does it take the key?"""

from __future__ import annotations

import http.server
import sys
import threading
from pathlib import Path

import pytest

from tests._model_card import make_card

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

from preflight.core import Check  # noqa: E402
from preflight.model import check_model  # noqa: E402

KEY = "the-key-nobody-may-see"


@pytest.fixture
def endpoint():
    """A server that answers every GET the way ``server.answer`` says, and notes it."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.server.asked.append((self.path, self.headers.get("authorization")))
            status, headers = self.server.answer
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.answer = [], (200, {})
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _rows(url: str, *, key=lambda name: KEY) -> dict[str, tuple[bool, str]]:
    c = Check()
    check_model(c, make_card(base_url=f"{url}/v1"), resolve_key=key, timeout_s=5)
    assert KEY not in repr(c.rows)
    return {name: (ok, detail) for name, ok, detail, *_ in c.rows}


def test_it_asks_for_the_list_with_the_key(endpoint) -> None:
    rows = _rows(endpoint.url)
    assert endpoint.asked == [("/v1/models", f"Bearer {KEY}")]
    assert rows["model key"] == (True, "TEST_MODEL_KEY is set")
    assert rows["model endpoint"][0]


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_it_does_not_take_stops_the_run(endpoint, status: int) -> None:
    endpoint.answer = (status, {})
    ok, detail = _rows(endpoint.url)["model endpoint"]
    assert not ok
    assert "doesn't accept the key TEST_MODEL_KEY" in detail


@pytest.mark.parametrize("status", [404, 405, 500])
def test_no_list_to_show_is_no_reason_to_stop(endpoint, status: int) -> None:
    endpoint.answer = (status, {})
    assert _rows(endpoint.url)["model endpoint"][0]


def test_the_key_never_follows_a_redirect(endpoint) -> None:
    endpoint.answer = (302, {"location": f"{endpoint.url}/elsewhere"})
    assert _rows(endpoint.url)["model endpoint"][0]
    assert [path for path, _ in endpoint.asked] == ["/v1/models"]


def test_an_endpoint_that_is_off_and_a_key_that_is_missing(endpoint) -> None:
    ok, detail = _rows("http://127.0.0.1:9")["model endpoint"]
    assert not ok
    assert "doesn't answer" in detail

    def missing(name: str) -> str:
        raise RuntimeError(f"{name} is not set")

    rows = _rows(endpoint.url, key=missing)
    assert rows == {"model key": (False, "TEST_MODEL_KEY is not set")}
    assert endpoint.asked == [], "without its key the endpoint isn't asked"

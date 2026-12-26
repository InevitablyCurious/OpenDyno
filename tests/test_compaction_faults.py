"""Pins for three compaction-handling faults in the serve client.

Fault 1: a session that is retrying must read as busy, never as finished
(``parse_busy_status``).
Fault 2: a 2xx POST /summarize is not proof the compaction landed — the
transcript must carry a summary message with ``finish`` set and no ``error``
(``ServeClient.summarize``).
Fault 3: one blocking summarize on a large session can take minutes, so its
timeout is 1200 s, not 300 s.
"""

from __future__ import annotations

import pytest

import harness.serve_client as serve_client
from harness.serve_client import ServeClient, ServeClientError
from harness.serve_transport import parse_busy_status


def test_retry_status_reads_as_busy():
    assert parse_busy_status({"sid": {"type": "retry"}}, "sid") is True


def test_summarize_requires_compaction_proof(monkeypatch):
    client = ServeClient("http://127.0.0.1:4096")

    # NEGATIVE: 2xx, but no summary-with-finish message appears in the
    # transcript afterwards — summarize must raise, not report success.
    messages = [{"info": {"role": "user"}, "parts": []}]

    def fake_status_2xx(method, url, body=None, timeout=5.0):
        assert method == "POST" and url.endswith("/session/ses_1/summarize")
        return 200

    def fake_messages(method, url, body=None, timeout=5.0):
        assert method == "GET" and url.endswith("/session/ses_1/message")
        return list(messages)

    monkeypatch.setattr(serve_client, "_http_status", fake_status_2xx)
    monkeypatch.setattr(serve_client, "_http_json", fake_messages)
    with pytest.raises(ServeClientError):
        client.summarize("ses_1", provider_id="p", model_id="m")

    # POSITIVE: the POST lands a fresh summary-with-finish message — summarize
    # returns None (no raise).
    messages = [{"info": {"role": "user"}, "parts": []}]

    def fake_status_lands_compaction(method, url, body=None, timeout=5.0):
        messages.append(
            {
                "info": {
                    "role": "assistant",
                    "summary": True,
                    "finish": "stop",
                    "error": None,
                },
                "parts": [],
            }
        )
        return 200

    monkeypatch.setattr(serve_client, "_http_status", fake_status_lands_compaction)
    monkeypatch.setattr(serve_client, "_http_json", fake_messages)
    assert client.summarize("ses_1", provider_id="p", model_id="m") is None


def test_summarize_timeout_is_1200():
    assert serve_client.SUMMARIZE_TIMEOUT_S == 1200.0

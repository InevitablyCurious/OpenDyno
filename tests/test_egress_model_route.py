"""The one way out of a cell: from the worker, through its sidecar, to the endpoint."""

from __future__ import annotations

import hashlib

import pytest

from harness.egress import model_upstream, worker_model_base_url


@pytest.mark.parametrize(
    ("base_url", "origin"),
    [
        ("https://openrouter.ai/api/v1", "https://openrouter.ai"),
        ("https://example.com:8443/v1", "https://example.com:8443"),
        # This machine is another one to a container.
        ("http://localhost:11434/v1", "http://host.docker.internal:11434"),
        ("http://models.localhost:1234/v1", "http://host.docker.internal:1234"),
        ("http://127.0.0.1:4545/v1", "http://host.docker.internal:4545"),
        ("http://0.0.0.0:8000", "http://host.docker.internal:8000"),
        ("http://[::1]:8000/v1", "http://host.docker.internal:8000"),
        # Another machine in the house stays itself.
        ("http://192.168.1.20:1234/v1", "http://192.168.1.20:1234"),
        ("http://[fd00::5]:1234/v1", "http://[fd00::5]:1234"),
    ],
)
def test_where_the_sidecar_sends_the_calls(base_url: str, origin: str) -> None:
    assert model_upstream(base_url) == origin


def test_the_worker_calls_its_own_sidecar_with_the_endpoints_path() -> None:
    name = "bench-egress-" + hashlib.sha256(b"run-1").hexdigest()[:12]
    assert (
        worker_model_base_url("run-1", "https://openrouter.ai/api/v1/")
        == f"http://{name}:4545/api/v1"
    )
    assert (
        worker_model_base_url("run-1", "http://localhost:80") == f"http://{name}:4545"
    )

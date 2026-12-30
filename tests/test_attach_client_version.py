"""The board's own opencode client: which version is it? Asked in a home that isn't yours."""

from pathlib import Path

import pytest

from harness.worker_image import attach_client_version


def _client(folder: Path, script: str) -> Path:
    binary = folder / "opencode"
    binary.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


@pytest.mark.parametrize("line", ["opencode v2.7.0", "v2.7.0", "2.7.0"])
def test_the_version_is_read_from_the_line_it_prints(tmp_path: Path, line: str) -> None:
    assert attach_client_version(_client(tmp_path, f'echo "{line}"')) == "2.7.0"


@pytest.mark.parametrize("script", ["exit 1", "true"])
def test_a_client_that_states_nothing_has_no_version(
    tmp_path: Path, script: str
) -> None:
    assert attach_client_version(_client(tmp_path, script)) is None
    assert attach_client_version(tmp_path / "not-there") is None


def test_it_is_never_asked_in_the_operators_own_home(
    tmp_path: Path, monkeypatch
) -> None:
    """A newer opencode started in their home converts their database for good."""
    monkeypatch.setenv("HOME", "/the/operators/home")
    monkeypatch.setenv("XDG_DATA_HOME", "/the/operators/data")
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/the/operators/config")
    said = tmp_path / "said"
    binary = _client(tmp_path, f'env > "{said}"; echo "opencode v2.7.0"')
    assert attach_client_version(binary) == "2.7.0"
    assert "/the/operators/" not in said.read_text(encoding="utf-8")

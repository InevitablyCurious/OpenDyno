"""The key of a run's endpoint, found by its name."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.model_key import NO_KEY, ModelKeyError, resolve_model_key


def test_the_environment_first_then_the_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("MY_KEY=from-file\nMY_KEY=second\n", encoding="utf-8")
    found = resolve_model_key("MY_KEY", env={}, dotenv_path=env_file)
    assert found == "from-file", "a name set twice: the first one counts"
    env = {"MY_KEY": "from-env"}
    assert resolve_model_key("MY_KEY", env=env, dotenv_path=env_file) == "from-env"
    env = {"MY_KEY": "  "}
    assert resolve_model_key("MY_KEY", env=env, dotenv_path=env_file) == "from-file"


def test_an_endpoint_that_needs_no_key_gets_a_word_in_its_place() -> None:
    assert resolve_model_key(None, env={}) == NO_KEY


def test_a_missing_key_is_named_and_so_is_the_place_to_put_it(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("OTHER=secret-value\n", encoding="utf-8")
    with pytest.raises(ModelKeyError) as refused:
        resolve_model_key("MY_KEY", env={}, dotenv_path=env_file)
    assert "MY_KEY is not set" in str(refused.value)
    assert str(env_file) in str(refused.value)
    assert "secret-value" not in str(refused.value)

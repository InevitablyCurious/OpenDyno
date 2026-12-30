"""The ``.env`` reader."""

from __future__ import annotations

from pathlib import Path

from harness.dotenv import (
    DEFAULT_DOTENV_PATH,
    DOTENV_ENV_VAR,
    read_dotenv,
    resolve_dotenv_path,
)


def test_quotes_comments_blanks_export_and_expansion(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "\n"
        "# comment\n"
        "export BASE=alpha\n"
        "A=' spaced value '\n"
        'B="${BASE}-beta"\n'
        "C=$BASE-gamma\n"
        "MISSING_EQUALS\n",
        encoding="utf-8",
    )
    values = read_dotenv(dotenv, env={})
    assert values["BASE"] == "alpha"
    assert values["A"] == " spaced value "
    assert values["B"] == "alpha-beta"
    assert values["C"] == "alpha-gamma"
    assert "MISSING_EQUALS" not in values


def test_a_missing_file_has_no_settings(tmp_path: Path) -> None:
    assert read_dotenv(tmp_path / "does-not-exist.env", env={}) == {}


def test_the_path_asked_for_then_the_environments_then_the_default(
    tmp_path: Path,
) -> None:
    explicit = tmp_path / "explicit.env"
    from_env = tmp_path / "from-env.env"
    assert resolve_dotenv_path(env={}, dotenv_path=explicit) == explicit
    assert resolve_dotenv_path(env={DOTENV_ENV_VAR: str(from_env)}) == from_env
    assert resolve_dotenv_path(env={}) == DEFAULT_DOTENV_PATH


def test_keys_and_private_addresses_stay_out_of_git() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    text = (repo_root / ".gitignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines()}
    assert {".env", "/config/providers.local.json"} <= lines

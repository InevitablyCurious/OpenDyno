"""Unit tests for the compaction rule and its flag resolution.

The rule is harness-agnostic (percent-of-context math only); the flag resolved
here is ``BENCH_COMPACT_ABOVE`` — process env first, then the repo ``.env``
(or a temp file in tests), then the default 70.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.compact_setting import CompactSetting, resolve_compact_above
from harness.compaction_rule import (
    DEFAULT_PCT,
    MAX_PCT,
    MIN_PCT,
    OFF,
    line_text,
    line_tokens,
    parse_compaction_line,
    should_compact,
)

# ── parse_compaction_line ───────────────────────────────────────────────────


def test_constants() -> None:
    assert (OFF, DEFAULT_PCT, MIN_PCT, MAX_PCT) == ("off", 70, 1, 99)


def test_parse_accepts_off_and_whole_numbers_in_range() -> None:
    assert parse_compaction_line("off") is None
    assert parse_compaction_line("70") == 70
    assert parse_compaction_line("1") == 1
    assert parse_compaction_line("99") == 99


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "  ",
        "70%",
        "0.7",
        "0",
        "100",
        "true",
        "false",
        "every-idle",
        "after-build",
        "-5",
        "101",
    ],
)
def test_parse_rejects_everything_else_naming_the_bad_value(bad: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        parse_compaction_line(bad)
    assert (
        str(excinfo.value)
        == f"BENCH_COMPACT_ABOVE={bad} is not allowed — a whole number 1–99 or 'off'"
    )


# ── should_compact ──────────────────────────────────────────────────────────


def test_off_never_compacts_however_full() -> None:
    assert should_compact(262144, 262144, None) is False
    assert should_compact(999999, 262144, None) is False


def test_exactly_at_the_line_does_not_compact() -> None:
    assert 183500 * 100 == 18350000
    assert 70 * 262144 == 18350080
    assert should_compact(183500, 262144, 70) is False


def test_one_token_over_the_line_compacts() -> None:
    assert should_compact(183501, 262144, 70) is True


@pytest.mark.parametrize(
    ("used", "size"),
    [(None, 262144), (183501, None), (0, 262144), (183501, 0)],
)
def test_unknown_or_non_positive_sizes_do_not_compact(
    used: int | None, size: int | None
) -> None:
    assert should_compact(used, size, 70) is False


def test_a_high_line_with_tiny_used_does_not_compact() -> None:
    assert should_compact(100, 262144, 99) is False


# ── line_text / line_tokens ─────────────────────────────────────────────────


def test_line_text_and_line_tokens() -> None:
    assert line_text(70, 262144) == "new phases, and above 70% of 262144"
    assert line_text(None, 262144) == "off"
    assert line_tokens(70, 262144) == 183500


# ── resolve_compact_above (temp dotenv only, never the real .env) ───────────


def _write_dotenv(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(content, encoding="utf-8")
    return path


def test_env_wins_over_dotenv(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=40\n")
    assert resolve_compact_above(
        env={"BENCH_COMPACT_ABOVE": "55"}, dotenv_path=dotenv
    ) == CompactSetting(55, "environment")


def test_dotenv_value_used_when_env_unset(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=40\n")
    assert resolve_compact_above(env={}, dotenv_path=dotenv) == CompactSetting(
        40, ".env"
    )


def test_default_70_when_neither_is_set(tmp_path: Path) -> None:
    assert resolve_compact_above(
        env={}, dotenv_path=tmp_path / "missing.env"
    ) == CompactSetting(70, "default")


def test_empty_env_value_raises_not_falls_through_to_dotenv(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=40\n")
    with pytest.raises(ValueError):
        resolve_compact_above(env={"BENCH_COMPACT_ABOVE": ""}, dotenv_path=dotenv)


def test_empty_dotenv_value_raises(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=\n")
    with pytest.raises(ValueError):
        resolve_compact_above(env={}, dotenv_path=dotenv)


def test_off_in_dotenv(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=off\n")
    assert resolve_compact_above(env={}, dotenv_path=dotenv) == CompactSetting(
        None, ".env"
    )


def test_off_in_env(tmp_path: Path) -> None:
    dotenv = _write_dotenv(tmp_path, "BENCH_COMPACT_ABOVE=40\n")
    assert resolve_compact_above(
        env={"BENCH_COMPACT_ABOVE": "off"}, dotenv_path=dotenv
    ) == CompactSetting(None, "environment")

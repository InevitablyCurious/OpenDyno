"""Tests for tools.docs.placeholders using self-contained temp trees."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.docs.placeholders import PlaceholderError, render, scan


def _complete(
    number: str,
    title: str,
    *,
    waits_for: str = "the decisions",
    must_contain: str = "the decision list",
    get_it_from: str = "the author",
    done_when: str = "the list is full",
    then: str = "replace this block",
) -> str:
    return "\n".join(
        [
            f"> **PLACEHOLDER: {number}, {title}**",
            f"> **Waits for:** {waits_for}",
            f"> **Must contain:** {must_contain}",
            f"> **Get it from:** {get_it_from}",
            f"> **Done when:** {done_when}",
            f"> **Then:** {then}",
        ]
    )


def test_missing_field_fails(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "\n".join(
            [
                "> **PLACEHOLDER: decisions-01, one limit**",
                "> **Waits for:** the decision",
                "> **Must contain:** the limit",
                "> **Get it from:** the author",
                "> **Done when:** it is written",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlaceholderError):
        scan(tmp_path)


def test_repeated_number_fails(tmp_path: Path) -> None:
    for name in ("a.md", "b.md"):
        (tmp_path / name).write_text(
            _complete("decisions-01", "one limit"), encoding="utf-8"
        )
    with pytest.raises(PlaceholderError):
        scan(tmp_path)


def test_unfinished_pages_listed(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "page.md").write_text(
        _complete("decisions-01", "one limit", waits_for="one limit stays open")
        + "\n\n"
        + _complete("challenge-02", "the second thing", waits_for="the plan settles"),
        encoding="utf-8",
    )
    found = scan(tmp_path)
    assert [(p.page, p.number, p.waits_for) for p in found] == [
        ("sub/page.md", "challenge-02", "the plan settles"),
        ("sub/page.md", "decisions-01", "one limit stays open"),
    ]
    assert render(found) == "\n".join(
        [
            "sub/page.md — challenge-02 — waits for: the plan settles",
            "sub/page.md — decisions-01 — waits for: one limit stays open",
        ]
    )


def test_non_placeholder_blockquote_ignored(tmp_path: Path) -> None:
    (tmp_path / "page.md").write_text(
        "> just a quote\n> still not a placeholder\n", encoding="utf-8"
    )
    assert scan(tmp_path) == []

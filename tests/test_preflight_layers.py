"""Preflight asks freshness PER LAYER: box image and every proven harness image.

The worker is three layers and each gets its own row naming the layer, so an
operator knows which layer the single Refresh worker remedy rebuilds. A missing
image, a bare ``docker build`` with no baked source digest, and a stale digest
are three different failure details — and each carries the worker-image-rebuild
tool id.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import harness.container_images as container_images  # noqa: E402
from preflight.core import REBUILD_CMD, Check  # noqa: E402
from preflight.images import check_image  # noqa: E402
import preflight.images as preflight_images  # noqa: E402

BOX_WANT = "a" * 64
BOX_BAKED = "1" * 64
HARNESS_WANT = "b" * 64
HARNESS_BAKED = "2" * 64
PI_WANT = "c" * 64
PI_BAKED = "3" * 64
REMEDY = "worker-image-rebuild"
HARNESS_ROWS = (
    ("harness image", HARNESS_WANT, HARNESS_BAKED),
    ("pi harness image", PI_WANT, PI_BAKED),
)


def _rows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    box_baked: str | None,
    harness_baked: str | None,
    pi_baked: str | None,
    box_want: str = BOX_WANT,
    harness_want: str = HARNESS_WANT,
    pi_want: str = PI_WANT,
) -> list[dict]:
    monkeypatch.setattr(container_images, "box_source_digest", lambda: box_want)
    monkeypatch.setattr(
        container_images,
        "harness_source_digest",
        lambda harness, _version: harness_want if harness == "opencode" else pi_want,
    )
    monkeypatch.setattr(container_images, "box_image_digest", lambda: box_baked)
    monkeypatch.setattr(
        container_images,
        "harness_image_digest",
        lambda harness, _version: harness_baked if harness == "opencode" else pi_baked,
    )
    monkeypatch.setattr(
        preflight_images.shutil, "which", lambda _name: "/usr/bin/docker"
    )
    c = Check()
    check_image(c)
    return c.as_rows()


def _by_name(rows: list[dict]) -> dict[str, dict]:
    assert [r["name"] for r in rows] == [
        "box image",
        "harness image",
        "pi harness image",
    ]
    return {r["name"]: r for r in rows}


def test_both_layers_current_are_green_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _by_name(
        _rows(
            monkeypatch,
            box_baked=BOX_WANT,
            harness_baked=HARNESS_WANT,
            pi_baked=PI_WANT,
        )
    )

    for name, want in (
        ("box image", BOX_WANT),
        ("harness image", HARNESS_WANT),
        ("pi harness image", PI_WANT),
    ):
        row = rows[name]
        assert row["ok"] is True
        assert row["status"] == "pass"
        assert "current" in row["detail"]
        assert want[:12] in row["detail"]
        assert row["remedy_tool"] is None


def test_a_stale_box_layer_fails_on_its_own_row_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _by_name(
        _rows(
            monkeypatch,
            box_baked=BOX_BAKED,
            harness_baked=HARNESS_WANT,
            pi_baked=PI_WANT,
        )
    )

    box = rows["box image"]
    assert box["ok"] is False
    assert box["status"] == "fail"
    assert "needs a refresh" in box["detail"]
    assert BOX_BAKED[:12] in box["detail"]
    assert BOX_WANT[:12] in box["detail"]
    assert REBUILD_CMD in box["detail"]
    assert box["remedy_tool"] == REMEDY

    for name in ("harness image", "pi harness image"):
        harness = rows[name]
        assert harness["ok"] is True
        assert harness["remedy_tool"] is None


def test_a_stale_harness_layer_fails_on_its_own_row_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _by_name(
        _rows(
            monkeypatch,
            box_baked=BOX_WANT,
            harness_baked=HARNESS_BAKED,
            pi_baked=PI_BAKED,
        )
    )

    box = rows["box image"]
    assert box["ok"] is True
    assert box["remedy_tool"] is None

    for name, want, baked in HARNESS_ROWS:
        harness = rows[name]
        assert harness["ok"] is False
        assert harness["status"] == "fail"
        assert "needs a refresh" in harness["detail"]
        assert baked[:12] in harness["detail"]
        assert want[:12] in harness["detail"]
        assert REBUILD_CMD in harness["detail"]
        assert harness["remedy_tool"] == REMEDY


def test_a_missing_layer_says_not_built_and_offers_the_remedy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _by_name(
        _rows(monkeypatch, box_baked=None, harness_baked=None, pi_baked=None)
    )

    for name in ("box image", "harness image", "pi harness image"):
        row = rows[name]
        assert row["ok"] is False
        assert "is not built" in row["detail"]
        assert row["remedy_tool"] == REMEDY


def test_a_bare_build_without_a_source_digest_is_not_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _by_name(_rows(monkeypatch, box_baked="", harness_baked="", pi_baked=""))

    for name in ("box image", "harness image", "pi harness image"):
        row = rows[name]
        assert row["ok"] is False
        assert "carries no source digest" in row["detail"]
        assert row["remedy_tool"] == REMEDY

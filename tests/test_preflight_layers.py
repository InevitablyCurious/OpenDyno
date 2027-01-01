"""Preflight asks freshness PER LAYER: box image and every proven harness image.

The worker is three layers and each gets its own row naming the layer, so an
operator knows which layer the single Refresh worker remedy rebuilds. A missing
image, a bare ``docker build`` with no baked source digest, and a stale digest
are three different failure details — and each carries the worker-image-rebuild
tool id.
"""

from __future__ import annotations

import re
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

#: A harness identifier compared to a quoted string literal, in either order and
#: with any operator/quote form (``==``/``!=``/``===``/``!==``, ``"`` or ``'``).
HARNESS_NAME_COMPARE = re.compile(
    r"(?<![A-Za-z0-9])harness(?:_name|Name)?\s*(?:===|!==|==|!=)\s*(?:\"[^\"\n]*\"|'[^'\n]*')"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:===|!==|==|!=)\s*(?<![A-Za-z0-9])harness(?:_name|Name)?(?![A-Za-z0-9])"
)

BOX_WANT = "a" * 64
BOX_BAKED = "1" * 64
HARNESS_WANT = "b" * 64
HARNESS_BAKED = "2" * 64
PI_WANT = "c" * 64
PI_BAKED = "3" * 64
HERMES_WANT = "d" * 64
HERMES_BAKED = "4" * 64
REMEDY = "worker-image-rebuild"
HARNESS_ROWS = (
    ("harness image", HARNESS_WANT, HARNESS_BAKED),
    ("pi harness image", PI_WANT, PI_BAKED),
    ("hermes harness image", HERMES_WANT, HERMES_BAKED),
)


def _rows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    box_baked: str | None,
    harness_baked: str | None,
    pi_baked: str | None,
    hermes_baked: str | None,
    box_want: str = BOX_WANT,
    harness_want: str = HARNESS_WANT,
    pi_want: str = PI_WANT,
    hermes_want: str = HERMES_WANT,
) -> list[dict]:
    wants = {"opencode": harness_want, "pi": pi_want, "hermes": hermes_want}
    bakes = {"opencode": harness_baked, "pi": pi_baked, "hermes": hermes_baked}
    monkeypatch.setattr(container_images, "box_source_digest", lambda: box_want)
    monkeypatch.setattr(
        container_images,
        "harness_source_digest",
        lambda harness, _version: wants[harness],
    )
    monkeypatch.setattr(container_images, "box_image_digest", lambda: box_baked)
    monkeypatch.setattr(
        container_images,
        "harness_image_digest",
        lambda harness, _version: bakes[harness],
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
        "hermes harness image",
    ]
    return {r["name"]: r for r in rows}


def test_both_layers_current_are_green_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _by_name(
        _rows(
            monkeypatch,
            box_baked=BOX_WANT,
            harness_baked=HARNESS_WANT,
            pi_baked=PI_WANT,
            hermes_baked=HERMES_WANT,
        )
    )

    for name, want in (
        ("box image", BOX_WANT),
        ("harness image", HARNESS_WANT),
        ("pi harness image", PI_WANT),
        ("hermes harness image", HERMES_WANT),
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
            hermes_baked=HERMES_WANT,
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

    for name in ("harness image", "pi harness image", "hermes harness image"):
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
            hermes_baked=HERMES_BAKED,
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
        _rows(
            monkeypatch,
            box_baked=None,
            harness_baked=None,
            pi_baked=None,
            hermes_baked=None,
        )
    )

    for name in (
        "box image",
        "harness image",
        "pi harness image",
        "hermes harness image",
    ):
        row = rows[name]
        assert row["ok"] is False
        assert "is not built" in row["detail"]
        assert row["remedy_tool"] == REMEDY


def test_a_bare_build_without_a_source_digest_is_not_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _by_name(
        _rows(
            monkeypatch,
            box_baked="",
            harness_baked="",
            pi_baked="",
            hermes_baked="",
        )
    )

    for name in (
        "box image",
        "harness image",
        "pi harness image",
        "hermes harness image",
    ):
        row = rows[name]
        assert row["ok"] is False
        assert "carries no source digest" in row["detail"]
        assert row["remedy_tool"] == REMEDY


def test_preflight_images_branches_on_data_not_harness_name() -> None:
    """The row-label choice is a per-harness table, never a name comparison.

    Guard the source: no comparison of a harness identifier against a quoted
    string literal may remain (no matter the operator or quote form), and the
    per-harness label lookup must still be present.
    """
    payload = (REPO / "scripts" / "preflight" / "images.py").read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in scripts/preflight/images.py"
    )
    assert "_HARNESS_IMAGE_ROW_LABELS" in payload

"""The three image layers' names, build argv and source digests (unit, no docker).

The worker is three layers — box -> harness -> setup. These tests pin the names
and the two build commands (box, harness) and the source digests they bake, as
contents questions: the same bytes on disk always mint the same digest and the
argv is the one sanctioned build command.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness.container_images import (
    BOX_IMAGE,
    box_build_argv,
    box_source_digest,
    harness_build_argv,
    harness_image_name,
    harness_source_digest,
)
from harness.harness_versions import HERMES_COMMIT, HERMES_INSTALLER_SHA256

REPO = Path(__file__).resolve().parents[1]
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
#: A harness identifier compared to a quoted string literal, in either order and
#: with any operator/quote form (``==``/``!=``/``===``/``!==``, ``"`` or ``'``).
HARNESS_NAME_COMPARE = re.compile(
    r"(?<![A-Za-z0-9])harness(?:_name|Name)?\s*(?:===|!==|==|!=)\s*(?:\"[^\"\n]*\"|'[^'\n]*')"
    r"|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?:===|!==|==|!=)\s*(?<![A-Za-z0-9])harness(?:_name|Name)?(?![A-Za-z0-9])"
)


def _flag_values(argv: list[str], flag: str) -> list[str]:
    """Every value paired with ``flag`` in ``argv``."""
    return [argv[i + 1] for i, part in enumerate(argv[:-1]) if part == flag]


def _build_arg(argv: list[str], name: str) -> str | None:
    """The value of ``--build-arg NAME=value`` in ``argv``, or None."""
    for value in _flag_values(argv, "--build-arg"):
        key, sep, rest = value.partition("=")
        if sep and key == name:
            return rest
    return None


@pytest.mark.parametrize(("prefix", "first"), [(None, "opendyno"), ("mine", "mine")])
def test_every_layer_has_its_own_name_and_a_second_checkout_another(
    prefix: str | None, first: str
) -> None:
    code = (
        "from harness.container_images import BOX_IMAGE, harness_image_name as n;"
        "print(BOX_IMAGE, n('opencode', '2.7.0'))"
    )
    env = {k: v for k, v in os.environ.items() if k != "BENCH_IMAGE_PREFIX"}
    said = subprocess.run(
        [sys.executable, "-c", code],
        env=env | ({"BENCH_IMAGE_PREFIX": prefix} if prefix else {}),
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert said == [f"{first}-box:v1", f"{first}-harness:opencode-2.7.0"]


def test_box_build_argv_tags_the_box_and_passes_its_source_digest() -> None:
    argv = box_build_argv()

    assert argv[:2] == ["docker", "build"]
    assert _flag_values(argv, "-t") == [BOX_IMAGE]

    contexts = _flag_values(argv, "--build-context")
    assert any(value.startswith("sidecar=") for value in contexts), contexts

    digest = _build_arg(argv, "BENCH_BOX_SOURCE_DIGEST")
    assert digest is not None
    assert _HEX64.match(digest), digest
    assert digest == box_source_digest()


def test_harness_build_argv_tags_version_pins_npm_and_passes_source_digest() -> None:
    argv = harness_build_argv("opencode", "2.7.0")

    assert argv[:2] == ["docker", "build"]
    assert _flag_values(argv, "-t") == [harness_image_name("opencode", "2.7.0")]

    assert _build_arg(argv, "NPM_SPEC") == "@opencode/cli@2.7.0"
    checksum = _build_arg(argv, "NPM_CHECKSUM")
    assert checksum is not None
    assert checksum.startswith("sha512-"), checksum

    digest = _build_arg(argv, "BENCH_HARNESS_SOURCE_DIGEST")
    assert digest is not None
    assert _HEX64.match(digest), digest
    assert digest == harness_source_digest("opencode", "2.7.0")


def test_harness_build_argv_for_hermes_pins_its_installer_not_npm() -> None:
    argv = harness_build_argv("hermes", "1.1.2")

    assert argv[:2] == ["docker", "build"]
    assert _flag_values(argv, "-t") == [harness_image_name("hermes", "1.1.2")]

    assert _build_arg(argv, "INSTALL_COMMIT") == HERMES_COMMIT
    assert _build_arg(argv, "INSTALL_CHECKSUM") == HERMES_INSTALLER_SHA256
    assert _build_arg(argv, "NPM_SPEC") is None
    assert _build_arg(argv, "NPM_CHECKSUM") is None

    digest = _build_arg(argv, "BENCH_HARNESS_SOURCE_DIGEST")
    assert digest is not None
    assert _HEX64.match(digest), digest
    assert digest == harness_source_digest("hermes", "1.1.2")


def test_container_images_has_no_harness_name_branches() -> None:
    """harness/container_images.py looks up per-harness data, never the name.

    The install pin reader and its build-arg names are per-harness tables, so no
    harness identifier may be compared against a quoted string literal (any
    operator or quote form).
    """
    payload = (REPO / "harness" / "container_images.py").read_text(encoding="utf-8")
    assert not HARNESS_NAME_COMPARE.search(payload), (
        "harness-name comparison literal in harness/container_images.py"
    )
    assert "_INSTALL_IDENTITY" in payload


def test_source_digests_are_deterministic_and_non_empty() -> None:
    first = box_source_digest()
    second = box_source_digest()

    assert first
    assert first == second
    assert _HEX64.match(first), first

    harness_first = harness_source_digest("opencode", "2.7.0")
    harness_second = harness_source_digest("opencode", "2.7.0")
    assert harness_first
    assert harness_first == harness_second
    assert _HEX64.match(harness_first), harness_first

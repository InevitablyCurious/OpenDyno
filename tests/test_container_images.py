"""The three image layers' names, build argv and source digests (unit, no docker).

The worker is three layers — box -> harness -> setup. These tests pin the names
and the two build commands (box, harness) and the source digests they bake, as
contents questions: the same bytes on disk always mint the same digest and the
argv is the one sanctioned build command.
"""

from __future__ import annotations

import re

from harness.container_images import (
    BOX_IMAGE,
    box_build_argv,
    box_source_digest,
    harness_build_argv,
    harness_image_name,
    harness_source_digest,
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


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


def test_box_image_is_one_shared_base_tag() -> None:
    assert BOX_IMAGE == "opendyno-box:v1"


def test_harness_image_name_carries_harness_and_version() -> None:
    assert harness_image_name("opencode", "2.7.0") == "opendyno-harness:opencode-2.7.0"


def test_box_build_argv_tags_the_box_and_passes_its_source_digest() -> None:
    argv = box_build_argv()

    assert argv[:2] == ["docker", "build"]
    assert _flag_values(argv, "-t") == ["opendyno-box:v1"]

    contexts = _flag_values(argv, "--build-context")
    assert any(value.startswith("sidecar=") for value in contexts), contexts

    digest = _build_arg(argv, "BENCH_BOX_SOURCE_DIGEST")
    assert digest is not None
    assert _HEX64.match(digest), digest
    assert digest == box_source_digest()


def test_harness_build_argv_tags_version_pins_npm_and_passes_source_digest() -> None:
    argv = harness_build_argv("opencode", "2.7.0")

    assert argv[:2] == ["docker", "build"]
    assert _flag_values(argv, "-t") == ["opendyno-harness:opencode-2.7.0"]

    assert _build_arg(argv, "NPM_SPEC") == "@opencode/cli@2.7.0"
    checksum = _build_arg(argv, "NPM_CHECKSUM")
    assert checksum is not None
    assert checksum.startswith("sha512-"), checksum

    digest = _build_arg(argv, "BENCH_HARNESS_SOURCE_DIGEST")
    assert digest is not None
    assert _HEX64.match(digest), digest
    assert digest == harness_source_digest("opencode", "2.7.0")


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

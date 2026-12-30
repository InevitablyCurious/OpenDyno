#!/usr/bin/env python3
"""Rebuild the worker's image layers from images/box and images/harness.

THE WORKER IS THREE LAYERS stacked by Docker: box -> harness -> setup (the
setup layer lives in harness/setup_image.py and is built per operator setup).
This script builds the first two:

    box      opendyno-box:v1                        generic job needs only
    harness  opendyno-harness:<harness>-<version>   one proven harness version

The box is built (and only built) when its image is missing or its baked source
digest differs from the source on disk. The harness images are then built for
every proven version in harness/harness_versions.VERSIONS.

Each build bakes the digest of its own source (harness/container_images.py) as
a label, so the freshness check has something CONTENT-based to compare against
instead of a timestamp docker never moves on a cache hit. Same bytes on disk ->
same digest; a single changed byte -> a different one.

Output is docker's own, streamed through unchanged: the build log is the only
evidence of what happened, and rewriting it would hide which layer failed.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from harness.container_images import (  # noqa: E402
    BOX_IMAGE,
    box_build_argv,
    box_image_digest,
    box_source_digest,
    harness_build_argv,
    harness_image_name,
    harness_source_digest,
)
from harness.harness_versions import VERSIONS  # noqa: E402


def _run_build(argv: list[str], image: str) -> int:
    """Run one docker build; on failure say the image was NOT replaced."""
    code = subprocess.run(argv, cwd=REPO, check=False).returncode
    if code != 0:
        print(
            f"\ndocker build exited {code} — the image was NOT replaced ({image})",
            file=sys.stderr,
        )
    return code


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            f"Rebuild the worker's box ({BOX_IMAGE}) and harness image layers "
            "from images/box and images/harness."
        )
    )
    parser.parse_args()

    if shutil.which("docker") is None:
        print("docker is not on PATH — cannot build the worker images", file=sys.stderr)
        return 2

    box_dir = REPO / "images" / "box"
    harness_dir = REPO / "images" / "harness"
    for dockerfile in (box_dir / "Dockerfile", harness_dir / "Dockerfile"):
        if not dockerfile.is_file():
            print(f"no Dockerfile at {dockerfile}", file=sys.stderr)
            return 2

    # ── LAYER 1: BOX ────────────────────────────────────────────────────────
    # Only rebuild when the image is missing or its baked label disagrees with
    # the source on disk: the box is shared by every harness version, so an
    # unchanged box must not be rebuilt out from under them.
    want_box = box_source_digest()
    baked_box = box_image_digest()
    if baked_box == want_box:
        print(f"box {BOX_IMAGE} — current (source digest {want_box[:12]})")
    else:
        if baked_box is None:
            why = "not built"
        elif not baked_box:
            why = "no source digest"
        else:
            why = f"{baked_box[:12]} → {want_box[:12]}"
        print(f"box {BOX_IMAGE} — building ({why})")
        sys.stdout.flush()
        code = _run_build(box_build_argv(), BOX_IMAGE)
        if code != 0:
            return code

    # ── LAYER 2: HARNESS (one image per proven version) ─────────────────────
    for entry in VERSIONS.values():
        image = harness_image_name(entry.harness, entry.version)
        want = harness_source_digest(entry.harness, entry.version)
        print(
            f"harness {entry.harness}-{entry.version} {image} — building "
            f"(source digest {want[:12]})"
        )
        sys.stdout.flush()
        code = _run_build(harness_build_argv(entry.harness, entry.version), image)
        if code != 0:
            return code

    print("\nworker layers rebuilt — preflight will read their digests back")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

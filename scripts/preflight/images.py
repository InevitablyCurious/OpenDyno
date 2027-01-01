"""Worker / grader image currency and wiring checks."""

from __future__ import annotations

import shutil
import subprocess
import sys

from harness.challenge_spec import default_spec
from preflight.core import REBUILD_CMD, REPO, Check

# Per-harness row label for the harness-layer check: opencode keeps the bare
# "harness image" row (scripts/start.py reads it); every other harness gets
# "<harness> harness image".
_HARNESS_IMAGE_ROW_LABELS = {"opencode": "harness image"}


def check_image(c: Check) -> None:
    """Are the worker's image layers built from the source on disk?

    THE WORKER IS THREE LAYERS stacked by Docker — box -> harness -> setup —
    and freshness is asked PER LAYER.

    ASKED AS A CONTENT QUESTION, not a timestamp one: the build bakes a digest
    of its own source (harness/container_images.py) into the layer's image as a
    label, and this reads it back. A timestamp check could not be cleared —
    re-saving a file without changing a byte bumps its mtime, a content-
    identical rebuild is a full cache hit, and nothing the check can see moves.

    Each missing/stale layer is its own row naming the layer, so an operator
    knows which layer the single Refresh worker remedy will rebuild.
    """
    if shutil.which("docker") is None:
        c.add("worker image", False, "docker not on PATH")
        return

    # Function-local: the remedy id is a literal in the entry (regex-pinned by
    # control/control.test.mjs); a top-level import here would be circular.
    from bench_preflight import TOOL_WORKER_REBUILD

    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from harness.container_images import (
        BOX_IMAGE,
        box_image_digest,
        box_source_digest,
        harness_image_digest,
        harness_image_name,
        harness_source_digest,
    )
    from harness.harness_versions import VERSIONS

    # ── LAYER 1: BOX ────────────────────────────────────────────────────────
    # The shared base every harness stacks on: generic job needs only.
    want_box = box_source_digest()
    baked_box = box_image_digest()
    if baked_box is None:
        c.add(
            "box image",
            False,
            f"{BOX_IMAGE} is not built — {REBUILD_CMD}",
            remedy=TOOL_WORKER_REBUILD,
        )
    elif not baked_box:
        # Built by a bare `docker build`, which records nothing about its
        # source. "We cannot tell" is not "it is current".
        c.add(
            "box image",
            False,
            f"{BOX_IMAGE} carries no source digest — it was not built by the "
            f"rebuild path, so nothing recorded what it was built from — {REBUILD_CMD}",
            remedy=TOOL_WORKER_REBUILD,
        )
    elif baked_box != want_box:
        c.add(
            "box image",
            False,
            f"needs a refresh: the box source changed since {BOX_IMAGE} was "
            f"built ({baked_box[:12]} → {want_box[:12]}) — {REBUILD_CMD}",
            remedy=TOOL_WORKER_REBUILD,
        )
    else:
        c.add(
            "box image",
            True,
            f"{BOX_IMAGE} current ({want_box[:12]}) — matches images/box and "
            "images/sidecar byte for byte",
        )

    # ── LAYER 2: HARNESS (every proven harness) ────────────────────────────
    # The worker runs a proven harness layer on top of the box; check each one,
    # keeping opencode's row named "harness image" (scripts/start.py reads it).
    harness_rows = [
        (
            entry.harness,
            entry.version,
            _HARNESS_IMAGE_ROW_LABELS.get(
                entry.harness, f"{entry.harness} harness image"
            ),
        )
        for entry in VERSIONS.values()
    ]
    for harness, version, row_name in harness_rows:
        harness_image = harness_image_name(harness, version)
        want_harness = harness_source_digest(harness, version)
        baked_harness = harness_image_digest(harness, version)
        if baked_harness is None:
            c.add(
                row_name,
                False,
                f"{harness_image} (harness {harness} {version}) is not built — "
                f"{REBUILD_CMD}",
                remedy=TOOL_WORKER_REBUILD,
            )
        elif not baked_harness:
            c.add(
                row_name,
                False,
                f"{harness_image} (harness {harness} {version}) carries no source "
                "digest — it was not built by the rebuild path, so nothing recorded "
                f"what it was built from — {REBUILD_CMD}",
                remedy=TOOL_WORKER_REBUILD,
            )
        elif baked_harness != want_harness:
            c.add(
                row_name,
                False,
                f"needs a refresh: the harness source changed since {harness_image} "
                f"({harness} {version}) was built "
                f"({baked_harness[:12]} → {want_harness[:12]}) — {REBUILD_CMD}",
                remedy=TOOL_WORKER_REBUILD,
            )
        else:
            c.add(
                row_name,
                True,
                f"{harness_image} ({harness} {version}) current "
                f"({want_harness[:12]}) — matches images/harness byte for byte",
            )

    # A setup's own image is no row here: its tag names what is in it, so it can't be
    # stale, and a run that needs it builds it (harness/setup_image.py).


def check_grader_image(c: Check) -> None:
    """Is the grading image built, and current with the gates on disk?

    Grading runs ONLY in this image — same digest-pinned Node the candidate is
    built against, toolchain installed from the lockfile. A missing image aborts
    the run rather than falling back to the host, so catching it here turns a
    mid-campaign abort into a line the operator can act on before starting.

    Staleness is a content question, exactly as it is for the worker image: a
    digest of the source is baked in at build time and read back. A stale image
    grades against gate code that is not the code on disk, and nothing in the
    report would say so.
    """
    if shutil.which("docker") is None:
        c.add("grader image", False, "docker not on PATH")
        return
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    # Function-local, like the worker's (see check_image): the id is a literal
    # in bench_preflight.py, regex-pinned by the control-plane seam test.
    from bench_preflight import TOOL_GRADER_REBUILD

    from harness.grader_image import IMAGE, image_digest, source_digest

    gates = default_spec().grader_dir
    dockerfile = REPO / "images" / "grader" / "Dockerfile"
    baked = image_digest(IMAGE)
    if baked is None:
        c.add(
            "grader image",
            False,
            f"{IMAGE} is not built (or carries no source digest) — "
            "press Refresh grader in the ☰ menu",
            remedy=TOOL_GRADER_REBUILD,
        )
        return
    live = source_digest(gates, dockerfile)
    if baked != live:
        c.add(
            "grader image",
            False,
            f"needs a refresh: grader/ changed since {IMAGE} was built "
            f"({baked[:12]} → {live[:12]}) — press Refresh grader in the ☰ menu",
            remedy=TOOL_GRADER_REBUILD,
        )
        return
    c.add("grader image", True, f"{IMAGE} current ({live[:12]})")


def check_grader_resources(c: Check) -> None:
    """Can grading actually fit on this machine right now?

    ASKED OF THE CONTAINER, never of this host: only the container knows what it
    has been given, and the answer changes with whatever else is running. It is
    sized against FREE cpu and memory, not total — the operator may already have
    containers up, and a worker count derived from the total would start
    browsers into memory that is already spoken for.

    Caught HERE because the alternative is an OOM kill part-way through a
    grading pass, and an OOM kill is recorded as gates failing: a machine that
    was busy, certified as a candidate that was wrong.
    """
    if shutil.which("docker") is None:
        c.add("grader resources", False, "docker not on PATH")
        return
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from harness.grader_image import IMAGE, image_digest

    if image_digest(IMAGE) is None:
        # The image row above already says this, in the words that fix it.
        from bench_preflight import TOOL_GRADER_REBUILD

        c.add(
            "grader resources",
            False,
            "not asked — the grading image is not built",
            remedy=TOOL_GRADER_REBUILD,
        )
        return
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv
            ["docker", "run", "--rm", IMAGE, "--resources"],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        c.add("grader resources", False, f"could not ask the grading image: {exc}")
        return

    detail = (out.stdout or "").strip().splitlines()
    summary = detail[-1] if detail else "no answer"
    if out.returncode != 0:
        reason = (out.stderr or "").strip().splitlines()
        c.add("grader resources", False, reason[-1] if reason else summary)
        return
    c.add("grader resources", True, summary)


def check_serve_drive_image(c: Check) -> None:
    """Prove the worker image can serve the :4096 live-view data path.

    The live view (opencode serve over host :4096) is carried by the egress
    sidecar's ingress forward, which the cell reaches over the --internal net
    (WO-25). A worker image built BEFORE that fix bakes an egress-sidecar.js
    WITHOUT the ingress forward, so host :4096 silently serves nothing and the
    harness quietly falls back to the deadlock-prone stdout drive. Liveness is
    not wiring (AGENTS.md §2.1): instead of trusting the image timestamp, read
    the baked sidecar and assert the ingress-forward capability is present.
    """
    if shutil.which("docker") is None:
        c.add("serve-drive image", False, "docker not on PATH")
        return

    # Function-local: remedy id is a literal in the entry (see check_image).
    from bench_preflight import TOOL_WORKER_REBUILD

    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from harness.container_images import harness_image_name
    from harness.harness_versions import OPENCODE_VERSION

    # The sidecar scripts live in the box layer; the harness layer FROMs the
    # box, so reading them from the worker's harness image proves both layers.
    image = harness_image_name("opencode", OPENCODE_VERSION)
    proc = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "cat",
            image,
            "/opt/bench/egress-sidecar.js",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        c.add(
            "serve-drive image",
            False,
            "cannot read baked egress-sidecar.js: "
            + (detail[-1][:160] if detail else f"exit {proc.returncode}"),
            remedy=TOOL_WORKER_REBUILD,
        )
        return
    if "BENCH_INGRESS_CELL_HOST" in proc.stdout:
        c.add(
            "serve-drive image",
            True,
            "baked egress-sidecar.js carries the :4096 ingress forward "
            "(BENCH_INGRESS_CELL_HOST present)",
        )
    else:
        c.add(
            "serve-drive image",
            False,
            "baked egress-sidecar.js LACKS the :4096 ingress forward — image "
            "predates the sidecar-ingress fix (137b025); " + REBUILD_CMD,
            remedy=TOOL_WORKER_REBUILD,
        )


def check_attach_client(c: Check) -> None:
    """Does the board's terminal mirror have an attach client of the worker's version?

    The mirror runs `opencode --server` on the host. The host's own opencode is
    the operator's (2.x dropped `attach`), so the bench installs its own. Not
    blocking: the mirror is a view; the run and its measurement never use it.
    """
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from harness.harness_versions import OPENCODE_VERSION
    from harness.worker_image import (
        ATTACH_CLIENT_BIN,
        attach_client_version,
    )

    want = OPENCODE_VERSION
    fix = ".venv/bin/python scripts/install_attach_client.py"
    if not ATTACH_CLIENT_BIN.exists():
        c.add(
            "attach client",
            False,
            f"not installed — the terminal mirror cannot attach — {fix}",
            blocking=False,
        )
        return
    got = attach_client_version()
    ok = got == want
    c.add(
        "attach client",
        ok,
        f"opencode {got}, the worker's version"
        if ok
        else f"opencode {got or '?'} but the worker pins {want} — {fix}",
        blocking=False,
    )

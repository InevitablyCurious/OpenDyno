"""The image layers' names, build commands and source digests.

WHY THIS MODULE EXISTS
----------------------
A cell's container stack is three layers, each named for what it holds and
never by one bare version tag:

    box      opendyno-box:v1                              generic job needs only
    harness  opendyno-harness:<harness>-<version>         one proven harness version
    setup    opendyno-setup:<harness>-<version>-<digest>  one operator setup
                                                          (harness/setup_image.py)

``images/worker/Dockerfile`` is a link to the box's: the grader's own tests compare its
Node version with the grader's under that older name.

``bench-worker:v1`` used to be spelled out in two modules
(``harness/worker_image.py`` and ``harness/adapters/docker_worker.py``), where
two constants could drift apart. The names live here once, in one path for
every caller.

Each layer is content-addressed the way docker asks it: a sha256 of what goes
into the image, minted here, passed as a build arg and baked into the image as
a label (see ``images/box/Dockerfile`` and ``images/harness/Dockerfile``), so
freshness is a content question and not an mtime guess. Same bytes on disk ->
same digest; a single changed byte -> a different one.

The digest shape deliberately mirrors ``harness/fingerprint.py``'s ``dir_hash``:
every regular file's POSIX relative path (utf-8) then its raw bytes, in sorted
path order; symlinks, ``.DS_Store`` and somebody's own notes (``INFO.md``) are skipped.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from harness.harness_versions import hermes_install_pin, npm_pin

#: The repository root. Read at call time by the digest/argv helpers so a test
#: can point them at a synthetic tree.
REPO_ROOT = Path(__file__).resolve().parents[1]

#: What every layer's name starts with. Two checkouts on one computer would build over
#: each other's containers, and a run would find its own "stale": give one another name.
IMAGE_PREFIX = os.environ.get("BENCH_IMAGE_PREFIX") or "opendyno"

#: The box layer's tag: one shared base for every harness version.
BOX_IMAGE = f"{IMAGE_PREFIX}-box:v1"

#: The labels each layer's Dockerfile bakes its source digest into. The
#: literals must match ``images/box/Dockerfile`` and ``images/harness/Dockerfile``.
BOX_SOURCE_DIGEST_LABEL = "bench.box.source_digest"
HARNESS_SOURCE_DIGEST_LABEL = "bench.harness.source_digest"

#: Never hashed from an image build context: Finder debris, VCS and Python cache.
DIGEST_EXCLUDED_NAMES: frozenset[str] = frozenset({".DS_Store", "INFO.md"})
DIGEST_EXCLUDED_DIRS: frozenset[str] = frozenset({".git", "__pycache__"})


def harness_image_name(harness: str, version: str) -> str:
    """The harness layer's tag: one image per harness version."""
    return f"{IMAGE_PREFIX}-harness:{harness}-{version}"


def image_label_digest(image: str, label: str) -> str | None:
    """The value of ``label`` baked into ``image``, or None when it cannot be read.

    Mirrors the old ``worker_image.image_digest`` semantics exactly:
    None means the image is absent (or docker failed to inspect it); an EMPTY
    STRING means the image exists but carries no such label (a bare
    ``docker build``, whose Dockerfile default leaves ``unset``); anything else
    is the stripped label value.
    """
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv
            [
                "docker",
                "image",
                "inspect",
                image,
                "--format",
                f'{{{{ index .Config.Labels "{label}" }}}}',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if out.returncode != 0:
        return None
    value = (out.stdout or "").strip()
    return "" if value in ("", "<no value>", "unset") else value


def box_image_digest() -> str | None:
    """The source digest baked into the box image, or None when it is absent."""
    return image_label_digest(BOX_IMAGE, BOX_SOURCE_DIGEST_LABEL)


def harness_image_digest(harness: str, version: str) -> str | None:
    """The source digest baked into a harness version's image, or None."""
    return image_label_digest(
        harness_image_name(harness, version), HARNESS_SOURCE_DIGEST_LABEL
    )


def _tree_entries(root: Path, prefix: str) -> list[tuple[str, Path]]:
    """Every regular file under ``root`` as ``(prefix/rel, path)``, dir_hash style.

    Raises when ``root`` is not a directory: a missing build context is a build
    nobody can reproduce, never an empty digest.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"image build context missing: {root}")
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in DIGEST_EXCLUDED_DIRS)
        for name in sorted(filenames):
            if name in DIGEST_EXCLUDED_NAMES:
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            entries.append((f"{prefix}/{rel}", path))
    return entries


def _hash_entries(entries: list[tuple[str, Path]]) -> str:
    """sha256 over ``(rel, path)`` entries, sorted by rel — dir_hash's shape."""
    digest = hashlib.sha256()
    for rel, path in sorted(entries, key=lambda e: e[0]):
        digest.update(rel.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def box_source_digest() -> str:
    """sha256 over what the box image bakes: its Dockerfile, its
    ``.dockerignore`` when present, and the sidecar tree the build injects as
    the named ``sidecar`` context (``images/sidecar/**``).

    A missing ``images/box/Dockerfile`` raises: there is no box source to hash.
    """
    images = REPO_ROOT / "images"
    box_dir = images / "box"
    dockerfile = box_dir / "Dockerfile"
    if not dockerfile.is_file():
        raise FileNotFoundError(f"box Dockerfile missing: {dockerfile}")
    entries: list[tuple[str, Path]] = [("box/Dockerfile", dockerfile)]
    dockerignore = box_dir / ".dockerignore"
    if dockerignore.is_file():
        entries.append(("box/.dockerignore", dockerignore))
    entries += _tree_entries(images / "sidecar", "sidecar")
    return _hash_entries(entries)


#: Each harness whose install pin is not an npm package: its reader
#: (version -> (spec, checksum)). Every other harness is npm-pinned.
_INSTALL_IDENTITY: dict[str, Callable[[str], tuple[str, str]]] = {
    "hermes": hermes_install_pin,
}

#: The build-arg names a non-npm harness's (spec, checksum) pin is passed under.
_INSTALL_IDENTITY_KEYS: dict[str, tuple[str, str]] = {
    "hermes": ("INSTALL_COMMIT", "INSTALL_CHECKSUM"),
}

#: The build-arg names every npm harness's (spec, checksum) pin is passed under.
_NPM_IDENTITY_KEYS = ("NPM_SPEC", "NPM_CHECKSUM")


def _install_identity(harness: str, version: str) -> tuple[str, str]:
    """The (spec, checksum) that pins this harness's install source.

    npm harnesses pin (package@version, registry dist.integrity); Hermes
    pins (git commit, installer sha256) since it is not npm-installed.
    """
    pin = _INSTALL_IDENTITY.get(harness)
    return pin(version) if pin else npm_pin(harness, version)


def harness_source_digest(harness: str, version: str) -> str:
    """sha256 over everything a harness image is made of: the box it stands on,
    ``images/harness/**``, and the build args that pick the package.

    The box counts: it holds the shell and the sidecar every run works through, so
    a changed box is another instrument and makes every harness image stale. Raises
    when the version is not proven or the build context is missing.
    """
    source_spec, source_checksum = _install_identity(harness, version)
    entries = _tree_entries(REPO_ROOT / "images" / "harness", "harness")
    digest = hashlib.sha256()
    digest.update(b"box\0" + box_source_digest().encode("ascii"))
    digest.update(b"harness-build-args")
    for part in (harness, version, source_spec, source_checksum):
        digest.update(b"\0")
        digest.update(part.encode("utf-8"))
    digest.update(b"\0files\0")
    digest.update(_hash_entries(entries).encode("ascii"))
    return digest.hexdigest()


def box_build_argv() -> list[str]:
    """The one sanctioned build command for the box layer.

    The sidecar tree is injected as the named build context ``sidecar`` plus
    the ``SIDECAR_CONTEXT`` build arg — the literals ``sidecar`` /
    ``SIDECAR_CONTEXT`` must match ``images/box/Dockerfile``'s seam exactly.
    """
    images = REPO_ROOT / "images"
    return [
        "docker",
        "build",
        "--build-context",
        f"sidecar={images / 'sidecar'}",
        "--build-arg",
        "SIDECAR_CONTEXT=sidecar",
        "--build-arg",
        f"BENCH_BOX_SOURCE_DIGEST={box_source_digest()}",
        "-t",
        BOX_IMAGE,
        str(images / "box"),
    ]


def harness_build_argv(harness: str, version: str) -> list[str]:
    """The one sanctioned build command for a harness version's layer.

    The build args must match ``images/harness/Dockerfile``'s seam exactly:
    ``BOX_IMAGE``, ``HARNESS``, ``VERSION``, the install pin (npm harnesses:
    ``NPM_SPEC`` package@version + ``NPM_CHECKSUM`` the registry's
    ``dist.integrity``; Hermes: ``INSTALL_COMMIT`` + ``INSTALL_CHECKSUM`` the
    installer's sha256), verified by the Dockerfile before anything installs,
    and ``BENCH_HARNESS_SOURCE_DIGEST``. Raises when the version is not proven.
    """
    source_spec, source_checksum = _install_identity(harness, version)
    spec_key, checksum_key = _INSTALL_IDENTITY_KEYS.get(harness, _NPM_IDENTITY_KEYS)
    install_args = [
        "--build-arg",
        f"{spec_key}={source_spec}",
        "--build-arg",
        f"{checksum_key}={source_checksum}",
    ]
    images = REPO_ROOT / "images"
    return [
        "docker",
        "build",
        "--build-arg",
        f"BOX_IMAGE={BOX_IMAGE}",
        "--build-arg",
        f"HARNESS={harness}",
        "--build-arg",
        f"VERSION={version}",
        *install_args,
        "--build-arg",
        f"BENCH_HARNESS_SOURCE_DIGEST={harness_source_digest(harness, version)}",
        "-t",
        harness_image_name(harness, version),
        str(images / "harness"),
    ]


__all__ = [
    "BOX_IMAGE",
    "BOX_SOURCE_DIGEST_LABEL",
    "HARNESS_SOURCE_DIGEST_LABEL",
    "IMAGE_PREFIX",
    "REPO_ROOT",
    "box_build_argv",
    "box_image_digest",
    "box_source_digest",
    "harness_build_argv",
    "harness_image_digest",
    "harness_image_name",
    "harness_source_digest",
    "image_label_digest",
]

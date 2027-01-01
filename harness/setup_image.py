"""The container of a run with a setup: a proven harness, the person's programs, their folder.

    FROM opendyno-harness:<harness>-<version>
    install.sh, once, with internet and without a key
    the <harness>-<version>/ folder at SETUP_STAGE_DIR

WHERE THINGS GO. In a run the root of the container can't be written to and the home is
empty and fresh, so nothing baked under the home would be there. The folder waits at
:data:`SETUP_STAGE_DIR` and is copied into the harness's own place before it starts
(``DockerCell.start_serve``). ``install.sh`` runs with :data:`PROGRAMS_HOME` as its home,
so a program that installs itself into a home folder is there in a run too.

THE TAG SAYS WHAT IS IN IT: the harness image it stands on, ``install.sh`` and every file
of the folder. The same bytes are never built twice, one changed byte is another image,
and an image that exists can't be stale.

DROPPED STATE never enters the image: a harness whose setup carries runtime state that
stays home (see :data:`_LEARNED_STATE_HARNESSES`; Hermes's memory, sessions, cron,
pending messages, databases, usage ledger and learned skills) bakes and hashes only the
files that come along. A harness with no entry bakes its whole folder.

LINKS are followed: many people keep their tools somewhere else and link them in. What
counts, in the image and in the digest, is what a link leads to. ``node_modules`` stays
out, it was made for the person's own computer: the packages ``package.json`` names are
installed for the container. ``.env`` is never copied anywhere.

ONE IMAGE FOR EACH FOLDER is kept. They are large, and a folder somebody works on would
leave one behind with every change.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

from harness.container_images import (
    IMAGE_PREFIX,
    harness_image_name,
    harness_source_digest,
)
from harness.setup import ENV_FILE_NAME, INSTALL_FILE_NAME, SetupError, SetupInfo

SETUP_STAGE_DIR = "/opt/bench/setup"
PROGRAMS_HOME = "/opt/bench/programs"
#: Where installers that use the home put their commands. They are linked to where every
#: shell looks, never over a command that is there already.
_PROGRAM_BINS = (".local/bin", ".bun/bin", ".cargo/bin", ".deno/bin", "go/bin", "bin")

#: Said between the two, so a build that stops can say which of them stopped it.
_PACKAGES = "install.sh is done, now the packages of package.json"

#: Never taken along from the folder.
SKIPPED_NAMES = frozenset({ENV_FILE_NAME, ".DS_Store", ".git", "node_modules"})


def _hermes_learned_skills(folder: Path) -> set[str]:
    """The skill folders Hermes's ``skills/.usage.json`` marks as learned."""
    path = folder / "skills" / ".usage.json"
    if not path.is_file():
        return set()
    from harness.adapters.hermes_harness import learned_skills_from_usage

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return learned_skills_from_usage(text)


def _is_hermes_dropped_state(rel: str, learned: set[str]) -> bool:
    """Whether one folder file is Hermes runtime state that stays home.

    The decided staging rule is an allowlist: only SOUL.md, config.yaml, the
    person's own skills (never a learned one), plugins and hooks come along;
    memory, sessions, cron, pending messages, the databases, the usage ledger
    and every other unlisted entry stay home and are never baked into the
    setup image. A skill folder copied in without ``.usage.json`` is the
    person's own and counts; only the folders the ledger marks
    ``created_by: agent``/``learn`` stay home.
    """
    if rel == "skills/.usage.json":
        return True
    from harness.adapters.hermes_harness import hermes_setup_path_kept

    return not hermes_setup_path_kept(rel, learned)


#: Each harness whose setup folder carries runtime state that stays home: reads
#: its learned skills from the folder, and says whether a folder file is
#: dropped state (memory, sessions, databases, usage ledger, learned skills).
#: A harness not named here bakes its whole folder.
_LEARNED_STATE_HARNESSES: dict[
    str, tuple[Callable[[Path], set[str]], Callable[[str, set[str]], bool]]
] = {
    "hermes": (_hermes_learned_skills, _is_hermes_dropped_state),
}


def setup_files(
    folder: Path, *, harness: str | None = None
) -> Iterator[tuple[str, Path]]:
    """Every file the image gets from the folder: ``(path in the folder, file)``, sorted.

    When ``harness`` names a harness in :data:`_LEARNED_STATE_HARNESSES`, its
    dropped runtime state (see the table) is left out; any other harness takes
    its whole folder. A link that leads nowhere, or back into a folder it is
    in, is a :class:`SetupError`.
    """
    state = _LEARNED_STATE_HARNESSES.get(harness) if harness else None
    learned = state[0](folder) if state else set()
    dropped = state[1] if state else None

    def walk(directory: Path, rel: str, above: tuple[Path, ...]) -> Iterator:
        real = directory.resolve()
        if real in above:
            raise SetupError(f"{folder.name}/{rel} is a link to a folder it is in")
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.name in SKIPPED_NAMES:
                continue
            path = f"{rel}/{entry.name}" if rel else entry.name
            if dropped is not None and dropped(path, learned):
                continue
            if entry.is_dir():
                yield from walk(entry, path, (*above, real))
            elif entry.is_file():
                yield path, entry
            elif entry.is_symlink():
                raise SetupError(
                    f"{folder.name}/{path} is a link to something that isn't there"
                )

    yield from walk(folder, "", ())


def copy_setup(setup: SetupInfo, to: Path, *, folder: str) -> None:
    """The folder, as ``folder``, and ``install.sh``: all of a setup but ``.env``
    and, for a harness with dropped runtime state, the state that stays home."""
    for rel, path in setup_files(setup.folder, harness=setup.harness):
        target = to / folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    (to / folder).mkdir(parents=True, exist_ok=True)
    shutil.copy2(setup.install_sh, to / INSTALL_FILE_NAME)


def setup_digest(setup: SetupInfo) -> str:
    """What the run's setup is, for the fingerprint: its files that come along.

    For a harness whose runtime state stays home (see
    :data:`_LEARNED_STATE_HARNESSES`) memory, sessions, databases and learned
    skills are not part of the run's setup; a skill copied in without the
    learned mark is the person's own and counts.
    """
    digest = hashlib.sha256()

    def add(name: str, data: bytes) -> None:
        for part in (name.encode(), data):
            digest.update(len(part).to_bytes(8, "big") + part)

    add("harness", setup.folder.name.encode())
    add(INSTALL_FILE_NAME, setup.install_sh.read_bytes())
    for rel, path in setup_files(setup.folder, harness=setup.harness):
        add(rel, path.read_bytes())
        # A script that may be run and one that may not are two different setups.
        add("run", b"1" if os.access(path, os.X_OK) else b"0")
    return digest.hexdigest()


def setup_image_digest(setup: SetupInfo) -> str:
    """Every file the setup image bakes; dropped runtime state is left out."""
    digest = hashlib.sha256()

    def add(name: str, data: bytes) -> None:
        for part in (name.encode(), data):
            digest.update(len(part).to_bytes(8, "big") + part)

    add("harness", setup.folder.name.encode())
    add(INSTALL_FILE_NAME, setup.install_sh.read_bytes())
    for rel, path in setup_files(setup.folder, harness=setup.harness):
        add(rel, path.read_bytes())
        add("run", b"1" if os.access(path, os.X_OK) else b"0")
    return digest.hexdigest()


def setup_image_name(setup: SetupInfo) -> str:
    base = harness_source_digest(setup.harness, setup.version)
    tag = hashlib.sha256(f"{base}\0{setup_image_digest(setup)}".encode()).hexdigest()[
        :16
    ]
    return f"{IMAGE_PREFIX}-setup:{setup.folder.name}-{tag}"


def setup_dockerfile(setup: SetupInfo) -> str:
    bins = [f"{PROGRAMS_HOME}/{b}" for b in _PROGRAM_BINS]
    return f"""\
FROM {harness_image_name(setup.harness, setup.version)}
USER root
COPY setup/ {SETUP_STAGE_DIR}/
COPY install.sh /tmp/install.sh
# The box gives up on the network at once, since a run has none. Here there is one.
RUN mkdir -p {PROGRAMS_HOME} && export HOME={PROGRAMS_HOME} PATH={":".join(bins)}:$PATH \\
      NPM_CONFIG_FETCH_RETRIES=3 NPM_CONFIG_FETCH_TIMEOUT=300000 && \\
    unset XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME XDG_STATE_HOME && \\
    sh -e /tmp/install.sh && rm /tmp/install.sh && echo '{_PACKAGES}' && \\
    cd {SETUP_STAGE_DIR} && if [ -f package-lock.json ]; then npm ci --omit=dev --no-fund --no-audit; \\
    elif [ -f package.json ]; then npm install --omit=dev --no-fund --no-audit; fi && \\
    for d in {" ".join(bins)}; do [ ! -d $d ] || ln -s $d/* /usr/local/bin/ 2>/dev/null || true; done && \\
    rm -rf {PROGRAMS_HOME}/.npm {PROGRAMS_HOME}/.cache && \\
    chmod -R a+rX {PROGRAMS_HOME} {SETUP_STAGE_DIR}
USER worker
"""


def _docker(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *argv], capture_output=True, text=True, check=False
    )


def _label(setup: SetupInfo) -> str:
    """Which folder on this computer an image was made from."""
    where = hashlib.sha256(str(setup.dir.absolute()).encode()).hexdigest()[:16]
    return f"opendyno.setup={where}"


def _forget_older(setup: SetupInfo, image: str) -> None:
    """Remove the folder's earlier images. Docker itself keeps one that is in use."""
    listed = _docker(
        *("images", "--filter", f"label={_label(setup)}"),
        *("--format", "{{.Repository}}:{{.Tag}}"),
    )
    older = [name for name in listed.stdout.split() if name != image]
    for name in older:
        _docker("image", "rm", name)


def ensure_setup_image(setup: SetupInfo) -> str:
    """The setup's image, built if it isn't there yet. :class:`SetupError` if it can't be."""
    image = setup_image_name(setup)
    if _docker("image", "inspect", image).returncode == 0:
        return image
    with tempfile.TemporaryDirectory(prefix="opendyno-setup-") as context:
        root = Path(context)
        copy_setup(setup, root, folder="setup")
        (root / "Dockerfile").write_text(setup_dockerfile(setup), encoding="utf-8")
        built = _docker(
            *("build", "--progress=plain", "--label", _label(setup), "-t", image),
            context,
        )
    if built.returncode != 0:
        raise SetupError(_why_not_built(setup, built.stderr or built.stdout or ""))
    _forget_older(setup, image)
    return image


def _why_not_built(setup: SetupInfo, log: str) -> str:
    """What stopped the build, in the words of whatever stopped it."""
    base = harness_image_name(setup.harness, setup.version)
    # "#8 1.234 text" is what a program said; every other line is docker's own.
    said = re.findall(r"^#\d+ \d+\.\d+ (.*\S)", log, re.MULTILINE)
    code = re.search(r"did not complete successfully: exit code: (\d+)", log)
    if _PACKAGES in said:
        what = "the packages of package.json couldn't be installed"
        # npm says what is wrong first, and then a lot about where to read more.
        said = [line for line in said if line.startswith("npm error")][:4]
    elif code:
        what = f"{INSTALL_FILE_NAME} stopped with exit code {code[1]}"
    elif re.search(rf"^ERROR: .*{re.escape(base)}", log, re.MULTILINE):
        return (
            f"the {setup.folder.name} container isn't built on this computer yet: "
            "make start builds it"
        )
    else:
        what = "docker couldn't build the container"
        said = [line.strip() for line in log.splitlines() if line.strip()]
    return "\n".join([f"{what}:", *said[-4:]]) if said else f"{what} and said nothing"

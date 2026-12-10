"""Startup orphan sweep for dead benchmark containers and session-db volumes.

A benchmark run that dies hard (crash, SIGKILL, reboot) leaves its Docker
artifacts behind: ``bench-cell-*`` cell containers, ``bench-egress-*``
sidecars, ``bench-play-*`` play containers, and the per-cell
``bench-cell-*-session-db`` volumes. This module removes exactly those whose
owning run is DEAD, and it decides "dead" only from EVIDENCE:

* the launch records under ``runs/launches/`` and ``runs/<tree>/launches/``,
  which name a cell's campaign home (``run_dir``) plus its ``finished`` and
  ``pid``; and
* a host process scan for a live ``run_cumulative.py`` harness whose
  ``--manifest`` resolves to that campaign home.

Never container age, never a name alone, never mere Docker presence: a run
that is still alive keeps every artifact. Anything ambiguous -- no bind mount
resolving to a known campaign home, an inconclusive process scan, a failing
Docker call -- leaves the artifact untouched and is counted, never guessed.
The sweep never raises: a broken sweep must never stop a run from starting.
"""

import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

CONTAINER_PREFIXES = ("bench-cell-", "bench-egress-", "bench-play-")
VOLUME_PREFIX = "bench-cell-"
VOLUME_SUFFIX = "-session-db"
KIND_BY_PREFIX = {
    "bench-cell-": "cell",
    "bench-egress-": "egress",
    "bench-play-": "play",
}
_ACTIVE_TREE_FILE = "active-tree.json"
_MANIFEST_RE = re.compile(r"--manifest\s+(\S+)")
_DOCKER_TIMEOUT_S = 30
_PS_TIMEOUT_S = 15
_PLAY_SUFFIXES = ("-cand", "-fwd", "-net")


@dataclass
class SweepReport:
    """What one sweep removed and what it deliberately left behind."""

    removed_containers: list[tuple[str, str, str]] = field(default_factory=list)
    removed_volumes: list[tuple[str, str]] = field(default_factory=list)
    alive_left: int = 0
    unknown_left: int = 0
    error: str | None = None


def _docker_call(
    docker: str, argv: list[str], *, timeout: int = _DOCKER_TIMEOUT_S
) -> subprocess.CompletedProcess:
    """Run one Docker argv (docker included) and return the completed process."""
    return subprocess.run(
        [docker, *argv],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _read_active_tree_id(runs_root: Path) -> str | None:
    """The active tree id from ``runs/active-tree.json``, or None when absent."""
    try:
        payload = json.loads(
            (runs_root / _ACTIVE_TREE_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    tree_id = payload.get("active") if isinstance(payload, dict) else None
    return tree_id if isinstance(tree_id, str) and tree_id else None


def _normalize_home(home: object, runs_root: Path) -> str | None:
    """A runs-root-relative campaign home string, or None when unusable."""
    if not isinstance(home, str) or not home:
        return None
    path = Path(home)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(runs_root.resolve())
        except (OSError, RuntimeError, ValueError):
            return None
    return path.as_posix()


def _load_launch_records(
    runs_root: Path, log: logging.Logger
) -> tuple[set[str], dict[str, dict]]:
    """Enumerate launch records: known homes and the first record per home.

    A record that cannot be read or parsed is skipped as if absent; a candidate
    whose home then has no record is fail-closed to ``unknown`` later on.
    """
    launch_dirs: list[Path] = []
    tree_id = _read_active_tree_id(runs_root)
    if tree_id is not None:
        launch_dirs.append(runs_root / tree_id / "launches")
    launch_dirs.append(runs_root / "launches")

    known_homes: set[str] = set()
    record_by_home: dict[str, dict] = {}
    for launch_dir in launch_dirs:
        try:
            paths = sorted(launch_dir.glob("*.json"))
        except OSError:
            continue
        for path in paths:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.debug("orphan sweep unreadable launch record path=%s", path)
                continue
            if not isinstance(record, dict):
                continue
            home = _normalize_home(record.get("run_dir"), runs_root)
            if home is None:
                continue
            known_homes.add(home)
            record_by_home.setdefault(home, record)
    return known_homes, record_by_home


def _resolve_manifest_home(token: str, runs_root: Path) -> str | None:
    """The campaign home a ``--manifest`` token names, or None when outside."""
    token = token.strip().strip("\"'")
    if not token:
        return None
    path = Path(token)
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        parent = path.resolve().parent
        return parent.relative_to(runs_root.resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None


def _alive_homes(runs_root: Path) -> set[str] | None:
    """Campaign homes held by a live harness; None when the scan is inconclusive.

    An empty set is a valid answer (no harness running). A harness line whose
    ``--manifest`` is missing or resolves outside the runs root makes the whole
    scan inconclusive -- an unparseable harness could own any candidate.
    """
    try:
        proc = subprocess.run(
            ["ps", "-axww", "-o", "pid=,command="],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None

    homes: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        if "run_cumulative.py" not in line:
            continue
        match = _MANIFEST_RE.search(line)
        if match is None:
            return None
        home = _resolve_manifest_home(match.group(1), runs_root)
        if home is None:
            return None
        homes.add(home)
    return homes


def _kind_for(name: str) -> str:
    """The artifact kind a container name belongs to."""
    for prefix, kind in KIND_BY_PREFIX.items():
        if name.startswith(prefix):
            return kind
    return "cell"


def _play_base(name: str) -> str | None:
    """The shared ``bench-play-<sha12>`` base of a play container, or None."""
    for suffix in _PLAY_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return None


def _bind_sources(proc: subprocess.CompletedProcess) -> list[Path] | None:
    """Bind-mount ``Source`` paths from ``docker inspect`` mounts JSON, or None."""
    if proc.returncode != 0:
        return None
    try:
        mounts = json.loads(proc.stdout or "[]")
    except ValueError:
        return None
    if not isinstance(mounts, list):
        return None
    sources: list[Path] = []
    for mount in mounts:
        if not isinstance(mount, dict) or mount.get("Type") != "bind":
            continue
        source = mount.get("Source")
        if not isinstance(source, str) or not source:
            continue
        path = Path(source)
        if not path.is_absolute():
            continue
        sources.append(path)
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            continue
        sources.append(resolved)
    return sources


def _resolve_owner_home(
    sources: list[Path], homes: set[str], runs_root: Path
) -> str | None:
    """The longest known campaign home that contains one of the bind sources."""
    best: str | None = None
    best_length = -1
    for home in homes:
        try:
            home_abs = (runs_root / home).resolve()
        except (OSError, RuntimeError):
            continue
        for source in sources:
            try:
                matches = source.is_relative_to(home_abs)
            except (OSError, ValueError):
                matches = False
            if matches and len(str(home_abs)) > best_length:
                best = home
                best_length = len(str(home_abs))
    return best


def _remove(
    docker: str,
    argv: list[str],
    names: list[str],
    log: logging.Logger,
    label: str,
) -> bool:
    """Batch-remove artifacts; True only when Docker reports success."""
    try:
        proc = _docker_call(docker, [*argv, *names])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("orphan sweep %s removal failed: %s", label, exc)
        return False
    if proc.returncode != 0:
        log.warning(
            "orphan sweep %s removal rc=%d detail=%r",
            label,
            proc.returncode,
            (proc.stderr or proc.stdout or "").strip(),
        )
        return False
    return True


def _sweep(
    runs_root: Path,
    run_identity: str | None,
    log: logging.Logger,
    report: SweepReport,
) -> None:
    """The sweep body; the public wrapper owns the never-raise contract."""
    docker = shutil.which("docker")
    if docker is None:
        log.info("orphan sweep docker unavailable; skipping")
        return

    try:
        containers = _docker_call(docker, ["ps", "-a", "--format", "{{.Names}}"])
    except (OSError, subprocess.SubprocessError) as exc:
        report.error = f"container inventory inconclusive: {exc}"
        log.warning("orphan sweep container inventory inconclusive: %s", exc)
        return
    if containers.returncode != 0:
        report.error = "container inventory inconclusive"
        log.warning(
            "orphan sweep container inventory rc=%d detail=%r",
            containers.returncode,
            (containers.stderr or containers.stdout or "").strip(),
        )
        return
    inventory = [name.strip() for name in (containers.stdout or "").splitlines()]
    inventory = [name for name in inventory if name]

    try:
        volumes = _docker_call(docker, ["volume", "ls", "--format", "{{.Name}}"])
    except (OSError, subprocess.SubprocessError) as exc:
        report.error = f"volume inventory inconclusive: {exc}"
        log.warning("orphan sweep volume inventory inconclusive: %s", exc)
        return
    if volumes.returncode != 0:
        report.error = "volume inventory inconclusive"
        log.warning(
            "orphan sweep volume inventory rc=%d detail=%r",
            volumes.returncode,
            (volumes.stderr or volumes.stdout or "").strip(),
        )
        return
    volume_names = [name.strip() for name in (volumes.stdout or "").splitlines()]
    volume_names = [name for name in volume_names if name]

    known_homes, record_by_home = _load_launch_records(runs_root, log)

    alive = _alive_homes(runs_root)
    if alive is None:
        report.error = "harness process scan inconclusive"
        log.warning(
            "orphan sweep harness process scan inconclusive; "
            "leaving every artifact untouched"
        )
        return

    candidates = [
        name
        for name in inventory
        if name.startswith(CONTAINER_PREFIXES)
        and not (run_identity and name.endswith(f"-{run_identity}"))
    ]

    decisions: dict[str, str] = {}
    resolved_home: dict[str, str] = {}
    dead: list[tuple[str, str, str]] = []
    for name in candidates:
        try:
            inspected = _docker_call(
                docker, ["inspect", name, "--format", "{{json .Mounts}}"]
            )
        except (OSError, subprocess.SubprocessError) as exc:
            decisions[name] = "unknown"
            report.unknown_left += 1
            log.info(
                "orphan sweep skip name=%s reason=owner_unresolvable detail=%s",
                name,
                exc,
            )
            continue
        sources = _bind_sources(inspected)
        if sources is None:
            decisions[name] = "unknown"
            report.unknown_left += 1
            log.info("orphan sweep skip name=%s reason=owner_unresolvable", name)
            continue
        home = _resolve_owner_home(sources, known_homes, runs_root)
        if home is None:
            decisions[name] = "unknown"
            report.unknown_left += 1
            log.info("orphan sweep skip name=%s reason=owner_unresolvable", name)
            continue
        resolved_home[name] = home
        if home in alive:
            decisions[name] = "alive"
            report.alive_left += 1
            continue
        record = record_by_home.get(home, {})
        evidence = (
            f"run_dir={home} finished={record.get('finished')} pid={record.get('pid')}"
        )
        decisions[name] = "dead"
        dead.append((name, _kind_for(name), evidence))

    # Play siblings share one hashed base: the candidate bind-mounts the graded
    # tree, the forwarder/network carry no mount. Resolve the trio by base so a
    # dead run's whole play group is swept together, never by name alone.
    base_home: dict[str, str] = {}
    for name, decision in decisions.items():
        if decision not in ("alive", "dead"):
            continue
        base = _play_base(name)
        home = resolved_home.get(name)
        if base is not None and home is not None:
            base_home.setdefault(base, home)
    for name in list(decisions):
        if decisions[name] != "unknown":
            continue
        base = _play_base(name)
        home = base_home.get(base) if base is not None else None
        if home is None:
            continue  # stays unknown (fail-closed)
        report.unknown_left -= 1
        if home in alive:
            decisions[name] = "alive"
            report.alive_left += 1
        else:
            record = record_by_home.get(home, {})
            evidence = (
                f"run_dir={home} finished={record.get('finished')} "
                f"pid={record.get('pid')}"
            )
            decisions[name] = "dead"
            dead.append((name, _kind_for(name), evidence))

    removed_container_names: set[str] = set()
    if dead and _remove(
        docker, ["rm", "-f"], [name for name, _, _ in dead], log, "cell container"
    ):
        for name, kind, evidence in dead:
            removed_container_names.add(name)
            report.removed_containers.append((name, kind, evidence))
            log.info("orphan sweep remove kind=%s name=%s %s", kind, name, evidence)

    dead_evidence = {name: evidence for name, _, evidence in dead}
    dead_volumes: list[tuple[str, str]] = []
    for volume_name in volume_names:
        if not volume_name.startswith(VOLUME_PREFIX):
            continue
        if not volume_name.endswith(VOLUME_SUFFIX):
            continue
        cell_name = volume_name[: -len(VOLUME_SUFFIX)]
        if cell_name in removed_container_names:
            evidence = f"cell={cell_name} {dead_evidence[cell_name]}"
            dead_volumes.append((volume_name, evidence))
        elif decisions.get(cell_name) == "alive":
            report.alive_left += 1
        else:
            # Fail-closed: the cell is gone or undecided, so the volume's name
            # is the only identity it carries -- never positive owner evidence.
            report.unknown_left += 1

    if dead_volumes and _remove(
        docker,
        ["volume", "rm", "-f"],
        [name for name, _ in dead_volumes],
        log,
        "session-db volume",
    ):
        for volume_name, evidence in dead_volumes:
            report.removed_volumes.append((volume_name, evidence))
            log.info(
                "orphan sweep remove kind=%s name=%s %s",
                "volume",
                volume_name,
                evidence,
            )


def sweep_orphans(
    runs_root: Path,
    *,
    run_identity: str | None = None,
    logger: logging.Logger | None = None,
) -> SweepReport:
    """Remove dead runs' bench artifacts; never raise, never guess.

    ``run_identity`` is the sweep's own 12-hex run-instance token: any
    candidate container ending with ``-<run_identity>`` is this run's and is
    never a target. Every path out of this function leaves a summary log line.
    """
    log = logger if logger is not None else logging.getLogger(__name__)
    report = SweepReport()
    try:
        _sweep(Path(runs_root), run_identity, log, report)
    except Exception as exc:  # the sweep must never stop a run from starting
        log.exception("orphan sweep failed; leaving every artifact untouched")
        report.error = f"{type(exc).__name__}: {exc}"
    log.info(
        "orphan sweep summary removed_containers=%d removed_volumes=%d "
        "alive_left=%d unknown_left=%d error=%s",
        len(report.removed_containers),
        len(report.removed_volumes),
        report.alive_left,
        report.unknown_left,
        report.error,
    )
    return report

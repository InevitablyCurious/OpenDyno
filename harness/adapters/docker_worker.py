"""Docker worker isolation primitives for benchmark cells."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import base64
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from harness.adapters.harness_factory import docker_cell_spec
from harness.container_images import BOX_IMAGE, harness_image_name
from harness.egress import (
    EGRESS_INGRESS_CELL_HOST_ENV,
    EGRESS_INGRESS_PORT_ENV,
    EGRESS_NETWORK,
    EGRESS_TOOLS_UPSTREAM_ENV,
    EGRESS_TOOLS_UPSTREAM_HEADER_ENV,
    EGRESS_TOOLS_UPSTREAM_KEY_ENV,
    EGRESS_UPSTREAMS_ENV,
    TOOLS_UPSTREAM_ENV,
    ModelRoute,
    routes_json,
)
from harness.harness_versions import HERMES_VERSION, OPENCODE_VERSION
from harness.serve_transport import is_service_refusal
from harness.setup_image import SETUP_STAGE_DIR


# Proven-harness default: the runner resolves the real image per
# harness/version/setup; setup images come later (harness/container_images.py).
WORKER_IMAGE = harness_image_name("opencode", OPENCODE_VERSION)

# ── CELL RESOURCE BOUNDS ────────────────────────────────────────────────────
#
# The cell had strong SECURITY isolation (cap-drop ALL, read-only root,
# no-new-privileges, non-root uid) and NO resource bounds whatsoever. Measured
# on a real cell (2026-08-24): 27 zombie processes accumulated in 49 minutes
# because PID 1 was `sleep infinity`, which never reaps an orphan.
#
# These bounds exist for MEASUREMENT INTEGRITY, not just tidiness. Docker's VM
# is shared: an unbounded worker that runs away does not merely fail its own
# cell — it can starve the co-resident spend-proxy Postgres and the model
# proxies, and corrupt the run around it. Bounding the cell keeps the blast
# radius inside the cell, where a failure is recorded honestly instead of
# silently damaging its neighbours.
#
# Sized against observation, not taste: the cell peaked at ~30 processes, so
# 512 PIDs is ~17x headroom and only a genuine runaway reaches it.
WORKER_PIDS_LIMIT = int(os.environ.get("BENCH_WORKER_PIDS_LIMIT", "512"))
WORKER_MEMORY = os.environ.get("BENCH_WORKER_MEMORY", "4g")
WORKER_CPUS = os.environ.get("BENCH_WORKER_CPUS", "8")
WORKER_NETWORK = "bench-net"

# Loop-kill marker exchange: the egress sidecar (a SEPARATE container) writes
# marker files here when it observes a loop-kill trip on the wire; the host
# harness reads them from the run_dir. Bind-mounted into the sidecar only
# (writable despite --read-only: the mount is not part of the container root).
LOOP_KILL_MARKER_DIRNAME = "loop-kill-markers"

# Asks the worker's model for one token and prints the HTTP status, or 0 when
# nothing answered. A model that is still loading can take a minute.
_MODEL_ANSWERS_TIMEOUT_S = 120
_MODEL_ANSWERS_JS = """
const c = JSON.parse(require("fs").readFileSync(process.env.OPENCODE_CONFIG, "utf8"));
const [provider, ...model] = c.model.split("/");
const o = c.providers[provider].settings;
const key = String(o.apiKey ?? "").replace(/^\\{env:(.+)\\}$/, (_, name) => process.env[name] ?? "");
fetch(`${o.baseURL}/chat/completions`, {
  method: "POST",
  headers: { "content-type": "application/json", authorization: `Bearer ${key}` },
  body: JSON.stringify({ model: model.join("/"), max_tokens: 1, messages: [{ role: "user", content: "Say ok" }] }),
  signal: AbortSignal.timeout(%d),
}).then((r) => console.log(r.status), () => console.log(0));
""" % (_MODEL_ANSWERS_TIMEOUT_S * 1000)

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImageFingerprint:
    """Auditable identity of the Docker worker image used by a run."""

    image_id: str
    created: str

    def to_dict(self) -> dict[str, str]:
        return {"image_id": self.image_id, "created": self.created}


def _ingress_cell_alias(container_name: str) -> str:
    """Short (<=63-char) DNS-resolvable alias for the cell's :4096 ingress forward.

    Docker's embedded DNS cannot resolve container NAMES longer than the 63-char
    DNS label limit (RFC 1035). A cloud run_label yields a 71-char container name,
    which the egress sidecar fails to resolve (ENOTFOUND), so its ingress forward
    to the cell's live-view serve returns 502 and the TUI/live view never connects.
    The cell keeps its full name for logs/reaper, but is also attached to the
    --internal network under this short deterministic alias, which the sidecar's
    BENCH_INGRESS_CELL_HOST resolves instead.
    """
    return "cell-" + hashlib.sha256(container_name.encode("utf-8")).hexdigest()[:12]


def docker_available() -> tuple[bool, str]:
    """Return Docker daemon availability and detail, never raising."""
    cmd = ["docker", "version", "--format", "{{.Server.Version}}"]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False, "docker CLI not found in PATH"
    except Exception as exc:  # noqa: BLE001 - contract requires never raising.
        return False, f"docker availability probe failed: {exc}"

    if completed.returncode != 0:
        detail = _result_detail(completed)
        return False, detail or "docker daemon unavailable"

    version = completed.stdout.strip()
    if not version:
        return False, "docker daemon reported empty version"
    return True, version


def worker_image_fingerprint(tag: str = WORKER_IMAGE) -> ImageFingerprint | None:
    """Return the local worker image identity, or None with an explicit log reason."""

    cmd = ["docker", "image", "inspect", tag, "--format", "{{.Id}}\n{{.Created}}"]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        _LOG.error(
            "docker_worker.image_fingerprint_failed tag=%s err=docker CLI not found in PATH",
            tag,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - provenance probe must not raise.
        _LOG.error("docker_worker.image_fingerprint_failed tag=%s err=%s", tag, exc)
        return None

    if completed.returncode != 0:
        detail = _result_detail(completed) or f"exit={completed.returncode}"
        _LOG.warning(
            "docker_worker.image_fingerprint_absent tag=%s detail=%s", tag, detail
        )
        return None

    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        _LOG.error(
            "docker_worker.image_fingerprint_invalid tag=%s stdout_lines=%s stderr=%s",
            tag,
            len(lines),
            (completed.stderr or "").strip(),
        )
        return None

    fingerprint = ImageFingerprint(image_id=lines[0], created=lines[1])
    _LOG.info(
        "docker_worker.image_fingerprint tag=%s image_id=%s created=%s",
        tag,
        fingerprint.image_id,
        fingerprint.created,
    )
    return fingerprint


def image_exists(tag: str = WORKER_IMAGE) -> bool:
    """Return true when the requested worker image tag exists locally."""

    return worker_image_fingerprint(tag) is not None


def ensure_network(name: str = WORKER_NETWORK, *, internal: bool = False) -> None:
    """Ensure the benchmark network exists (idempotent).

    ``internal=True`` creates the network with ``docker network create
    --internal``: zero internet route and no host gateway — the egress
    contract's worker-side network (see harness/egress.py).
    """
    inspect_cmd = ["docker", "network", "inspect", name]
    create_cmd = ["docker", "network", "create"]
    if internal:
        create_cmd.append("--internal")
    create_cmd.append(name)

    try:
        inspected = subprocess.run(
            inspect_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("docker CLI not found in PATH") from exc
    except Exception as exc:  # noqa: BLE001 - include full failure detail.
        raise RuntimeError(f"docker network inspect failed for {name}: {exc}") from exc

    if inspected.returncode == 0:
        return

    created = subprocess.run(
        create_cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode == 0:
        return

    detail = _result_detail(created).lower()
    if "already exists" in detail:
        return
    raise RuntimeError(
        f"docker network create failed for {name}: {_result_detail(created)}"
    )


@dataclass
class DockerCellConfig:
    worktree: Path
    variant: str
    container_name: str
    image: str = WORKER_IMAGE
    network: str = WORKER_NETWORK
    # When set, the worker runs on the --internal egress network and reaches
    # model/MCP/hub only via the sidecar container of this name. Empty (default)
    # keeps the legacy bridge-network path with direct host.docker.internal reach.
    egress_host: str = ""
    # Where the run's models live, each address with its key. They go to the sidecar
    # and never into the worker's container.
    routes: tuple[ModelRoute, ...] = ()
    # The server a setup's tools need outside: its origin as the sidecar sees it, and
    # the address the tools find in their environment (UPSTREAM). Both or neither.
    tools_upstream: str = ""
    tools_url: str = ""
    # The tools upstream's key and auth-header form (template with `{key}`).
    # Host/sidecar only; never in the worker container.
    tools_upstream_key: str = field(default="", repr=False)
    tools_upstream_header: str = field(default="", repr=False)
    # The run's own name, handed to the tools as env `OPENDYNO_RUN`.
    opendyno_run: str = ""
    # Whether the image carries a setup (harness/setup_image.py) that has to be put
    # in the harness's own place before it starts.
    has_setup: bool = False
    home_dir: str = "/home/worker"
    output_token_max: int | None = None
    worker_logs_dir: Path | None = None
    session_db_host_path: Path | None = None
    # Live-view topology: persistent `opencode serve` ports. Fixed host:8719 ->
    # container:4096 (opencode serve default). Wired from RunConfig by the harness.
    # Publisher depends on the path: the cell publishes it directly in the legacy
    # (non-egress) path; in egress mode the SIDECAR publishes it (WO-25) because
    # the cell is on the --internal network where -p is silently dropped.
    serve_host_port: int = 8719
    serve_container_port: int = 4096
    # The harness this cell runs. "opencode" puts the setup in OPENCODE_CONFIG_DIR
    # and launches `opencode serve`; "pi" stages the Pi agent dir (setup, settings,
    # models, extension) and launches `pi --mode rpc` (no HTTP serve).
    harness: str = "opencode"
    # Pi run inputs (unused by opencode): the lead's `provider/model`, the
    # `models.json` text built host-side from the run's model cards (sidecar base
    # URL + placeholder key — the key lives in the sidecar) and the setup agents'
    # models (patched into their agent files so each helper runs on its own model).
    model: str = ""
    pi_models_json: str = ""
    pi_agent_models: tuple[tuple[str, str], ...] = ()
    # Hermes run inputs (unused by opencode/pi), set by the factory's
    # `_enrich_hermes_cell`: the generated config.yaml text, the helpers model,
    # the loopback push port and Hermes's concurrent-helper cap.
    hermes_config_yaml: str = ""
    hermes_helpers_model: str = ""
    hermes_push_port: int = 4547
    hermes_max_concurrent_children: int = 10
    # The Hermes version the cell's image runs, set by the factory's
    # `_enrich_hermes_cell`. Restoring a saved HERMES_HOME (and re-pointing its
    # frozen route) is only proven on :data:`HERMES_VERSION`; the launch
    # refuses any other version instead of mis-binding a 1.1.2-only format.
    hermes_version: str | None = None
    # Host directory to copy into the cell's HERMES_HOME when the cell starts
    # (a resumed cell restoring a saved home at the same path); None for a fresh
    # cell.
    hermes_restore_home: Path | None = None
    # Conformance-only: host directories bind-mounted at the SAME absolute path
    # inside the cell (so a host temp-root file marker is shared across the
    # container boundary). Empty for every production cell.
    same_path_mounts: tuple[Path, ...] = ()


#: Where the supervised shell notes the jobs it let go on, one file named after the
#: session of each (its default for BENCH_DETACHED_DIR).
DETACHED_JOBS_DIR = "/tmp/opendyno-detached"


def detached_jobs(listing: str) -> list[tuple[int, int, str]]:
    """The processes of the noted sessions, from `session <id>` and `ps` lines."""
    sessions: set[str] = set()
    found: list[tuple[int, int, str]] = []
    for line in listing.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 2 and parts[0] == "session":
            sessions.add(parts[1])
        elif len(parts) == 5 and parts[2] in sessions and parts[3][:1] != "Z":
            found.append((int(parts[0]), int(parts[1]), parts[4]))
    return found


#: Process comm names that are cell infrastructure, never a helper leftover.
_INFRA_COMMS = frozenset({"docker-init", "tini", "init", "worker"})
#: Command-line fragments that identify the box's own helpers: the egress
#: sidecar, the opencode supervised-shell wrapper and its out-of-process
#: watchdog (`node -e <WATCHDOG_SRC>`), the loop-kill scanner, and Hermes's
#: on-demand driver (`node /opt/bench/hermes-driver.mjs`) plus the gateway
#: child it spawns (`hermes gateway run`, which execs `hermes_main.py gateway
#: run`). Both are the run's live transport, never a helper leftover.
_INFRA_ARG_MARKERS = (
    "egress-sidecar.js",
    "supervised-shell.js",
    "loop-kill-scanner.cjs",
    "process.kill(-pgid",
    "const [pgid, wrapper]",
    "hermes-driver.mjs",
    "hermes_main.py",
    "hermes gateway",
)
#: The container entry command (`sleep infinity`): a child of PID 1 like an
#: orphan, but the thing keeping the cell alive — never a leftover.
_SLEEP_INFINITY_RE = re.compile(r"^sleep\s+(?:infinity|inf)$")
#: The harness process (`pi`): comm is `pi`, or its argv names the pi CLI
#: (`pi --mode ...`, `node /usr/local/bin/pi ...`) even if it runs as `node`.
_PI_PROCESS_RE = re.compile(r"(?:^|[\s/])pi(?:\s+--mode\b|\s*$)")
#: A Pi helper's mode flag: the lead runs `pi --mode rpc`; helpers run
#: `pi --mode json -p --no-session`.
_PI_JSON_MODE_RE = re.compile(r"(?<![\w-])--mode\s+json\b")


def _is_pi_helper_process(args: str) -> bool:
    """True when a `ps` row is a Pi helper (`pi --mode json -p --no-session`).

    The lead `pi --mode rpc` is cell infrastructure; helpers are spawned as its
    children in json mode and are leftover candidates (a helper may have left a
    background program running).
    """
    if not _PI_JSON_MODE_RE.search(args):
        return False
    return bool(_PI_PROCESS_RE.search(args)) or "pi-coding-agent" in args


def _is_infrastructure_process(comm: str, args: str) -> bool:
    """True when a `ps` row is cell infrastructure, never a helper leftover."""
    name = comm.strip()
    if name in _INFRA_COMMS:
        return True
    if _SLEEP_INFINITY_RE.match(args.strip()):
        return True
    if _is_pi_helper_process(args):
        return False
    if "pi-coding-agent" in args:
        return True
    if _PI_PROCESS_RE.search(args):
        return True
    return any(marker in args for marker in _INFRA_ARG_MARKERS)


def filter_background_processes(
    ps_output: str,
    *,
    excluded_pids: Iterable[int] = (),
) -> list[tuple[int, int, str]]:
    """Select leftover background processes from a container `ps` table.

    Pure — no docker and no signalling — so it is testable on a synthetic
    `ps` output. Input is `ps -ww -eo pid,ppid,comm,args` text, optionally
    preceded by a ``BENCH_PS_SELF=<pid>`` marker naming the listing shell; the
    listing shell and its `ps` child are excluded.

    A row is excluded when it is cell infrastructure, in ``excluded_pids``
    (the tracked serve tree), the listing shell or its `ps` child, or when ANY
    of its ancestors in the same table is infrastructure or in
    ``excluded_pids``. It does NOT have to be an orphan (`ppid == 1`): a
    helper's background program whose parent is still alive (a live
    ``pi --mode json`` helper or a shell below it) is found. The ancestry walk
    stops at PID 1 (the reaper, so an orphan's own root stays a candidate) and
    at a Pi helper (``pi --mode json``, or a pi process below another pi
    process — Pi 1.12.0 rewrites ``process.title`` so a helper's row reads
    ``pi pi`` like the lead), which is a candidate root in its own right — the
    lead ``pi --mode rpc`` above it is infrastructure, but the helper and
    everything it spawned are leftovers, while the lead's non-helper descendants
    stay excluded.
    """
    excluded = {int(pid) for pid in excluded_pids}
    self_pid: int | None = None
    lines = ps_output.splitlines()
    for raw in lines:
        line = raw.strip()
        if line.startswith("BENCH_PS_SELF="):
            value = line.split("=", 1)[1].strip()
            if value.isdigit():
                self_pid = int(value)
            break
    rows: dict[int, tuple[int, str, str]] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("BENCH_PS_SELF="):
            continue
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid = int(parts[0])
        ppid = int(parts[1])
        comm = parts[2]
        args = parts[3] if len(parts) > 3 else comm
        rows[pid] = (ppid, comm, args)

    def _is_pi_row(comm: str, args: str) -> bool:
        return (
            comm.strip() == "pi"
            or bool(_PI_PROCESS_RE.search(args))
            or "pi-coding-agent" in args
        )

    def _has_pi_ancestor(pid: int) -> bool:
        seen = {pid}
        ppid = rows[pid][0]
        while ppid > 1 and ppid not in seen:
            seen.add(ppid)
            row = rows.get(ppid)
            if row is None:
                return False
            if _is_pi_row(row[1], row[2]):
                return True
            ppid = row[0]
        return False

    # A `pi --mode json` helper identifies itself by argv, but Pi 1.12.0 sets
    # process.title=APP_NAME, so a live helper's `ps` row looks like the lead
    # (`pi pi`). A pi process below another pi process is therefore a helper
    # too, and its subtree is a candidate.
    helper_pids = {
        pid
        for pid, (_ppid, comm, args) in rows.items()
        if _is_pi_helper_process(args)
        or (_is_pi_row(comm, args) and _has_pi_ancestor(pid))
    }

    def _excluded_by_ancestry(pid: int) -> bool:
        seen = {pid}
        ppid = rows[pid][0]
        while ppid > 1 and ppid not in seen:
            seen.add(ppid)
            row = rows.get(ppid)
            if row is None:
                break
            ancestor_ppid, ancestor_comm, ancestor_args = row
            if ppid in helper_pids:
                # A helper is a candidate root: the lead above it must not
                # exempt the helper or anything the helper spawned.
                return False
            if ppid in excluded or _is_infrastructure_process(
                ancestor_comm, ancestor_args
            ):
                return True
            ppid = ancestor_ppid
        return False

    found: list[tuple[int, int, str]] = []
    for pid, (ppid, comm, args) in rows.items():
        if pid <= 1:
            continue
        if self_pid is not None and (pid == self_pid or ppid == self_pid):
            continue
        if pid in excluded:
            continue
        is_helper = pid in helper_pids
        if not is_helper and _is_infrastructure_process(comm, args):
            continue
        if not is_helper and _excluded_by_ancestry(pid):
            continue
        found.append((pid, ppid, comm))
    return found


class DockerCell:
    """Context-managed Docker cell lifecycle for isolated benchmark workers."""

    def __init__(
        self,
        config: DockerCellConfig,
        *,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.container_name = config.container_name
        self.container_id: str | None = None
        self.egress_container: str | None = (
            None  # sidecar name, set only when egress is enabled
        )
        self.serve_pid: int | None = (
            None  # container-side PID of the persistent opencode serve
        )
        # Every container-side PID of the serve tree (starter + child serve +
        # opencode-pty), so stop_serve kills the WHOLE tree by number, never by
        # process name. Seeded with serve_pid and refreshed by start_serve.
        self._serve_pids: set[int] = set()
        # Per-cell serve secret for OPENCODE_SERVER_PASSWORD (2.7.0 always
        # requires it; HTTP Basic user `opencode`). Lives only in the docker
        # CLI child env and at the probe header — never in argv or logs.
        self._serve_password: str | None = None
        self._progress_cb = progress

    def __enter__(self) -> DockerCell:
        mode = self.config.variant.strip().lower()
        if mode != "a":
            raise ValueError("DockerCellConfig.variant must be 'a'")

        worktree = Path(self.config.worktree).expanduser().resolve()
        worktree.mkdir(parents=True, exist_ok=True)
        if self.config.session_db_host_path is not None:
            self.config.session_db_host_path.mkdir(parents=True, exist_ok=True)

        if self.config.egress_host and not self.config.routes:
            raise ValueError("the cell got no route to a model")

        self._progress(f"PROGRESS docker-network ensure name={self.config.network}")
        ensure_network(self.config.network)
        self._progress(f"PROGRESS docker-network ready name={self.config.network}")

        if self.config.egress_host:
            # Egress contract (harness/egress.py): the worker cell will run on
            # the --internal network (zero internet route, no host gateway) and reach
            # model/MCP/hub ONLY through this sidecar, which is attached to BOTH the
            # internal network and the routable bench network.
            self._progress(f"PROGRESS egress-network ensure name={EGRESS_NETWORK}")
            ensure_network(EGRESS_NETWORK, internal=True)
            self._progress(f"PROGRESS egress-network ready name={EGRESS_NETWORK}")

            # Loop-kill marker dir: created in the run_dir (worktree parent) and
            # bind-mounted into the sidecar so it can write markers the host
            # harness reads. The mount stays writable under --read-only (only
            # the container root is read-only).
            loop_kill_marker_dir = worktree.parent / LOOP_KILL_MARKER_DIRNAME
            loop_kill_marker_dir.mkdir(parents=True, exist_ok=True)

            sidecar_cmd = _build_sidecar_argv(
                config=self.config, loop_kill_marker_dir=loop_kill_marker_dir
            )
            self._progress(
                f"PROGRESS egress-sidecar start name={self.config.egress_host} image={BOX_IMAGE}"
            )
            try:
                # Stale-name guard: the sidecar name is run-unique, so this
                # clears a leaked sidecar of THIS run's exact name (e.g. from a
                # crashed prior run kept alive by --restart unless-stopped,
                # holding the host serve port) and never a sibling's live
                # sidecar. Mirrors the worker cell's docker rm -f guard.
                subprocess.run(
                    ["docker", "rm", "-f", self.config.egress_host],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                env = {
                    **os.environ,
                    EGRESS_UPSTREAMS_ENV: routes_json(self.config.routes),
                }
                if self.config.tools_upstream_key:
                    env[EGRESS_TOOLS_UPSTREAM_KEY_ENV] = self.config.tools_upstream_key
                if self.config.tools_upstream_header:
                    env[EGRESS_TOOLS_UPSTREAM_HEADER_ENV] = (
                        self.config.tools_upstream_header
                    )
                started_sidecar = subprocess.run(
                    sidecar_cmd, env=env, capture_output=True, text=True, check=False
                )
            except FileNotFoundError as exc:
                raise RuntimeError("docker CLI not found in PATH") from exc
            except Exception as exc:  # noqa: BLE001 - include full failure detail.
                raise RuntimeError(
                    f"docker run failed to launch egress sidecar {self.config.egress_host}: {exc}"
                ) from exc

            if started_sidecar.returncode != 0:
                detail = _result_detail(started_sidecar)
                self._progress(
                    f"PROGRESS egress-sidecar fail name={self.config.egress_host} "
                    f"rc={started_sidecar.returncode} detail={detail}"
                )
                raise RuntimeError(
                    f"docker run failed name={self.config.egress_host} image={BOX_IMAGE} "
                    f"rc={started_sidecar.returncode} detail={detail}"
                )

            self.egress_container = self.config.egress_host
            self._progress(
                f"PROGRESS egress-sidecar ready name={self.config.egress_host} "
                f"networks={EGRESS_NETWORK},{self.config.network}"
            )

        uid = _host_uid()
        gid = _host_gid()
        if self.config.session_db_host_path is not None:
            self._ensure_session_db_volume(uid=uid, gid=gid)
        mount = f"{worktree}:/work"
        run_cmd = _build_run_argv(
            config=self.config,
            worktree=worktree,
            uid=uid,
            gid=gid,
            variant=mode,
        )

        run_env = os.environ.copy()
        # Per-cell serve password: 2.7.0 rejects every door without it (HTTP
        # Basic user `opencode`). The value rides the docker CLI child env only
        # (bare `-e OPENCODE_SERVER_PASSWORD` in argv), never argv or logs.
        password = self._ensure_serve_password()
        run_env["OPENCODE_SERVER_PASSWORD"] = password
        # Side file the control plane reads to reach this cell's serve
        # (control/runstate.mjs::cellServePassword): <cell run_dir>/serve-password,
        # plain text, mode 0600. The value is never logged and never published
        # on cell.start/live.jsonl.
        password_path = worktree.parent / "serve-password"
        try:
            password_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, (password + "\n").encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(password_path, 0o600)
        except OSError as exc:
            self._progress(
                f"PROGRESS serve-password write fail path={password_path} detail={exc}"
            )

        self._progress(
            "PROGRESS docker-run start "
            f"name={self.container_name} image={self.config.image} mount={mount} "
            f"variant={mode} uid_gid={uid}:{gid}"
        )

        try:
            started = subprocess.run(
                run_cmd,
                env=run_env,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("docker CLI not found in PATH") from exc
        except Exception as exc:  # noqa: BLE001 - include full failure detail.
            raise RuntimeError(
                f"docker run failed to launch container {self.container_name}: {exc}"
            ) from exc

        if started.returncode != 0:
            detail = _result_detail(started)
            self._progress(
                f"PROGRESS docker-run fail name={self.container_name} rc={started.returncode} detail={detail}"
            )
            raise RuntimeError(
                f"docker run failed name={self.container_name} image={self.config.image} "
                f"rc={started.returncode} detail={detail}"
            )

        container_id = started.stdout.strip()
        if not container_id:
            raise RuntimeError(
                f"docker run returned empty container id for name={self.container_name} image={self.config.image}"
            )

        self.container_id = container_id
        self._progress(
            "PROGRESS docker-run ready "
            f"name={self.container_name} container_id={container_id[:12]} image={self.config.image} variant={mode}"
        )
        return self

    def exec_argv(self, inner_argv: list[str]) -> list[str]:
        return ["docker", "exec", "-i", "-w", "/work", self.container_name, *inner_argv]

    def _ensure_serve_password(self) -> str:
        """Return the per-cell serve password, generating it on first use.

        2.7.0 requires OPENCODE_SERVER_PASSWORD on every door (HTTP Basic user
        `opencode`). __enter__ sets it in the docker run env; start_serve calls
        this too so a directly-started serve (tests) has the same semantics.
        The value is never logged and never appears in argv.
        """
        if self._serve_password is None:
            self._serve_password = secrets.token_urlsafe(24)
        return self._serve_password

    def serve_password(self) -> str:
        """The per-cell serve password (2.7.0 HTTP Basic, user `opencode`)."""
        return self._ensure_serve_password()

    def worker_state(self) -> dict[str, Any]:
        """Is the worker container still running, and if not, how did it exit.

        Asked only when the harness has lost contact with the worker's serve.
        A container that is gone entirely (inspect fails) is not running.
        """
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv
                ["docker", "inspect", "-f", "{{json .State}}", self.container_name],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            # Docker itself could not be asked: that is not evidence the worker
            # died, so report it running and let the normal wait continue.
            return {
                "running": True,
                "exit_code": None,
                "detail": f"inspect failed: {exc}",
            }
        if done.returncode != 0:
            return {
                "running": False,
                "exit_code": None,
                "detail": done.stderr.strip()[:200],
            }
        try:
            state = json.loads(done.stdout)
        except ValueError:
            return {
                "running": True,
                "exit_code": None,
                "detail": "unreadable inspect output",
            }
        return {
            "running": bool(state.get("Running")),
            "exit_code": state.get("ExitCode"),
            "detail": state.get("Status"),
        }

    def model_answers(self) -> bool:
        """Does the worker's model take a request right now? One token, sent the
        way the worker sends its own: from its container, with its own settings.

        An answer about the request itself (:func:`is_service_refusal`) still
        means the service is there. A worker that is gone answers True: waiting
        would not bring it back, and the drive finds and names a dead worker.
        """
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv
                self.exec_argv(["node", "-e", _MODEL_ANSWERS_JS]),
                capture_output=True,
                text=True,
                timeout=_MODEL_ANSWERS_TIMEOUT_S + 15,
                check=False,
            )
            status = int(done.stdout.strip() or 0) if done.returncode == 0 else 0
        except (OSError, ValueError, subprocess.SubprocessError):
            status = 0
        if status > 0:
            return not is_service_refusal(status)
        return not self.worker_state().get("running", True)

    def kill_worker_processes(self) -> None:
        """ABORT-path kill hook: a no-op that PRESERVES the serve tree.

        On the 2.7.0 serve-drive path there is no transient worker process to
        kill: the drive talks HTTP to the persistent serve from the host, and a
        stopped turn is interrupted/cancelled over the serve API before this
        hook runs. The only opencode processes inside the cell are the
        persistent serve tree (starter + child serve + opencode-pty), which
        must stay alive — the live view and the next attempt continue on it.
        Name-killing is gone because on 2.7.0 matching on the opencode name also
        catches and kills that tree. Teardown kills the tree by tracked PID
        (stop_serve).
        """
        if not self.container_name:
            return
        self._progress(f"PROGRESS worker-process-kill start name={self.container_name}")
        self._progress(
            f"PROGRESS worker-process-kill done name={self.container_name} "
            "detail=noop-serve-preserved"
        )

    def _read_hermes_setup(self) -> tuple[list[str], str, str]:
        """Read the setup's file list, ``skills/.usage.json`` and ``config.yaml``.

        The setup is baked into the image at ``SETUP_STAGE_DIR`` (not the tmpfs
        home); one ``docker exec`` returns them as JSON so the staging plan and
        the config merge are computed in Python before the shell script is
        generated.
        """
        done = subprocess.run(
            self.exec_argv(["node", "-e", _HERMES_SETUP_MANIFEST_JS]),
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            detail = _result_detail(done)
            self._progress(
                f"PROGRESS hermes-setup-read fail name={self.container_name} "
                f"rc={done.returncode} detail={detail}"
            )
            raise RuntimeError(
                f"could not read the Hermes setup from {SETUP_STAGE_DIR} "
                f"name={self.container_name} rc={done.returncode} detail={detail}"
            )
        try:
            data = json.loads(done.stdout or "{}")
        except ValueError as exc:
            raise RuntimeError(
                f"could not parse the Hermes setup manifest "
                f"name={self.container_name}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise TypeError(
                f"could not parse the Hermes setup manifest "
                f"name={self.container_name}: not an object"
            )
        raw_files = data.get("files")
        files = (
            [str(path) for path in raw_files if isinstance(path, str)]
            if isinstance(raw_files, list)
            else []
        )
        usage = data.get("usage")
        config = data.get("config")
        return (
            files,
            usage if isinstance(usage, str) else "",
            config if isinstance(config, str) else "",
        )

    def start_serve(self) -> None:
        """Start the persistent live-view `opencode serve` inside the container.

        Launches a backgrounded `opencode serve` (nohup, inside the container) and
        records its container-side PID. Survives the per-attempt `docker exec opencode
        run` subprocess AND the per-attempt process-group SIGKILL: the serve is a
        sibling `docker exec` (its own PID/group), not a descendant of the killed
        `docker exec` PID. Reachability timeout is non-fatal by design.
        """
        if self.serve_pid is not None:
            self._progress(
                f"PROGRESS serve start skip reason=already pid={self.serve_pid}"
            )
            return

        host_port = int(self.config.serve_host_port)
        container_port = int(self.config.serve_container_port)
        spec = docker_cell_spec(self.config.harness)
        if spec.launch == "pi":
            # A Pi cell has no `opencode serve`: the script stages the Pi agent
            # dir and launches `pi --mode rpc` (no HTTP door to probe).
            script = _pi_serve_launch(self.config)
        elif spec.launch == "hermes":
            # A Hermes cell stages its isolated HERMES_HOME here; the drive's
            # on-demand `node /opt/bench/hermes-driver.mjs` spawns the gateway
            # itself, so there is no persistent serve to track.
            if self.config.has_setup:
                setup_files, usage_json, person_config_yaml = self._read_hermes_setup()
                script = _hermes_serve_launch(
                    self.config,
                    setup_files=setup_files,
                    usage_json=usage_json,
                    person_config_yaml=person_config_yaml,
                )
            else:
                script = _hermes_serve_launch(self.config)
        else:
            # Lazy password for a directly-started serve; normally __enter__ already
            # set OPENCODE_SERVER_PASSWORD in the container env, which this docker
            # exec inherits. The literal never appears in the command or argv.
            self._ensure_serve_password()
            script = _serve_launch_script(
                container_port, has_setup=self.config.has_setup
            )
        try:
            started = subprocess.run(
                self.exec_argv(["sh", "-c", script]),
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            self._progress(
                f"PROGRESS serve start fail name={self.container_name} reason=docker_cli_missing"
            )
            raise RuntimeError("docker CLI not found in PATH") from None
        except Exception as exc:  # noqa: BLE001 - surface full failure detail.
            self._progress(
                f"PROGRESS serve start fail name={self.container_name} reason=exception detail={exc}"
            )
            raise RuntimeError(
                f"docker exec serve-start failed for name={self.container_name}: {exc}"
            ) from exc

        serve_pid_raw = (started.stdout or "").strip()
        if started.returncode != 0 or not serve_pid_raw.isdigit():
            self._progress(
                f"PROGRESS serve start fail name={self.container_name} rc={started.returncode} "
                f"detail={_result_detail(started)}"
            )
            raise RuntimeError(
                f"docker exec serve-start failed name={self.container_name} "
                f"rc={started.returncode} detail={_result_detail(started)}"
            )

        if spec.launch == "hermes":
            # No persistent serve: the drive spawns the gateway on demand
            # (`docker exec -i node /opt/bench/hermes-driver.mjs`) and the
            # staging script only echoed its success marker. Track nothing, so
            # stop_serve stays a no-op (no kill -9 0) and no HTTP wait runs.
            self.serve_pid = None
            self._serve_pids = set()
            self._progress(
                f"PROGRESS serve start reach=hermes-on-demand host=127.0.0.1 "
                f"host_port={host_port} container_port={container_port} "
                "status=staged"
            )
            return

        self.serve_pid = int(serve_pid_raw)
        # Track the WHOLE serve tree (starter + child serve + opencode-pty),
        # not just the starter: on 2.7.0 the `opencode` command is a starter
        # whose child serves, and killing only the starter leaves the child
        # holding the port and the pty alive. One docker exec walks the
        # starter's descendants so teardown can kill every PID by number.
        self._serve_pids = self._discover_serve_pids([self.serve_pid])
        self._serve_pids.add(self.serve_pid)

        if spec.serve_transport == "stdio":
            # Pi speaks RPC over stdio, not HTTP: the lead the drive transport
            # spawns is started on demand (`docker exec -i`), so there is no
            # host port to wait on.
            self._progress(
                f"PROGRESS serve start reach=pi-rpc host=127.0.0.1 "
                f"host_port={host_port} container_port={container_port} "
                f"pid={self.serve_pid} "
                f"pids={','.join(str(p) for p in sorted(self._serve_pids))}"
            )
            return

        # Reachability wait on the host-published port. Timeout is NON-FATAL: the
        # harness surfaces it later; we never raise on unreachable.
        # 120s (not 30s): a cell's first serve request can trigger opencode to
        # attempt a background install of the provider's npm SDK (@ai-sdk/
        # openai-compatible, absent from the image and unreachable with no
        # internet), which blocks the serve for ~70s before it fails. 30s was too
        # short, so the harness fell back to the deadlock-prone stdout drive.
        deadline = time.monotonic() + 120.0
        reach = "unreachable"
        while time.monotonic() < deadline:
            reach = self._serve_reachable(host_port)
            if reach == "ok":
                break
            time.sleep(0.5)
        reach_label = {"ok": "ok", "html": "html-old-door"}.get(reach, "unreachable")
        self._progress(
            f"PROGRESS serve start reach={reach_label} host=127.0.0.1 "
            f"host_port={host_port} container_port={container_port} "
            f"pid={self.serve_pid} "
            f"pids={','.join(str(p) for p in sorted(self._serve_pids))}"
        )

    @staticmethod
    def _serve_tree_walk(roots: list[int]) -> str:
        """Shell snippet setting $all to `roots` plus their recursive descendants.

        Walks with `pgrep -P` inside the container, so the 2.7.0 starter, its
        child serve and the opencode-pty daemon are collected without matching
        process names.
        """
        seeds = " ".join(str(int(pid)) for pid in roots)
        return (
            f'seeds="{seeds}"; '
            'all="$seeds"; '
            'front="$seeds"; '
            'while [ -n "$front" ]; do '
            'next=""; '
            "for p in $front; do "
            'for k in $(pgrep -P "$p" 2>/dev/null || true); do '
            'case " $all " in *" $k "*) ;; *) all="$all $k"; next="$next $k";; esac; '
            "done; "
            "done; "
            'front="$next"; '
            "done"
        )

    def _discover_serve_pids(self, roots: list[int]) -> set[int]:
        """Container-side PIDs of `roots` and their recursive descendants."""
        try:
            walked = subprocess.run(
                self.exec_argv(
                    ["sh", "-lc", f'{self._serve_tree_walk(roots)}; echo "$all"']
                ),
                capture_output=True,
                text=True,
                check=False,
            )
        except Exception:  # noqa: BLE001 - PID discovery must never raise.
            return set()
        if walked.returncode != 0:
            return set()
        return {int(tok) for tok in (walked.stdout or "").split() if tok.isdigit()}

    def _serve_reachable(self, host_port: int) -> str:
        """Probe the 2.7.0 serve API door; returns "ok" | "html" | "unreachable".

        GET /api/session with HTTP Basic (user `opencode`, the per-cell
        password). 2.7.0 answers the pre-`/api` doors with an HTML web page, so
        status alone is not enough: "ok" requires 200
        AND a JSON content-type; a non-JSON 200 is "html" (NOT reachable).
        Any HTTPError (including 401), URLError or OSError is "unreachable".
        """
        url = f"http://127.0.0.1:{host_port}/api/session"
        token = base64.b64encode(
            f"opencode:{self._serve_password or ''}".encode()
        ).decode("ascii")
        request = urllib.request.Request(
            url, headers={"Authorization": f"Basic {token}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=3.0) as resp:
                content_type = (resp.headers.get("content-type") or "").lower()
                if resp.status == 200 and "application/json" in content_type:
                    return "ok"
                if resp.status == 200:
                    return "html"
                return "unreachable"
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            return "unreachable"

    def stop_serve(self) -> None:
        """Kill the WHOLE persistent serve tree inside the container by PID.

        Tracked PIDs (`self._serve_pids` plus `self.serve_pid`) are the seeds;
        one docker exec re-walks their descendants (a late-spawned child such as
        opencode-pty joins the tree after start_serve) and `kill -9`s every PID
        by number — never by process name. Never raises; teardown must remain
        clean.
        """
        seeds = set(self._serve_pids)
        if self.serve_pid is not None:
            seeds.add(int(self.serve_pid))
        if not seeds:
            return
        try:
            walk = self._serve_tree_walk(sorted(seeds))
            stop_script = (
                f"{walk}; "
                'for p in $all; do kill -9 "$p" 2>/dev/null || true; done; '
                'echo "$all"'
            )
            subprocess.run(
                self.exec_argv(["sh", "-lc", stop_script]),
                capture_output=True,
                text=True,
                check=False,
            )
            self._progress(
                f"PROGRESS serve stop ok name={self.container_name} "
                f"pid={self.serve_pid} "
                f"pids={','.join(str(p) for p in sorted(seeds))}"
            )
        except Exception as exc:  # noqa: BLE001 - stop_serve must never raise.
            self._progress(
                f"PROGRESS serve stop fail name={self.container_name} "
                f"pid={self.serve_pid} detail={exc}"
            )
        finally:
            self.serve_pid = None
            self._serve_pids = set()

    def _serve_tree_pids(self) -> set[int]:
        """Tracked container-side serve tree PIDs (seeds + serve_pid)."""
        pids = set(self._serve_pids)
        if self.serve_pid is not None:
            pids.add(int(self.serve_pid))
        return pids

    def list_background_processes(self) -> list[tuple[int, int, str]] | None:
        """Container-side leftover background processes as ``(pid, ppid, comm)``.

        Runs `ps` INSIDE the container through `exec_argv` (never a host scan:
        container PIDs mean nothing on the host). The table is filtered by
        :func:`filter_background_processes` — tracked serve tree PIDs, the
        harness (`pi`) lead, the sidecar, the supervised-shell/worker, the
        container init and entry command, and the listing shell are excluded,
        along with anything descended from them; a Pi helper
        (`pi --mode json`) and anything it spawned — including a program whose
        parent is still alive — are leftovers. Returns ``None`` when the
        process table could not be read, so a failed read is never mistaken
        for "clean".
        """
        try:
            done = subprocess.run(
                self.exec_argv(
                    [
                        "sh",
                        "-lc",
                        'echo "BENCH_PS_SELF=$$"; ps -ww -eo pid,ppid,comm,args',
                    ]
                ),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception:  # noqa: BLE001 - listing must never abort a grade.
            return None
        if done.returncode != 0:
            return None
        return filter_background_processes(
            done.stdout or "",
            excluded_pids=self._serve_tree_pids(),
        )

    def list_detached_jobs(self) -> list[tuple[int, int, str]] | None:
        """What is left of the jobs the agent started with `nohup`: ``(pid, ppid, comm)``.

        opencode doesn't know them: the shell that let them go on noted the session of
        each (images/sidecar/supervised-shell.js), and everything still in one of those
        sessions is listed. Read INSIDE the container, like
        :meth:`list_background_processes`, and ``None`` when it couldn't be.
        """
        try:
            done = subprocess.run(
                self.exec_argv(
                    [
                        "sh",
                        "-c",
                        f'[ -d "{DETACHED_JOBS_DIR}" ] || exit 0; '
                        f'ls "{DETACHED_JOBS_DIR}" | sed "s/^/session /"; '
                        "ps -ww -eo pid=,ppid=,sid=,stat=,comm=",
                    ]
                ),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception:  # noqa: BLE001 - listing must never abort a grade.
            return None
        if done.returncode != 0:
            return None
        return detached_jobs(done.stdout or "")

    def kill_shell(self, pid: int) -> None:
        """Kill one background shell job's PID tree inside the container by number.

        Walks the pid's descendants with `pgrep -P` and `kill -9`s each PID by
        number — never by process name. Refuses PID 1, the serve tree (tracked
        serve PIDs or serve_pid), and any target whose in-container `comm`/args
        identify cell infrastructure (the container's entry command, init, the
        harness/lead `pi --mode rpc`, the sidecar, the supervised shell): a
        wrong PID must never take down the cell, its entry command or the
        harness. An unidentifiable target is refused rather than killed blind.
        Never raises.
        """
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return
        serve_tree = self._serve_tree_pids()
        if pid in serve_tree:
            return
        try:
            probe = subprocess.run(
                self.exec_argv(["ps", "-ww", "-o", "comm=,args=", "-p", str(int(pid))]),
                capture_output=True,
                text=True,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - kill_shell must never raise.
            self._progress(
                f"PROGRESS shell kill refuse name={self.container_name} pid={pid} "
                f"reason=probe_failed detail={exc}"
            )
            return
        rows = [
            line.strip() for line in (probe.stdout or "").splitlines() if line.strip()
        ]
        if probe.returncode != 0 or not rows:
            self._progress(
                f"PROGRESS shell kill refuse name={self.container_name} pid={pid} "
                "reason=not_found"
            )
            return
        parts = rows[0].split(None, 1)
        target_comm = parts[0] if parts else ""
        target_args = parts[1].strip() if len(parts) > 1 else target_comm
        if _is_infrastructure_process(target_comm, target_args):
            self._progress(
                f"PROGRESS shell kill refuse name={self.container_name} pid={pid} "
                f"reason=infrastructure comm={target_comm}"
            )
            return
        try:
            walk = self._serve_tree_walk([pid])
            stop_script = (
                f"{walk}; "
                'for p in $all; do kill -9 "$p" 2>/dev/null || true; done; '
                'echo "$all"'
            )
            done = subprocess.run(
                self.exec_argv(["sh", "-lc", stop_script]),
                capture_output=True,
                text=True,
                check=False,
            )
            self._progress(
                f"PROGRESS shell kill ok name={self.container_name} pid={pid} "
                f"pids={','.join((done.stdout or '').split())}"
            )
        except Exception as exc:  # noqa: BLE001 - kill_shell must never raise.
            self._progress(
                f"PROGRESS shell kill fail name={self.container_name} "
                f"pid={pid} detail={exc}"
            )

    def session_db_volume_name(self) -> str:
        """Name of the per-cell named volume backing the opencode session DB."""
        return f"{self.container_name}-session-db"

    def _ensure_session_db_volume(self, *, uid: int, gid: int) -> None:
        """Create the session-DB volume and hand it to the worker uid.

        WO-DBVOL-1: a FRESH named volume is created root:root 0755, but the
        worker runs under ``--user <uid>:<gid>``, so opencode's first write
        fails EACCES (verified empirically: ``touch`` -> Permission denied on a
        default volume, ``WRITE OK`` after this chown). The chown runs in a
        throwaway root container because the worker container itself is
        ``--user`` + ``cap-drop ALL`` and cannot chown its own mount.

        A stale volume from a prior cell of the same name is removed first: a
        session DB must never inherit another cell's transcript.
        """
        volume = self.session_db_volume_name()
        subprocess.run(
            ["docker", "volume", "rm", "-f", volume],
            capture_output=True,
            text=True,
            check=False,
        )
        created = subprocess.run(
            ["docker", "volume", "create", volume],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            raise RuntimeError(
                f"docker volume create failed name={volume} "
                f"rc={created.returncode} detail={_result_detail(created)}"
            )
        chowned = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                # --user 0:0 is REQUIRED and must not be dropped: the worker
                # image bakes `USER worker` (uid 1000), and a non-root user
                # cannot chown the volume root — verified: "chown: changing
                # ownership of '/vol': Operation not permitted", after which
                # opencode cannot create its DB and the cell dies at startup.
                "--user",
                "0:0",
                "-v",
                f"{volume}:/vol",
                self.config.image,
                "sh",
                "-lc",
                f"chown {uid}:{gid} /vol && chmod 0700 /vol",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if chowned.returncode != 0:
            raise RuntimeError(
                f"session-db volume chown failed name={volume} "
                f"rc={chowned.returncode} detail={_result_detail(chowned)}"
            )
        self._progress(
            f"PROGRESS session-db-volume ready name={volume} owner={uid}:{gid} "
            "backing=docker-volume reason=sqlite-safe-fs"
        )

    def _remove_session_db_volume(self) -> None:
        """Drop the per-cell volume AFTER its contents have been exported."""
        volume = self.session_db_volume_name()
        removed = subprocess.run(
            ["docker", "volume", "rm", "-f", volume],
            capture_output=True,
            text=True,
            check=False,
        )
        status = "ok" if removed.returncode == 0 else "failed"
        self._progress(f"PROGRESS session-db-volume rm name={volume} status={status}")

    def _export_session_db_pre_teardown(self) -> None:
        """Copy the session DB out of its volume to the published host path.

        WO-DBVOL-1: the DB now LIVES in a Docker volume (SQLite-safe ext4), so
        it must be exported before the container is removed. Everything
        downstream — extraction (via the exported ``session_db_path``),
        forensics, the dashboard — keeps reading the same host path as before.

        Ordering matters: ``teardown`` calls ``stop_serve`` FIRST, so opencode
        is dead before this copy and the DB is quiescent. The WAL and SHM
        sidecars are copied with it — omitting the WAL would silently drop the
        most recent turns, which is precisely the kind of quiet data loss this
        work exists to eliminate.

        Never raises: teardown must stay clean. A failed export is reported
        loudly and leaves the integrity check (run by the caller) to void the
        cell rather than letting a missing DB read as an empty one.
        """
        if docker_cell_spec(self.config.harness).session_export != "database":
            # A non-opencode cell has no opencode session DB; its own session
            # record is exported by _export_pi_session_pre_teardown instead.
            return
        if self.config.session_db_host_path is None:
            return
        destination = Path(self.config.session_db_host_path).expanduser().resolve()
        try:
            destination.mkdir(parents=True, exist_ok=True)
            copied = subprocess.run(
                [
                    "docker",
                    "cp",
                    f"{self.container_name}:{self.config.home_dir}/.local/share/opencode/.",
                    str(destination),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._progress(
                f"PROGRESS session-db-export status=failed path={destination} "
                f"reason=exception detail={exc}"
            )
            return

        if copied.returncode != 0:
            self._progress(
                f"PROGRESS session-db-export status=failed path={destination} "
                f"rc={copied.returncode} detail={_result_detail(copied)}"
            )
            return

        db_path = destination / "opencode.db"
        size = db_path.stat().st_size if db_path.is_file() else 0
        self._progress(
            f"PROGRESS session-db-export status=ok path={destination} db_bytes={size}"
        )

    def pi_session_host_dir(self) -> Path:
        """Where a Pi cell's session JSONL tree is exported (sibling of session-db)."""
        if self.config.session_db_host_path is not None:
            return (
                Path(self.config.session_db_host_path).expanduser().resolve().parent
                / "pi-session"
            )
        return Path(self.config.worktree).expanduser().resolve().parent / "pi-session"

    def _export_pi_session_pre_teardown(self) -> None:
        """Copy Pi's session JSONL tree out of the cell before it is removed.

        ``derive_cost_from_pi`` reads the exported tree at ``<cell>/pi-session/``.
        The lead's sessions live under ``$PI_CODING_AGENT_DIR/sessions`` on the
        cell's tmpfs home, which ``docker cp`` cannot read (it reads the image
        rootfs, not tmpfs mounts), so the tree is streamed out through
        ``docker exec tar`` and unpacked host-side. Never raises: teardown must
        stay clean.
        """
        if docker_cell_spec(self.config.harness).session_export != "jsonl":
            return
        agent_dir = pi_agent_dir(self.config)
        destination = self.pi_session_host_dir()
        try:
            destination.mkdir(parents=True, exist_ok=True)
            done = subprocess.run(
                self.exec_argv(["tar", "-C", agent_dir, "-cf", "-", "sessions"]),
                capture_output=True,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._progress(
                f"PROGRESS pi-session-export status=failed path={destination} "
                f"reason=exception detail={exc}"
            )
            return
        if done.returncode != 0:
            detail = (done.stderr or b"").decode("utf-8", errors="replace").strip()
            self._progress(
                f"PROGRESS pi-session-export status=failed path={destination} "
                f"rc={done.returncode} detail={detail or 'tar failed'}"
            )
            return
        try:
            self._extract_pi_session_tar(done.stdout or b"", destination)
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._progress(
                f"PROGRESS pi-session-export status=failed path={destination} "
                f"reason=untar detail={exc}"
            )
            return
        files = [p for p in destination.rglob("*.jsonl") if p.is_file()]
        self._progress(
            f"PROGRESS pi-session-export status=ok path={destination} "
            f"files={len(files)}"
        )

    @staticmethod
    def _extract_pi_session_tar(payload: bytes, destination: Path) -> None:
        """Unpack the session tree into ``destination``, refusing stray paths."""
        root = destination.resolve()
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r|") as archive:
            for member in archive:
                if not (member.isfile() or member.isdir()):
                    continue
                target = (destination / member.name).resolve()
                if target != root and root not in target.parents:
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    continue
                with target.open("wb") as handle:
                    shutil.copyfileobj(source, handle)

    def hermes_session_host_dir(self) -> Path:
        """Where a Hermes cell's HERMES_HOME is exported (sibling of session-db)."""
        if self.config.session_db_host_path is not None:
            return (
                Path(self.config.session_db_host_path).expanduser().resolve().parent
                / "hermes-home"
            )
        return Path(self.config.worktree).expanduser().resolve().parent / "hermes-home"

    def _export_hermes_home_pre_teardown(self) -> None:
        """Export Hermes's isolated HERMES_HOME directory before teardown.

        The home lives under the cell's tmpfs home, which ``docker cp`` cannot
        read (it reads the image rootfs, not tmpfs mounts), so the tree is
        streamed out through ``docker exec tar`` and unpacked host-side. Never
        raises: teardown must stay clean.
        """
        if docker_cell_spec(self.config.harness).session_export != "directory":
            return
        home_dir = hermes_home_dir(self.config)
        destination = self.hermes_session_host_dir()
        try:
            destination.mkdir(parents=True, exist_ok=True)
            done = subprocess.run(
                self.exec_argv(
                    [
                        "tar",
                        "-C",
                        home_dir,
                        "--warning=no-file-changed",
                        "--ignore-failed-read",
                        "--exclude=*.sock",
                        "-cf",
                        "-",
                        ".",
                    ]
                ),
                capture_output=True,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._progress(
                f"PROGRESS hermes-home-export status=failed path={destination} "
                f"reason=exception detail={exc}"
            )
            return
        # tar exits 1 on non-fatal warnings (a skipped socket, a file that
        # changed mid-read) and still writes a valid archive to stdout; only a
        # real failure (rc >= 2, or rc == 1 with no archive at all) loses data.
        if done.returncode not in (0, 1) or (done.returncode == 1 and not done.stdout):
            detail = (done.stderr or b"").decode("utf-8", errors="replace").strip()
            self._progress(
                f"PROGRESS hermes-home-export status=failed path={destination} "
                f"rc={done.returncode} detail={detail or 'tar failed'}"
            )
            return
        if done.returncode == 1:
            detail = (done.stderr or b"").decode("utf-8", errors="replace").strip()
            self._progress(
                f"PROGRESS hermes-home-export status=ok-with-warnings path={destination} "
                f"rc={done.returncode} detail={detail or 'tar warnings'}"
            )
        try:
            self._extract_hermes_home_tar(done.stdout or b"", destination)
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._progress(
                f"PROGRESS hermes-home-export status=failed path={destination} "
                f"reason=untar detail={exc}"
            )
            return
        files = [p for p in destination.rglob("*") if p.is_file()]
        self._progress(
            f"PROGRESS hermes-home-export status=ok path={destination} "
            f"files={len(files)}"
        )

    @staticmethod
    def _extract_hermes_home_tar(payload: bytes, destination: Path) -> None:
        """Unpack the HERMES_HOME tree into ``destination``, refusing stray paths."""
        root = destination.resolve()
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r|") as archive:
            for member in archive:
                if not (member.isfile() or member.isdir()):
                    continue
                target = (destination / member.name).resolve()
                if target != root and root not in target.parents:
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    continue
                with target.open("wb") as handle:
                    shutil.copyfileobj(source, handle)

    def teardown(self) -> None:
        if not self.container_name:
            return

        # Stop the persistent live-view serve BEFORE removing the container (a
        # running serve inside the container cannot survive `docker rm -f`'s own
        # teardown, and we must not orphan the published host port).
        self.stop_serve()

        self._capture_worker_logs_pre_teardown()
        self._export_session_db_pre_teardown()
        self._export_pi_session_pre_teardown()
        self._export_hermes_home_pre_teardown()

        self._progress(f"PROGRESS docker-rm start name={self.container_name}")

        # try/finally: the two early returns below (docker CLI missing, docker
        # rm raising) must still drop the per-cell volume. Without this a failed
        # teardown leaks one named volume per cell, and a long campaign silently
        # fills the Docker VM's disk — a slow way to break every later run.
        try:
            try:
                removed = subprocess.run(
                    ["docker", "rm", "-f", self.container_name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except FileNotFoundError:
                self._progress(
                    f"PROGRESS docker-rm fail name={self.container_name} reason=docker_cli_missing"
                )
                self.container_id = None
                return
            except Exception as exc:  # noqa: BLE001 - teardown must not raise.
                self._progress(
                    f"PROGRESS docker-rm fail name={self.container_name} reason=exception detail={exc}"
                )
                self.container_id = None
                return

            detail = _result_detail(removed)
            if removed.returncode == 0:
                self._progress(
                    f"PROGRESS docker-rm done name={self.container_name} detail={detail or 'removed'}"
                )
            elif "No such container" in detail:
                self._progress(
                    f"PROGRESS docker-rm done name={self.container_name} detail=already-absent"
                )
            else:
                self._progress(
                    f"PROGRESS docker-rm fail name={self.container_name} rc={removed.returncode} detail={detail}"
                )

            self.container_id = None

            # The sidecar exists only to serve THIS cell; remove it after the cell
            # container so a torn-down cell never leaves a routable proxy behind.
            if self.egress_container:
                self._remove_egress_sidecar()
        finally:
            if self.config.session_db_host_path is not None:
                self._remove_session_db_volume()

    def _remove_egress_sidecar(self) -> None:
        """Remove the per-cell egress sidecar container (tolerates already-absent)."""
        sidecar_name = self.egress_container or ""
        try:
            removed = subprocess.run(
                ["docker", "rm", "-f", sidecar_name],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            self._progress(
                f"PROGRESS egress-sidecar rm fail name={sidecar_name} reason=docker_cli_missing"
            )
            self.egress_container = None
            return
        except Exception as exc:  # noqa: BLE001 - teardown must not raise.
            self._progress(
                f"PROGRESS egress-sidecar rm fail name={sidecar_name} reason=exception detail={exc}"
            )
            self.egress_container = None
            return

        detail = _result_detail(removed)
        if removed.returncode == 0:
            self._progress(
                f"PROGRESS egress-sidecar rm done name={sidecar_name} detail={detail or 'removed'}"
            )
        elif "No such container" in detail:
            self._progress(
                f"PROGRESS egress-sidecar rm done name={sidecar_name} detail=already-absent"
            )
        else:
            self._progress(
                f"PROGRESS egress-sidecar rm fail name={sidecar_name} rc={removed.returncode} detail={detail}"
            )
        self.egress_container = None

    def _capture_worker_logs_pre_teardown(self) -> None:
        if self.config.worker_logs_dir is None:
            self._progress(
                "INFO op=worker_logs.capture step=skip path=none bytes=0 "
                "status=skipped reason=worker_logs_dir_none"
            )
            return

        destination = Path(self.config.worker_logs_dir).expanduser().resolve()
        inspect_path = destination / "container-inspect.json"
        docker_logs_path = destination / "container-docker.log"
        opencode_path = destination / "opencode"

        try:
            destination.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            reason = self._capture_reason(f"destination_mkdir_failed detail={exc}")
            self._log_worker_capture(
                step="inspect",
                path=inspect_path,
                bytes_count=0,
                status="failed",
                reason=reason,
            )
            self._log_worker_capture(
                step="docker_logs",
                path=docker_logs_path,
                bytes_count=0,
                status="failed",
                reason=reason,
            )
            self._log_worker_capture(
                step="cp",
                path=opencode_path,
                bytes_count=0,
                status="failed",
                reason=reason,
            )
            return

        try:
            inspected = subprocess.run(
                ["docker", "inspect", self.container_name],
                capture_output=True,
                text=True,
                check=False,
            )
            if inspected.returncode != 0:
                self._log_worker_capture(
                    step="inspect",
                    path=inspect_path,
                    bytes_count=0,
                    status="failed",
                    reason=f"rc={inspected.returncode} detail={_result_detail(inspected)}",
                )
            else:
                text = inspected.stdout or ""
                if self._serve_password:
                    text = text.replace(self._serve_password, "<redacted>")
                inspect_path.write_text(text, encoding="utf-8")
                self._log_worker_capture(
                    step="inspect",
                    path=inspect_path,
                    bytes_count=self._path_bytes(inspect_path),
                    status="ok",
                    reason="none",
                )
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._log_worker_capture(
                step="inspect",
                path=inspect_path,
                bytes_count=0,
                status="failed",
                reason=f"exception detail={exc}",
            )

        try:
            docker_logs = subprocess.run(
                ["docker", "logs", "--timestamps", self.container_name],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            docker_logs_path.write_text(docker_logs.stdout or "", encoding="utf-8")
            bytes_count = self._path_bytes(docker_logs_path)
            if docker_logs.returncode != 0:
                self._log_worker_capture(
                    step="docker_logs",
                    path=docker_logs_path,
                    bytes_count=bytes_count,
                    status="failed",
                    reason=f"rc={docker_logs.returncode} detail={_result_detail(docker_logs)}",
                )
            else:
                self._log_worker_capture(
                    step="docker_logs",
                    path=docker_logs_path,
                    bytes_count=bytes_count,
                    status="ok",
                    reason="none",
                )
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._log_worker_capture(
                step="docker_logs",
                path=docker_logs_path,
                bytes_count=0,
                status="failed",
                reason=f"exception detail={exc}",
            )

        try:
            opencode_path.mkdir(parents=True, exist_ok=True)

            staging_host_path = (
                Path(self.config.worktree).expanduser().resolve()
                / ".bench-worker-log-export"
            )
            try:
                shutil.rmtree(staging_host_path)
            except FileNotFoundError:
                pass

            staged = subprocess.run(
                self.exec_argv(
                    [
                        "sh",
                        "-lc",
                        (
                            "mkdir -p /work/.bench-worker-log-export/opencode "
                            f"&& cp -a {self.config.home_dir}/.local/share/opencode/. "
                            "/work/.bench-worker-log-export/opencode/"
                        ),
                    ]
                ),
                capture_output=True,
                text=True,
                check=False,
            )
            if staged.returncode != 0:
                self._log_worker_capture(
                    step="cp",
                    path=opencode_path,
                    bytes_count=self._path_bytes(opencode_path),
                    status="failed",
                    reason=f"stage_rc={staged.returncode} detail={_result_detail(staged)}",
                )
            else:
                copied = subprocess.run(
                    [
                        "docker",
                        "cp",
                        f"{self.container_name}:/work/.bench-worker-log-export/opencode/.",
                        str(opencode_path),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if copied.returncode != 0:
                    self._log_worker_capture(
                        step="cp",
                        path=opencode_path,
                        bytes_count=self._path_bytes(opencode_path),
                        status="failed",
                        reason=f"rc={copied.returncode} detail={_result_detail(copied)}",
                    )
                else:
                    self._log_worker_capture(
                        step="cp",
                        path=opencode_path,
                        bytes_count=self._path_bytes(opencode_path),
                        status="ok",
                        reason="none",
                    )

            try:
                shutil.rmtree(staging_host_path)
            except FileNotFoundError:
                pass
        except Exception as exc:  # noqa: BLE001 - teardown must never raise.
            self._log_worker_capture(
                step="cp",
                path=opencode_path,
                bytes_count=0,
                status="failed",
                reason=f"exception detail={exc}",
            )

    def _log_worker_capture(
        self,
        *,
        step: str,
        path: Path,
        bytes_count: int,
        status: str,
        reason: str,
    ) -> None:
        self._progress(
            "PROGRESS op=worker_logs.capture "
            f"step={step} path={path} bytes={max(0, int(bytes_count))} "
            f"status={status} reason={self._capture_reason(reason)}"
        )

    @staticmethod
    def _capture_reason(reason: str) -> str:
        normalized = " ".join(str(reason).split())
        if not normalized:
            return "none"
        if len(normalized) > 512:
            return f"{normalized[:509]}..."
        return normalized

    @staticmethod
    def _path_bytes(path: Path) -> int:
        candidate = Path(path)
        if not candidate.exists():
            return 0
        if candidate.is_file():
            return max(0, int(candidate.stat().st_size))
        total = 0
        for child in candidate.rglob("*"):
            if child.is_file():
                total += max(0, int(child.stat().st_size))
        return total

    def force_kill(self) -> None:
        self.teardown()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> None:
        self.teardown()

    def _progress(self, message: str) -> None:
        _emit(self._progress_cb, message)


def _emit(progress: Callable[[str], None] | None, message: str) -> None:
    if progress is None:
        return
    progress(message)


# THE WORKER'S SETTINGS FILE LIVES OUTSIDE /work. It carries the permission
# rules, and those name the grading and reference folders — a file inside /work
# is one the model can open, and run 1789474325's model did. It sits in a
# sibling of the worktree, mounted read-only as a DIRECTORY so the rewrite before
# each drive is visible inside the container.
WORKER_CONFIG_CONTAINER_DIR = "/etc/opencode"
WORKER_CONFIG_CONTAINER_FILE = f"{WORKER_CONFIG_CONTAINER_DIR}/opencode.json"


#: The exit code that says the setup couldn't be put in its place.
SETUP_NOT_PLACED = 97

#: The makers' subagent extension baked into the harness image (images/harness/Dockerfile).
PI_SUBAGENT_EXTENSION_DIR = "/opt/bench/pi-subagent-extension"
#: The Pi agent dir under the cell's tmpfs home (``PI_CODING_AGENT_DIR``).
PI_AGENT_SUBDIR = ".pi/agent"


def pi_agent_dir(config: DockerCellConfig) -> str:
    """The in-container Pi agent dir (``PI_CODING_AGENT_DIR``): ``$HOME/.pi/agent``."""
    return f"{config.home_dir}/{PI_AGENT_SUBDIR}"


#: The installer's home in the harness image: the shared Hermes program/tools
#: and installs live here, outside the cell's tmpfs /home/worker (whose
#: ``--tmpfs`` mount would mask anything baked under it) and outside the cell's
#: isolated HERMES_HOME.
HERMES_RUNTIME_DIR = "/opt/bench/hermes/.hermes/tools"
HERMES_INSTALLS_DIR = "/opt/bench/hermes/.hermes/installs"
#: Read-only mount point of a saved HERMES_HOME restored into the cell (see
#: ``DockerCellConfig.hermes_restore_home``).
HERMES_RESTORE_CONTAINER_DIR = "/opt/bench/hermes-restore"
#: The exit code that says a saved HERMES_HOME couldn't be copied in.
HERMES_RESTORE_FAILED = 98
#: The exit code that says the restored session's frozen route couldn't be
#: re-pointed (no usable install venv, a saved home with no ``state.db``, or
#: the re-point python itself failing).
HERMES_ROUTE_REPOINT_FAILED = 96
#: The exit code that says a saved-home restore/route re-point was requested
#: on a Hermes version it was never proven on.
HERMES_ROUTE_REPOINT_UNSUPPORTED = 99

#: The Python body of the Hermes route re-point: rewrites the frozen launch route
#: in ``state.db`` — the ``sessions`` row's ``model_config.base_url`` (recursive)
#: and ``billing_base_url`` column, plus the AUTHORITATIVE launch-policy receipt in
#: ``state_meta`` (``gateway.local_policy.v1:<sid>``, JSON ``policy.config_json``)
#: which is what the gateway actually reads on resume — to the new cell's sidecar
#: URL (``$OPENDYNO_HERMES_BASE_URL``). Run under the install venv's python (see
#: :func:`_hermes_route_repoint_step`) BEFORE any gateway spawn.
_HERMES_ROUTE_REPOINT_PY = """import hashlib
import json
import os
import sqlite3
import sys
from urllib.parse import urlsplit, urlunsplit

home = os.environ["HERMES_HOME"]
new_base_url = os.environ["OPENDYNO_HERMES_BASE_URL"]
db = os.path.join(home, "state.db")
if not os.path.exists(db):
    print(
        "Hermes route re-point failed: state.db is missing at " + db
        + " after restoring the saved home",
        file=sys.stderr,
    )
    raise SystemExit(__ROUTE_REPOINT_FAILED__)


def normalize_route_base_url(base_url):
    raw = str(base_url or "")
    if not raw:
        return ""
    if any(ord(c) <= 0x20 for c in raw):
        return raw
    had_query_delimiter = "?" in raw.split("#", 1)[0]
    try:
        parsed = urlsplit(raw)
        hostname = parsed.hostname
        if not parsed.scheme or not hostname:
            return raw
        scheme = parsed.scheme.lower()
        host = hostname.lower()
        port = parsed.port
    except (TypeError, ValueError):
        return raw
    route_host = parsed.netloc.rsplit("@", 1)[-1]
    if route_host.startswith("[") or ":" in host:
        host = "[" + host + "]"
    if port is not None and (scheme, port) not in (("http", 80), ("https", 443)):
        host = host + ":" + str(port)
    if "@" in parsed.netloc:
        host = parsed.netloc.rsplit("@", 1)[0] + "@" + host
    path = parsed.path
    if path.endswith("/") and not had_query_delimiter:
        path = path[:-1]
    normalized = urlunsplit((scheme, host, path, parsed.query, ""))
    if had_query_delimiter and not parsed.query:
        normalized += "?"
    return normalized


def binding_digest(config):
    block = (config.get("providers") or {}).get("opendyno") or {}
    endpoint = {k: block[k] for k in ("provider", "base_url", "api", "url", "command", "args", "api_mode") if k in block}
    entry_url = block.get("api") or block.get("url") or block.get("base_url") or ""
    endpoint["resolved"] = normalize_route_base_url(entry_url)
    for key in ("base_url", "api", "url"):
        if isinstance(endpoint.get(key), str):
            endpoint[key] = normalize_route_base_url(endpoint[key])
    payload = [["providers", "opendyno", "api_key"], endpoint]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def rewrite(value):
    changed = False
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "base_url" and isinstance(item, str):
                value[key] = new_base_url
                changed = True
            else:
                changed = rewrite(item) or changed
    elif isinstance(value, list):
        for item in value:
            changed = rewrite(item) or changed
    return changed


def rewrite_json_text(text):
    if not isinstance(text, str):
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict) and rewrite(parsed):
        return json.dumps(parsed)
    return None


PREFIX = "profile-config-v1:"


def rebind_config_secret_ref(ref, config):
    if not isinstance(ref, str) or not ref.startswith(PREFIX):
        return None
    try:
        data = json.loads(ref[len(PREFIX):])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    bound = data.get("bound")
    if not isinstance(bound, list):
        return None
    new_digest = binding_digest(config)
    rebind = False
    for entry in bound:
        if isinstance(entry, list) and len(entry) == 2 and entry[0] == ["providers", "opendyno", "api_key"]:
            if entry[1] != new_digest:
                entry[1] = new_digest
                rebind = True
    if not rebind:
        return None
    data["bound"] = bound
    return PREFIX + json.dumps(data, sort_keys=True)


conn = sqlite3.connect(db)
try:
    for sid, model_config, billing_base_url in conn.execute(
        "SELECT id, model_config, billing_base_url FROM sessions"
    ).fetchall():
        updated = rewrite_json_text(model_config)
        if updated is not None:
            conn.execute("UPDATE sessions SET model_config = ? WHERE id = ?", (updated, sid))
        if isinstance(billing_base_url, str) and billing_base_url:
            conn.execute("UPDATE sessions SET billing_base_url = ? WHERE id = ?", (new_base_url, sid))

    for key, value in conn.execute(
        "SELECT key, value FROM state_meta WHERE key LIKE 'gateway.local_policy.v1:%'"
    ).fetchall():
        try:
            meta = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        policy = meta.get("policy")
        if not isinstance(policy, dict):
            continue
        updated = rewrite_json_text(policy.get("config_json"))
        rebind = None
        if updated is not None:
            policy["config_json"] = updated
            rebind = rebind_config_secret_ref(policy.get("config_secret_ref"), json.loads(updated))
        if updated is not None or rebind is not None:
            if rebind is not None:
                policy["config_secret_ref"] = rebind
            conn.execute("UPDATE state_meta SET value = ? WHERE key = ?", (json.dumps(meta), key))
    conn.commit()
finally:
    conn.close()
"""


def _hermes_route_repoint_step(new_base_url: str) -> str:
    """Shell lines that re-point a restored Hermes session's frozen route to ``new_base_url``.

    The Hermes 1.1.2 cell image has no ``python3`` on PATH — the interpreter
    lives in the install venv, resolved the same way the image's
    ``/opt/bench/hermes/bin/hermes`` launcher does (the ``environment`` field of
    ``installs/*/facts.json``). An unresolved venv, or a saved home without a
    ``state.db``, fails the launch with :data:`HERMES_ROUTE_REPOINT_FAILED` — a
    silent no-op would keep the frozen route and die later at the first turn.
    """
    resolve = (
        'venv=$(sed -n \'s/.*"environment": *"\\([^"]*\\)".*/\\1/p\' '
        f'"{HERMES_INSTALLS_DIR}"/*/facts.json | head -n 1)'
    )
    python_body = _HERMES_ROUTE_REPOINT_PY.replace(
        "__ROUTE_REPOINT_FAILED__", str(HERMES_ROUTE_REPOINT_FAILED)
    ).rstrip("\n")
    no_venv = shlex.quote(
        "Hermes route re-point failed: no usable install venv python found "
        f"under {HERMES_INSTALLS_DIR} (facts.json environment is empty or the "
        "interpreter is missing)"
    )
    lines = [
        f"export OPENDYNO_HERMES_BASE_URL={shlex.quote(new_base_url)}",
        resolve,
        'if [ -n "$venv" ] && [ -x "$venv/bin/python" ]; then',
        "  \"$venv/bin/python\" - <<'PY'",
        python_body,
        "PY",
        "else",
        f"  echo {no_venv} >&2",
        f"  exit {HERMES_ROUTE_REPOINT_FAILED}",
        "fi",
    ]
    return "\n".join(lines)


def hermes_home_dir(config: DockerCellConfig) -> str:
    """The in-container isolated Hermes home (``HERMES_HOME``)."""
    return f"{config.home_dir}/hermes"


def hermes_locks_dir(config: DockerCellConfig) -> str:
    """The in-container gateway lock dir (``HERMES_GATEWAY_LOCK_DIR``)."""
    return f"{config.home_dir}/locks"


def hermes_install_state_dir(config: DockerCellConfig) -> str:
    """The writable Hermes install-state dir (``HERMES_INSTALL_STATE_DIR``).

    A cell mounts ``--read-only``, so Hermes's PM locks/leases cannot live in
    the image's install tree at :data:`HERMES_INSTALLS_DIR`; this folder in the
    tmpfs home is where the launcher points the named state dir.
    """
    return f"{config.home_dir}/install-state"


#: Reads the setup manifest for Hermes's isolated-home staging from the image:
#: the setup's file list (``node_modules`` skipped — the staging plan never
#: includes it), the person's ``skills/.usage.json`` and ``config.yaml`` text.
#: Node is in the worker image (the Hermes driver runs on it).
_HERMES_SETUP_MANIFEST_JS = """
const fs = require("fs"), path = require("path");
const root = "/opt/bench/setup";
const files = [];
(function walk(dir, rel) {
  let entries;
  try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch (e) { return; }
  for (const entry of entries) {
    if (entry.name === "node_modules") continue;
    const next = rel ? rel + "/" + entry.name : entry.name;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, next);
    else if (entry.isFile() || entry.isSymbolicLink()) files.push(next);
  }
})(root, "");
let usage = "", config = "";
try { usage = fs.readFileSync(path.join(root, "skills/.usage.json"), "utf8"); } catch (e) {}
try { config = fs.readFileSync(path.join(root, "config.yaml"), "utf8"); } catch (e) {}
files.sort();
process.stdout.write(JSON.stringify({ files, usage, config }));
""".strip()

#: Suffix ``hermes_staging_plan`` appends to a learned skill's drop entry.
_HERMES_LEARNED_NOTE = " (learned skill stays home)"


def _hermes_drop_path(entry: str) -> str:
    """The setup-relative path a ``hermes_staging_plan`` drop entry names."""
    if entry.endswith(_HERMES_LEARNED_NOTE):
        return entry[: -len(_HERMES_LEARNED_NOTE)]
    return entry


def _hermes_serve_launch(
    config: DockerCellConfig,
    *,
    setup_files: Iterable[str] | None = None,
    usage_json: str = "",
    person_config_yaml: str = "",
) -> str:
    """The shell script that stages Hermes's isolated home and echoes ``0``.

    A Hermes cell has no persistent serve: the drive's on-demand
    ``node /opt/bench/hermes-driver.mjs`` spawns the gateway itself, and the
    isolated env (``HERMES_HOME`` / ``HERMES_GATEWAY_LOCK_DIR`` /
    ``HERMES_INSTALL_STATE_DIR`` / ``HERMES_RUNTIME_DIR`` + the isolated
    ``HOME``) is set in the container env by the factory's
    ``_hermes_container_env`` (``docker run -e``), which the driver inherits.
    This script creates the same paths the container env names: the isolated
    HERMES_HOME / lock dirs / writable install-state dir, an empty memory
    directory, symlinks ``<HERMES_HOME>/installs`` to the image's shared
    installs (an isolated home refuses to boot without it), copies the setup's own files
    when there is a setup (honoring ``hermes_staging_plan``: SOUL.md, the
    person's own skills/plugins/hooks; memory, sessions, databases, ``.env``
    and learned skills stay home), restores only the continuity state of a
    saved home mounted read-only at :data:`HERMES_RESTORE_CONTAINER_DIR` when
    ``hermes_restore_home`` is set (``state.db``, ``memories/``, ``skills/``,
    ``SOUL.md`` — never the exported home's logs/, sessions/, auth or other
    runtime state), writes the generated ``config.yaml`` —
    merged under the cleaned person's config when one is in the setup, after
    the copy so the run's config wins — re-points a restored session's frozen
    launch route in ``state.db`` to the new sidecar URL, and, only for a cell
    with no setup, a placeholder ``SOUL.md`` when none is present. ``echo 0``
    is the success marker ``start_serve`` reads.

    A restore and its route re-point are only proven on
    :data:`HERMES_VERSION`: another (or unknown) version gets a script that
    prints the refusal to stderr and exits
    :data:`HERMES_ROUTE_REPOINT_UNSUPPORTED`.
    """
    if (
        config.hermes_restore_home is not None
        and config.hermes_version != HERMES_VERSION
    ):
        diagnostic = shlex.quote(
            "Hermes route re-point unsupported: restoring a saved HERMES_HOME "
            f"is only proven for Hermes {HERMES_VERSION}; this cell runs "
            f"{config.hermes_version or 'an unknown version'}, refusing to start"
        )
        return f"echo {diagnostic} >&2\nexit {HERMES_ROUTE_REPOINT_UNSUPPORTED}"
    home_q = shlex.quote(hermes_home_dir(config))
    locks_q = shlex.quote(hermes_locks_dir(config))
    state_q = shlex.quote(hermes_install_state_dir(config))
    home = hermes_home_dir(config)
    memories_q = shlex.quote(f"{home}/memories")
    installs_q = shlex.quote(f"{home}/installs")
    config_q = shlex.quote(f"{home}/config.yaml")
    soul_q = shlex.quote(f"{home}/SOUL.md")
    generated_config = (config.hermes_config_yaml or "").strip() or "{}"

    parts: list[str] = [
        f"HERMES_HOME={home_q}",
        f"HERMES_GATEWAY_LOCK_DIR={locks_q}",
        f"HERMES_INSTALL_STATE_DIR={state_q}",
        f"HERMES_RUNTIME_DIR={shlex.quote(HERMES_RUNTIME_DIR)}",
        "export HERMES_HOME HERMES_GATEWAY_LOCK_DIR HERMES_INSTALL_STATE_DIR HERMES_RUNTIME_DIR",
        f"mkdir -p {home_q} {locks_q} {state_q}",
        f"mkdir -p {memories_q}",
        f"ln -sfn {shlex.quote(HERMES_INSTALLS_DIR)} {installs_q}",
    ]
    config_yaml = generated_config
    if config.has_setup:
        if setup_files is None:
            raise ValueError(
                "a Hermes cell with a setup needs the setup files read from "
                f"{SETUP_STAGE_DIR} before staging its home"
            )
        from harness.adapters.hermes_harness import (
            hermes_staging_plan,
            learned_skills_from_usage,
            merge_hermes_config,
        )

        learned = learned_skills_from_usage(usage_json)
        _keep, drop = hermes_staging_plan(setup_files, learned_skills=learned)
        parts.append(
            f"cp -R {shlex.quote(SETUP_STAGE_DIR)}/. {home_q}/ 1>&2 "
            f"|| exit {SETUP_NOT_PLACED}"
        )
        drop_paths = sorted({_hermes_drop_path(entry) for entry in drop if entry})
        if drop_paths:
            targets = " ".join(shlex.quote(f"{home}/{path}") for path in drop_paths)
            parts.append(f"rm -rf {targets}")
        # The raw config.yaml (keys/logins) is never kept: the cleaned merged
        # config is written below, after the copy, so the run's config wins.
        parts.append(f"rm -f {config_q}")
        config_yaml = (
            merge_hermes_config(person_config_yaml, generated_config).strip() or "{}"
        )
    if config.hermes_restore_home is not None:
        restore_q = shlex.quote(HERMES_RESTORE_CONTAINER_DIR)
        skills_q = shlex.quote(f"{home}/skills")
        parts.append(
            f'if [ -d {restore_q} ] && [ -n "$(ls -A {restore_q} 2>/dev/null)" ]; then'
        )
        # Continuity state ONLY: the saved home also carries logs/, sessions/,
        # auth.json, runtime/cache/cron state and the like — restoring those
        # would replay the old run's bill/logs and stale runtime state.
        # Continuity state includes the SQLite WAL/SHM companions: after a
        # mid-turn kill the session lives in state.db-wal, and restoring only
        # the main file drops it (resume_session -> not_found). The stale
        # *.lock files are deliberately NOT copied.
        parts.append(
            f"  for _f in state.db state.db-wal state.db-shm; do "
            f"if [ -f {restore_q}/$_f ]; then cp {restore_q}/$_f {home_q}/$_f 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi; done"
        )
        parts.append(
            f"  if [ -d {restore_q}/memories ]; then "
            f"cp -R {restore_q}/memories/. {memories_q}/ 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        )
        parts.append(
            f"  if [ -d {restore_q}/skills ]; then "
            f"mkdir -p {skills_q} && "
            f"cp -R {restore_q}/skills/. {skills_q}/ 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        )
        parts.append(
            f"  if [ -f {restore_q}/SOUL.md ]; then "
            f"cp {restore_q}/SOUL.md {soul_q} 1>&2 "
            f"|| exit {HERMES_RESTORE_FAILED}; fi"
        )
        parts.append("fi")
    parts.append(
        f"cat > {config_q} <<'HERMES_CONFIG_EOF'\n{config_yaml}\nHERMES_CONFIG_EOF"
    )
    if config.hermes_restore_home is not None:
        from harness.adapters.hermes_harness import hermes_lead_base_url

        new_base_url = hermes_lead_base_url(config_yaml)
        if new_base_url:
            parts.append(_hermes_route_repoint_step(new_base_url))
    if not config.has_setup:
        parts.append(
            f"if [ ! -f {soul_q} ]; then printf '# OpenDyno run\\n' > {soul_q}; fi"
        )
    from harness.adapters.hermes_harness import hermes_provider_identifier_writes

    parts.extend(hermes_provider_identifier_writes(config_yaml))
    parts.append("echo 0")
    return "\n".join(parts)


def pi_model_line_patch(agent_file: str, model: str) -> str:
    """Shell snippet that sets ``model: <model>`` in a Pi agent file's frontmatter.

    Pi parses only the leading ``---`` frontmatter block of an agent file, so the
    model line must go inside it. The run's resolved model always wins: an existing
    ``model:`` line in that block is replaced, and when there is none the line is
    inserted before the closing ``---``. A file with no leading frontmatter block is
    left alone. Shared by the run path (``_pi_serve_launch``) and the setup check
    (``setup_check._pi_agent_bootstrap``) so the two never drift.
    """
    file_q = shlex.quote(agent_file)
    line_q = shlex.quote(f"model: {model}")
    return (
        f"f={file_q}; "
        'if [ -f "$f" ]; then '
        f'awk -v m={line_q} \'NR==1 && $0!="---" {{exit 1}} '
        "/^model:/ && !done {print m; done=1; next} "
        'NR>1 && !done && $0=="---" {print m; done=1} {print}\' "$f" '
        '> "$f.tmp" && mv "$f.tmp" "$f" || rm -f "$f.tmp"; fi'
    )


def _pi_serve_launch(config: DockerCellConfig) -> str:
    """The shell script that stages the Pi agent dir and starts ``pi --mode rpc``.

    A Pi cell has no HTTP serve. The script stages the same way
    ``setup_check._pi_agent_bootstrap`` does (the setup's files and the makers'
    extension's bundled agents under ``$PI_CODING_AGENT_DIR``), forces Pi's own
    auto-compaction off (OpenDyno compacts over RPC), writes ``models.json``
    (sidecar base URL, placeholder key — the key stays in the sidecar), installs
    the makers' subagent extension where Pi auto-discovers it, and launches the
    lead with :func:`build_pi_argv` (``setup_run=True``). The PID is echoed so
    ``start_serve`` tracks it for status and teardown.
    """
    from harness.adapters.pi_harness import build_pi_argv

    agent_dir = pi_agent_dir(config)
    extension = f"{agent_dir}/extensions/pi-subagent-extension/index.ts"
    argv = build_pi_argv(
        extension_paths=[extension],
        model=config.model or None,
        setup_run=True,
    )
    launch = shlex.join(["pi", *argv])
    models_json = (config.pi_models_json or "").strip() or '{"providers": {}}'
    agent_dir_q = shlex.quote(agent_dir)
    agents_q = shlex.quote(f"{agent_dir}/agents")
    extensions_q = shlex.quote(f"{agent_dir}/extensions")
    settings_q = shlex.quote(f"{agent_dir}/settings.json")
    models_q = shlex.quote(f"{agent_dir}/models.json")

    parts: list[str] = [
        f"HOME={shlex.quote(config.home_dir)}",
        f"PI_CODING_AGENT_DIR={agent_dir_q}",
        "PI_OFFLINE=1",
        "export HOME PI_CODING_AGENT_DIR PI_OFFLINE",
        f"mkdir -p {agents_q} {extensions_q}",
        # The makers' extension agents first; a setup agent of the same name
        # copied after still wins (mirrors setup_check._pi_agent_bootstrap).
        f"cp {PI_SUBAGENT_EXTENSION_DIR}/agents/*.md {agents_q}/ 2>/dev/null || true",
    ]
    if config.has_setup:
        parts.append(
            f"cp -R {SETUP_STAGE_DIR}/. {agent_dir_q}/ 1>&2 || exit {SETUP_NOT_PLACED}"
        )
    # Each helper agent file names its own model in its leading frontmatter block
    # (Pi parses only that block); the run's resolved model overwrites any
    # `model:` line the setup's file carried.
    for agent, model in config.pi_agent_models:
        parts.append(pi_model_line_patch(f"{agent_dir}/agents/{agent}.md", model))
    parts.extend(
        [
            # The makers' subagent extension where Pi auto-discovers it
            # ($PI_CODING_AGENT_DIR/extensions/<dir>/index.ts), so the lead the
            # drive transport spawns loads it without needing `-e`; the launch
            # below names the same resolved path (Pi dedupes by path).
            (
                f"rm -rf {extensions_q}/pi-subagent-extension && "
                f"cp -R {PI_SUBAGENT_EXTENSION_DIR} {extensions_q}/pi-subagent-extension"
            ),
            # Pi must never silently auto-compact: OpenDyno compacts over RPC.
            # Merge with any setup settings.json instead of overwriting it.
            (
                'node -e \'const fs=require("fs");const p=process.argv[1];let s={};'
                'try{s=JSON.parse(fs.readFileSync(p,"utf8"))||{}}catch(e){}'
                "s.compaction=Object.assign({},s.compaction||{},{enabled:false});"
                "s.enableAnalytics=false;"
                # Nobody set a thinking level → send none: Pi maps "off" to no
                # `reasoning` field on the wire, so the model's own default holds
                # even when the model's reasoning:true. A setup-set level
                # (defaultThinkingLevel or modelThinkingLevels) is left alone.
                "if(s.defaultThinkingLevel==null&&(s.modelThinkingLevels==null"
                "||Object.keys(s.modelThinkingLevels).length===0))"
                '{s.defaultThinkingLevel="off";}'
                f'fs.writeFileSync(p,JSON.stringify(s,null,2)+"\\n")\' {settings_q}'
            ),
            f"cat > {models_q} <<'PIMODELS_EOF'\n{models_json}\nPIMODELS_EOF",
            f"nohup {launch} </dev/null >/tmp/pi-serve.log 2>&1 & echo $!",
        ]
    )
    return "\n".join(parts)


def _serve_launch_script(container_port: int, *, has_setup: bool) -> str:
    """The shell script that puts the setup in its place and starts ``opencode serve``.

    The settings are handed over twice, as the file and as OPENCODE_CONFIG_CONTENT: in
    2.7.0 only the second wins over what an agent's own file says, so the run's models
    and what the benchmark forbids hold for a setup's agents too.

    A setup that can't be copied ends the start: without it the run would go on as one
    without tools, and nobody would notice.
    """
    place = (
        f'mkdir -p "$OPENCODE_CONFIG_DIR" && '
        f'cp -R {SETUP_STAGE_DIR}/. "$OPENCODE_CONFIG_DIR/" 1>&2 || '
        f"exit {SETUP_NOT_PLACED}; "
        if has_setup
        else ""
    )
    return (
        f"{place}"
        f'OPENCODE_CONFIG_CONTENT="$(cat {WORKER_CONFIG_CONTAINER_FILE})" '
        f"OPENCODE_CONFIG={WORKER_CONFIG_CONTAINER_FILE} nohup opencode serve "
        f"--hostname 0.0.0.0 --port {container_port} "
        "--print-logs >/tmp/opencode-serve.log 2>&1 & echo $!"
    )


def worker_config_host_dir(worktree: Path) -> Path:
    """Host directory holding a cell's opencode.json, beside its worktree."""
    return Path(worktree).expanduser().resolve().parent / "worker-config"


def _build_sidecar_argv(
    *,
    config: DockerCellConfig,
    loop_kill_marker_dir: Path,
) -> list[str]:
    """Build the egress-sidecar `docker run` argv without touching process env.

    The sidecar carries NO restart policy, exactly like the cell it serves. A
    sidecar without its cell is useless (it proxies that one cell), and Docker's
    `unless-stopped` resurrected a lone sidecar after a host restart, holding a
    host port for eight days with no cell behind it (register O-047). Nothing
    restarts the sidecar mid-run: it is started once here and removed at
    teardown, and a sidecar that dies mid-run aborts the run.
    """
    sidecar_cmd: list[str] = [
        "docker",
        "run",
        "-d",
        "--name",
        config.egress_host,
        "--network",
        EGRESS_NETWORK,
        "--network",
        config.network,
        "--add-host",
        "host.docker.internal:host-gateway",
        "--init",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:mode=1777",
        # Ingress forward (WO-25): the sidecar publishes host serve_host_port
        # and forwards to the cell container's serve port over the shared
        # --internal network. The cell itself publishes nothing (it is on a
        # network with no gateway — a -p there is silently dropped); the
        # env names/semantics are the contract in harness/egress.py.
        "-p",
        f"127.0.0.1:{config.serve_host_port}:{config.serve_container_port}",
        "-e",
        f"{EGRESS_INGRESS_CELL_HOST_ENV}={_ingress_cell_alias(config.container_name)}",
        "-e",
        f"{EGRESS_INGRESS_PORT_ENV}={config.serve_container_port}",
        "-v",
        f"{loop_kill_marker_dir}:/bench-markers",
        "-e",
        "BENCH_LOOP_KILL_MARKER_DIR=/bench-markers",
        # The model routes hold the keys: named here, handed over in the environment
        # of the docker command (DockerCell.__enter__).
        "-e",
        EGRESS_UPSTREAMS_ENV,
    ]
    if config.tools_upstream:
        sidecar_cmd.extend(
            ["-e", f"{EGRESS_TOOLS_UPSTREAM_ENV}={config.tools_upstream}"]
        )
        if config.tools_upstream_key:
            sidecar_cmd.extend(["-e", EGRESS_TOOLS_UPSTREAM_KEY_ENV])
        if config.tools_upstream_header:
            sidecar_cmd.extend(["-e", EGRESS_TOOLS_UPSTREAM_HEADER_ENV])
    sidecar_cmd.extend(
        [
            # Our own image, never the setup's: whoever wrote a setup's install.sh
            # could change what is in there, and this container holds the keys.
            BOX_IMAGE,
            "node",
            "/opt/bench/egress-sidecar.js",
        ]
    )
    return sidecar_cmd


def _build_run_argv(
    *,
    config: DockerCellConfig,
    worktree: Path,
    uid: int,
    gid: int,
    variant: str,
) -> list[str]:
    """Build the docker run argv for a worker cell without touching process env."""
    mount = f"{Path(worktree).expanduser().resolve()}:/work"
    run_cmd: list[str] = [
        "docker",
        "run",
        "-d",
        "--name",
        config.container_name,
    ]
    if config.egress_host:
        # Egress contract: the cell runs on the --internal network, which has ZERO
        # internet route and no host gateway — host.docker.internal is dead here,
        # so no --add-host pair. Model/MCP/hub are reachable only via the sidecar
        # container (launched in DockerCell.__enter__) on this same network.
        # The --network-alias gives the sidecar a <=63-char name to resolve: the
        # full container name can exceed the DNS label limit and become ENOTFOUND
        # (the sidecar's ingress forward then 502s and the live view never connects).
        run_cmd.extend(
            [
                "--network",
                EGRESS_NETWORK,
                "--network-alias",
                _ingress_cell_alias(config.container_name),
            ]
        )
    else:
        run_cmd.extend(
            [
                "--network",
                config.network,
                "--add-host",
                "host.docker.internal:host-gateway",
            ]
        )
    run_cmd.extend(
        [
            "--user",
            f"{uid}:{gid}",
            # PID 1 must REAP. Without an init, an orphan reparents to
            # `sleep infinity`, which never calls wait(), so every process whose
            # parent exited first becomes a permanent zombie and the cell leaks PIDs
            # for as long as it runs.
            "--init",
            "--pids-limit",
            str(WORKER_PIDS_LIMIT),
            "--memory",
            WORKER_MEMORY,
            # Without this, the cgroup can spill into swap and evade the memory
            # bound entirely — the limit has to cover memory+swap to mean anything.
            "--memory-swap",
            WORKER_MEMORY,
            "--cpus",
            WORKER_CPUS,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            # tmpfs mounts default to root:root 0755; the worker runs as the host
            # (non-root) uid via --user, so HOME/tmp must be world-writable (1777,
            # standard /tmp semantics) or opencode's ~/.local/share mkdir fails with
            # EACCES. Isolation is preserved by --read-only + cap-drop ALL +
            # no-new-privileges + external_directory deny, not by tmpfs ownership.
            # Size caps (disk-clip): tmpfs mounts otherwise grow until the Docker VM
            # disk is full; an unbounded tmpfs is an unbounded write surface.
            "--tmpfs",
            "/tmp:mode=1777,size=512m",
            "--tmpfs",
            f"{config.home_dir}:mode=1777,size=1g",
            "-e",
            f"HOME={config.home_dir}",
            # The image pins XDG_CONFIG_HOME/OPENCODE_CONFIG_DIR under /etc/xdg on the
            # --read-only root, but opencode must WRITE state (e.g. its config-dir
            # .gitignore) or it aborts with "FileSystem.writeFile". Redirect the XDG +
            # opencode state dirs into the writable HOME tmpfs. OPENCODE_CONFIG points
            # at the per-cell opencode.json (a read-only mount OUTSIDE /work),
            # loaded container-wide so every `docker exec opencode run` process and the
            # serve use it without the --config flag; the baked /etc/xdg config remains
            # the image-level fallback for any unconfigured process.
            "-e",
            f"XDG_CONFIG_HOME={config.home_dir}/.config",
            "-e",
            f"XDG_DATA_HOME={config.home_dir}/.local/share",
            "-e",
            f"XDG_CACHE_HOME={config.home_dir}/.cache",
            "-e",
            f"OPENCODE_CONFIG_DIR={config.home_dir}/.config/opencode",
            "-e",
            f"OPENCODE_CONFIG={WORKER_CONFIG_CONTAINER_FILE}",
            # The per-cell serve password: bare `-e NAME` makes docker read the
            # value from the docker CLI process env (set by DockerCell.__enter__),
            # so it never appears in argv or a failure detail.
            "-e",
            "OPENCODE_SERVER_PASSWORD",
            # Where our shell asks whether a command was started in the
            # background on purpose (images/sidecar/supervised-shell.js).
            "-e",
            f"BENCH_SERVE_PORT={config.serve_container_port}",
            "-v",
            mount,
            "-v",
            f"{worker_config_host_dir(worktree)}:{WORKER_CONFIG_CONTAINER_DIR}:ro",
        ]
    )

    # Same-path bind mounts (empty for every production cell): the host path is
    # mounted at the identical absolute string inside the cell, so a file the
    # host writes under that path and the cell writes under that path are one.
    for host_path in config.same_path_mounts:
        run_cmd.extend(["-v", f"{Path(host_path).expanduser().resolve()}:{host_path}"])
    if config.hermes_restore_home is not None:
        run_cmd.extend(
            [
                "-v",
                f"{Path(config.hermes_restore_home).expanduser().resolve()}:"
                f"{HERMES_RESTORE_CONTAINER_DIR}:ro",
            ]
        )

    # The per-harness container-env contribution (e.g. Pi's agent dir + offline
    # flag) comes from the factory entry, never a name branch here. HOME is
    # already the tmpfs home above; no key is here (keys live in the egress
    # sidecar).
    run_cmd.extend(docker_cell_spec(config.harness).container_env(config))

    if config.tools_url:
        run_cmd.extend(["-e", f"{TOOLS_UPSTREAM_ENV}={config.tools_url}"])
    if config.opendyno_run:
        run_cmd.extend(["-e", f"OPENDYNO_RUN={config.opendyno_run}"])

    if config.session_db_host_path is not None:
        host_session_db = Path(config.session_db_host_path).expanduser().resolve()
        # WO-DBVOL-1 (2026-08-11): the session DB is served from a NAMED DOCKER
        # VOLUME, never a macOS bind mount.
        #
        # A bind mount puts SQLite on osxfs/gRPC-FUSE, whose locking and fsync
        # semantics SQLite does not trust — and the corruption was real, not
        # theoretical: `PRAGMA integrity_check` on the preserved DBs of BOTH
        # 500-failing cells reports "database disk image is malformed", with
        # the damaged pages in tree 27 = the `part` table, exactly the table in
        # the failing `select ... from "part" where "message_id" in (?...)`.
        # The 11:14 cell that never 500'd is clean. The IN-list size was a red
        # herring: a larger list touches more pages, so it meets a corrupt page
        # sooner. A named volume lives on ext4 inside the Linux VM, where
        # SQLite's guarantees actually hold.
        #
        # The host directory remains the published artifact location; the DB is
        # copied out of the volume at teardown (_export_session_db). Reads of
        # the exported copy (extraction, forensics) are unchanged.
        volume_name = f"{config.container_name}-session-db"
        run_cmd.extend(
            [
                "--tmpfs",
                f"{config.home_dir}/.local:mode=1777,size=1g",
                "-v",
                # nocopy: Docker fills a new volume from the image's folder at that
                # path and gives it that folder's owner, and the worker, who runs as
                # the operator, could not write its log any more.
                f"{volume_name}:{config.home_dir}/.local/share/opencode:rw,nocopy",
            ]
        )
        host_session_db.mkdir(parents=True, exist_ok=True)

    if config.output_token_max is not None:
        # Enforced output-cap lever for opencode workers: this EXPERIMENTAL env flag
        # maps to AI-SDK `maxOutputTokens`, which then serializes to request-body
        # `max_tokens`. It only constrains completions when the configured value is
        # <= the selected model's own output-token limit. For the worker image's
        # exact pinned opencode version, honoring is still a live assertion pending
        # request-body capture.
        run_cmd.extend(
            [
                "-e",
                f"OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX={config.output_token_max}",
            ]
        )

    # Live-view topology: in the LEGACY (non-egress) path the cell itself
    # publishes host:serve_host_port -> container:serve_container_port. In
    # egress mode the cell runs on the --internal network (no gateway), where a
    # `-p` publish is silently dropped (WO-24) — instead the SIDECAR publishes
    # host :serve_host_port and forwards to the cell over the shared internal
    # network (WO-25, harness/egress.py). So here: publish only when there
    # is no egress sidecar. MUST land before the container command.
    #
    # The 127.0.0.1 host prefix is a SECURITY BOUNDARY, not decoration. `-p 4096:4096`
    # binds 0.0.0.0 (verified: "0.0.0.0:4096->4096/tcp, [::]:4096->4096/tcp"), which
    # publishes the worker's opencode serve — full session transcript, and an API that
    # can drive the agent — to every device on the operator's network. Binding the host
    # side to loopback keeps the live view reachable only from this machine. The
    # container side still listens on 0.0.0.0 INSIDE its own namespace, which is correct
    # and required: docker's proxy is the only thing that can reach it.
    if not config.egress_host:
        run_cmd.extend(
            ["-p", f"127.0.0.1:{config.serve_host_port}:{config.serve_container_port}"]
        )
    run_cmd.extend([config.image, "sleep", "infinity"])
    return run_cmd


def _result_detail(completed: subprocess.CompletedProcess[str]) -> str:
    stderr = completed.stderr.strip() if completed.stderr else ""
    stdout = completed.stdout.strip() if completed.stdout else ""
    detail = stderr or stdout
    return detail or f"exit={completed.returncode}"


def _host_uid() -> int:
    getter = getattr(os, "getuid", None)
    if callable(getter):
        return int(getter())
    return 0


def _host_gid() -> int:
    getter = getattr(os, "getgid", None)
    if callable(getter):
        return int(getter())
    return 0

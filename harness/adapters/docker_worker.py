"""Docker worker isolation primitives for benchmark cells."""

from __future__ import annotations

from dataclasses import dataclass, field
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from harness.egress import (
    EGRESS_INGRESS_CELL_HOST_ENV,
    EGRESS_INGRESS_PORT_ENV,
    EGRESS_VARIANT_UPSTREAM_ENV,
    EGRESS_NETWORK,
)
from harness.serve_transport import is_service_refusal
from harness.spend_key import resolve_cloud_api_key


WORKER_IMAGE = "bench-worker:v1"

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


PLUGIN_PRESENT_LABEL = "bench.worker.plugin_present"


def image_plugin_present(tag: str = WORKER_IMAGE) -> bool:
    """True when the image's ``bench.worker.plugin_present`` label is exactly "1".

    The worker Dockerfile bakes this label when the variant plugin package
    (BENCH_PLUGIN_DIR) is injected into the image (dev build); a vanilla image
    carries "0" or no label at all. Missing docker CLI, a failed probe, or an
    absent label all read as False: a per-cell config that omits the plugin
    paths is a healthy vanilla outcome, while one pointing at plugin files the
    image never baked kills the worker at opencode boot.
    """

    cmd = [
        "docker",
        "image",
        "inspect",
        tag,
        "--format",
        f'{{{{index .Config.Labels "{PLUGIN_PRESENT_LABEL}"}}}}',
    ]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        _LOG.error(
            "docker_worker.image_plugin_present_failed tag=%s err=docker CLI not found in PATH",
            tag,
        )
        return False
    except Exception as exc:  # noqa: BLE001 - label probe must not raise.
        _LOG.error("docker_worker.image_plugin_present_failed tag=%s err=%s", tag, exc)
        return False

    if completed.returncode != 0:
        detail = _result_detail(completed) or f"exit={completed.returncode}"
        _LOG.warning(
            "docker_worker.image_plugin_present_absent tag=%s detail=%s", tag, detail
        )
        return False

    present = completed.stdout.strip() == "1"
    _LOG.info(
        "docker_worker.image_plugin_present tag=%s present=%s",
        tag,
        str(present).lower(),
    )
    return present


#: Where the worker Dockerfile links the installed variant plugin package, and
#: the labels that name its entry file (relative to PLUGIN_ROOT) and name@version.
PLUGIN_ROOT = "/opt/bench-plugin"
PLUGIN_ENTRY_LABEL = "bench.worker.plugin_entry"
PLUGIN_ID_LABEL = "bench.worker.plugin_id"


@dataclass(frozen=True)
class BakedPlugin:
    """The variant plugin an image carries: the file opencode loads, and its name@version."""

    entry: str
    identity: str


def baked_plugin(tag: str = WORKER_IMAGE) -> BakedPlugin | None:
    """The variant plugin baked into the image, read from its labels; None if vanilla.

    A missing docker CLI, a failed probe, or an image built before the entry label
    existed all read as None. The caller decides what that means: an A cell
    needs no plugin, and a variant B cell refuses to start without one, rather
    than run as an A cell under a B label.
    """
    labels = (PLUGIN_PRESENT_LABEL, PLUGIN_ENTRY_LABEL, PLUGIN_ID_LABEL)
    fmt = "|".join(f'{{{{index .Config.Labels "{label}"}}}}' for label in labels)
    try:
        completed = subprocess.run(
            ["docker", "image", "inspect", tag, "--format", fmt],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 - label probe must not raise.
        _LOG.error("docker_worker.baked_plugin_failed tag=%s err=%s", tag, exc)
        return None
    if completed.returncode != 0:
        detail = _result_detail(completed) or f"exit={completed.returncode}"
        _LOG.warning("docker_worker.baked_plugin_absent tag=%s detail=%s", tag, detail)
        return None
    values = [
        "" if value.strip() == "<no value>" else value.strip()
        for value in completed.stdout.strip().split("|")
    ]
    present, entry, identity = (values + ["", "", ""])[:3]
    if present != "1" or not entry:
        _LOG.info("docker_worker.baked_plugin tag=%s plugin=none", tag)
        return None
    plugin = BakedPlugin(entry=f"{PLUGIN_ROOT}/{entry}", identity=identity or "unknown")
    _LOG.info(
        "docker_worker.baked_plugin tag=%s plugin=%s entry=%s",
        tag,
        plugin.identity,
        plugin.entry,
    )
    return plugin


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
    proxy_base_url: str | None = None
    proxy_token: str | None = None
    # Cloud mode (derived by ChallengeRunner from the model slug's provider id;
    # never set independently): True swaps the cell's key path from the spend-proxy
    # token to the OrcaRouter API key resolved on the host.
    cloud: bool = False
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
    # VARIANT — set on variant B cells only (harness/variant_slot.py); empty on A
    # cells, which therefore have no route to the variant and no variant settings.
    # variant_upstream opens the sidecar's variant route (harness/egress.py).
    # variant_env is the variant plugin's own settings, passed into the worker BY
    # NAME (bare `-e NAME`, values in the docker CLI env) so a key in them never
    # appears in argv, `docker inspect` or a failure message.
    variant_upstream: str = ""
    variant_env: dict[str, str] = field(default_factory=dict)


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
        if mode not in {"a", "b"}:
            raise ValueError("DockerCellConfig.variant must be 'a' or 'b'")

        worktree = Path(self.config.worktree).expanduser().resolve()
        worktree.mkdir(parents=True, exist_ok=True)
        if self.config.session_db_host_path is not None:
            self.config.session_db_host_path.mkdir(parents=True, exist_ok=True)

        # Mode-aware key gate: LOCAL cells forward the spend-proxy token exactly
        # as before (path byte-identical); CLOUD cells resolve the OrcaRouter API
        # key on the host (env export wins over the key file) and fail loud when
        # absent. Only the key NAME changes per mode — the value never does here
        # (sizes only in PROGRESS, never the key itself).
        if self.config.cloud:
            cloud_key = resolve_cloud_api_key()
            key_present = True
            key_len = len(cloud_key)
        else:
            proxy_token = (self.config.proxy_token or "").strip()
            if not proxy_token:
                raise ValueError(
                    "proxy token required; direct OrcaRouter key forwarding is removed "
                    "(worker uses spend-proxy token path only; R-13 one path, no fallback)"
                )
            key_present = True
            key_len = len(proxy_token)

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
                f"PROGRESS egress-sidecar start name={self.config.egress_host} image={self.config.image}"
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
                started_sidecar = subprocess.run(
                    sidecar_cmd,
                    capture_output=True,
                    text=True,
                    check=False,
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
                    f"docker run failed name={self.config.egress_host} image={self.config.image} "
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
        if self.config.cloud:
            run_env["ORCAROUTER_API_KEY"] = cloud_key
        else:
            run_env["LOCAL_LLM_PROXY_API_KEY"] = proxy_token
        # The variant plugin's settings: argv names them, this env holds the values.
        run_env.update(self.config.variant_env)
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
            f"variant={mode} key_present={str(key_present).lower()} key_len={key_len} uid_gid={uid}:{gid}"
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
        # Lazy password for a directly-started serve; normally __enter__ already
        # set OPENCODE_SERVER_PASSWORD in the container env, which this docker
        # exec inherits. The literal never appears in the command or argv.
        self._ensure_serve_password()
        script = (
            f"OPENCODE_CONFIG={WORKER_CONFIG_CONTAINER_FILE} nohup opencode serve "
            f"--hostname 0.0.0.0 --port {container_port} "
            "--print-logs >/tmp/opencode-serve.log 2>&1 & echo $!"
        )
        try:
            started = subprocess.run(
                self.exec_argv(["sh", "-lc", script]),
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

        self.serve_pid = int(serve_pid_raw)
        # Track the WHOLE serve tree (starter + child serve + opencode-pty),
        # not just the starter: on 2.7.0 the `opencode` command is a starter
        # whose child serves, and killing only the starter leaves the child
        # holding the port and the pty alive. One docker exec walks the
        # starter's descendants so teardown can kill every PID by number.
        self._serve_pids = self._discover_serve_pids([self.serve_pid])
        self._serve_pids.add(self.serve_pid)

        # Reachability wait on the host-published port. Timeout is NON-FATAL: the
        # harness surfaces it later; we never raise on unreachable.
        # 120s (not 30s): a cloud cell's first serve request triggers opencode to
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

    def kill_shell(self, pid: int) -> None:
        """Kill one background shell job's PID tree inside the container by number.

        Walks the pid's descendants with `pgrep -P` and `kill -9`s each PID by
        number — never by process name. Refuses the serve tree (tracked serve
        PIDs or serve_pid) so a shell job can never take down the persistent
        serve. Never raises.
        """
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return
        serve_tree = set(self._serve_pids)
        if self.serve_pid is not None:
            serve_tree.add(int(self.serve_pid))
        if pid in serve_tree:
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

    def teardown(self) -> None:
        if not self.container_name:
            return

        # Stop the persistent live-view serve BEFORE removing the container (a
        # running serve inside the container cannot survive `docker rm -f`'s own
        # teardown, and we must not orphan the published host port).
        self.stop_serve()

        self._capture_worker_logs_pre_teardown()
        self._export_session_db_pre_teardown()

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
    ]
    # Variant route: opened only when the cell names a variant server,
    # which only variant B cells do. The origin is not a secret.
    if config.variant_upstream:
        sidecar_cmd.extend(
            [
                "-e",
                f"{EGRESS_VARIANT_UPSTREAM_ENV}={config.variant_upstream}",
            ]
        )
    sidecar_cmd.extend(
        [
            config.image,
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
            "-e",
            "LOCAL_LLM_PROXY_API_KEY",
            # Per-cell serve password: bare `-e NAME` makes docker read the
            # value from the docker CLI process env (set by DockerCell.__enter__),
            # so it never appears literally in argv or `docker inspect`.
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

    # Cloud cells additionally forward ORCAROUTER_API_KEY. The BARE `-e VAR` form
    # makes docker read the value from the docker CLI process env (set by
    # DockerCell.__enter__), so the key never appears literally in argv and cannot
    # leak via `docker inspect` or run-failure detail.
    if config.cloud:
        run_cmd.extend(["-e", "ORCAROUTER_API_KEY"])

    # The variant plugin's settings (variant B cells), bare `-e NAME` like the
    # cloud key: docker reads each value from the docker CLI process env.
    for name in sorted(config.variant_env):
        run_cmd.extend(["-e", name])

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
                f"{volume_name}:{config.home_dir}/.local/share/opencode:rw",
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

"""Hermes 1.1.2 conformance configuration and container cell launch.

Hermes runs ONLY in a container (``opendyno-try-harness:hermes-1.1.2``),
driven through ``DockerCell`` + ``DockerHermesTransport`` + the in-image
``/opt/bench/hermes-driver.mjs``. The shared conformance rows are scripted
against the host :class:`tests.conformance.shared.pretend_model.PretendModel`
(``mid_stream``/``hang``/``repeat``/``cached_tokens``/per-``[H<N>]`` key
routing), which the container reaches through the per-cell **egress sidecar**:
the sidecar is attached to the routable bench network and the internal cell
network, forwards ``EGRESS_MODEL_PORT`` to the host model as
``host.docker.internal:<port>``, and rewrites the ``Host`` header to that
upstream host. The container therefore calls the model as
``http://bench-egress-<hash>:4545/v1`` while the model sees
``host.docker.internal:<port>``.

Mirrors the proven path in ``harness/setup_check.py::try_every_part_hermes`` and
``harness/adapters/challenge/bootstrap.py::_build_cell_config`` (egress group,
routes tuple, model config) without dragging in the run bootstrap.
"""

from __future__ import annotations

import contextlib
import sys
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = Path(__file__).resolve().parent
for _entry in (str(REPO_ROOT), str(SCRIPT_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from harness.adapters.docker_worker import (
    DockerCell,
    DockerCellConfig,
    worker_config_host_dir,
)
from harness.adapters.hermes_harness import hermes_config_yaml
from harness.container_images import harness_image_name
from harness.egress import (
    EGRESS_MODEL_PORT,
    ModelRoute,
    egress_container_name,
    model_upstream,
    worker_model_base_url,
)
from harness.free_port import allocate_free_host_port
from tests.conformance.shared.pretend_model import PretendModel

EXPECTED_VERSION = "1.1.2"
CONTEXT_WINDOW = 262144
MODEL_ID = "testmodel"
PROVIDER_ID = "pretend"
MAX_CONCURRENT_CHILDREN = 10
HOME_DIR = "/home/worker"
SERVE_CONTAINER_PORT = 4096
DRIVER_CONTAINER_PATH = "/opt/bench/hermes-driver.mjs"
HELLO_TEXT = "hello from the conformance workdir\n"


def container_model_base_url(run_label: str, model_base_url: str) -> str:
    """The model's URL as the container calls it: the egress sidecar + ``/v1``.

    ``worker_model_base_url`` gives ``http://bench-egress-<hash>:4545``; the
    shared pretend model's own ``base_url`` carries no path, so the single
    ``/v1`` suffix Hermes needs (``base_url`` + ``/chat/completions``) is added
    here exactly once.
    """
    base = worker_model_base_url(run_label, model_base_url).rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base


def build_hermes_cell_config(
    *,
    worktree: Path,
    container_name: str,
    egress_host: str,
    run_label: str,
    model_base_url: str,
    push_port: int,
    serve_host_port: int,
    same_path_mounts: tuple[Path, ...] = (),
) -> DockerCellConfig:
    """The DockerCellConfig for one conformance Hermes container."""
    config_base_url = container_model_base_url(run_label, model_base_url)
    return DockerCellConfig(
        worktree=worktree,
        variant="a",
        container_name=container_name,
        image=harness_image_name("hermes", EXPECTED_VERSION),
        hermes_version=EXPECTED_VERSION,
        home_dir=HOME_DIR,
        harness="hermes",
        hermes_config_yaml=hermes_config_yaml(
            base_url=config_base_url,
            lead_model=MODEL_ID,
            helpers_model=MODEL_ID,
            max_concurrent_children=MAX_CONCURRENT_CHILDREN,
            push_port=push_port,
            context_length=CONTEXT_WINDOW,
        ),
        hermes_helpers_model=MODEL_ID,
        hermes_push_port=push_port,
        hermes_max_concurrent_children=MAX_CONCURRENT_CHILDREN,
        serve_host_port=serve_host_port,
        serve_container_port=SERVE_CONTAINER_PORT,
        # The egress sidecar: the cell runs on the --internal network and
        # reaches the host PretendModel ONLY through this sidecar's model port.
        egress_host=egress_host,
        routes=(ModelRoute(EGRESS_MODEL_PORT, model_upstream(model_base_url)),),
        # The row-17 file marker is a host path under the temp root; mounting the
        # root at the same absolute path makes it shared with the container.
        same_path_mounts=same_path_mounts,
    )


class CellHarness:
    """One Hermes 1.1.2 container cell + the host pretend model it reaches."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.worktree = self.root / "cell" / "worktree"
        identity = uuid.uuid4().hex[:12]
        self.identity = identity
        self.container_name = f"bench-hermes-conformance-{identity}"
        self.egress_host = egress_container_name(identity)
        self.push_port = allocate_free_host_port()
        self.serve_host_port = allocate_free_host_port()
        while self.serve_host_port == self.push_port:
            self.serve_host_port = allocate_free_host_port()
        self.model: PretendModel | None = None
        self.config: DockerCellConfig | None = None
        self.box: DockerCell | None = None

    def prepare_worktree(self) -> None:
        self.worktree.mkdir(parents=True, exist_ok=True)
        (self.worktree / "package.json").write_text(
            '{"name":"game","type":"module"}\n', encoding="utf-8"
        )
        (self.worktree / "hello.txt").write_text(HELLO_TEXT, encoding="utf-8")
        # Sibling of the worktree: mounted read-only as the worker config dir
        # by _build_run_argv; it must exist before `docker run`.
        worker_config_host_dir(self.worktree).mkdir(parents=True, exist_ok=True)

    def exec_argv(self, inner: list[str]) -> list[str]:
        """The docker exec prefix the Hermes transport runs its driver under."""
        if self.box is not None:
            return self.box.exec_argv(inner)
        return [
            "docker",
            "exec",
            "-i",
            "-w",
            "/work",
            self.container_name,
            *inner,
        ]

    def start(self) -> CellHarness:
        """Start the host pretend model, the egress sidecar and the cell."""
        self.model = PretendModel().start()
        try:
            self.prepare_worktree()
            self.config = build_hermes_cell_config(
                worktree=self.worktree,
                container_name=self.container_name,
                egress_host=self.egress_host,
                run_label=self.identity,
                model_base_url=self.model.base_url,
                push_port=self.push_port,
                serve_host_port=self.serve_host_port,
                same_path_mounts=(self.root,),
            )
            box = DockerCell(self.config)
            self.box = box
            box.__enter__()
            box.start_serve()
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        """Remove the container + its egress sidecar and stop the model."""
        box, self.box = self.box, None
        if box is not None:
            with contextlib.suppress(Exception):
                box.__exit__(None, None, None)
        model, self.model = self.model, None
        if model is not None:
            with contextlib.suppress(Exception):
                model.stop()

    def __enter__(self) -> CellHarness:
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.close()


__all__ = [
    "CONTEXT_WINDOW",
    "DRIVER_CONTAINER_PATH",
    "EXPECTED_VERSION",
    "HELLO_TEXT",
    "HOME_DIR",
    "MAX_CONCURRENT_CHILDREN",
    "MODEL_ID",
    "PROVIDER_ID",
    "SERVE_CONTAINER_PORT",
    "CellHarness",
    "build_hermes_cell_config",
    "container_model_base_url",
]

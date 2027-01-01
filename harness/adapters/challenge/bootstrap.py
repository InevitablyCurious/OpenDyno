"""Cell-bootstrap methods for the challenge runner.

Extracted VERBATIM from harness/adapters/challenge/__init__.py
(WO-LI15-I2C STAGE 2C) into a role mixin: ChallengeRunner inherits
BootstrapMixin, so every self./cls. cross-call resolves through the MRO
with zero call-site changes. This module must not import from the package
__init__ at module level -- the package __init__ imports this module.

LATE-BOUND SEAM (the only one): _build_cell_config consumes
DockerCellConfig, which tests monkeypatch ON THE PACKAGE
(challenge_mod.DockerCellConfig in test_challenge_cell_loop.py and
test_snapshot_capture.py), so this module does NOT import DockerCellConfig
at the top; the method reads the package attribute into a local once per
call -- same pattern as hold_ui.py's _HOLD_UI_PORT late-bind. The
harness.grader_run-style names this module needs
(build_worker_opencode_config) are not monkeypatched anywhere, so they
import directly. Host git runs through piece_git's isolated runner, never a
bare `git` subprocess.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .constants import _GRADER_DIR
from harness.adapters.docker_worker import worker_config_host_dir
from harness.adapters.harness_factory import docker_cell_spec, enrich_cell_config

from harness.container_images import harness_image_name
from harness.egress import EGRESS_TOOLS_PORT, model_upstream, through_the_sidecar
from harness.harness_versions import harness_version
from harness.model_card import all_cards, card_for

from .piece_git import git_init_worktree
from .worker_config import build_worker_opencode_config

_LOG = logging.getLogger(__name__)


def _read_hermes_session_id(live_view: Path) -> str | None:
    try:
        for line in live_view.read_text(encoding="utf-8").splitlines():
            if line.startswith("session_id="):
                value = line[len("session_id=") :].strip()
                return value or None
    except OSError:
        return None
    return None


def hermes_resume_plan(resume_checkpoint) -> tuple[Path | None, str | None]:
    """Locate the saved HERMES_HOME + lead session id for a resumed Hermes cell.

    Returns ``(restore_home, session_id)``. ``restore_home`` is the source
    cell's exported ``hermes-home`` directory; ``session_id`` is the lead
    session id. ``(None, None)`` means no save to restore (fresh cell).
    """
    if not resume_checkpoint:
        return None, None
    cp_dir = (
        resume_checkpoint.get("dir") if isinstance(resume_checkpoint, dict) else None
    )
    if not cp_dir:
        return None, None
    source_cell = Path(cp_dir).resolve().parent.parent
    restore_home = source_cell / "hermes-home"
    if not (restore_home / "state.db").is_file():
        return None, None
    session_id = _read_hermes_session_id(source_cell / "live-view.txt")
    if not session_id:
        return None, None
    return restore_home, session_id


class BootstrapMixin:
    def _write_worker_permission_config(self, *, worktree: Path) -> None:
        gates_dir = str(_GRADER_DIR.resolve())
        golden_dir = str((self.task_dir / "golden").resolve())
        helpers = getattr(self, "_helpers", None)
        config = build_worker_opencode_config(
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            setup_reasoning_effort=getattr(self, "setup_reasoning_effort", None),
            model_base_url=self.model_base_url,
            gates_dir=gates_dir,
            golden_dir=golden_dir,
            session_id=self.session_id,
            helpers=helpers,
            base_urls=getattr(self, "_base_urls", None),
            has_setup=getattr(self, "_setup", None) is not None,
        )
        session_header_set = bool(self.session_id)
        provider_id, _, model_id = self.model.partition("/")
        if provider_id and model_id:
            self._progress(
                "PROGRESS step=worker-permission-config "
                f"model_declared={model_id} provider={provider_id} "
                f"session_header_set={str(session_header_set).lower()}"
            )

        self._progress(
            "PROGRESS step=worker-permission-config-provider "
            f"provider={provider_id or 'none'} model={model_id or 'none'} "
            f"model_base_url_set={str(bool(self.model_base_url)).lower()} "
            f"session_header_set={str(session_header_set).lower()}"
        )

        # Output token caps are enforced via Docker env
        # OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX, not model `options.max_tokens`
        # in opencode.json.
        if provider_id and model_id and self.reasoning_effort is not None:
            self._progress(
                "PROGRESS step=worker-permission-config "
                f"reasoning_effort={self.reasoning_effort} model={self.model}"
            )
        # Outside the worktree: the permission rules name the grading and
        # reference folders, and anything in /work is readable by the model.
        config_dir = worker_config_host_dir(worktree)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "opencode.json").write_text(
            json.dumps(config, indent=2) + "\n", encoding="utf-8"
        )
        task_state = "task_ask=active" if helpers is not None else "task_deny=active"
        self._progress(
            "PROGRESS step=worker-permission-config external_directory=deny "
            f"oracle_bash_deny=active {task_state} skip_permissions_removed=true"
        )

    def _build_cell_config(
        self,
        *,
        worktree: Path,
        container_name: str,
        egress_host: str = "",
        opendyno_run: str = "",
    ) -> DockerCellConfig:
        import harness.adapters.challenge as _pkg

        DockerCellConfig = (
            _pkg.DockerCellConfig
        )  # late-bound: tests patch the package attr; read once per call
        # The harness this run drives; the cell boots it (opencode serve vs Pi's
        # staged agent dir + `pi --mode rpc`).
        harness_name = getattr(self, "_harness_name", "opencode")
        # Only a harness whose session record is the opencode SQLite DB
        # (session_export == "database") needs the per-cell named volume + mount;
        # Pi (jsonl) and Hermes (directory) export their own session record from
        # the cell tmpfs and have no opencode DB to back.
        session_db_dir = worktree.parent / "session-db"
        has_session_db = docker_cell_spec(harness_name).session_export == "database"
        if has_session_db:
            session_db_dir.mkdir(parents=True, exist_ok=True)
        cell_config = DockerCellConfig(
            worktree=worktree,
            variant=self.variant,
            container_name=container_name,
        )
        setup = getattr(self, "_setup", None)
        if setup is not None:
            cell_config.image = setup.image
            cell_config.has_setup = True
            if setup.upstream:
                cell_config.tools_upstream = model_upstream(setup.upstream)
                cell_config.tools_upstream_key = setup.upstream_key or ""
                cell_config.tools_upstream_header = setup.upstream_header or ""
                cell_config.tools_url = through_the_sidecar(
                    egress_host, setup.upstream, EGRESS_TOOLS_PORT
                )
        else:
            version = harness_version(harness_name)
            if version is None:
                raise ValueError(f"harness {harness_name!r} is not proven")
            # No setup: boot the harness layer of the selected harness, never
            # the opencode default (a helperless Pi run must boot Pi's image).
            cell_config.image = harness_image_name(harness_name, version)
        if has_session_db:
            cell_config.session_db_host_path = session_db_dir
        cell_config.harness = harness_name
        cell_config.opendyno_run = opendyno_run
        enrich_cell_config(cell_config, harness_name, runner=self)
        self._hermes_resume_session_id: str | None = None
        if (
            docker_cell_spec(harness_name).hermes_home_restore
            and getattr(self, "resume_checkpoint", None) is not None
        ):
            restore_home, resume_session_id = hermes_resume_plan(self.resume_checkpoint)
            if restore_home is not None and resume_session_id is not None:
                cell_config.hermes_restore_home = restore_home
                self._hermes_resume_session_id = resume_session_id
                # Record the pre-resume session_model_usage snapshot in the
                # cell dir so the resumed cell's bill subtracts the restored
                # work and charges only its own calls. Best-effort: a
                # baseline failure must never block the resume.
                try:
                    from scripts.run_cumulative.cost_from_hermes import (
                        write_hermes_baseline,
                    )

                    write_hermes_baseline(
                        restore_home / "state.db",
                        worktree.parent / "hermes-baseline.json",
                    )
                except Exception as exc:  # noqa: BLE001 - baseline failure must never block the resume.
                    _LOG.warning(
                        "hermes baseline write failed for %s: %s",
                        restore_home / "state.db",
                        exc,
                    )
        # Must exist before `docker run`, or Docker creates the mount source
        # itself; the file inside is written once the container is up.
        worker_config_host_dir(worktree).mkdir(parents=True, exist_ok=True)
        cell_config.output_token_max = self.max_output_tokens
        cell_config.routes = self._routes
        # When set, docker_worker runs this cell on the --internal egress
        # network and launches the sidecar of this name; empty = legacy path.
        cell_config.egress_host = egress_host
        cell_config.worker_logs_dir = worktree.parent / "worker-logs"
        cell_config.serve_host_port = self.serve_host_port
        cell_config.serve_container_port = self.serve_container_port
        return cell_config

    def _pi_models_json(self) -> str:
        """The run's Pi ``models.json``: each provider's cards at its sidecar URL.

        Reuses ``setup_check.pi_models_config`` (apiKey placeholder; the real key
        lives in the egress sidecar, never in this file or the cell). Every card
        of the run is included, so a setup's helper agents resolve their own
        model as well as the lead's.
        """
        from harness.setup_check import pi_models_config

        lead = card_for(self.model)
        cards = {card.full_name: card for card in [lead, *all_cards()]}
        base_urls = getattr(self, "_base_urls", None) or {}
        providers: dict[str, dict[str, object]] = {}
        for card in cards.values():
            url = base_urls.get(card.provider)
            if url is None and card.provider == lead.provider:
                url = getattr(self, "model_base_url", None)
            if url is None:
                url = card.base_url
            if card.provider not in providers:
                providers[card.provider] = {"base_url": url, "models": []}
            models = providers[card.provider]["models"]
            if isinstance(models, list):
                models.append((card.model, card.context, card.output, card.reasoning))
        return json.dumps(pi_models_config(providers), indent=2) + "\n"

    def _init_worktree_git(self, *, worktree: Path) -> None:
        # opencode resolves the session worktree by walking up from --dir /work
        # looking for .git; with no .git at/above the bind-mount root it falls
        # back to "/". git-init the seeded worktree so every session resolves
        # worktree=/work — the project the model is handed.
        if not git_init_worktree(worktree):
            raise RuntimeError(f"git init failed for worktree {worktree}")
        self._progress(f"PROGRESS step=worktree-git-init path={worktree}")

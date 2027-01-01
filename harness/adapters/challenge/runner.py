"""G0/G1 base of the challenge runner.

Extracted VERBATIM from harness/adapters/challenge/__init__.py
(WO-LI15-I3B STAGE 3B): the ChallengeRunner class statement -- its
class-level attributes and the G0/G1 base methods (__init__,
_record_checkpoint, run_cell, _mark_harness_resume, _run_cell_impl,
_run_cell_attempt) -- now lives here; the package __init__ is a thin
re-export shim. The role mixins (utils, pricing, feedback, telemetry,
transport, bootstrap, grading, serve) are imported for the bases, so
every self./cls. cross-call still resolves through the MRO with zero
call-site changes. This module must not import from the package __init__
at module level -- the package __init__ imports this module.

SEAM NOTES. Four names stay PACKAGE globals that tests monkeypatch
(monkeypatch.setattr(challenge_mod, NAME, fake)): DockerCell,
docker_available, ServeClient and worker_image_fingerprint
(consumed in _run_cell_impl). Each consuming method binds them as
call-time LOCALS -- one read of the package attribute per call
(`import harness.adapters.challenge as _pkg` at the top of the
method) -- so the patch seam stays exactly where the tests set it and
this module never imports them at module level. subprocess is
dual-safe (the tests patch challenge_mod.subprocess.run -- an
attribute of the shared module object this module also imports
normally). Annotation-only names (ImageFingerprint, and the late-bound
DockerCell/ServeClient where they annotate signatures) are PEP 563
strings under `from __future__ import annotations`, never evaluated at
runtime. Every other name below is not monkeypatched anywhere, so
importing it directly is correct -- same rationale as serve.py
(STAGE 3A) and transport.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Callable

from harness import grader_image as grader_image_mod
from harness.agent_events import agent_events_path_for_cell
from harness.adapters.harness_factory import (
    DEFAULT_HARNESS as _FACTORY_DEFAULT_HARNESS,
)
from harness.adapters.harness_factory import (
    build_harness,
    harness_factory_for,
    resolve_harness,
)
from harness.checkpoint import (
    checkpoint_root,
    read_checkpoint,
    record_checkpoint,
    seed_worktree_from_checkpoint,
)
from harness.compaction_rule import line_text
from harness.container_images import harness_image_name, harness_source_digest
from harness.context_budget import CONTEXT_EXHAUSTED, model_limits
from harness.egress import EGRESS_MODEL_PORT, ModelRoute, egress_container_name
from harness.harness_contract import (
    HarnessAdapter,
    HarnessClient,
    HarnessStatement,
    check_capabilities,
)
from harness.fingerprint import (
    cell_fingerprint,
    git_status_dirty,
    this_computer,
    write_cell_fingerprint,
)
from harness.harness_statement import harness_statement
from harness.harness_versions import harness_version, refusal_text
from harness.helpers_setting import HelpersAtOnce, UNLIMITED
from harness.model_card import Price, agent_models, all_cards, card_for
from harness.live_stream import Heartbeat, LiveStream
from harness.outcomes.predicate_emitter import STATE_ALG
from harness.runner import AgentRunner
from harness.serve_client import (
    INSTRUMENT_FAULT,
    REASON_STREAM_FINALIZE_TIMEOUT,
    WORKER_DIED,
    ServeClientError,
    founder_attach_command,
)
from harness.setup import SetupInUse, what_changed
from harness.tool_dirs import tool_dirs, top_dirs

from ...cell_isolation import (
    assert_clean_worktree,
    assert_no_docker_residue,
)
from ...prompt_pack import Phase, PromptPack, phase_label
from ..docker_worker import (
    WORKER_CPUS,
    WORKER_MEMORY,
    WORKER_PIDS_LIMIT,
    ImageFingerprint,
)
from ..mapping import write_session_mapping
from ..transcript import write_session_transcript
from .bootstrap import BootstrapMixin
from .constants import (
    _GRADER_DIR,
    _HARNESS_LIMIT_REASONS,
    _REASONING_EFFORT_ENV,
    _REPO_ROOT,
    _WORKER_AGENTS_MD,
    DEFAULT_GATE_TIMEOUT_S,
    DEFAULT_TURN_STALL_TIMEOUT_S,
    TURN_TERMINAL_GUARD_ABORT,
    TURN_TERMINAL_OBSERVATION_LOST,
    TURN_TERMINAL_STALLED,
    TURN_TERMINAL_TRANSPORT_ERROR,
)
from .exceptions import (
    CompactionFailureError,
    GateTimeoutError,
    IncompleteBuildError,
    InstrumentFaultError,
    ServeTransportError,
)
from .feedback import (
    FeedbackMixin,
    _default_progress,
    build_chunk_completion,
)
from .grading import GradingMixin
from .hold_ui import _hold_for_operator
from .messages import (
    NON_ROLLBACK_WORK,
    ROLLBACK_WORK,
    naming_rules_for,
    non_rollback_message,
    restore_message,
    rollback_causing_problems,
    rollback_message,
)
from .models import (
    ChallengeCellResult,
    _OpencodeRunStats,
)
from .piece_git import git_head
from .piece_loop import PieceLoopMixin
from .spend import SPEND_LIMIT, SpendMixin
from .serve import ServeMixin
from .stages import (
    AspectAsk,
    LayerMap,
    Stage,
    asked_after,
    aspect_order,
    check_id,
    finding_message,
    load_layers,
    load_stages,
    needs_of,
    player_order,
    player_view,
    told_complaints_fixed,
)
from .telemetry import (
    TelemetryMixin,
    _code_state,
    _snapshot_state_hash,
)
from .transport import (
    TransportMixin,
    _is_instrument_anomaly,
    _is_unrecovered_anomaly,
)
from .unmeasured import UnmeasuredFlowMixin
from .utils import UtilsMixin
from .variant_record import VariantRecordMixin
from .worker_config import bench_session_title

#: A run-tree ancestor directory name is a unix timestamp (scripts/run_cumulative/paths.py).
_RUN_TREE_RE = re.compile(r"\d{9,11}")


def opendyno_run_name(run_dir: Path, run_label: str) -> str:
    """The run's own name, handed to tools as env ``OPENDYNO_RUN``.

    Unique per run, identical across a resume of the same cell: ``run_label`` is
    stable across a resume but repeats across campaign trees, and the
    timestamp-named tree ancestor of ``run_dir`` is the run-unique durable token.
    """
    for ancestor in (run_dir, *run_dir.parents):
        if _RUN_TREE_RE.fullmatch(ancestor.name):
            return f"{ancestor.name}-{run_label}"
    return run_label


# ── TWO COMPACTIONS BEFORE A GRADE (TROUBLESHOOT ONLY) ──────────────────────
#
# `compactions_before_grade` is the reason a REPAIR session is ended for making
# no progress: it compacted TWICE without a grade landing in between.
#
# WHY ONE IS HEALTHY AND TWO IS NOT. opencode auto-compacts when the
# conversation outgrows the window. Inside a repair round that is recovery —
# the session rebuilt its context and carried on fixing. A second compaction
# before any grade means the round is spending its budget rewriting context
# instead of changing code, so the cell is ended rather than scored as if it
# were a real result.
#
# Display twin. `termination_reason` carries this machine string;
# `attempts_to_green` carries the UPPER literal "COMPACTIONS_BEFORE_GRADE" —
# the same split `termination_reason = CONTEXT_EXHAUSTED` /
# `attempts_to_green = "CONTEXT_EXHAUSTED"` uses.
COMPACTIONS_BEFORE_GRADE = "compactions_before_grade"

# ── HOW LONG THE GATE ROSTER ENUMERATION MAY TAKE ───────────────────────────
#
# One enumeration per CAMPAIGN, host-side, and it executes no test: `roster.mjs`
# shells out to `vitest list` and `playwright test --list` only. The value
# mirrors scripts/run_cumulative/paths.py GATE_ROSTER_TIMEOUT_S; the harness
# cannot import it from there (the campaign layer sits above the adapter, never
# below it), so the number is stated here rather than reached for.
_GATE_ROSTER_TIMEOUT_S = 300

#: The default harness name this challenge runner speaks (the proven-versions
#: registry is keyed by harness name + version). A run selects its harness via
#: the factory; `_HARNESS_NAME` stays for back-compat readers.
DEFAULT_HARNESS = _FACTORY_DEFAULT_HARNESS
_HARNESS_NAME = DEFAULT_HARNESS

# WO-77: the first pass is a sequence of chunk prompts (task/backgammon/prompts/
# chunk-NN.md), driven one per user message over the one serve session.
#
# ── HOW A CHUNK ENDS (WO-MARKER-RIP, 2026-09-09) ────────────────────────────
#
# A chunk is over when the SESSION GOES IDLE. Nothing else.
#
# It used to be over when the model printed the literal string `CHUNK FINISHED`,
# which every chunk prompt instructed it to emit; a chunk that went idle without
# it was re-driven with a nudge, up to ten times, and failed the attempt on
# exhaustion. That machinery is DELETED — the prompts no longer ask for the
# string, the harness no longer looks for it, and the nudging protocol no longer
# owns any trigger of its own.
#
# WHY. The marker was a SELF-REPORT standing in for an event the harness
# already observes directly. It could be printed by a model that had written
# nothing, it was withheld by a model that had finished, and — because the
# instruction lives only in the five build prompts while repair rounds run in the
# SAME session — the model kept printing it out of habit while fixing gate
# failures, firing compactions in the middle of the phase the measurement is
# actually about (run 1788462647). Idle is a fact the transport reports; the
# marker was prose the model chose to emit.
#
# WHAT THE NUDGING PROTOCOL IS NOW. Exactly three upstream conditions, all of
# them raised by the proxy and none of them by the model: a relay LOOP kill, a
# relay STREAM DEATH, and a provider outage the relay is relaying. See the
# recovery-nudge block below.


# ── FIRST TROUBLESHOOTING MESSAGE PREAMBLE ──────────────────────────────────
#
# GOAL/PROBLEM/TASK frame for the model's FIRST troubleshooting message only —
# gated on attempt == 1 at the prepend site in the feedback loop. An inline
# literal, not a pack text: repair/first-round.md re-fires whenever a new stage
# unlocks, not only round 1, so the one-shot gate cannot live in the pack.
_FIRST_MESSAGE_PREAMBLE = """GOAL: We are building a fully functioning backgammon game using Node.js and TypeScript, served and played in the browser — a complete, playable game from the opening position through rolling dice, moving checkers around the board, bearing off, and winning.

PROBLEM: The game is not fully functional yet and requires work.

TASK: Here are the problems that require attention:"""


def _code_unchanged_since_last_round(attempt_reports: list[dict[str, Any]]) -> bool:
    """True when the last two graded rounds ran against identical code."""
    if len(attempt_reports) < 2:
        return False
    before = attempt_reports[-2].get("state_hash")
    after = attempt_reports[-1].get("state_hash")
    return before is not None and before == after


_LINE_ASPECT_RE = re.compile(r"\[aspect: ([a-z]+)\]")


def _failing_aspects(problems: list[Any]) -> dict[str, list[str | None]]:
    """check -> the aspects its findings name this round (None: its general line)."""
    found: dict[str, list[str | None]] = {}
    for p in problems:
        if not isinstance(p, dict):
            continue
        m = _LINE_ASPECT_RE.search(finding_message(p.get("observed", "")))
        aspects = found.setdefault(str(p.get("check", "")).strip(), [])
        if (aspect := m.group(1) if m else None) not in aspects:
            aspects.append(aspect)
    return found


def _regressed_checks(
    attempt_reports: list[dict[str, Any]],
    visible: list[dict[str, Any]],
    first_phase_of: Callable[[str], int] | None = None,
    order: dict[str, dict[str, list[AspectAsk]]] | None = None,
) -> set[str]:
    """The checks told THIS round that PASSED the immediately-previous graded round.

    Or that got further last round than they get now: a test stops at its first
    failing assertion, so one that failed on a LATER ask last time had passed the
    one it fails on today (``order``, stages.aspect_order; the round's aspects are
    ``failing_aspects`` on its record). Run 1798228214's turn waited for End Turn
    after both numbers and ended by itself after one; the fix turned the two
    round, and the model wasn't told it had broken what worked.

    A regression is the model's own fix undoing code that worked: the check is
    told this round (it is in ``visible``) and the previous round — which
    actually graded, on changed code — did not carry it in ``failed_gates``.
    ``failed_gates`` holds every non-passing check of a normal round — failing,
    withheld, unevaluated, ``[needs:]``-blocked — so absence from it means the
    check genuinely passed last round. A degraded previous round (gate timeout,
    instrument fault) graded nothing, so nothing is known to have "worked";
    unchanged code cannot regress anything. Both return the empty set.

    WHICH ROUND, BY PHASE INDEX (operator ruling, 2026-12-02). A phase is
    graded by its own checks PLUS every earlier phase's, so the previous
    round's ``phase_index`` says exactly how far the graded checks reach: a
    check whose FIRST graded phase is above that index never ran there, so it
    cannot have worked. ``first_phase_of`` names that first phase for each
    check. Layer was the wrong key twice over — a backend phase has no layer at
    all, and two phases can share one (6 and 7 both grade 3), so a layer
    comparison could neither exclude a later phase's check nor tell which phase
    finished it (run 1794307865: the first layer-2 grade told the stack checks
    as "working last time" — layer 1 had no pieces to stack).
    """
    if len(attempt_reports) < 2:
        return set()
    prev = attempt_reports[-2]
    if prev.get("gate_timeout") or prev.get("instrument_fault"):
        return set()
    if _code_unchanged_since_last_round(attempt_reports):
        return set()
    prev_failed = {str(g).strip() for g in (prev.get("failed_gates") or [])}
    checks = [p for p in visible if isinstance(p, dict)]
    # The round record's phase key is ``phase_index``, which ``phase_label``
    # writes on EVERY row (a backend row carries no ``phase_layer`` at all).
    # Reading the layer here found nothing on a backend round and collapsed
    # two phases into one on the frontend (step-4 sweep, 34 false "working
    # last time" lines it should have dropped).
    prev_index = prev.get("phase_index")
    eligible = checks
    if first_phase_of is not None and isinstance(prev_index, int):
        eligible = [
            p for p in checks if first_phase_of(str(p.get("check", ""))) <= prev_index
        ]
    # A pass on a board whose groundwork was broken did not "work": a check
    # whose [needs:] failed last round passed on the broken part, not on its
    # own (run 1794591826 round 2 told the facing colours as "working last
    # time" after a round whose points were flat wedges, F30 failing).
    prev_failed_ids = {i for g in prev_failed if (i := check_id(g))}
    eligible = [
        p for p in eligible if not any(n in prev_failed_ids for n in needs_of(p))
    ]
    regressed = {
        str(p.get("check", "")).strip()
        for p in eligible
        if str(p.get("check", "")).strip() not in prev_failed
    }

    def aspect_of(p: dict[str, Any]) -> str | None:
        m = _LINE_ASPECT_RE.search(finding_message(p.get("observed", "")))
        return m.group(1) if m else None

    if order:
        before = prev.get("failing_aspects") or {}
        by_check: dict[str, list[dict[str, Any]]] = {}
        for p in checks:
            by_check.setdefault(str(p.get("check", "")).strip(), []).append(p)

        def got_past(p: dict[str, Any]) -> bool:
            check, aspect = str(p.get("check", "")).strip(), aspect_of(p)
            was = before.get(check) or []
            return (
                aspect is not None
                and p in eligible
                and aspect not in was
                and any(
                    b and asked_after(order, check_id(check) or "", b, aspect)
                    for b in was
                )
            )

        regressed |= {c for c, ps in by_check.items() if all(got_past(p) for p in ps)}

    # A line belongs to a gate id and aspect, not to one check: while another
    # check of the same line failed last round too, the line is still broken,
    # not newly so (run 1793747894 round 2 told G12's line under "these were
    # working last time" and again under "I'm still seeing").
    def line(p: dict[str, Any]) -> tuple[str, str | None]:
        check = str(p.get("check", "")).strip()
        return (check_id(check) or check, aspect_of(p))

    still = {
        line(p) for p in checks if str(p.get("check", "")).strip() not in regressed
    }
    return {
        str(p.get("check", "")).strip()
        for p in checks
        if str(p.get("check", "")).strip() in regressed and line(p) not in still
    }


def _failed_gates_scoped(gate_results: Any) -> list[str]:
    """The failure NAMES scoped to this round's graded layer.

    ``report["failed_gates"]`` is CUMULATIVE by design — the grader does not
    scope it (grader/report.mjs), so a check in a layer above this round's
    ``--layer`` scope appears there as a failure the model was never asked to
    fix. The folded ``gate_results`` rows ARE the scoped view: a gate beyond the
    scope is folded ``not_run``/``not_graded``, never ``fail``. So
    ``status == "fail"`` is exactly the in-scope failures, by name.

    ``failed_gates`` itself is never narrowed to this — the two keys answer two
    different questions and both are published.
    """
    return [
        str(row["id"])
        for row in (gate_results or [])
        if isinstance(row, dict) and row.get("status") == "fail"
    ]


def _pause_grade(report: dict[str, Any], report_path: Path) -> dict[str, Any]:
    """The grade an operator pause shows (WO-PAUSE-AFTER-GRADE): values the
    attempt's report already carries, plus its path. Nothing is re-derived."""
    gates = report.get("failed_gates")
    problems = report.get("problems")
    grade: dict[str, Any] = {
        "report_path": str(report_path),
        "verdict": report.get("verdict"),
        "conformed": report.get("conformed"),
        # CUMULATIVE, kept verbatim from the grader: a failing check that sits in
        # a layer above the one graded this round is still in here. The scoped
        # subset is the SECOND key below, never a rewrite of this one.
        "failed_gates": [str(g) for g in gates] if isinstance(gates, list) else [],
        "failed_gates_scoped": _failed_gates_scoped(report.get("gate_results")),
        "n_problems": len(problems) if isinstance(problems, list) else 0,
    }
    results = report.get("results")
    if isinstance(results, dict):
        grade["results"] = {str(k): bool(v) for k, v in results.items()}
    return grade


def _live_cell_outcome(verdict: str | None, terminal_reason: str | None) -> str:
    """How the cell ENDED, in the one vocabulary ``cost.json`` already uses.

    ``cell.end`` is written from ``run_cell``'s ``finally``, which cannot see
    the graded report — only the verdict the adapter settled on and the
    termination reason. That is enough for five of the six endings; the sixth
    (``error_cap``) is raised by the campaign layer AFTER ``run_cell`` returns,
    so it is not reachable here and is deliberately not produced.

    Order matters: ``compactions_before_grade`` is decided before the verdict
    because an aborted-before-grade cell may still carry a ``FAIL`` verdict.
    """
    if terminal_reason == "compactions_before_grade":
        return "aborted_compaction"
    if verdict == "PASS":
        return "passed"
    if verdict == "FAIL":
        return "failed"
    if terminal_reason == "stopped":
        return "stopped"
    return "crashed"


def _cell_start_fields(
    harness: Any, *, serve_host_port: int, serve_url: str
) -> dict[str, Any]:
    """The ``cell.start`` fields for a harness.

    A harness with a screen (opencode) exposes an HTTP serve the board can
    attach to; ``cell.start`` carries ``serve_host_port``/``serve_url`` for it.
    A Pi cell has no opencode serve and no screen (``screen() == "none"``), so
    its record carries ``helper_view="none"`` and neither serve field.
    """
    statement = getattr(harness, "statement", None)
    helper_view = getattr(statement, "helper_view", None) or "none"
    fields: dict[str, Any] = {"helper_view": helper_view}
    screen_fn = getattr(harness, "screen", None)
    screen = screen_fn() if callable(screen_fn) else None
    if screen != "none":
        fields["serve_host_port"] = int(serve_host_port)
        fields["serve_url"] = serve_url
    return fields


def _assert_cell_start_handshake(
    harness: Any,
    *,
    harness_name: str,
    confirmed_version: str,
    confirmed_window: int,
) -> str:
    """Refuse a RUNNING harness that differs from what was confirmed for the cell.

    The two running values come from the live serve (two plain GETs:
    ``GET /api/info`` and ``GET /api/model``) — zero model tokens and no
    session. A mismatch stops the cell before its first brief, loudly and with
    both values shown, rather than running a stale or misbuilt serve. A probe
    that cannot read (``None``) is a mismatch too: never a silent fallback to
    the confirmed values. Returns the running version on a match.
    """
    running_version = harness.version_probe()
    running_window = harness.window_probe()
    if running_version is None or running_version != confirmed_version:
        raise RuntimeError(
            f"harness version mismatch before the first brief: confirmed "
            f"{harness_name} {confirmed_version}, running "
            f"{running_version!r} — stop and rebuild the worker image"
        )
    if running_window is None or running_window != confirmed_window:
        raise RuntimeError(
            f"harness window mismatch before the first brief: confirmed "
            f"{harness_name} {confirmed_window} tokens, running "
            f"{running_window!r} — stop and check the model config"
        )
    return running_version


def _assert_rule_fits(
    statement: HarnessStatement,
    *,
    pct: int | None,
    size: int,
    helpers: HelpersAtOnce | None = None,
) -> None:
    """Refuse a harness that can't carry the compaction rule in force.

    Also refuses a helpers-on run (``helpers`` not None) when the harness has
    no helpers (``statement.helpers == "none"``), with the one standard
    sentence from :func:`check_capabilities`. The start screen refuses the same
    way, from the same check. This one covers a run that never saw a start
    screen.
    """
    verdict = check_capabilities(statement, pct=pct, size=size, helpers=helpers)
    if verdict.blocked:
        raise RuntimeError(
            "the compaction rule can't run on this harness: "
            + "; ".join(problem.message for problem in verdict.refusals)
        )


class ChallengeRunner(
    UtilsMixin,
    SpendMixin,
    FeedbackMixin,
    TelemetryMixin,
    TransportMixin,
    BootstrapMixin,
    GradingMixin,
    UnmeasuredFlowMixin,
    PieceLoopMixin,
    ServeMixin,
    VariantRecordMixin,
    AgentRunner,
):
    def __init__(
        self,
        *,
        task_dir: Path,
        work_root: Path,
        model: str,
        variant: str = "a",
        resume_budget: int = 2,
        token_cap: int = 200000,
        gate_timeout_s: int = DEFAULT_GATE_TIMEOUT_S,
        #: Fraction of the GRADING CONTAINER's own resources to use for test
        #: workers. None leaves the container's default (lib/workers.mjs).
        grader_worker_target: float | None = None,
        completion_grace_s: int = 30,
        price: Price | None = None,
        spend_limit_usd: float | None = None,
        max_output_tokens: int | None = None,
        max_steps_per_attempt: int | None = None,
        reasoning_effort: str | None = None,
        model_base_url: str | None = None,
        model_key: str | None = None,
        model_upstream: str = "",
        # A setup's helpers may run on models of other providers: where each provider
        # is reached from the container, and the sidecar's routes there. The three
        # above are the short way to say the same for one model.
        base_urls: Mapping[str, str] | None = None,
        routes: Sequence[ModelRoute] | None = None,
        setup: SetupInUse | None = None,
        harness: str | None = None,
        session_id: str | None = None,
        agent: str = "build",
        logger: Any = None,
        progress: Callable[[str], None] | None = None,
        gate_roster_path: Path | str | None = None,
        compact_line: int | None = None,
        compact_source: str = "default",
        helpers: HelpersAtOnce | None = None,
        pause_after_grade: bool = False,
        source_commit: str | None = None,
        resume_checkpoint: Path | str | None = None,
        resume_phase: int | None = None,
        agent_events_path: Path | str | None = None,
    ) -> None:
        # WO-GATE-ROSTER: the campaign's gate roster, written once at cell start
        # by the sequencer. Passed to `report.mjs` so it can report which gates
        # did NOT run. None is legitimate (a run predating the artifact); the
        # gate report then says so rather than inferring an empty suite.
        # The run-level agent-events.jsonl a harness with its own event stream
        # writes neutral rows to (Pi); None derives it from the cell's run_dir
        # at cell start, guarded to the campaign layout.
        self._agent_events_path = (
            Path(agent_events_path) if agent_events_path is not None else None
        )
        self.gate_roster_path = (
            Path(gate_roster_path).expanduser().resolve()
            if gate_roster_path is not None
            else None
        )
        self.task_dir = Path(task_dir).expanduser().resolve()
        self.work_root = Path(work_root).expanduser().resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)

        self.model = str(model)
        # ── THE COMPACTION LINE ─────────────────────────────────────────────
        #
        # DECLARED BY THE OPERATOR, NEVER INFERRED HERE. A whole-number
        # percentage 1..99 of the model's context window, or None = off (never
        # compact). The send point in serve.py judges the end-of-turn fill
        # against it. The control plane computes the default from the model's
        # context window and puts it in the confirmation the operator reads;
        # the adapter is told the answer — deriving it here would be a SECOND
        # definition of the rule, free to disagree with the one the operator
        # confirmed. Defaults None (off) so every existing construction site
        # (tests, direct callers) keeps today's behaviour.
        self._compact_line = compact_line
        self._compact_source = compact_source
        self._helpers = helpers
        # Operator pause between grades (WO-PAUSE-AFTER-GRADE). Off by default:
        # the loop then behaves exactly as before — no hold file, no extra wait,
        # no new output. When on, the runner holds the cell after every graded
        # pass (round) and again at the very end (final), calling
        # `_hold_for_operator`. Decided entirely by this flag; the harness never
        # reads an env var for it (BENCH_HOLD_UI is deleted).
        self.pause_after_grade = bool(pause_after_grade)
        # ── RESUME FROM A CHECK-POINT (dev mode only) ───────────────────────
        #
        # The dev loop's step 6 (operator, 2026-11-11): after a grader fix, the run
        # continues from the check-point where the wrong grade was given —
        # never from zero. The cell's worktree is seeded with that check-point's
        # tree, every phase before `resume_phase` is taken as built, and
        # `resume_phase` itself starts at its GRADE (its build is the code in
        # the tree). The model gets a fresh session, so the first message it
        # receives re-hands the phase header and the spec so far.
        #
        # A RESUMED CELL IS NOT A MEASUREMENT: it skips the work before the
        # check-point, so it is only allowed with the operator pause (dev mode)
        # and it writes `resume.json` into its run dir to say what it is.
        self._setup = setup
        # The harness this run drives: the setup's harness wins over the
        # requested name, and with neither the no-setup default is used. The
        # factory refuses a name with no proven version.
        self._harness_name = resolve_harness(
            harness, setup_harness=getattr(self._setup, "harness", None)
        )
        self.resume_checkpoint: dict | None = None
        self.resume_phase: int | None = None
        if resume_checkpoint is not None:
            if not self.pause_after_grade:
                raise ValueError(
                    "a resumed cell is a dev-mode cell: resume_checkpoint needs "
                    "pause_after_grade"
                )
            meta = read_checkpoint(Path(resume_checkpoint))
            # BACKSTOP, Python side: a run recorded on an older harness cannot
            # be resumed — its check-point belongs to another harness. The
            # source cell is the check-point's grandparent
            # (``<cell>/checkpoints/cp-NN``) and its ``fingerprint.json``
            # records the harness as ``<name>@<version>``.
            source_cell = Path(resume_checkpoint).resolve().parent.parent
            try:
                recorded = json.loads(
                    (source_cell / "fingerprint.json").read_text(encoding="utf-8")
                )
                recorded_values = dict(recorded.get("values", {}))
                recorded_name = recorded.get("noted", {}).get("setup")
            except (OSError, ValueError, AttributeError, TypeError):
                recorded_values, recorded_name = {}, None
            harness_record = recorded_values.get("harness")
            recorded_harness_name = (
                harness_record.rsplit("@", 1)[0]
                if isinstance(harness_record, str) and harness_record
                else None
            )
            recorded_version = (
                harness_record.rsplit("@", 1)[-1]
                if isinstance(harness_record, str) and harness_record
                else None
            )
            if (
                not recorded_harness_name
                or not recorded_version
                or recorded_harness_name != self._harness_name
                or recorded_version != harness_version(self._harness_name)
            ):
                raise ValueError(
                    f"This run was made on an older {self._harness_name} and "
                    "cannot be resumed — start a new run."
                )
            changed = what_changed(
                recorded_values.get("setup"),
                self._setup_identity(),
                then_name=recorded_name,
                now_name=None if setup is None else setup.name,
            )
            if changed is not None:
                raise ValueError(f"This save can't be resumed: {changed}.")
            phase_k = (
                resume_phase if resume_phase is not None else meta.get("build_phase")
            )
            if not isinstance(phase_k, int) or phase_k < 1:
                raise ValueError(
                    f"check-point {meta['dir']} records no build phase — pass "
                    "resume_phase (the phase-plan index it was graded at)"
                )
            if (
                resume_phase is not None
                and isinstance(meta.get("build_phase"), int)
                and meta["build_phase"] != resume_phase
            ):
                raise ValueError(
                    f"resume_phase {resume_phase} contradicts check-point "
                    f"{meta['dir']}, which was graded at phase {meta['build_phase']}"
                )
            self.resume_checkpoint = meta
            self.resume_phase = phase_k
        elif resume_phase is not None:
            raise ValueError("resume_phase without resume_checkpoint")
        self.variant = str(variant)
        # Set once at cell start in _run_cell_impl (stable across attempts and
        # resumes); read by the serve-session create call and the first-run argv.
        self._cell_ts: int | None = None
        self._session_title: str | None = None
        # The run's own name (env OPENDYNO_RUN), set once in run_cell from the
        # run's timestamp tree ancestor and its label. Never in the fingerprint.
        self._opendyno_run: str = ""
        # The corpus identity this cell runs against. Produced by the campaign
        # layer and threaded in — never re-derived here: a number computed twice
        # is two numbers that can disagree. The commit is noted with the
        # fingerprint and is no part of it.
        self._source_commit = source_commit
        self.resume_budget = int(resume_budget)
        if self.resume_budget < 0:
            raise ValueError("resume_budget must be >= 0")
        self.gate_timeout_s = int(gate_timeout_s)
        if self.gate_timeout_s <= 0:
            raise ValueError("gate_timeout_s must be > 0")
        # Optional READ-ONLY overlay of the grader source over the image's
        # /gates, for a stale image that must not be rebuilt. ``None`` (the
        # default) grades the baked source. Set directly by a caller/test; no
        # constructor kwarg, because it is not an operator knob — it is a
        # workaround for one known-stale image, not a supported run condition.
        self.grader_gates_dir: Path | None = None
        # ONE LOOK AT THE GRADER IMAGE PER RUN, latched. None until the pin runs
        # (`_assert_grader_image_current_once`), then True (current) or False
        # (stale, or absent). Instance state because one cell grades many times
        # and the image cannot change mid-run: a second look would be a second
        # answer to a question already answered.
        self._grader_image_currency: bool | None = None
        # ── HOW MUCH OF THE MACHINE GRADING MAY USE ────────────────────────
        #
        # Passed INTO the container, never read from this host: the container
        # resolves its worker count from its own cgroup limits and this only
        # scales the fraction of them it takes. So the same setting means the
        # same thing on a laptop and on a build server, and no host's numbers
        # appear anywhere in the code.
        #
        # The operator sets it in the board's hamburger drawer. It changes how
        # LONG grading takes and must never change what it reports — the guard
        # for that is scripts/verify_worker_parity.py.
        self.grader_worker_target = (
            None if grader_worker_target is None else float(grader_worker_target)
        )
        if self.grader_worker_target is not None and not (
            0 < self.grader_worker_target <= 1
        ):
            raise ValueError("grader_worker_target must be in (0, 1]")
        # What the run's model costs, and the dollars after which the run is over.
        self.price = price
        self.spend_limit_usd = (
            None if spend_limit_usd is None else float(spend_limit_usd)
        )
        self.max_output_tokens = (
            None if max_output_tokens is None else int(max_output_tokens)
        )
        self.max_steps_per_attempt = (
            None if max_steps_per_attempt is None else int(max_steps_per_attempt)
        )
        resolved_reasoning_effort: str | None
        if reasoning_effort is not None:
            resolved_reasoning_effort = str(reasoning_effort)
        else:
            # No default effort (2026-08-09 directive): the worker request
            # shape must match the daily opencode driver, which sends no
            # reasoning field. Opt-in only via arg or BENCH_REASONING_EFFORT.
            env_reasoning_effort = os.getenv(_REASONING_EFFORT_ENV)
            if env_reasoning_effort is not None and env_reasoning_effort.strip():
                resolved_reasoning_effort = env_reasoning_effort.strip()
            else:
                resolved_reasoning_effort = None
        self.reasoning_effort = resolved_reasoning_effort
        # Where the run's models are: as the worker calls them (the sidecar), and the
        # sidecar's own routes with their keys.
        self.model_base_url = None if model_base_url is None else str(model_base_url)
        self._base_urls = dict(base_urls or {})
        self._routes = tuple(
            routes or [ModelRoute(EGRESS_MODEL_PORT, str(model_upstream), model_key)]
        )
        # Live-view topology: fixed serve ports for the persistent per-cell opencode
        # serve, defaulted from env consistent with config.RunConfig.
        self.serve_host_port = int(os.environ.get("BENCH_SERVE_HOST_PORT") or "8719")
        self.serve_container_port = int(
            os.environ.get("BENCH_SERVE_CONTAINER_PORT") or "4096"
        )
        self.session_id = None if session_id is None else str(session_id)

        # Serve-drive wiring (WO-WATCH-1E): the persistent per-cell serve
        # client and its cell-scoped session id, created at cell open when a live
        # serve is up. None until/unless a serve session is established.
        self._serve_client: HarnessClient | None = None
        self._harness: HarnessAdapter | None = None
        # Rebuilds the selected harness over a drive client's moment snapshot
        # (memoized transcript reads). Set at cell open with the proven version.
        self._harness_factory: Callable[[Any], HarnessAdapter] | None = None
        self._cell_session_id: str | None = None
        # Set to the selected harness's proven version before the fingerprint is
        # written, then confirmed against the running serve by the cell-start
        # handshake (same value on any cell that proceeds).
        self._harness_version: str | None = None
        # Piece-phase durable records; re-set per cell at `_run_cell_impl` start.
        self._piece_events: list[dict[str, Any]] = []
        self._piece_rollback_count = 0
        self._round_method: str | None = None

        self.logger = logger
        self._progress_cb = progress or _default_progress
        self._repo_root = _REPO_ROOT

        if self.variant != "a":
            raise ValueError("variant must be 'a'")
        if int(token_cap) < 1:
            raise ValueError("token_cap must be >= 1")
        if int(completion_grace_s) < 1:
            raise ValueError("completion_grace_s must be >= 1")
        if self.spend_limit_usd is not None:
            if self.spend_limit_usd <= 0:
                raise ValueError("spend_limit_usd must be > 0")
            if self._cost_usd({}) is None:
                raise ValueError(
                    f"a spend limit needs the price of {self.model} for input and "
                    "output: without them nobody can tell when it is reached"
                )
            for card in all_cards():
                if card.full_name == self.model:
                    continue
                if card.price.cost_usd({}) is None:
                    raise ValueError(
                        f"a spend limit needs the price of {card.full_name} for "
                        "input and output: without them nobody can tell when it "
                        "is reached"
                    )
        if self.max_output_tokens is not None and self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be > 0")
        if self.max_steps_per_attempt is not None and self.max_steps_per_attempt <= 0:
            raise ValueError("max_steps_per_attempt must be > 0")
        allowed_reasoning_efforts = {
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "none",
        }
        if (
            self.reasoning_effort is not None
            and self.reasoning_effort not in allowed_reasoning_efforts
        ):
            allowed = ", ".join(sorted(allowed_reasoning_efforts))
            raise ValueError(f"reasoning_effort must be one of: {allowed}")

        # The largest context this cell's session held, maxed over every drive
        # (serve.py) and stated on cell.end, so a last round that never reaches
        # grading still counts (1790258326: out of room at 256,688 after its
        # last attempt.end said 192,334). Reset when each cell's session opens.
        self._cell_context_peak: int | None = None

    @property
    def setup_reasoning_effort(self) -> str | None:
        """The level the setup's own files set, or None when it sets none.

        The raw level (each harness validates or notes its own). A run without a
        setup, or a setup whose info carries no level, sends nothing of its own.
        """
        if self._setup is None:
            return None
        return getattr(self._setup, "reasoning_effort", None)

    @property
    def effective_reasoning_effort(self) -> str | None:
        """The run's reasoning level: the setup's own wins over BENCH_REASONING_EFFORT."""
        return self.setup_reasoning_effort or self.reasoning_effort

    def _record_what_it_runs_on(self, run_dir: Path, built: ImageFingerprint) -> None:
        """Write the run's fingerprint before it runs (harness/fingerprint.py).

        Whatever can't be read raises: a run that can't say what it ran on must not run
        at all.
        """
        import harness.adapters.challenge as _pkg

        proven_version = harness_version(self._harness_name)
        if proven_version is None:
            raise ValueError(f"harness {self._harness_name!r} is not proven")
        self._harness_version = proven_version
        # The pinned harness's statement without a live client: its real helper
        # depth and its own at-once cap (Pi: 1 level, 3 at once; opencode: 2, none).
        statement = harness_statement(self._harness_name, model=self.model)
        helpers_at_once: HelpersAtOnce | None = self._helpers
        if helpers_at_once == UNLIMITED and isinstance(statement.helpers_at_once, int):
            helpers_at_once = statement.helpers_at_once
        agent_image = (
            self._setup.image
            if self._setup is not None
            else harness_image_name(self._harness_name, self._harness_version)
        )
        programs = {
            "agent": _pkg.programs_of(agent_image),
            "grader": _pkg.programs_of(grader_image_mod.IMAGE),
        }
        for whose, found in programs.items():
            # Beside the fingerprint, so that anybody can see which program differs.
            (run_dir / f"programs-{whose}.txt").write_text(
                "\n".join(found) + "\n", encoding="utf-8"
            )
        grader_built = _pkg.worker_image_fingerprint(grader_image_mod.IMAGE)
        write_cell_fingerprint(
            run_dir,
            cell_fingerprint(
                repo_root=self._repo_root,
                task_dir=self.task_dir,
                grader_dir=_GRADER_DIR,
                grader_image={
                    "image": grader_image_mod.IMAGE,
                    "source_digest": grader_image_mod.source_digest(
                        _GRADER_DIR,
                        self._repo_root / "images" / "grader" / "Dockerfile",
                    ),
                },
                grader_programs=programs["grader"],
                harness=f"{self._harness_name}@{self._harness_version}",
                worker_source_digest=harness_source_digest(
                    self._harness_name, self._harness_version
                ),
                worker_programs=programs["agent"],
                model_card=card_for(self.model).identity(),
                reasoning_effort=self.effective_reasoning_effort,
                compaction=line_text(
                    self._compact_line, model_limits(self.model)["context"]
                ),
                helpers=helpers_at_once,
                # The pinned harness's real helper depth (Pi 1, opencode 2).
                helper_levels=statement.helper_levels,
                limits={
                    "steps_per_attempt": self.max_steps_per_attempt,
                    "silence_s": DEFAULT_TURN_STALL_TIMEOUT_S,
                },
                container={
                    "cpus": WORKER_CPUS,
                    "memory": WORKER_MEMORY,
                    "processes": WORKER_PIDS_LIMIT,
                },
                setup=self._setup_identity(),
            ),
            noted={
                "model": self.model,
                "model_address": card_for(self.model).base_url,
                "setup": None if self._setup is None else self._setup.name,
                "agent_container": built.to_dict(),
                "grader_container": grader_built and grader_built.to_dict(),
                "commit": self._source_commit,
                "uncommitted_changes": git_status_dirty(self._repo_root),
                "spend_limit_usd": self.spend_limit_usd,
                "dev_mode": self.pause_after_grade,
                "computer": this_computer(),
            },
        )

    def _setup_identity(self) -> dict[str, Any] | None:
        """The setup as the fingerprint says it, or None for a run without one."""
        if self._setup is None:
            return None
        cards = {card.full_name: card for card in all_cards()}
        return self._setup.identity(
            agents={a: cards[model].served for a, model in agent_models().items()},
            cards=[card.identity() for card in cards.values()],
        )

    def _record_checkpoint(
        self,
        *,
        run_dir,
        worktree,
        attempt,
        phase,
        state_hash,
        run_label,
        build_phase=None,
        layer=None,
    ):
        entry = record_checkpoint(
            run_dir=run_dir,
            worktree=worktree,
            attempt=attempt,
            phase=phase,
            state_hash=state_hash,
            run_id=str(run_label),
            build_phase=build_phase,
            layer=layer,
            excluded=tool_dirs(worktree),
        )
        if entry is None:
            live = getattr(self, "_live", None)
            if live is not None:
                live.notice(
                    "harness",
                    "checkpoint_capture_failed",
                    level="warn",
                    cell_seq=getattr(self, "_cell_seq", None),
                    detail={"attempt": attempt, "phase": phase},
                )
        return entry

    def _compaction_failed_terminal(
        self,
        exc: CompactionFailureError,
        *,
        run_label: str,
        phase: str,
        attempt: int | None,
        session_id: str | None,
    ) -> None:
        """Surface a ``CompactionFailureError`` as an infrastructure fault.

        The harness's own compaction at the send point could not complete
        (``compaction_failed``) or a finished turn carried no size at all
        (``turn_size_missing``). That is the instrument failing, never a
        capability result: the cell ends with the reason as its terminal
        verdict, void and resumable from the last checkpoint. The live notice
        and progress line name the exact reason.
        """
        live = getattr(self, "_live", None)
        if live is not None:
            live.notice(
                "harness",
                exc.reason,
                level="error",
                cell_seq=getattr(self, "_cell_seq", None),
                session_id=session_id,
                detail={
                    "phase": phase,
                    "attempt": attempt,
                    "reason": exc.reason,
                },
            )
        self._progress(
            f"PROGRESS run_label={run_label} step={exc.reason} phase={phase} "
            f"attempt={attempt} action=end-cell"
        )

    def run_cell(
        self,
        run_label: str,
        run_dir: Path,
        task_id: str | None = None,
        run_identity: str | None = None,
    ) -> ChallengeCellResult:
        # One run-instance identity, normalized ONCE here so it is stable
        # across every attempt of this cell: the cell container is created
        # per CELL, not per attempt, and the grader name derives from the
        # same token. Concurrent run-instances therefore cannot collide.
        run_identity = run_identity or uuid.uuid4().hex[:12]
        # The challenge names itself: its directory is its id, so a second
        # challenge does not report under the example's name.
        task_id = task_id or self.task_dir.name
        # The run's own name: unique per run, identical across a resume.
        self._opendyno_run = opendyno_run_name(run_dir, run_label)
        # THE LIVE STREAM OPENS HERE, before any work, so `cell.start` (and the
        # session id on it) reaches a reader while the cell is still running
        # rather than after it ends. See docs/live-stream.md. Best-effort by
        # construction: a stream that cannot be written drops silently and the
        # cell is unaffected.
        self._live = LiveStream.for_run(run_dir, run_id=str(run_label))
        cell_seq = getattr(self, "_cell_seq", None)

        # `run.start` FIRST, so a reader that opens only this cell's stream has
        # the campaign context without going to the manifest. The roster is
        # stamped on by the sequencer (see run_cumulative.py) the same way
        # `_cell_seq` is — an adapter that predates it still works.
        self._live.emit(
            "run.start",
            task=str(task_id),
            roster=getattr(self, "_campaign_roster", None),
        )

        # ── THE CELL'S LIVENESS SIGNAL ──────────────────────────────────────
        #
        # Started before any work and stopped in a `finally`, so the stream
        # carries a beat for exactly as long as the cell is running and stops
        # the instant it is not. Everything downstream — the board's status
        # header included — derives "is this alive" from these beats and from
        # nothing else. See docs/live-stream.md.
        #
        # It cannot fail the cell: daemon thread, wrapped ticks, and `emit`
        # never raises. A beat that cannot be written stops the SIGNAL, which
        # correctly reads as a stall, not the RUN.
        self._heartbeat = Heartbeat(self._live, cell_seq=cell_seq)
        self._heartbeat.start()
        verdict = None
        terminal_reason = None
        terminal_exception = None
        # The pause total lives on the instance because `cell.end` is written
        # HERE, after `_run_cell_impl` has returned — a local of that method is
        # out of scope in this `finally`. Initialized before the call so the
        # terminal record can still carry a pause total when `_run_cell_impl`
        # raises before it starts accumulating.
        self._paused_seconds = 0.0
        try:
            # First-prompt tokens and tool calls, read outside the cell's wall time
            # (variant_record.py).
            self._variant_begin(run_label=run_label)
            result = self._run_cell_impl(
                run_label=run_label,
                run_dir=run_dir,
                task_id=task_id,
                run_identity=run_identity,
            )
            self._variant_finish(
                run_label=run_label,
                run_dir=run_dir,
                session_id=getattr(self, "_cell_session_id", None),
            )
            verdict = str(getattr(result, "verdict", "") or "") or None
            # THE FIELD IS `termination_reason`. This read `terminal_reason`,
            # which ChallengeCellResult does not have and never had, so the
            # getattr default won every time: `cell.end` carried NO terminal
            # reason for any cell that ended normally, and null values are
            # dropped from the stream by design, so the field was simply absent.
            # The one record that says WHY a cell ended was empty exactly when
            # the cell ended cleanly.
            terminal_reason = (
                str(getattr(result, "termination_reason", "") or "") or None
            )
            return result
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            # SIGINT lands here too (the board's Stop sends it), and a stopped
            # cell is a terminal state a reader must be able to see. Recorded,
            # never swallowed.
            #
            # A PYTHON CLASS NAME IS NOT IN THE TERMINATION VOCABULARY, so it is
            # not written into the same field as one. `terminal_reason` keeps the
            # vocabulary's own word for "the harness itself broke"; the class name
            # travels beside it as `terminal_exception`, where a reader can see it
            # is a different kind of fact. Writing `KeyboardInterrupt` into a
            # field whose other values are `gates_green` and `context_exhausted`
            # is how a vocabulary stops being one.
            # THE BOARD'S STOP IS NOT A HARNESS FAULT. It sends SIGINT, which
            # arrives as KeyboardInterrupt; recording it as harness_error voided
            # runs an operator had simply stopped (1789710421, 1789711588).
            terminal_reason = (
                "stopped" if isinstance(exc, KeyboardInterrupt) else "harness_error"
            )
            terminal_exception = type(exc).__name__
            raise
        finally:
            # THE BEAT STOPS BEFORE `cell.end` IS WRITTEN, so the last record in
            # the stream is the terminal one and no beat can arrive after it to
            # suggest the cell is still going.
            self._heartbeat.stop()
            # MEASURED WALL, derived from the epoch rather than from a clock
            # this `finally` does not have: `_cell_ts` is the cell's wall epoch
            # (set in `_run_cell_impl`, absent if the cell never got that far —
            # in which case the field is dropped rather than guessed). Paused
            # time is subtracted because it is not the cell's own time; the
            # same subtraction the result's `wall_seconds` makes.
            _cell_ts = getattr(self, "_cell_ts", None)
            _paused = getattr(self, "_paused_seconds", 0.0)
            measured_wall = None
            if _cell_ts is not None:
                measured_wall = round((time.time() - _cell_ts) - _paused, 3)
            self._live.emit(
                "cell.end",
                cell_seq=cell_seq,
                verdict=verdict,
                terminal_reason=terminal_reason,
                # The v2 terminal vocabulary, so a reader of the stream does not
                # have to re-derive "how did this end" from verdict + reason.
                outcome=_live_cell_outcome(verdict, terminal_reason),
                measured_wall_seconds=measured_wall,
                # Always present: a genuinely zero-pause cell says 0.0 rather
                # than staying silent, so "no pause" and "no record" differ.
                paused_seconds=round(_paused, 3),
                # Dropped when None, like every other null on this stream — so a
                # clean cell carries no exception field at all rather than an
                # empty one a reader has to interpret.
                terminal_exception=terminal_exception,
                # The cell's largest context, as opencode counts it (serve.py);
                # absent when no drive recorded one.
                context_peak=self._cell_context_peak,
                context_window=(
                    model_limits(self.model)["context"]
                    if self._cell_context_peak is not None
                    else None
                ),
            )

    @staticmethod
    def _mark_harness_resume(prev: _OpencodeRunStats | None) -> None:
        """Mark the previous invocation's last burned turn as harness-resumed.

        A follow-up ``opencode run --session <id>`` invocation (pass-injection
        or feedback) on the same session IS the retry of a turn the transport
        burned at the tail of the previous invocation. Mutates the shared
        anomaly dict so the cell ledger sees the linkage.
        """
        if prev is None or not prev.turn_anomalies:
            return
        last = prev.turn_anomalies[-1]
        if not last.get("retried"):
            last["retried"] = True
            last["retry_kind"] = "harness_resume"

    def _assert_grader_image_current_once(self) -> None:
        """ONE look at the grader image per run: refuse a STALE instrument.

        The grader image IS the instrument (`harness/grader_image.py`): it bakes
        the gate suite, so an image built from a different tree grades with
        gates nobody wrote here. Its digest is the content-addressed identity of
        what it baked, and ``report.mjs`` has no strict argv parse — an old
        image silently ignores a selector it does not know and runs a FULL
        grade, so staleness has to be refused rather than reported.

        WHY IT LATCHES. A cell grades once per phase and repairs between them;
        the image cannot change mid-run, and asking docker again per grade would
        be a second answer to a question already answered. ``None`` means
        "not looked yet"; after the first call it is True (current) or False
        (stale or absent) forever.

        A MISSING IMAGE IS NOT A STALE ONE. ``baked`` None means no image, or
        one the sanctioned builder did not make — a different failure, whose own
        message and remedy the per-grade availability guard already gives
        (`grader_run.assert_image_available`). It is recorded here as not
        current and NOT raised, so the failure is reported once, by the guard
        that owns it, rather than twice in two vocabularies.
        """
        if self._grader_image_currency is not None:
            return
        baked = grader_image_mod.image_digest(grader_image_mod.IMAGE)
        if baked is None:
            self._grader_image_currency = False
            return
        # The overlay (`grader_gates_dir`) is the source a pass actually grades
        # with when it is set, so THAT is what the image must match.
        live = grader_image_mod.source_digest(
            self.grader_gates_dir or _GRADER_DIR,
            self._repo_root / "images" / "grader" / "Dockerfile",
        )
        self._grader_image_currency = baked == live
        if not self._grader_image_currency:
            raise RuntimeError(
                f"the grading image {grader_image_mod.IMAGE} is STALE: it was "
                f"built from a different gate suite than the source on disk "
                f"(baked {baked}, live {live}). Grading in it would measure the "
                "candidate with an instrument nobody wrote in this tree, and an "
                "old image ignores a scope flag it does not know — the grade "
                "would not even be the one that was asked for. Build it with:\n"
                "    python3 scripts/rebuild_grader_image.py"
            )

    def _run_cell_impl(
        self,
        *,
        run_label: str,
        run_dir: Path,
        task_id: str,
        run_identity: str | None = None,
    ) -> ChallengeCellResult:
        # Defensive normalization for direct callers of _run_cell_impl (tests
        # call it without a run_identity): run_cell normalizes before it
        # forwards, so this only fires on a direct call. Without it, a None
        # would crash egress_container_name(None) (sha256 of None) or name the
        # cell container `bench-cell-{label}-None`.
        run_identity = run_identity or uuid.uuid4().hex[:12]
        # WO-LI15-I3B STAGE 3B: late-bound patch seams. Tests monkeypatch
        # DockerCell/docker_available/ServeClient/worker_image_fingerprint on
        # the PACKAGE (harness.adapters.challenge), so bind them as call-time
        # locals -- one read of the package attr per call -- and the patched
        # object is what runs. Never a module-top import here. (ServeClient is
        # read the same way by harness.adapters.harness_factory._build_opencode.)
        import harness.adapters.challenge as _pkg

        DockerCell = _pkg.DockerCell
        docker_available = _pkg.docker_available
        worker_image_fingerprint = _pkg.worker_image_fingerprint

        started = time.monotonic()
        # WO-PAUSE-AFTER-GRADE: seconds the cell spent HELD for operator review.
        # Accumulated across every round + final pause and excluded from
        # `wall_seconds`; also recorded beside it as `paused_seconds`.
        # INSTANCE attribute, not a local: `cell.end` is emitted from
        # `run_cell`'s `finally` and has to be able to read the total. Re-set
        # here so a DIRECT caller of `_run_cell_impl` (tests do) starts at zero.
        self._paused_seconds = 0.0
        # WO-STRIP-2b: capture the cell epoch ONCE so every surface of this
        # cell (serve session, first-run argv, result, status stream) carries
        # the identical deterministic title, stable across attempts/resumes.
        self._cell_ts = int(time.time())
        self._session_title = bench_session_title(self.variant, self._cell_ts)
        cell_cost_usd = 0.0
        run_dir = Path(run_dir).expanduser().resolve()
        run_dir.mkdir(parents=True, exist_ok=True)

        worktree = run_dir / "worktree"
        if worktree.exists():
            shutil.rmtree(worktree)
        worktree.mkdir(parents=True, exist_ok=True)

        # Every cell starts from the scaffold. The scaffold-copy literal is
        # LOAD-BEARING: the AGENTS.md ordering guard in
        # tests/test_challenge_serve_source_guards.py indexes on it verbatim.
        self._copy_tree_contents(self.task_dir / "scaffold", worktree)
        # No runtime/model block: naming the model back to itself is a tell
        # that something is driving it, and nothing downstream reads this.
        (worktree / "AGENTS.md").write_text(_WORKER_AGENTS_MD, encoding="utf-8")
        self._progress(
            f"PROGRESS run_label={run_label} step=worktree-seed "
            f"src={self.task_dir / 'scaffold'} "
            f"dst={worktree}"
        )
        # ── ISOLATION PREFLIGHT (1/2): the tree the model will edit ──────────
        #
        # The rmtree + re-seed above is a REMOVAL, not a check, and a partial
        # copy or a failed delete is silent. Assert here, while the worktree is
        # exactly scaffold + AGENTS.md and before `git init` or any container
        # exists, that not one file survives from a previous cell. Back-to-back
        # runs of the SAME model are the case where inherited work is both most
        # likely and least visible — the leftovers look plausible because the
        # same model wrote them.
        assert_clean_worktree(worktree=worktree, scaffold=self.task_dir / "scaffold")
        self._progress(
            f"PROGRESS run_label={run_label} step=isolation-worktree result=clean dst={worktree}"
        )
        if self.resume_checkpoint is not None:
            # After the clean assert, so the check still proves nothing leaked
            # in from a previous cell; the seed is the one deliberate import.
            seed_worktree_from_checkpoint(
                worktree=worktree, cp_dir=Path(self.resume_checkpoint["dir"])
            )
            (run_dir / "resume.json").write_text(
                json.dumps(
                    {
                        "resumed_from": self.resume_checkpoint["dir"],
                        "build_phase": self.resume_phase,
                        "checkpoint_attempt": self.resume_checkpoint.get("attempt"),
                        "checkpoint_state_hash": self.resume_checkpoint.get(
                            "state_hash"
                        ),
                        "measurement": False,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            self._progress(
                f"PROGRESS run_label={run_label} step=resume-seed "
                f"checkpoint={self.resume_checkpoint['dir']} "
                f"phase={self.resume_phase} result=exact"
            )

        session_id: str | None = None
        input_tokens_total = 0
        output_tokens_total = 0
        # KEPT SEPARATE FROM output_tokens_total ON PURPOSE. `output_tokens_total`
        # has folded reasoning into itself since this adapter was written, so the
        # persisted `work_output_tokens` is really output+reasoning and no record
        # ever carried the split. These three exist so the board can stack a bar
        # by real category. NOTHING is subtracted from the existing totals — the
        # scored numbers are byte-identical to before.
        reasoning_tokens_total = 0
        cache_read_total = 0
        cache_write_total = 0
        turns_total = 0
        provider_truncations_total = 0
        cap_cutoffs_total = 0
        cap_cutoffs_nudged_total = 0
        turn_anomalies_all: list[dict[str, Any]] = []
        unmetered_turns_total = 0
        unmetered_turn_wall_total = 0.0
        prev_run_stats: _OpencodeRunStats | None = None
        # `<worktree>.events.jsonl` USED TO BE DECLARED HERE and is gone: the
        # stdout transport that wrote it was deleted in the serve-only
        # migration, and its three readers have all been re-pointed or removed
        # (2026-09-04). `.user-events.jsonl` below is a DIFFERENT file with a
        # live writer (`_append_user_event`) — do not confuse the two.
        user_events_path = Path(f"{worktree}.user-events.jsonl")

        attempt_reports: list[dict[str, Any]] = []
        self._piece_events: list[dict[str, Any]] = []
        # Rollback count within the current piece phase; reset at each piece
        # phase start. The third-or-later failure tells EVERY measured finding,
        # earlier failures tell only the earliest.
        self._piece_rollback_count = 0
        final_report: dict[str, Any] = {}
        verdict = "FAIL"
        # WHAT THE CELL REPORTED AS "PASSES THAT WERE NOT GREEN": the SUM of the
        # failed grades each layer needed (a layer that passed first try adds 0,
        # as `attempt - 1` did when there was one end-of-cell grade). A terminal
        # path replaces it with its own word, exactly as before.
        attempts_to_green: int | str = 0
        termination_reason = "pending"
        # The build's completion rows, one per PHASE, concatenated across the
        # phase loop — the joined build the cell reports (and grades the all-or-
        # nothing WO-ABORT check on).
        chunk_reports: list[dict[str, Any]] = []
        # Transport resumes the cell performed. An exit-1 stream-incomplete build
        # is resumed in place, never re-driven from scratch, and every resume
        # anywhere in the sequence counts here.
        transport_resume_count = 0
        # PLAYER ORDER (stages.py): the checks the model was told about last
        # round, and the complaints it was told that have failed in every grade
        # since. "That fixed it" names only checks it was told about; the
        # second-sighting line goes only to a complaint it has heard and that
        # never went away.
        # Per COMPLAINT — (check, aspect) — so a complaint that is gone can be
        # reported fixed even while its check still fails on something asked
        # after it (stages.told_complaints_fixed).
        told_last_round: dict[str, tuple[str, str | None]] = {}
        # complaint -> the line the model was first told for it, so "that fixed
        # it" quotes what was actually said (feedback.py _build_pass_verdict).
        told_first_label: dict[str, str] = {}
        told_open: set[str] = set()
        # Complaints told ahead of the player's order because what they are about had
        # worked the round before (stages.player_view ``broke``). They stay told until
        # they are gone: heard of once and then dropped, a fault reads as fixed. By
        # complaint, not by check: another fault of the same check keeps its own turn.
        broke_open: set[str] = set()
        # THE ROUND BEFORE A RESTART. A resumed cell starts with no record, so nothing
        # could be said to have been working last time. When the check-point carries the
        # grade of the code before it (``previous-round.json``: that code, graded by
        # today's grader, so a check tightened since is never "working before"), the
        # first round is compared with that.
        round_before_resume = (
            self._round_before_resume() if self.resume_checkpoint is not None else None
        )
        # General-line parts told as their general line whose picture has stayed
        # wrong in every grade since: still the same part, even when the fault
        # inside it changed (feedback.py ``repeat_parts``).
        told_parts_open: set[str] = set()
        # How many phases the build SHOULD have run, for the completion rows
        # below: a phase that never got a turn has no report to count.
        build_chunk_expected: int = 0

        worker_killed_reason: str | None = None
        # All three are bound unconditionally below, before the cell context is
        # entered: there is one variant, so there is no path that reaches the graded
        # loop without a Docker cell, an image fingerprint and a live context.
        active_cell: DockerCell
        cell_context: DockerCell
        worker_image_identity: ImageFingerprint

        docker_ok, docker_detail = docker_available()
        if not docker_ok:
            raise RuntimeError(
                "Docker required for isolated worker; "
                f"docker preflight failed: {docker_detail}"
            )
        # WHAT THIS CELL RUNS ON: the setup image when there is a setup, else
        # the selected harness's own layer (never an opencode default).
        proven_version = harness_version(self._harness_name)
        if proven_version is None:
            raise ValueError(f"harness {self._harness_name!r} is not proven")
        worker_image = (
            self._setup.image
            if self._setup is not None
            else harness_image_name(self._harness_name, proven_version)
        )
        worker_image_identity = worker_image_fingerprint(worker_image)
        if worker_image_identity is None:
            raise RuntimeError(
                "Docker worker image missing. "
                "Build it with: .venv/bin/python scripts/rebuild_worker_image.py"
            )
        # ── THE GRADER IMAGE IS THE INSTRUMENT: PIN IT BEFORE THE BUILD ──────
        #
        # Once per run, latched (`_assert_grader_image_current_once`). Staleness
        # is refused HERE — before the first token is spent building — because
        # an old image silently ignores a scope flag it does not know and runs a
        # full grade: a cell that looked scoped and measured everything.
        self._assert_grader_image_current_once()
        self._record_what_it_runs_on(run_dir, worker_image_identity)
        sanitized_label = re.sub(r"[^a-zA-Z0-9_.-]", "-", run_label)
        container_name = f"bench-cell-{sanitized_label}-{run_identity}"
        stale_rm = subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True,
            text=True,
            check=False,
        )
        stale_detail = (stale_rm.stderr or stale_rm.stdout or "").strip()
        if stale_rm.returncode == 0:
            self._progress(
                "PROGRESS run_label="
                f"{run_label} step=docker-stale-remove name={container_name} detail={stale_detail or 'removed'}"
            )
        elif "no such container" in stale_detail.lower():
            self._progress(
                f"PROGRESS run_label={run_label} step=docker-stale-remove name={container_name} detail=already-absent"
            )
        else:
            raise RuntimeError(
                f"failed to remove stale docker container name={container_name}: "
                f"{stale_detail or f'exit={stale_rm.returncode}'}"
            )

        # ── ISOLATION PREFLIGHT (2/2): no container or session DB survives ──
        #
        # The `docker rm -f` above can exit 0 while a container lingers on a
        # wedged daemon, and the session-DB volume is removed later still.
        # Verify by asking docker what actually exists, by EXACT name only:
        # the variant's server is a separately-managed process whose survival
        # across runs is the experiment, and nothing here may enumerate or
        # delete beyond this one cell's two names.
        assert_no_docker_residue(container_name=container_name)
        self._progress(
            f"PROGRESS run_label={run_label} step=isolation-docker result=clean "
            f"container={container_name}"
        )
        self._progress(
            f"PROGRESS run_label={run_label} step=worker-isolation isolation=docker "
            f"image={worker_image} "
            f"image_id={worker_image_identity.image_id} "
            f"image_created={worker_image_identity.created} variant={self.variant} "
            f"container={container_name}"
        )
        self._init_worktree_git(worktree=worktree)
        # What is there before the setup's tools start is no folder of theirs.
        dirs_before = top_dirs(worktree)
        cell_config = self._build_cell_config(
            worktree=worktree,
            container_name=container_name,
            # Egress contract (harness/egress.py): the sidecar name is
            # derived from the run_identity token (sha256, DNS-safe by
            # construction) — NOT the sanitized container label — so it
            # matches the URL run_cumulative points the worker at.
            egress_host=egress_container_name(run_identity),
            opendyno_run=self._opendyno_run,
        )
        cell_context = DockerCell(
            cell_config,
            progress=self._progress,
        )

        with cell_context as managed_cell:
            if not isinstance(managed_cell, DockerCell):
                raise RuntimeError("docker worker context did not yield a DockerCell")
            active_cell = managed_cell
            self._write_worker_permission_config(worktree=worktree)

            # Live-view topology: start the persistent opencode serve for this
            # cell immediately after the container is entered, before the first
            # scored `opencode run`. Unconditional for both variants.
            active_cell.start_serve()
            self._progress(
                "PROGRESS step=live-view "
                f"serve=http://127.0.0.1:{self.serve_host_port} "
                f"attach_cmd='{founder_attach_command(self.serve_host_port)}'"
            )

            # WO-WATCH-1E: establish the serve-drive session and surface it so
            # the founder can attach without hunting.
            #
            # A FAILURE HERE IS A SCORED-CELL ABORT. It used to be survivable:
            # the session id stayed None and the entire cell ran down the
            # stdout subprocess path instead, producing a cell that had never
            # touched the transport every other cell uses. There is one
            # transport now, so no session means no cell.
            serve_base = f"http://127.0.0.1:{self.serve_host_port}"
            serve_password = getattr(active_cell, "serve_password", None)
            # The selected harness builds its own drive client + adapter pair.
            # The cell start supplies the exec seam (pi's in-container rpc) and
            # an empty extension tuple for now; the docker bootstrap wires the
            # makers' in-container extension path in a later chunk.
            agent_events_path = getattr(self, "_agent_events_path", None) or (
                agent_events_path_for_cell(run_dir)
            )
            client, harness = build_harness(
                self._harness_name,
                serve_base=serve_base,
                password=serve_password() if callable(serve_password) else None,
                exec_argv=getattr(active_cell, "exec_argv", None),
                model=self.model,
                version=self._harness_version,
                extension_paths=(),
                agent_events_path=agent_events_path,
                live_stream=getattr(self, "_live", None),
                hermes_config_yaml=getattr(cell_config, "hermes_config_yaml", ""),
                hermes_helpers_model=getattr(cell_config, "hermes_helpers_model", ""),
                aux_usage_path=str(run_dir / "aux-usage.jsonl"),
            )
            self._serve_client = client
            self._harness = harness
            self._harness_factory = harness_factory_for(
                self._harness_name,
                model=self.model,
                version=self._harness_version,
            )
            # ── THE CELL-START HANDSHAKE: THE RUNNING HARNESS IS THE INSTRUMENT ─
            #
            # Before the serve sees its first POST — no session, no brief, zero
            # model tokens — ask the RUNNING serve for its version
            # (`GET /api/info`) and the served model's window
            # (`GET /api/model`), and compare both with what the worker
            # image and the model config confirmed. A mismatch (or a probe that
            # cannot read) STOPS the cell loudly, both values shown — a stale or
            # misbuilt serve must never run silently. Mirrors the grader-image
            # latch above (`_assert_grader_image_current_once`).
            confirmed_version = self._harness_version
            self._harness_version = _assert_cell_start_handshake(
                harness,
                harness_name=self._harness_name,
                confirmed_version=confirmed_version,
                confirmed_window=model_limits(self.model)["context"],
            )
            refusal = refusal_text(self._harness_name, self._harness_version)
            if refusal is not None:
                raise RuntimeError(refusal)
            _assert_rule_fits(
                harness.statement,
                pct=self._compact_line,
                size=model_limits(self.model)["context"],
                helpers=self._helpers,
            )
            resume_session_id = getattr(self, "_hermes_resume_session_id", None)
            try:
                if resume_session_id is not None:
                    cell_session_id = self._serve_client.resume_session(
                        resume_session_id
                    )
                else:
                    cell_session_id = self._serve_client.create_session(
                        title=self._session_title
                    )
            except ServeClientError as exc:
                self._progress(
                    f"PROGRESS run_label={run_label} step=live-view "
                    f"status=abort reason=session_create_failed detail={exc}"
                )
                raise ServeTransportError(
                    f"could not create the serve session at {serve_base} "
                    f"({exc}) — the benchmark has one transport and this cell "
                    "cannot run without it"
                ) from exc
            self._cell_session_id = cell_session_id
            if self._setup is not None:
                self._wait_for_the_setup(
                    active_cell,
                    self._serve_client,
                    run_label=run_label,
                    before=dirs_before,
                )
            # The unmeasured flow's operator pause reads the cell context from
            # the runner instance (`self._active_cell`, `self._run_label`, and
            # `self._cell_session_id` above). Set once, before every graded
            # loop, so each pause names the same cell and serve session.
            self._active_cell = managed_cell
            self._run_label = run_label
            self._cell_context_peak = None
            # ── LIVE: THE JOIN KEY, PUBLISHED AT THE MOMENT IT EXISTS ───
            # Every consumer keys on session_id. Until this record existed
            # the only place it appeared was predicate-outcomes.jsonl,
            # written after the whole campaign exits — so the learning panel
            # resolved `unresolved` for entire runs. This is that fix: the
            # id is on the stream before the model takes a single turn.
            if getattr(self, "_live", None) is not None:
                self._live.emit(
                    "cell.start",
                    cell_seq=getattr(self, "_cell_seq", None),
                    session_id=cell_session_id,
                    variant=str(getattr(self, "variant", "") or "") or None,
                    model=str(getattr(self, "model", "") or "") or None,
                    **_cell_start_fields(
                        harness,
                        serve_host_port=int(self.serve_host_port),
                        serve_url=serve_base,
                    ),
                )
            self._progress(
                "PROGRESS step=live-view "
                f"session_id={cell_session_id or 'none'} serve={serve_base} "
                f"attach_cmd='{founder_attach_command(self.serve_host_port, cell_session_id)}'"
            )
            if cell_session_id is not None:
                try:
                    marker = worktree.parent / "live-view.txt"
                    marker.write_text(
                        f"session_id={cell_session_id}\n"
                        f"attach_cmd={founder_attach_command(self.serve_host_port, cell_session_id)}\n"
                        f"serve=http://127.0.0.1:{self.serve_host_port}\n",
                        encoding="utf-8",
                    )
                    self._progress(f"PROGRESS step=live-view marker={marker}")
                except OSError as exc:
                    self._progress(
                        f"PROGRESS step=live-view marker_write_failed detail={exc}"
                    )

            # THE PACK IS THE PLAN. `phases()` is the challenge's own
            # declaration (prompts/phase-plan.json): order, names, and the
            # grader layer each phase is graded against. Nothing below counts
            # phases or knows which of them carry a layer.
            pack = PromptPack(self.task_dir / "prompts")
            phases = pack.phases()
            build_chunk_expected = len(phases)
            # The whole number of phases in the run's plan, cached once here
            # (not recomputed per emit) so `phase.start` and every later record
            # can carry `phase_total` without re-reading/parsing
            # phase-plan.json.
            self._phase_total = build_chunk_expected
            first_piece_index = next(
                (p.index for p in phases if p.rollback is not None), None
            )
            # THE FIRST PHASE EACH CHECK IS GRADED AT, from the plan itself.
            # A phase's OWN ``checks`` are disjoint across phases (0 cross-phase
            # duplicates), so the first phase that declares an id is where that
            # check is first graded. This is the phase-index replacement for the
            # retired per-layer question, and it is what "did the previous round
            # even grade this check?" is answered with. First phase wins.
            first_phase_of_check: dict[str, int] = {}
            for plan_phase in phases:
                for ident in plan_phase.checks:
                    first_phase_of_check.setdefault(ident, plan_phase.index)
            # THE LAST PHASE THIS CELL ACTUALLY REACHED, held OUTSIDE the loop
            # below because the FINAL pause fires after it. A `for` variable is
            # not a scope: if the loop never ran (a budget stop before the first
            # phase), reading `phase` there would raise NameError, and the pause
            # that must still label the cell would crash instead. None means "no
            # phase was reached" and the label is then simply absent.
            last_phase: Phase | None = None
            # Only a character count for the launch line below — the cell is
            # driven phase-by-phase over serve, one build message at a time.
            task_prompt = pack.whole_spec()
            self._progress(
                f"PROGRESS run_label={run_label} step=worker-launch-start mode=real model={self.model} "
                f"prompt_chars={len(task_prompt)} prompt_chunks={len(phases)} "
                "prompt_delivery=stdin"
            )
            if phases:
                # ── THE OWNER'S SEQUENCE, ONE PHASE AT A TIME ───────────────
                #
                # The pack's declaration is the only thing that orders the phases
                # (harness/prompt_pack.py): three backend phases, the pieces the
                # board is built in, then gameplay and wiring, the only two with a
                # grader layer. Nothing here counts
                # phases or knows which of them carry a layer — `phase.layer`
                # is the declaration read back, so the two `--layer 3` passes
                # (after "Layer 3 — gameplay" and again after "Wire and
                # verify") fall out of the data rather than a special case.
                #
                # PER PHASE: drive that phase's build message over the one serve
                # session, then grade what the plan says this phase is graded
                # by — its cumulative check set (`--checks`, all phases up to
                # this one) AND, when the phase declares one, its `--layer N`.
                # Troubleshoot until that grade PASSes before the next phase is
                # built. A BACKEND phase declares no layer: it is graded by its
                # check set alone, or — when it declares no checks either —
                # built and compacted with nothing to grade.
                #
                # A SCOPE ADVANCES ONLY ON ITS PASS. Building layer 2 over
                # layer 1's unresolved failures would measure a task nobody was
                # asked for: the model is told one layer at a time, and repaired
                # one layer at a time.
                #
                # ONE TRANSPORT, AND NO SALVAGE. A transport fault in any
                # phase's build used to restart the whole build on the stdout
                # path with all chunks JOINED INTO ONE PROMPT. That is not the
                # same experiment — the phase boundaries are where the
                # compactions happen — so it aborts.
                attempt = 0
                # Set by every path that ends the CELL rather than ending one
                # troubleshooting stretch. `break` leaves the innermost `while`,
                # so a terminal verdict marks this and the phase loop honours it.
                cell_terminal = False

                for phase in phases:
                    # "THAT FIXED IT" STAYS IN ITS OWN PHASE: "drop it". The round
                    # that fixed a phase's last complaint
                    # passed, so nothing was told; carried over, the note opened
                    # the next phase that failed, however many phases later (run
                    # 1798026479: a cube rule fixed in phase 3 was reported fixed
                    # in phase 10, under the checkers).
                    told_last_round = {}
                    last_phase = phase
                    if phase.rollback is not None:
                        self._piece_rollback_count = 0
                    if self._serve_client is None or self._cell_session_id is None:
                        raise ServeTransportError(
                            "no serve session for the chunked build — the "
                            "benchmark has one transport and there is no second "
                            "way to run this cell"
                        )
                    self._progress(
                        f"PROGRESS run_label={run_label} step=build-phase-start "
                        f"phase={phase.index} name='{phase.name}' "
                        f"layer={'none' if phase.layer is None else phase.layer}"
                    )
                    # A RESUMED CELL (``resume_phase``) TAKES EVERY PHASE UP TO
                    # AND INCLUDING ITS CHECK-POINT'S AS BUILT: that code is the
                    # seeded tree. Its completion row says "seeded", never
                    # "complete" — nothing was driven here. The check-point's own
                    # phase then goes straight to its grade below.
                    seeded = (
                        self.resume_phase is not None
                        and phase.index <= self.resume_phase
                    )
                    if seeded:
                        chunk_reports.append(
                            {"chunk": phase.index, "exit_code": 0, "seeded": True}
                        )
                        self._progress(
                            f"PROGRESS run_label={run_label} step=build-phase-seeded "
                            f"phase={phase.index} name='{phase.name}'"
                        )
                        if phase.index < self.resume_phase:
                            continue
                        # The check-point's phase repairs in the cell's own
                        # fresh serve session — no build drive handed one back.
                        session_id = self._cell_session_id
                        if phase.rollback is not None:
                            self._adopt_good_history(
                                run_dir=run_dir, worktree=worktree, phase=phase
                            )
                    if not seeded:
                        if phase.index == first_piece_index:
                            self._start_pieces(run_dir=run_dir, worktree=worktree)
                        build_prompt = pack.build_step_message(phase.index)
                        if phase.rollback is not None:
                            piece_state_before = _snapshot_state_hash(worktree)
                            piece_head_before = git_head(worktree)
                            if phase.index == first_piece_index:
                                build_prompt = (
                                    pack.text("pieces/plan.md") + "\n\n" + build_prompt
                                )
                            build_prompt += "\n\n" + pack.text("pieces/commit.md")
                        self._round_method = None
                        try:
                            build_run = self._run_serve_chunked(
                                active_cell=active_cell,
                                client=self._serve_client,
                                harness=self._harness,
                                harness_factory=self._harness_factory,
                                session_id=self._cell_session_id,
                                prompts=[build_prompt],
                                phase_index=phase.index,
                                phase_label=phase_label(phase, "build"),
                                run_label=run_label,
                                sidecar_path=user_events_path,
                                prior_cost_usd=cell_cost_usd,
                                kill_hook=active_cell.kill_worker_processes,
                                kill_shell=getattr(active_cell, "kill_shell", None),
                                code_state=(
                                    None
                                    if phase.only_checks
                                    else lambda: _code_state(worktree)
                                ),
                            )
                        except ServeTransportError:
                            raise
                        except CompactionFailureError as exc:
                            verdict = "FAIL"
                            attempts_to_green = exc.reason.upper()
                            termination_reason = exc.reason
                            self._compaction_failed_terminal(
                                exc,
                                run_label=run_label,
                                phase=f"initial-chunk-{phase.index}",
                                attempt=None,
                                session_id=self._cell_session_id,
                            )
                            cell_terminal = True
                            break
                        except Exception as exc:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=serve-drive "
                                f"phase=initial-chunk-{phase.index} status=abort "
                                f"reason=exception detail={exc}"
                            )
                            raise ServeTransportError(
                                f"the chunked build failed on the serve transport "
                                f"({exc}) — aborting rather than salvaging it by "
                                "another route"
                            ) from exc
                        self._progress(
                            f"PROGRESS run_label={run_label} step=serve-drive "
                            f"phase=initial-chunk-{phase.index} status=used"
                        )
                        # THE DRIVER NUMBERED ITS ONE PROMPT "1". A completion row's
                        # `chunk` is the PHASE, not the prompt's position inside a
                        # single-prompt call — otherwise seven phases fold into
                        # seven rows all claiming chunk 1, six of them reported
                        # `not_reached`.
                        for row in build_run.chunk_reports or ():
                            chunk_reports.append({**row, "chunk": phase.index})
                        cell_cost_usd += build_run.cost_usd
                        session_id = build_run.session_id
                        input_tokens_total += build_run.input_tokens
                        output_tokens_total += (
                            build_run.output_tokens + build_run.reasoning_tokens
                        )
                        reasoning_tokens_total += build_run.reasoning_tokens
                        cache_read_total += build_run.cache_read_tokens
                        cache_write_total += build_run.cache_write_tokens
                        turns_total += build_run.turns
                        provider_truncations_total += build_run.provider_truncations
                        cap_cutoffs_total += build_run.cap_cutoffs
                        cap_cutoffs_nudged_total += build_run.cap_cutoffs_nudged
                        turn_anomalies_all.extend(build_run.turn_anomalies)
                        unmetered_turns_total += build_run.unmetered_turns
                        unmetered_turn_wall_total += build_run.unmetered_turn_wall_s
                        prev_run_stats = build_run
                        worker_killed_reason = build_run.killed_reason
                        self._progress(
                            f"PROGRESS run_label={run_label} step=worker-launch-end "
                            f"mode=real phase={phase.index} exit={build_run.exit_code} "
                            f"killed={build_run.killed_reason or 'none'} "
                            f"turns={build_run.turns} input={build_run.input_tokens} "
                            f"output={build_run.output_tokens} "
                            f"reasoning={build_run.reasoning_tokens} "
                            f"session_id={session_id or 'none'} "
                            f"cost_usd={build_run.cost_usd:.4f} "
                            f"cell_cost_usd={cell_cost_usd:.4f}"
                        )

                        # A PHASE THAT DID NOT FINISH ENDS THE CELL: it is not
                        # graded, and the next phase is never built on top of it.
                        # In the one-build flow a broken build was still graded
                        # (D-GATE-COUPLE: gates run regardless of
                        # `termination_reason`) because there was exactly one
                        # end-of-cell grade and its evidence was worth having. That
                        # reason does not survive the sequence: layer 1 graded
                        # against a backend that never finished reports failures the
                        # model was never given a chance to avoid, and layer 2 built
                        # over a dead layer 1 measures nothing at all.
                        if build_run.killed_reason == WORKER_DIED:
                            verdict = "FAIL"
                            attempts_to_green = "WORKER_DIED"
                            termination_reason = WORKER_DIED
                            cell_terminal = True  # grade nothing: the worker is gone
                        elif build_run.killed_reason == INSTRUMENT_FAULT:
                            # The harness's own transport (Pi's RPC stdio
                            # stream) broke mid-build: the session can never be
                            # observed again, so grade nothing and end the run.
                            verdict = "FAIL"
                            attempts_to_green = "INSTRUMENT_FAULT"
                            termination_reason = INSTRUMENT_FAULT
                            cell_terminal = True
                        elif build_run.context_exhausted:
                            # The genuine residual: the session raised
                            # ContextOverflowError, i.e. it was too large to compact
                            # at all. A build that merely filled its context was
                            # compacted and kept going, so it never arrives here.
                            verdict = "FAIL"
                            attempts_to_green = "CONTEXT_EXHAUSTED"
                            termination_reason = CONTEXT_EXHAUSTED
                            self._progress(
                                f"PROGRESS run_label={run_label} "
                                f"step=context-exhausted-stop phase=build graded=0"
                            )
                            cell_terminal = True
                        elif build_run.spend_limit_reached:
                            verdict = "FAIL"
                            attempts_to_green = "SPEND_LIMIT"
                            termination_reason = SPEND_LIMIT
                            cell_terminal = True
                        elif (
                            build_run.exit_code not in (0, None)
                            and build_run.killed_reason not in _HARNESS_LIMIT_REASONS
                        ):
                            # D-EXIT1-TERMINAL: stream-incomplete is transport, not
                            # terminal. Resume from checkpoint and keep building.
                            if (
                                build_run.exit_code == 1
                                and self._detect_stream_incomplete(build_run)
                            ):
                                self._progress(
                                    f"PROGRESS run_label={run_label} "
                                    f"step=transport-stoppage "
                                    f"phase=initial-chunk-{phase.index} exit_code=1 "
                                    "finish_reason=stream-incomplete "
                                    f"resume_budget={self.resume_budget} "
                                    f"session_id={build_run.session_id or 'none'}"
                                )
                                build_run = _OpencodeRunStats(
                                    input_tokens=build_run.input_tokens,
                                    output_tokens=build_run.output_tokens,
                                    reasoning_tokens=build_run.reasoning_tokens,
                                    turns=build_run.turns,
                                    session_id=build_run.session_id,
                                    killed_reason=None,
                                    exit_code=None,
                                    cost_usd=build_run.cost_usd,
                                    spend_limit_reached=build_run.spend_limit_reached,
                                    provider_truncations=build_run.provider_truncations,
                                    cap_cutoffs=build_run.cap_cutoffs,
                                    cap_cutoffs_nudged=build_run.cap_cutoffs_nudged,
                                    context_peak_tokens=build_run.context_peak_tokens,
                                    resume_count=1,
                                    turn_anomalies=build_run.turn_anomalies,
                                    unmetered_turns=build_run.unmetered_turns,
                                    unmetered_turn_wall_s=build_run.unmetered_turn_wall_s,
                                )
                                if self.resume_budget > 0:
                                    self._progress(
                                        f"PROGRESS run_label={run_label} "
                                        f"step=transport-resume-allowed "
                                        f"phase=initial-chunk-{phase.index} "
                                        f"resume_count=1 budget={self.resume_budget}"
                                    )
                            else:
                                verdict = "FAIL"
                                attempts_to_green = "FAIL"
                                termination_reason = "harness_error"
                                cell_terminal = True
                        transport_resume_count += build_run.resume_count
                        if cell_terminal:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=build-phase-end "
                                f"phase={phase.index} graded=0 "
                                f"termination_reason={termination_reason}"
                            )
                            break

                        if phase.rollback is not None:
                            # The build turn runs BEFORE the grade loop increments
                            # `attempt`, so the running value is the label here;
                            # it only names the live record.
                            self._piece_commit_after_turn(
                                run_dir=run_dir,
                                worktree=worktree,
                                run_label=run_label,
                                phase=phase,
                                turn_kind="build",
                                state_before=piece_state_before,
                                head_before=piece_head_before,
                                attempt=attempt,
                            )

                        # WO-ABORT: a phase whose own completion row is not
                        # `complete` is an incomplete build — abort, never grade,
                        # never advance. Folded up to THIS phase, so earlier phases
                        # are re-checked while a later phase's absence cannot trip
                        # it. A resumed stream-incomplete build is skipped, as
                        # before: its row records the transport fault already
                        # handled above.
                        if build_run.resume_count == 0:
                            completion = build_chunk_completion(
                                chunk_reports=tuple(chunk_reports),
                                expected=phase.index,
                            )
                            incomplete = [
                                row
                                for row in completion
                                if row["state"] not in ("complete", "seeded")
                            ]
                            if incomplete:
                                detail = ", ".join(
                                    f"chunk {row['chunk']} {row['state']}"
                                    for row in incomplete
                                )
                                raise IncompleteBuildError(
                                    f"chunked build incomplete: {detail} "
                                    f"(expected {build_chunk_expected} chunks)"
                                )

                    # WHAT THIS PHASE IS GRADED BY: its own checks PLUS every
                    # earlier phase's (the grade-K rule, one place —
                    # `PromptPack.cumulative_checks`). Computed BEFORE the skip
                    # because a BACKEND phase (layer None) that declares checks
                    # is graded like any other: it is built, then this set is
                    # graded, and it repairs until it passes.
                    checks = pack.cumulative_checks(phase.index)
                    if phase.layer is None and not checks:
                        # BACKEND PHASE WITH NOTHING TO GRADE: built and
                        # compacted, and there is no check set to measure it by.
                        self._progress(
                            f"PROGRESS run_label={run_label} step=build-phase-end "
                            f"phase={phase.index} graded=0 layer=none checks=0"
                        )
                        continue

                    # ONE ROSTER FOR THE WHOLE CELL, BEFORE THE FIRST GRADED
                    # PASS. A layered grade reads it to say which gates never
                    # ran (grader/report.mjs); a campaign that already wrote one
                    # keeps its roster — it is the denominator every grade in
                    # the campaign is compared against, so it is written once
                    # and never re-baselined.
                    self._ensure_gate_roster(run_dir=run_dir, run_label=run_label)

                    # THE ARM IS RE-ARMED AT THE START OF EVERY
                    # TROUBLESHOOTING STRETCH. The 2-compactions rule counts
                    # opencode's self compactions during the round's drive, and a
                    # build step never counts. Carrying a previous layer's arm into
                    # this one would charge this layer's repair for a drive it did
                    # not cause.
                    compaction_watermark: int | None = None
                    # EDGE-TRIGGERED SPEC RE-HAND, ARMED FROM ONE SOURCE.
                    # A RESUMED phase only: it opens a FRESH session with nothing
                    # in it, so its first message must still carry the phase
                    # header and the spec so far. A COMPACTION — the harness's own
                    # build summarize, or a live `session.compaction.ended` — no longer
                    # re-hands the spec: a compacted model reads the problems as
                    # the task, so the next message is the problems, composed
                    # exactly as any other round composes them. The flag is
                    # consumed (and cleared) by the very next feedback composition,
                    # so it never repeats on the following rounds.
                    spec_rehand_pending = (
                        self.resume_phase is not None
                        and phase.index == self.resume_phase
                    )
                    # The attempt number this layer's FIRST grade will take, so
                    # `attempts_to_green` can count this layer's failed grades
                    # (0 when it passes first try) on top of the cell total.
                    layer_first_attempt = attempt + 1
                    # Failing grades in a row with nothing true to tell.
                    nothing_to_tell = 0
                    while True:
                        attempt += 1
                        report_json = run_dir / f"attempt-{attempt}-report.json"
                        gate_log = run_dir / f"attempt-{attempt}-gate.log"
                        self._progress(
                            f"PROGRESS run_label={run_label} step=gate-attempt-start attempt={attempt} target={worktree}"
                        )
                        # BEFORE GRADING on a harness that does not account for
                        # a helper's background jobs: wait for and end any
                        # background program a helper left in the cell, inside
                        # the container, and say so in the run's log.
                        try:
                            # Inside the try: a failed process-table read raises
                            # InstrumentFaultError, which the handler below maps
                            # to termination_reason=instrument_fault.
                            self._sweep_leftover_background_programs(
                                active_cell=active_cell,
                                harness=harness,
                                run_label=run_label,
                            )
                            # THE SCOPE IS A GRADER ARGUMENT, NEVER AN ENV VAR:
                            # `--layer N` and `--checks <ids>` together scope the
                            # pass to what this phase is graded by, so an
                            # earlier phase's grade cannot report a later one's
                            # check the model has not been asked for yet. The two
                            # add (grader/gate-results.mjs gateInScope), so a
                            # layered phase still grades layer 1..N while every
                            # phase ALSO re-grades the checks its predecessors
                            # declared.
                            report = self._grade_measured(
                                worktree=worktree,
                                report_path=report_json,
                                log_path=gate_log,
                                attempt=attempt,
                                run_identity=run_identity,
                                layer=phase.layer,
                                checks=checks,
                                gates_dir=self.grader_gates_dir,
                            )
                        except GateTimeoutError as exc:
                            # A STALL IS NOT A VERDICT (WO-FEEDBACK-1).
                            #
                            # This exception was raised and never caught anywhere in the
                            # repo, so a timed-out gate propagated out of run_cell and
                            # ABORTED THE CAMPAIGN. The evidence existed (gate log,
                            # `step=gate-timeout`) but never reached the scored
                            # artifacts, so the canonical impractical-not-impossible
                            # event was the one outcome the record could not express.
                            #
                            # The gate was KILLED: nothing was measured. That is not the
                            # model failing, and it must never be recorded as such —
                            # hence its own termination_reason, and an
                            # `attempts_to_green` that says so in words rather than
                            # borrowing FAIL.
                            verdict = "FAIL"
                            attempts_to_green = "GATE_TIMEOUT"
                            termination_reason = "gate_timeout"
                            self._progress(
                                f"PROGRESS run_label={run_label} step=gate-timeout-recorded "
                                f"attempt={attempt} termination_reason=gate_timeout detail={exc}"
                            )
                            # Computed once for both consumers: the attempt
                            # record and the check-point.
                            attempt_state_hash = _snapshot_state_hash(worktree)
                            attempt_reports.append(
                                {
                                    # A terminal row names its phase too: this
                                    # attempt is still an attempt in a phase,
                                    # and a row without one cannot be placed.
                                    **phase_label(
                                        phase,
                                        "build"
                                        if attempt == layer_first_attempt
                                        else "troubleshooting",
                                    ),
                                    "attempt": attempt,
                                    "verdict": "FAIL",
                                    "conformed": False,
                                    "n_problems": 0,
                                    # Empty, NOT populated with the suite: no gate
                                    # failed, the runner was killed before it could
                                    # say. Inventing failures here would attribute a
                                    # harness death to the model.
                                    "failed_gates": [],
                                    # None, not [] — "not published" rather than
                                    # "published and empty" (invariants I-2 / I-4).
                                    "gate_results": None,
                                    "gate_totals": None,
                                    "state_hash": attempt_state_hash,
                                    "state_alg": STATE_ALG,
                                    "gate_timeout": True,
                                    "parity_pending": True,
                                }
                            )
                            self._record_checkpoint(
                                run_dir=run_dir,
                                build_phase=phase.index,
                                layer=phase.layer,
                                worktree=worktree,
                                attempt=attempt,
                                phase=(
                                    "initial"
                                    if attempt == 1
                                    else f"feedback-{attempt - 1}"
                                ),
                                state_hash=attempt_state_hash,
                                run_label=run_label,
                            )
                            cell_terminal = True
                            break
                        except InstrumentFaultError as exc:
                            # A GRADING PASS THAT MEASURED NOTHING, TWICE. _grade_measured
                            # already regraded once: an unreadable report or a pass the
                            # grader itself marked not gradable. On a piece phase the
                            # operator is asked (the model is told nothing); releasing
                            # that pause grades again and never voids the cell — only
                            # stopping the run ends it. A non-piece phase has no pause,
                            # so twice-unmeasured on the same code stays the
                            # instrument's failure (void) and says why.
                            piece_fault = phase.rollback is not None
                            if piece_fault:
                                self._instrument_fault_pause(
                                    f"the grader could not grade this code: {exc}",
                                    run_label=run_label,
                                    run_dir=run_dir,
                                    worktree=worktree,
                                    active_cell=active_cell,
                                    session_id=session_id,
                                    attempt=attempt,
                                    phase=phase,
                                    grade_kind="troubleshooting",
                                    attempt_reports=attempt_reports,
                                )
                            else:
                                verdict = "FAIL"
                                attempts_to_green = "INSTRUMENT_FAULT"
                                termination_reason = INSTRUMENT_FAULT
                            self._progress(
                                f"PROGRESS run_label={run_label} step=instrument-fault-recorded "
                                f"attempt={attempt} "
                                + (
                                    "action=regrade "
                                    if piece_fault
                                    else "termination_reason=instrument_fault "
                                )
                                + f"detail={exc}"
                            )
                            # Computed once for both consumers: the attempt
                            # record and the check-point.
                            attempt_state_hash = _snapshot_state_hash(worktree)
                            attempt_reports.append(
                                {
                                    # A row names its phase too: this attempt is
                                    # still an attempt in a phase, and a row
                                    # without one cannot be placed.
                                    **phase_label(
                                        phase,
                                        "build"
                                        if attempt == layer_first_attempt
                                        else "troubleshooting",
                                    ),
                                    "attempt": attempt,
                                    "verdict": "FAIL",
                                    "conformed": False,
                                    "n_problems": 0,
                                    # Empty, NOT populated with the suite: no gate
                                    # failed, the runner was killed before it could
                                    # say. Inventing failures here would attribute a
                                    # harness death to the model.
                                    "failed_gates": [],
                                    # None, not [] — "not published" rather than
                                    # "published and empty" (invariants I-2 / I-4).
                                    "gate_results": None,
                                    "gate_totals": None,
                                    "state_hash": attempt_state_hash,
                                    "state_alg": STATE_ALG,
                                    "instrument_fault": True,
                                    "parity_pending": True,
                                }
                            )
                            self._record_checkpoint(
                                run_dir=run_dir,
                                build_phase=phase.index,
                                layer=phase.layer,
                                worktree=worktree,
                                attempt=attempt,
                                phase=(
                                    "initial"
                                    if attempt == 1
                                    else f"feedback-{attempt - 1}"
                                ),
                                state_hash=attempt_state_hash,
                                run_label=run_label,
                            )
                            if piece_fault:
                                # Releasing the pause grades again; the model is
                                # told nothing and the cell never voids.
                                continue
                            cell_terminal = True
                            break
                        # ── AN UNMEASURED PIECE GRADE IS SETTLED BEFORE TELLING ────
                        # A piece grade that came back with `unmeasured` entries and
                        # nothing plainly wrong to tell is neither a pass nor a
                        # failure of the model's. The flow asks our own golden game
                        # whose fault it is, then returns a tellable report; releasing
                        # an operator pause grades again. Only a tellable grade or the
                        # run being stopped leaves it — never a void. Its own grades
                        # write under <run_dir>/instrument/ with attempt=None, so none
                        # counts as a model attempt and none is shown to the model.
                        # A check that only waits on an unmeasured one is no finding.
                        report = self._drop_unmeasured_waiters(report)
                        if phase.rollback is not None and self._is_unmeasured_only(
                            report
                        ):
                            decision, resolved = self._resolve_unmeasured_grade(
                                report,
                                phase=phase,
                                attempt=attempt,
                                checks=checks,
                                layer=phase.layer,
                                run_identity=run_identity,
                                report_json=report_json,
                            )
                            if decision == "stopped":
                                # The operator stopped the run during the pause:
                                # propagate the interrupt so the existing
                                # operator-stop path ends the cell as stopped.
                                raise KeyboardInterrupt
                            assert resolved is not None
                            report = resolved
                        final_report = report

                        # ── THE GRADE WATERMARK (THE FEEDBACK-ONLY ARM) ─────────────
                        #
                        # This is the one place every graded pass reaches, so it is the
                        # only honest statement of "a grade just completed". The value is
                        # passed through as the non-None ARM for the next repair round's
                        # self-compaction check; the count itself is the wait's own
                        # DeltaCounter (session.compaction.ended events observed during the turn),
                        # so the index is no longer compared against.
                        #
                        # A failed read leaves the watermark None, which skips the
                        # check for this round entirely. A transport hiccup must never
                        # end a cell that may be making progress.
                        compaction_watermark = None
                        if self._serve_client is not None and session_id:
                            try:
                                compaction_watermark = len(
                                    self._serve_client.get_messages(session_id)
                                )
                            except ServeClientError:
                                compaction_watermark = None

                        attempt_verdict = str(report.get("verdict", "FAIL"))
                        conformed = bool(report.get("conformed", False))
                        problems = (
                            report.get("problems")
                            if isinstance(report.get("problems"), list)
                            else []
                        )
                        unmeasured = (
                            report.get("unmeasured")
                            if isinstance(report.get("unmeasured"), list)
                            else []
                        )
                        failed_gates_raw = report.get("failed_gates")
                        failed_gates = (
                            [str(item) for item in failed_gates_raw]
                            if isinstance(failed_gates_raw, list)
                            else []
                        )
                        # WO-GATE-ROSTER. Carried through as-published, or None when the
                        # gate runner did not emit them (no roster, or an older report).
                        # None and [] mean different things here and must stay distinct:
                        # [] would assert "the suite ran and held no gates".
                        gate_results_raw = report.get("gate_results")
                        gate_results = (
                            gate_results_raw
                            if isinstance(gate_results_raw, list)
                            else None
                        )
                        gate_totals_raw = report.get("gate_totals")
                        gate_totals = (
                            gate_totals_raw
                            if isinstance(gate_totals_raw, dict)
                            else None
                        )
                        render_blocked = report.get("render_blocked")

                        # ── LIVE: ONE RECORD PER GATE, AS THE VERDICT LANDS ─────────
                        # `attempt_reports` below is written to manifest.status.jsonl
                        # only when the whole CELL finishes, so a wall fed from that
                        # file snaps from empty to final and shows nothing across the
                        # four verdict-passes in between. These records are the same
                        # facts, emitted at the moment they become true.
                        #
                        # This is NOT a second derivation of gate state: the payload is
                        # the runner's own published `gate_results` rows, passed through
                        # untouched. There is no in-flight or provisional square — a
                        # gate appears only once it has a real recorded verdict.
                        # THE STAGE A PLAYER HAS REACHED: the earliest one still failing.
                        view_of = partial(
                            player_view,
                            problems,
                            self._player_stages(),
                            is_infra=self._is_harness_infra_check,
                            layer=phase.layer,
                            layer_map=self._player_layers(),
                            checks=checks,
                            aspect_alarm=lambda p: self._missing_aspect_key(
                                str(p.get("check", "")), p.get("observed")
                            ),
                        )
                        stage_view = view_of()

                        # WHICH PHASE A CHECK IS FIRST GRADED AT, in the phase
                        # vocabulary the records now carry. A backend phase has no
                        # layer at all and two phases can share one (6 and 7 both
                        # grade 3), so the layer could neither place a backend
                        # check nor tell 6's work from 7's. An id `check_id` cannot
                        # resolve (a roster slug) counts as THIS phase: it is told
                        # as an ordinary complaint, never claimed as "working last
                        # time" or as broken from an earlier phase.
                        def first_graded_phase(check: str) -> int:
                            return first_phase_of_check.get(
                                check_id(check) or "", phase.index
                            )

                        attempt_state_hash = _snapshot_state_hash(worktree)
                        earlier_rounds = attempt_reports or (
                            [round_before_resume] if round_before_resume else []
                        )
                        # A board piece answers a break by rolling back, and says so in
                        # its own words (piece_loop.py); every other phase tells it now.
                        if phase.rollback is None:
                            broke_open &= {
                                self._complaint_id(p)
                                for p in problems
                                if isinstance(p, dict)
                            }
                            waiting = set(stage_view.withheld)
                            broke_now = waiting & _regressed_checks(
                                [
                                    *earlier_rounds,
                                    {
                                        "failed_gates": failed_gates,
                                        "failing_aspects": _failing_aspects(problems),
                                        "state_hash": attempt_state_hash,
                                    },
                                ],
                                [
                                    *stage_view.visible,
                                    *(
                                        p
                                        for p in problems
                                        if isinstance(p, dict)
                                        and str(p.get("check", "")).strip() in waiting
                                    ),
                                ],
                                first_phase_of=first_graded_phase,
                                order=self._aspect_order(),
                            )
                            broke_open |= {
                                self._complaint_id(p)
                                for p in problems
                                if isinstance(p, dict)
                                and str(p.get("check", "")).strip() in broke_now
                            }
                            if broke_open:
                                stage_view = view_of(
                                    broke=lambda p: self._complaint_id(p) in broke_open
                                )
                        # A NAMED ASPECT WITH NO LINE IS A GRADER ALARM THAT DOES
                        # NOT STOP THE CELL (operator: "a loud grader alarm, the
                        # way `[setup]` is, never the general line"). The step's
                        # measurement is valid but the grader's feedback data is
                        # misconfigured, so the step was withheld by `player_view`
                        # — never told, never the gate's general line — and the
                        # grade continues so every other finding is still told.
                        for check, key in stage_view.aspect_alarms:
                            gate, aspect = (key.split(".", 1) + [""])[:2]
                            self._progress(
                                f"GRADER ALARM run_label={run_label} step=missing-aspect-line "
                                f"gate={gate!r} aspect={aspect!r} key={key!r} check={check!r} — the "
                                "step is withheld from the model (never the general line); the grade continues"
                            )
                        # A GRADER ALARM IS THE OPERATOR'S, AND THE RUN GOES ON
                        # (the operator, 2026-12-25; it stopped the cell from
                        # 2026-11-23 until run 1798213932 lost its first gameplay
                        # build to one). A `[setup]` step failed while every check
                        # it names passed: the grader's own setup is wrong and no
                        # line about it is true for the model. It is said here, for
                        # the operator, and every other finding is still told. When
                        # nothing else is left to tell, see NOTHING TRUE TO TELL.
                        for check in stage_view.alarms:
                            seen_there = next(
                                (
                                    finding_message(p.get("observed"))[:300]
                                    for p in problems
                                    if isinstance(p, dict)
                                    and str(p.get("check", "")).strip() == check
                                ),
                                "",
                            )
                            self._progress(
                                f"GRADER ALARM run_label={run_label} step=setup-step-failed "
                                f"check={check!r} observed={seen_there!r} — a step of the "
                                "grader's own failed while the checks it needs passed; "
                                "the model is not told; the grade continues"
                            )
                        context_peak = (
                            prev_run_stats.context_peak_tokens
                            if prev_run_stats is not None
                            else None
                        )
                        context_window = (
                            model_limits(self.model)["context"]
                            if prev_run_stats is not None
                            else None
                        )
                        live = getattr(self, "_live", None)
                        # WHICH KIND OF GRADE THIS IS: the first grade of a
                        # troubleshooting stretch reads the tree the phase's
                        # build message produced ("build"); every later one
                        # reads a feedback round ("troubleshooting"). It is a
                        # fact about this ATTEMPT, so it belongs beside the
                        # phase identity on every record the attempt writes.
                        grade_kind = (
                            "build"
                            if attempt == layer_first_attempt
                            else "troubleshooting"
                        )
                        method = (
                            self._round_method
                            if grade_kind == "troubleshooting"
                            else None
                        )
                        method_fields: dict[str, Any] = (
                            {"method": method} if method is not None else {}
                        )
                        if live is not None:
                            # No `phase.start` here: this site is where an attempt
                            # ENDS. The phase identity is the canonical label, on
                            # the attempt record and on every gate row — one
                            # spelling, from `phase_label`.
                            for row in gate_results or []:
                                if not isinstance(row, dict):
                                    continue
                                live.emit(
                                    "gate.result",
                                    cell_seq=getattr(self, "_cell_seq", None),
                                    session_id=session_id,
                                    attempt=attempt,
                                    id=row.get("id"),
                                    status=row.get("status"),
                                    # The GRADER's grouping (conformance|backend|
                                    # frontend) is not a phase; it is renamed so
                                    # `phase` means one thing only.
                                    gate_phase=row.get("phase"),
                                    duration_ms=row.get("duration_ms"),
                                    **phase_label(phase, grade_kind),
                                    **method_fields,
                                )
                            live.emit(
                                "attempt.end",
                                cell_seq=getattr(self, "_cell_seq", None),
                                session_id=session_id,
                                attempt=attempt,
                                verdict=attempt_verdict,
                                conformed=conformed,
                                failed=len(failed_gates),
                                stage=stage_view.stage.number
                                if stage_view.stage
                                else None,
                                stage_name=stage_view.stage.name
                                if stage_view.stage
                                else None,
                                # What the model is told this round, stated — not
                                # left for readers to derive as failed - withheld.
                                told=len(stage_view.visible),
                                withheld=len(stage_view.withheld),
                                unevaluated=len(stage_view.unevaluated),
                                grader_alarms=len(stage_view.alarms),
                                render_blocked=render_blocked,
                                context_peak=context_peak,
                                context_window=context_window,
                                **phase_label(phase, grade_kind),
                                **method_fields,
                            )

                        # THIS ATTEMPT'S OWN VOLUME, so a status stream can write a
                        # per-attempt row instead of re-deriving the split from the
                        # cell totals. `prev_run_stats` is the drive that produced
                        # the tree just graded — the phase build for this layer's
                        # first grade, the feedback round before it otherwise. None
                        # means no model ran this attempt: the fields are then
                        # ABSENT, never 0, because a zero would claim a measured
                        # turn that never happened.
                        attempt_tokens: dict[str, Any] = (
                            {
                                "input_tokens": prev_run_stats.input_tokens,
                                "output_tokens": prev_run_stats.output_tokens,
                                "reasoning_tokens": prev_run_stats.reasoning_tokens,
                                "cache_read_tokens": prev_run_stats.cache_read_tokens,
                                "cache_write_tokens": prev_run_stats.cache_write_tokens,
                                "turns": prev_run_stats.turns,
                            }
                            if prev_run_stats is not None
                            else {}
                        )
                        attempt_reports.append(
                            {
                                # The durable row carries the same canonical
                                # phase identity as the live `attempt.end`
                                # beside it: one spelling, from `phase_label`.
                                **phase_label(phase, grade_kind),
                                **method_fields,
                                "attempt": attempt,
                                "verdict": attempt_verdict,
                                "conformed": conformed,
                                "n_problems": len(problems),
                                "failed_gates": failed_gates,
                                # Which ask of its test each one failed on, so the
                                # next round can tell a step that worked from one
                                # that was never reached (_regressed_checks).
                                "failing_aspects": _failing_aspects(problems),
                                # The in-scope subset of the cumulative list
                                # above: this round's layer only. Both are
                                # published because they answer different
                                # questions — "what is wrong" vs "what was this
                                # round asked to fix" — and neither is derived
                                # from the other later.
                                "failed_gates_scoped": _failed_gates_scoped(
                                    gate_results
                                ),
                                "gate_results": gate_results,
                                "gate_totals": gate_totals,
                                # Captured NOW, not reconstructed later: this is the
                                # only moment this attempt's code exists on disk.
                                "state_hash": attempt_state_hash,
                                "state_alg": STATE_ALG,
                                **attempt_tokens,
                                # PLAYER ORDER: the stage this round reached, and how
                                # many failing checks lay beyond it (graded, not told).
                                "player_stage": stage_view.stage.number
                                if stage_view.stage
                                else None,
                                "player_stage_name": stage_view.stage.name
                                if stage_view.stage
                                else None,
                                "told_checks": len(stage_view.visible),
                                "withheld_checks": len(stage_view.withheld),
                                "unevaluated_checks": len(stage_view.unevaluated),
                                "grader_alarms": list(stage_view.alarms),
                                "context_peak": context_peak,
                                "context_window": context_window,
                                # Scored cell whose metering awaits parity confirmation against the
                                # first scored cell / the proxy log before it is treated as data.
                                "parity_pending": True,
                            }
                        )
                        self._record_checkpoint(
                            run_dir=run_dir,
                            build_phase=phase.index,
                            layer=phase.layer,
                            worktree=worktree,
                            attempt=attempt,
                            phase=(
                                "initial" if attempt == 1 else f"feedback-{attempt - 1}"
                            ),
                            state_hash=attempt_state_hash,
                            run_label=run_label,
                        )
                        self._progress(
                            f"PROGRESS gate attempt={attempt} verdict={attempt_verdict} "
                            f"conformed={conformed} problems={len(problems)} "
                            f"unmeasured={len(unmeasured)}"
                        )

                        if attempt_verdict == "PASS":
                            # A SCOPED PASS IS THE ONLY THING THAT ADVANCES A
                            # LAYER: `break` leaves this layer's troubleshooting
                            # `while` and the phase loop builds the next phase.
                            # The cell total counts the passes this layer was not
                            # green on (0 when it passed first try), which is
                            # exactly what the single-grade flow counted.
                            verdict = "PASS"
                            attempts_to_green += attempt - layer_first_attempt
                            termination_reason = "gates_green"
                            if phase.rollback is not None:
                                self._piece_passed(
                                    run_dir=run_dir,
                                    worktree=worktree,
                                    phase=phase,
                                    state_hash=attempt_state_hash,
                                    session_id=session_id,
                                    attempt=attempt,
                                    grade_kind=grade_kind,
                                )
                            # A PASSING LAYER IS A GRADE TOO. Dev mode pauses
                            # after every grade (operator ruling); the round pause above
                            # sits on the repair path only, so run 1794248721
                            # went from layer 1's PASS straight into building
                            # layer 2 with no chance to play the finished layer.
                            # Pause here before the next phase is built — told
                            # text is that phase's build message, the next thing
                            # sent. The last phase ends in the final pause below.
                            if self.pause_after_grade and phase is not phases[-1]:
                                next_phase = phases[phases.index(phase) + 1]
                                self._paused_seconds += self._run_operator_pause(
                                    run_label=run_label,
                                    run_dir=run_dir,
                                    worktree=worktree,
                                    active_cell=active_cell,
                                    session_id=session_id,
                                    kind="round",
                                    attempt=attempt,
                                    told_text=pack.build_step_message(next_phase.index),
                                    grade=_pause_grade(report, report_json),
                                    phase_label=phase_label(phase, "troubleshooting"),
                                )
                            break

                        if worker_killed_reason in _HARNESS_LIMIT_REASONS:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=attempt-harness-limit attempt={attempt} "
                                f"reason={worker_killed_reason} decision=continue_if_budget"
                            )
                        elif worker_killed_reason is not None:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=attempt-harness-limit attempt={attempt} "
                                f"reason={worker_killed_reason} decision=stop"
                            )
                            verdict = "FAIL"
                            attempts_to_green = (
                                "DID_NOT_CONFORM" if not conformed else "FAIL"
                            )
                            termination_reason = "harness_error"
                            cell_terminal = True
                            break

                        if not session_id:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=feedback-stop attempt={attempt} "
                                "reason=session_id_missing"
                            )
                            verdict = "FAIL"
                            attempts_to_green = (
                                "DID_NOT_CONFORM" if not conformed else "FAIL"
                            )
                            termination_reason = "harness_error"
                            cell_terminal = True
                            break

                        next_attempt = attempt + 1
                        # D-EXIT1-TERMINAL: check transport resume budget
                        if self.resume_budget <= 0:
                            self._progress(
                                f"PROGRESS run_label={run_label} step=transport-resume-exhausted "
                                f"attempt={attempt} resume_budget=0"
                            )
                            verdict = "FAIL"
                            attempts_to_green = "FAIL"
                            termination_reason = "transport_incomplete"
                            cell_terminal = True
                            break

                        # Never pass tool_choice="required" via worker config/CLI for these
                        # runs; provider path rejects it and the harness guard test enforces this.

                        # NOTHING TRUE TO TELL IS THE GRADER'S PROBLEM (operator,
                        # 2026-11-23: no untold checks). Every finding of a failing
                        # grade is a grader alarm, unevaluated (never reached, did
                        # not finish, waiting on a step) or harness infra, so there
                        # is nothing true to say to the model. The same code is
                        # graded once more; the same again and the operator is
                        # asked. Never a crash, which threw away the work the model
                        # had just done (run 1798213932, 2026-12-25), and never a
                        # round of the model's: the count of its failed grades
                        # skips ours.
                        if not stage_view.visible:
                            nothing_to_tell += 1
                            why = (
                                "the build failed, but no finding can be told: "
                                f"alarms={stage_view.alarms} "
                                f"unevaluated={stage_view.unevaluated} "
                                f"dropped_by_layer={stage_view.dropped_by_layer} "
                                f"failed={[str(g) for g in failed_gates]}"
                            )
                            self._progress(
                                f"GRADER ALARM run_label={run_label} step=nothing-to-tell "
                                f"attempt={attempt} time={nothing_to_tell} "
                                f"action={'regrade' if nothing_to_tell == 1 else 'ask-operator'} "
                                f"why={json.dumps(why)}"
                            )
                            if nothing_to_tell > 1:
                                self._instrument_fault_pause(
                                    why,
                                    run_label=run_label,
                                    run_dir=run_dir,
                                    worktree=worktree,
                                    active_cell=active_cell,
                                    session_id=session_id,
                                    attempt=attempt,
                                    phase=phase,
                                    grade_kind=grade_kind,
                                    attempt_reports=attempt_reports,
                                    grade=_pause_grade(report, report_json),
                                )
                            else:
                                attempt_reports[-1]["instrument_fault"] = True
                            layer_first_attempt += 1
                            continue
                        nothing_to_tell = 0

                        # ── A PIECE BROKE SOMETHING OLDER: roll back, build it again ──
                        # Read from everything that failed and could be judged, not
                        # from the one stage being told: the older check is as
                        # often as not behind the new piece's complaint.
                        judged = {
                            str(p.get("check", "")).strip() for p in stage_view.visible
                        } | set(stage_view.withheld)
                        broke = sorted(
                            rollback_causing_problems(
                                phase, problems, judged, first_phase_of_check, check_id
                            ),
                            key=lambda p: player_order(
                                str(p.get("check", "")).strip(), self._player_stages()
                            ),
                        )
                        if broke:
                            why = self._piece_why_not_roll_back(
                                run_dir=run_dir,
                                worktree=worktree,
                                phase=phase,
                                broke=[str(p["check"]) for p in broke],
                                state_hash=attempt_state_hash,
                            )
                            good = self._last_good(run_dir, phase)
                            restore_run = None
                            if why is None and good is not None:
                                self._piece_rollback_count += 1
                                # The third time, everything measured, not one thing.
                                told = (
                                    broke
                                    if self._piece_rollback_count >= 3
                                    else broke[:1]
                                )
                                measured = "; ".join(
                                    self._told_label(
                                        p,
                                        pass_kind="first",
                                        among=[
                                            q for q in problems if isinstance(q, dict)
                                        ],
                                    )[0].rstrip(".")
                                    for p in told
                                )
                                message = rollback_message(
                                    measured=measured,
                                    last_good=good["tag"],
                                    own_spec=pack.phase_spec(phase.index),
                                    phase_index=phase.index,
                                    phase_name=phase.name,
                                    constraints=self._constraints_for(phase.index),
                                    naming_rules=naming_rules_for(phase.index),
                                    commit=pack.text("pieces/commit.md"),
                                )
                                self._progress(
                                    f"PROGRESS run_label={run_label} step=piece-rollback "
                                    f"attempt={attempt} method={ROLLBACK_WORK} to={good['tag']}"
                                )
                                broken_commit = git_head(worktree)
                                back = {
                                    "who": "model",
                                    "from_commit": broken_commit,
                                    "to_commit": good["commit"],
                                    "reason": measured,
                                }
                                self._piece_events.append(
                                    {
                                        "type": "rollback",
                                        "piece": phase.piece_ordinal,
                                        **back,
                                    }
                                )
                                self._piece_live(
                                    "piece.rollback",
                                    phase,
                                    grade_kind,
                                    session_id=session_id,
                                    attempt=attempt,
                                    method=ROLLBACK_WORK,
                                    **back,
                                )
                                if phase.rollback == "ask":
                                    # Asked even when the run doesn't pause after
                                    # every grade: releasing it sends the message.
                                    self._paused_seconds += self._run_operator_pause(
                                        run_label=run_label,
                                        run_dir=run_dir,
                                        worktree=worktree,
                                        active_cell=active_cell,
                                        session_id=session_id,
                                        kind="rollback",
                                        attempt=attempt,
                                        told_text=message,
                                        grade=_pause_grade(report, report_json),
                                        why=f"{measured} (back to {good['tag']}, "
                                        f"{good['commit']}, from {broken_commit})",
                                        phase_label=phase_label(
                                            phase, "troubleshooting"
                                        ),
                                    )
                                self._append_user_event(
                                    kind="feedback",
                                    run_label=run_label,
                                    sidecar_path=user_events_path,
                                    attempt=attempt + 1,
                                    text=message,
                                )
                                self._write_worker_permission_config(worktree=worktree)
                                piece_state_before = _snapshot_state_hash(worktree)
                                self._round_method = ROLLBACK_WORK
                                try:
                                    drive = self._run_cell_attempt(
                                        active_cell=active_cell,
                                        run_label=run_label,
                                        phase=f"rollback-{attempt}",
                                        phase_label={
                                            **phase_label(phase, "troubleshooting"),
                                            "method": ROLLBACK_WORK,
                                        },
                                        prior_cost_usd=cell_cost_usd,
                                        kill_hook=active_cell.kill_worker_processes,
                                        kill_shell=getattr(
                                            active_cell, "kill_shell", None
                                        ),
                                        stdin_text=message,
                                        attempt=attempt + 1,
                                    )
                                except CompactionFailureError as exc:
                                    verdict = "FAIL"
                                    attempts_to_green = exc.reason.upper()
                                    termination_reason = exc.reason
                                    self._compaction_failed_terminal(
                                        exc,
                                        run_label=run_label,
                                        phase=f"rollback-{attempt}",
                                        attempt=attempt,
                                        session_id=session_id,
                                    )
                                    cell_terminal = True
                                    break
                                ended = None
                                while True:
                                    (
                                        cell_cost_usd,
                                        session_id,
                                        input_tokens_total,
                                        output_tokens_total,
                                        reasoning_tokens_total,
                                        turns_total,
                                        provider_truncations_total,
                                        cap_cutoffs_total,
                                        cap_cutoffs_nudged_total,
                                        unmetered_turns_total,
                                        unmetered_turn_wall_total,
                                    ) = self._account_piece_drive(
                                        drive,
                                        turn_anomalies_all=turn_anomalies_all,
                                        cell_cost_usd=cell_cost_usd,
                                        session_id=session_id,
                                        input_tokens_total=input_tokens_total,
                                        output_tokens_total=output_tokens_total,
                                        reasoning_tokens_total=reasoning_tokens_total,
                                        turns_total=turns_total,
                                        provider_truncations_total=provider_truncations_total,
                                        cap_cutoffs_total=cap_cutoffs_total,
                                        cap_cutoffs_nudged_total=cap_cutoffs_nudged_total,
                                        unmetered_turns_total=unmetered_turns_total,
                                        unmetered_turn_wall_total=unmetered_turn_wall_total,
                                    )
                                    prev_run_stats = drive
                                    worker_killed_reason = drive.killed_reason
                                    ended = self._piece_drive_terminal_outcome(
                                        drive, conformed=conformed
                                    )
                                    if ended is not None or drive is restore_run:
                                        break
                                    self._piece_commit_after_turn(
                                        run_dir=run_dir,
                                        worktree=worktree,
                                        run_label=run_label,
                                        phase=phase,
                                        turn_kind="rollback",
                                        state_before=piece_state_before,
                                        head_before=broken_commit,
                                        attempt=attempt,
                                    )
                                    if self._piece_rolled_back(
                                        worktree=worktree,
                                        good_commit=good["commit"],
                                        broken_commit=broken_commit,
                                    ):
                                        break
                                    try:
                                        restore_run = self._restore_good_and_rebuild(
                                            worktree=worktree,
                                            run_dir=run_dir,
                                            run_label=run_label,
                                            phase=phase,
                                            session_id=session_id,
                                            attempt=attempt,
                                            active_cell=active_cell,
                                            user_events_path=user_events_path,
                                            cell_cost_usd=cell_cost_usd,
                                            what_broke=measured,
                                        )
                                    except CompactionFailureError as exc:
                                        self._compaction_failed_terminal(
                                            exc,
                                            run_label=run_label,
                                            phase=f"restore-{attempt}",
                                            attempt=attempt,
                                            session_id=session_id,
                                        )
                                        ended = (
                                            "FAIL",
                                            exc.reason.upper(),
                                            exc.reason,
                                        )
                                        break
                                    if restore_run is None:
                                        why = (
                                            "the last good build could not be put back"
                                        )
                                        break
                                    drive = restore_run
                                if ended is not None:
                                    verdict, attempts_to_green, termination_reason = (
                                        ended
                                    )
                                    cell_terminal = True
                                    break
                            if why is None:
                                continue
                            self._instrument_fault_pause(
                                why,
                                run_label=run_label,
                                run_dir=run_dir,
                                worktree=worktree,
                                active_cell=active_cell,
                                session_id=session_id,
                                attempt=attempt,
                                phase=phase,
                                grade_kind=grade_kind,
                                attempt_reports=attempt_reports,
                                grade=_pause_grade(report, report_json),
                            )
                            # Releasing the pause grades again; the model is
                            # told nothing and the cell never voids.
                            continue

                        # PLAYER ORDER: only what the player reported last round can be
                        # reported fixed — a check the model never heard about passing
                        # is not news to it.
                        now_failing = [
                            (str(p.get("check", "")).strip(), self._complaint_aspect(p))
                            for p in problems
                            if isinstance(p, dict)
                        ]
                        with_record = {check for check, _ in now_failing}
                        now_failing += [
                            (str(g).strip(), None)
                            for g in attempt_reports[-1]["failed_gates"]
                            if str(g).strip() not in with_record
                        ]
                        fixed = set(
                            told_complaints_fixed(
                                told_last_round.values(),
                                now_failing,
                                self._aspect_order(),
                            )
                        )
                        # In the order a player meets them, like the problems
                        # themselves — not alphabetically, which put a setup check
                        # after every bracketed gate (WO-LI-GRADER-ORIENTATION).
                        # A complaint isn't always one check's: a step several checks
                        # take (STEP lines) and a refused route have names of their own,
                        # with no stage, so each is placed by the check that met it, and
                        # is gone only when no check meets it any more. Run 1798234498
                        # crashed here on the first such complaint a model ever mended.
                        still_there = {
                            self._complaint_id(p)
                            for p in problems
                            if isinstance(p, dict)
                        }
                        newly_passing = sorted(
                            (
                                c
                                for c, told in told_last_round.items()
                                if told in fixed and c not in still_there
                            ),
                            key=lambda c: player_order(
                                told_last_round[c][0], self._player_stages()
                            ),
                        )
                        still_failing = sorted(set(attempt_reports[-1]["failed_gates"]))
                        self._progress(
                            f"PROGRESS run_label={run_label} step=feedback-verdict-composed attempt={attempt} "
                            f"newly_passing_count={len(newly_passing)} still_failing_count={len(still_failing)}"
                        )

                        next_attempt_cost_usd = 0.0
                        # WO-FEEDBACK-ONEPHASE: ONE prompt per troubleshooting round.
                        # The pass verdict is no longer a separate `_run_cell_attempt`
                        # (`verdict-pass-N`); it is folded into the single feedback
                        # message below. Empty string when nothing newly passed.
                        # A BACKEND PHASE HAS NO PLACE AND NO GAME: the grade is
                        # its backend check set alone, so the player never plays
                        # and the telling is the team's alone (feedback.py).
                        backend_phase = self._is_backend_phase(phase.index, phase.layer)
                        pass_verdict = self._build_pass_verdict(
                            newly_passing=newly_passing,
                            told=told_first_label,
                            still_failing=still_failing,
                            backend_phase=backend_phase,
                        )

                        feedback_checks = [
                            str(p.get("check", "")).strip()
                            for p in problems
                            if isinstance(p, dict) and str(p.get("check", "")).strip()
                        ]
                        # THE GRADIENT (WO-FEEDBACK-1): a gate that ALSO failed last
                        # attempt gets one line of observed evidence attached, so the
                        # message the model receives actually changes when its fix did
                        # not work. Keyed on the raw gate id — the same strings
                        # `failed_gates` carries — so the match is exact. Harness-infra
                        # check names are excluded on BOTH sides: they are not gates,
                        # and a repeat infra failure must not leak into the prompt as
                        # if it were model-repairable work.
                        # PLAYER ORDER: the message carries only the earliest failing
                        # stage's problems. A check gets its second-sighting line only
                        # if the model has been told about it before — first time it
                        # appears (a later stage just unlocked) it is a first report.
                        visible_checks = {
                            str(p.get("check", "")).strip() for p in stage_view.visible
                        }
                        # Per COMPLAINT, not per check: a check that now says something
                        # new gets its first-sighting line (_complaint_id). And only a
                        # complaint that has failed in every grade since it was told is
                        # "still" there: one that was fixed and came back is a new
                        # sighting. Keyed on everything told, run 1790357047 told "The
                        # off tray is still drawn over some of the points." two rounds
                        # after "That fixed it" — the model had undone its own fix.
                        told_open &= {
                            self._complaint_id(p)
                            for p in problems
                            if isinstance(p, dict)
                        }
                        visible_complaints = {
                            self._complaint_id(p) for p in stage_view.visible
                        }
                        repeat_complaints = visible_complaints & told_open
                        # A part told as its general line is "still" not right while
                        # its picture stays wrong, whichever finding now says so: run
                        # 1794560336 heard the Fast Forward line as new because its
                        # fault moved from the vanished button to resuming.
                        found_now = [p for p in problems if isinstance(p, dict)]
                        told_parts_open &= {
                            part
                            for p in found_now
                            if (part := self._general_part(p, found_now))
                        }
                        parts_told_now = {
                            part
                            for p in stage_view.visible
                            if (part := self._general_part(p, found_now))
                        }
                        repeat_parts = parts_told_now & told_parts_open
                        self._progress(
                            f"PROGRESS run_label={run_label} step=player-stage attempt={attempt} "
                            f"stage={stage_view.stage.number if stage_view.stage else 'none'} "
                            f"told={len(visible_checks)} withheld={len(stage_view.withheld)} "
                            f"unevaluated={len(stage_view.unevaluated)} "
                            f"failing_total={len(feedback_checks)}"
                        )
                        told_last_round = {
                            self._complaint_id(p): (
                                str(p.get("check", "")).strip(),
                                self._complaint_aspect(p),
                            )
                            for p in stage_view.visible
                            if str(p.get("check", "")).strip()
                        }
                        told_open |= visible_complaints
                        told_parts_open |= parts_told_now
                        for p in stage_view.visible:
                            complaint = self._complaint_id(p)
                            if (
                                str(p.get("check", "")).strip()
                                and complaint not in told_first_label
                            ):
                                told_first_label[complaint] = self._told_label(
                                    p,
                                    pass_kind="first",
                                    among=[q for q in problems if isinstance(q, dict)],
                                )[0]

                        # A check told this round that PASSED the immediately-previous
                        # graded round is a REGRESSION — the model's own fix undid code
                        # that worked — and is told under its own opener (feedback.py).
                        rounds = (
                            [round_before_resume, *attempt_reports]
                            if round_before_resume and len(attempt_reports) == 1
                            else attempt_reports
                        )
                        regressions = _regressed_checks(
                            rounds,
                            stage_view.visible,
                            first_phase_of=first_graded_phase,
                            order=self._aspect_order(),
                        )
                        # A line told again as "still" has failed every grade since it
                        # was first told, the last one too, so it was not working last
                        # time: never both. The grader's own cause lines for a board
                        # that can't draw (conformance:REQ-STATE/server-not-answering,
                        # REQ-RENDER/blank-board) are told but never scored, so
                        # failed_gates never holds them and `_regressed_checks` alone
                        # read them as passing (two-round pairs test, 12-23: 17 of 684
                        # same-build pairs heard "broken now" over "still" lines).
                        regressions -= {
                            str(p.get("check", "")).strip()
                            for p in stage_view.visible
                            if self._complaint_id(p) in repeat_complaints
                        }

                        # BROKE AN EARLIER PHASE (operator, 2026-11-13): a grade
                        # advances only on a scoped PASS, so a told check from a
                        # phase an earlier one finished was right when that phase
                        # ended. Told first, under its own opener, the first time
                        # it is told; a repeat is "still seeing".
                        #
                        # And only when THIS cell saw it pass in an earlier
                        # round: a resumed cell never graded the phase that
                        # finished it, and a check tightened since (F71's
                        # spacing, 2026-11-16) never met the new bar — "it was
                        # working before" must be something the record shows.
                        def seen_passing(check: str) -> bool:
                            first = first_graded_phase(check)
                            return any(
                                isinstance(rep.get("phase_index"), int)
                                and rep["phase_index"] >= first
                                and check
                                not in {
                                    str(g).strip()
                                    for g in rep.get("failed_gates") or []
                                }
                                for rep in rounds[:-1]
                            )

                        # A BACKEND REGRESSION NEVER GETS THE TESTER'S OPENER:
                        # backend checks are told by the team channel, so a backend
                        # regression rides the existing team-regression.md header
                        # ONLY — never the tester broke-earlier header.
                        broke_earlier = {
                            str(p.get("check", "")).strip()
                            for p in stage_view.visible
                            if self._complaint_id(p) not in repeat_complaints
                            and first_graded_phase(str(p.get("check", "")).strip())
                            < phase.index
                            and seen_passing(str(p.get("check", "")).strip())
                        }
                        feedback = self._build_feedback_prompt(
                            problems=stage_view.visible,
                            # The repeats also choose the opener (feedback.py): "I'm
                            # still seeing these problems" heads a list of repeats only.
                            repeat_complaints=repeat_complaints,
                            repeat_parts=repeat_parts,
                            withheld=stage_view.withheld,
                            unevaluated=stage_view.unevaluated,
                            regressions=regressions,
                            found=[p for p in problems if isinstance(p, dict)],
                            phase_index=phase.index,
                            broke_earlier=broke_earlier,
                            phase_work=phase.work,
                            respec=self._respec_for(stage_view.visible),
                            backend_phase=backend_phase,
                        )
                        # WO-FEEDBACK-ONEPHASE: fold the pass verdict into the single
                        # round message — the player acknowledges what is fixed, then
                        # lists what is still broken. One prompt, not two.
                        if pass_verdict:
                            feedback = f"{pass_verdict}\n\n{feedback}"
                        # NO "you didn't change any code" NOTE: it is self-evident to
                        # the model, so it is never sent. The unchanged-code test
                        # (`_code_unchanged_since_last_round`) STAYS — it still gates
                        # the regression opener in `_regressed_checks`.
                        # FIRST TROUBLESHOOTING MESSAGE ONLY: orient the model with the
                        # GOAL/PROBLEM/TASK frame. Chunk (build) prompts are a separate
                        # emission path (serve.py, before this loop), so this prepend
                        # touches only the round-1 feedback message — never a build
                        # chunk and never a later round.
                        if attempt == 1:
                            feedback = f"{_FIRST_MESSAGE_PREAMBLE}\n\n{feedback}"
                        # A RESUMED PHASE ONLY: its fresh session starts empty, so the
                        # first message re-hands the spec — the SAME composer the
                        # build step uses, so there is one string for the plan and
                        # never a second paraphrase. Consumed here and cleared, so
                        # exactly one message carries it.
                        if spec_rehand_pending:
                            feedback = (
                                f"{pack.build_step_message(phase.index)}\n\n{feedback}"
                            )
                            spec_rehand_pending = False
                            self._progress(
                                f"PROGRESS run_label={run_label} step=spec-rehand "
                                f"phase={phase.index} attempt={attempt}"
                            )
                        # The conformance block closes every troubleshooting message:
                        # phase line + keep-list + naming rules. The keep-list that
                        # _build_feedback_prompt already appended is re-homed inside it.
                        feedback = non_rollback_message(
                            problem_speak=feedback,
                            phase_index=phase.index,
                            phase_name=phase.name,
                            constraints=self._constraints_for(phase.index),
                            naming_rules=naming_rules_for(phase.index),
                        )
                        if phase.rollback is not None:
                            feedback += "\n\n" + pack.text("pieces/commit.md")
                        self._progress(
                            f"PROGRESS run_label={run_label} step=feedback-problems-only-built attempt={attempt} "
                            f"method={NON_ROLLBACK_WORK} "
                            f"checks={len(feedback_checks)} repeats={len(repeat_complaints)}"
                        )
                        self._progress(
                            f"PROGRESS run_label={run_label} step=feedback-injection attempt={attempt} "
                            f"method={NON_ROLLBACK_WORK} "
                            f"problem_count={len(problems)} session_id={session_id}"
                        )

                        self._append_user_event(
                            kind="feedback",
                            run_label=run_label,
                            sidecar_path=user_events_path,
                            attempt=next_attempt,
                            text=feedback,
                        )

                        self._write_worker_permission_config(worktree=worktree)

                        # WO-PAUSE-AFTER-GRADE: ROUND pause. Reaching this point means
                        # this graded pass (attempt `attempt`) is NOT the final one and
                        # the loop WILL drive `next_attempt` below — so this is exactly
                        # one pause per non-final graded pass. The told lines for the
                        # next round are already on disk (`_append_user_event` above),
                        # and nothing has been sent to the model yet. Hold for the
                        # operator; released seconds are excluded from wall time.
                        if self.pause_after_grade:
                            self._paused_seconds += self._run_operator_pause(
                                run_label=run_label,
                                run_dir=run_dir,
                                worktree=worktree,
                                active_cell=active_cell,
                                session_id=session_id,
                                kind="round",
                                attempt=attempt,
                                told_text=feedback,
                                grade=_pause_grade(report, report_json),
                                phase_label=phase_label(phase, "troubleshooting"),
                            )

                        self._mark_harness_resume(prev_run_stats)
                        if phase.rollback is not None:
                            piece_state_before = _snapshot_state_hash(worktree)
                            piece_head_before = git_head(worktree)
                        self._round_method = NON_ROLLBACK_WORK
                        try:
                            feedback_run = self._run_cell_attempt(
                                active_cell=active_cell,
                                run_label=run_label,
                                phase=f"feedback-{attempt}",
                                phase_label={
                                    **phase_label(phase, "troubleshooting"),
                                    "method": NON_ROLLBACK_WORK,
                                },
                                prior_cost_usd=cell_cost_usd,
                                kill_hook=active_cell.kill_worker_processes,
                                kill_shell=getattr(active_cell, "kill_shell", None),
                                stdin_text=feedback,
                                attempt=next_attempt,
                                compaction_watermark=compaction_watermark,
                            )
                        except CompactionFailureError as exc:
                            verdict = "FAIL"
                            attempts_to_green = exc.reason.upper()
                            termination_reason = exc.reason
                            self._compaction_failed_terminal(
                                exc,
                                run_label=run_label,
                                phase=f"feedback-{attempt}",
                                attempt=attempt,
                                session_id=session_id,
                            )
                            cell_terminal = True
                            break
                        next_attempt_cost_usd += feedback_run.cost_usd
                        cell_cost_usd += feedback_run.cost_usd
                        if feedback_run.session_id:
                            session_id = feedback_run.session_id

                        input_tokens_total += feedback_run.input_tokens
                        output_tokens_total += (
                            feedback_run.output_tokens + feedback_run.reasoning_tokens
                        )
                        turns_total += feedback_run.turns
                        provider_truncations_total += feedback_run.provider_truncations
                        cap_cutoffs_total += feedback_run.cap_cutoffs
                        cap_cutoffs_nudged_total += feedback_run.cap_cutoffs_nudged
                        turn_anomalies_all.extend(feedback_run.turn_anomalies)
                        unmetered_turns_total += feedback_run.unmetered_turns
                        unmetered_turn_wall_total += feedback_run.unmetered_turn_wall_s
                        prev_run_stats = feedback_run
                        worker_killed_reason = feedback_run.killed_reason
                        self._progress(
                            f"PROGRESS run_label={run_label} step=feedback-injection-done attempt={attempt} "
                            f"exit={feedback_run.exit_code} killed={feedback_run.killed_reason or 'none'} "
                            f"turns={feedback_run.turns} input={feedback_run.input_tokens} "
                            f"output={feedback_run.output_tokens} reasoning={feedback_run.reasoning_tokens} "
                            f"cost_usd={feedback_run.cost_usd:.4f} cell_cost_usd={cell_cost_usd:.4f}"
                        )
                        # A live compaction no longer re-hands the spec: a compacted
                        # model reads the problems as the task, so the next message is
                        # the problems — composed exactly as any other round composes
                        # them. (The >= 2 stuck signal below is unchanged.)
                        # ── TWO COMPACTIONS BEFORE A GRADE ENDS THE CELL ────────────
                        #
                        # Enforced IN-DRIVE now: `_run_serve` hands the
                        # feedback drive's wait its own DeltaCounter, and the wait
                        # counts opencode's SELF (unasked) compactions -- the
                        # ``session.compaction.ended`` events it observed during the turn --
                        # ending at the second one and carrying the count back on
                        # ``compactions_since_grade``. OpenDyno's own asked summarize
                        # happens between waits and is never observed by that counter,
                        # so it never counts here. This block maps the signal to the
                        # cell terminal — the SAME verdict, reason, notice and progress
                        # line the post-drive check used to emit. There is no post-drive
                        # recount: after the drive returns the model has stopped, and
                        # the next grade re-arms, so the in-drive count is complete and
                        # a second counting path would only double-report.
                        #
                        # FEEDBACK-ONLY BY CONSTRUCTION: the arm is passed only by
                        # `_run_cell_attempt` (feedback). The chunked build never passes
                        # it, so build compaction is never counted. ONE IS HEALTHY, TWO
                        # IS STUCK: the first compaction is recovery; a second before any
                        # grade means the round rewrote context instead of fixing.
                        if feedback_run.compactions_since_grade >= 2:
                            verdict = "FAIL"
                            attempts_to_green = "COMPACTIONS_BEFORE_GRADE"
                            termination_reason = COMPACTIONS_BEFORE_GRADE
                            live = getattr(self, "_live", None)
                            if live is not None:
                                live.notice(
                                    "harness",
                                    "compactions_before_grade",
                                    level="error",
                                    cell_seq=getattr(self, "_cell_seq", None),
                                    session_id=session_id,
                                    detail={
                                        "phase": f"feedback-{attempt}",
                                        "compactions": feedback_run.compactions_since_grade,
                                        "attempt": attempt,
                                    },
                                )
                            self._progress(
                                f"PROGRESS run_label={run_label} "
                                f"step=compactions-before-grade phase=feedback-{attempt} "
                                f"compactions={feedback_run.compactions_since_grade} "
                                f"attempt={attempt} action=end-cell"
                            )
                            cell_terminal = True
                            break
                        if feedback_run.killed_reason == WORKER_DIED:
                            # The worker container stopped mid-round. The round graded
                            # before this one stands; nothing more can run.
                            verdict = "FAIL"
                            attempts_to_green = "WORKER_DIED"
                            termination_reason = WORKER_DIED
                            cell_terminal = True
                            break
                        if feedback_run.killed_reason == INSTRUMENT_FAULT:
                            # The harness's own transport (Pi's RPC stdio stream)
                            # broke mid-round: the session can never be observed
                            # again. The round graded before this one stands;
                            # nothing more can run.
                            verdict = "FAIL"
                            attempts_to_green = "INSTRUMENT_FAULT"
                            termination_reason = INSTRUMENT_FAULT
                            cell_terminal = True
                            break
                        if feedback_run.context_exhausted:
                            # ContextOverflowError mid-repair: the session was too large
                            # to compact, so nothing can continue. Stop the run; the
                            # round graded before this one is the cell's result.
                            verdict = "FAIL"
                            attempts_to_green = "CONTEXT_EXHAUSTED"
                            termination_reason = CONTEXT_EXHAUSTED
                            self._progress(
                                f"PROGRESS run_label={run_label} step=context-exhausted-stop "
                                f"phase=feedback-{attempt} graded={len(attempt_reports)}"
                            )
                            cell_terminal = True
                            break
                        if feedback_run.spend_limit_reached:
                            verdict = "FAIL"
                            attempts_to_green = "SPEND_LIMIT"
                            termination_reason = SPEND_LIMIT
                            cell_terminal = True
                            break
                        if (
                            feedback_run.exit_code not in (0, None)
                            and feedback_run.killed_reason not in _HARNESS_LIMIT_REASONS
                        ):
                            verdict = "FAIL"
                            attempts_to_green = (
                                "DID_NOT_CONFORM" if not conformed else "FAIL"
                            )
                            termination_reason = "harness_error"
                            cell_terminal = True
                            break

                        if phase.rollback is not None:
                            self._piece_commit_after_turn(
                                run_dir=run_dir,
                                worktree=worktree,
                                run_label=run_label,
                                phase=phase,
                                turn_kind="repair",
                                state_before=piece_state_before,
                                head_before=piece_head_before,
                                attempt=attempt,
                            )

                    if cell_terminal:
                        break

            # WO-PAUSE-AFTER-GRADE: FINAL pause. Every normal loop-exit path
            # converges here; this is the last statement inside the cell
            # context, so release resumes into the normal unconditional
            # teardown (RC-6). Replaces the deleted env gate (BENCH_HOLD_UI):
            # the pause fires ONLY when `pause_after_grade` is on. kind="final",
            # told_text is None (nothing further is being sent).
            if self.pause_after_grade:
                final_attempt = (
                    attempt_reports[-1]["attempt"] if attempt_reports else None
                )
                self._paused_seconds += self._run_operator_pause(
                    run_label=run_label,
                    run_dir=run_dir,
                    worktree=worktree,
                    active_cell=active_cell,
                    session_id=session_id,
                    kind="final",
                    attempt=final_attempt,
                    told_text=None,
                    grade=(
                        None
                        if final_attempt is None
                        else _pause_grade(
                            final_report,
                            run_dir / f"attempt-{final_attempt}-report.json",
                        )
                    ),
                    # The phase the cell stopped on. `last_phase` is held outside
                    # the loop for exactly this: a cell that never reached a
                    # phase publishes NO label rather than a stale or invented one.
                    phase_label=(
                        phase_label(last_phase, "troubleshooting")
                        if last_phase is not None
                        else None
                    ),
                )

        if termination_reason == "pending":
            verdict = "FAIL"
            attempts_to_green = "FAIL"
            termination_reason = "harness_error"

        wall_seconds = time.monotonic() - started - self._paused_seconds
        problems_final = self._normalize_problems(final_report.get("problems"))
        failed_gates_final = self._normalize_string_list(
            final_report.get("failed_gates")
        )
        # THE AUTOMATED ANTI-CHEAT SCAN IS REMOVED (operator, 2026-09-04). It read
        # `<worktree>.events.jsonl`, whose only writer was the stdout subprocess
        # transport deleted in the serve-only migration — and a missing input
        # returned `cheated=False`, so every cell, honest or not, was stamped
        # "CLEAN: no oracle access detected". A check that cannot run and says
        # nothing is a broken check; one that cannot run and reports an all-clear
        # is the silent-degradation class this benchmark exists to refuse.
        #
        # The prompt-side anti-cheat RULE stays (see WO-ANTICHEAT-1 above, pinned
        # by tests/test_blinding.py), and the operator watching the live session
        # remains the backstop — which has been the standing posture since the operator
        # retired the automated verdict flip on 2026-08-10. What is gone is the
        # scan, the `CHEAT` verdict and the `CHEAT.json` marker, so nothing
        # claims a clean bill of health that was never earned.

        if attempt_reports:
            attempt_reports[-1]["termination_reason"] = termination_reason

        # The session DB is exported by the cell's teardown, which has already
        # run — the cell context closed above. Path mirrors `_cell_config`.
        tool_calls_count, test_invocations_count = self._extract_event_counts(
            worktree.parent / "session-db" / "opencode.db",
            session_id=getattr(self, "_cell_session_id", None),
        )
        transcript_status = write_session_transcript(
            worktree.parent / "session-db" / "opencode.db",
            worktree.parent / "transcript.md",
        )
        self._progress(
            f"PROGRESS run_label={run_label} step=transcript "
            f"status={transcript_status} path={worktree.parent / 'transcript.md'}"
        )
        mapping_status = write_session_mapping(
            session_db_path=worktree.parent / "session-db" / "opencode.db",
            checkpoint_index_path=checkpoint_root(run_dir) / "index.json",
            mapping_path=worktree.parent / "mapping.json",
            user_events_path=user_events_path,
            run_id=str(run_label),
        )
        self._progress(
            f"PROGRESS run_label={run_label} step=mapping "
            f"status={mapping_status} path={worktree.parent / 'mapping.json'}"
        )
        agentic_cycles_count = self._extract_agentic_cycles(user_events_path)
        problems_before_count: int | None = None
        if attempt_reports:
            first_n_problems = attempt_reports[0].get("n_problems")
            if isinstance(first_n_problems, int):
                problems_before_count = first_n_problems

        return ChallengeCellResult(
            build_chunks=build_chunk_completion(
                chunk_reports=tuple(chunk_reports),
                expected=build_chunk_expected,
                worktree=worktree,
            )
            if build_chunk_expected
            else None,
            verdict=verdict,
            attempts_to_green=attempts_to_green,
            termination_reason=termination_reason,
            conformed=bool(final_report.get("conformed", False)),
            input_tokens=input_tokens_total,
            output_tokens=output_tokens_total,
            reasoning_tokens=reasoning_tokens_total,
            cache_read_tokens=cache_read_total,
            cache_write_tokens=cache_write_total,
            turns=turns_total,
            wall_seconds=wall_seconds,
            paused_seconds=round(self._paused_seconds, 3),
            failed_gates=failed_gates_final,
            problems_final=problems_final,
            attempt_reports=attempt_reports,
            worktree=str(worktree),
            session_id=session_id,
            session_title=self._session_title,
            piece_events=self._piece_events,
            variant=self.variant,
            model=self.model,
            # Not known is None, never a free run.
            wall_cost_usd=cell_cost_usd if self._cost_usd({}) is not None else None,
            tool_calls=tool_calls_count,
            test_invocations=test_invocations_count,
            agentic_cycles=agentic_cycles_count,
            problems_before=problems_before_count,
            provider_truncations=provider_truncations_total,
            cap_cutoffs=cap_cutoffs_total,
            cap_cutoffs_nudged=cap_cutoffs_nudged_total,
            transport_resume_count=transport_resume_count,
            turn_anomalies=turn_anomalies_all,
            truncated_turns=len(turn_anomalies_all),
            truncated_turns_retried=sum(
                1 for record in turn_anomalies_all if record.get("retried")
            ),
            guard_aborted_turns=sum(
                1
                for record in turn_anomalies_all
                if record.get("terminal") == TURN_TERMINAL_GUARD_ABORT
            ),
            # Every anomaly EXCEPT the model's own (loop guard, stall
            # watchdog, cap cut-off): see _is_instrument_anomaly.
            instrument_anomaly_turns=sum(
                1 for record in turn_anomalies_all if _is_instrument_anomaly(record)
            ),
            # WO-I1: the UNRECOVERED complement — every anomaly except the
            # recoverability gate's RECOVERABLE set (guard_abort,
            # transport_error+provider_unavailable,
            # transport_error+stream_finalize_timeout), regardless of whether
            # a retry actually happened. See the field's definition.
            unrecovered_anomaly_turns=sum(
                1 for record in turn_anomalies_all if _is_unrecovered_anomaly(record)
            ),
            finalize_timeout_turns=sum(
                1
                for record in turn_anomalies_all
                if record.get("terminal") == TURN_TERMINAL_TRANSPORT_ERROR
                and record.get("reason") == REASON_STREAM_FINALIZE_TIMEOUT
            ),
            stalled_turns=sum(
                1
                for record in turn_anomalies_all
                if record.get("terminal") == TURN_TERMINAL_STALLED
            ),
            observation_lost_turns=sum(
                1
                for record in turn_anomalies_all
                if record.get("terminal") == TURN_TERMINAL_OBSERVATION_LOST
            ),
            unmetered_turns=unmetered_turns_total,
            unmetered_turn_wall_s=unmetered_turn_wall_total,
            worker_image_fingerprint=worker_image_identity,
        )

    def _round_before_resume(self) -> dict[str, Any] | None:
        """The grade of the code before the resumed check-point, or None without one."""
        assert self.resume_checkpoint is not None
        path = Path(self.resume_checkpoint["dir"]) / "previous-round.json"
        if not path.is_file():
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        # A record that can't say what failed, or on which code, says nothing at all.
        missing = {"failed_gates", "problems", "phase_index", "state_hash"} - set(
            report
        )
        if missing:
            raise ValueError(f"{path} has no {', '.join(sorted(missing))}")
        return {
            "phase_index": report["phase_index"],
            "state_hash": report["state_hash"],
            "failed_gates": [str(g) for g in report["failed_gates"]],
            "failing_aspects": _failing_aspects(report["problems"]),
        }

    def _run_operator_pause(
        self,
        *,
        run_label: str,
        run_dir: Path,
        worktree: Path,
        active_cell: DockerCell,
        session_id: str | None,
        kind: str,
        attempt: int | None,
        told_text: str | None,
        grade: dict[str, Any] | None,
        why: str | None = None,
        phase_label: dict[str, Any] | None = None,
    ) -> float:
        """Run ONE operator pause (WO-PAUSE-AFTER-GRADE).

        Holds the cell stack via `_hold_for_operator` (which boots the artifact
        host-side and blocks until the operator releases it), brackets it with
        `pause.start`/`pause.end` live events, and returns the seconds this
        pause took — the artifact boot included — so the caller can exclude
        them from wall time. `kind` is "round" (a graded pass, feedback not yet
        sent), "final" (run end), or a piece's question: "rollback" (may this be
        sent?) and "instrument-fault" (the grader could not measure the piece;
        the operator is asked, the model is told nothing, and releasing the
        pause grades again), each with its `why`. `phase_label` is the canonical
        phase identity (:func:`harness.prompt_pack.phase_label`) of the phase
        the cell is on, so both pause records name it in the same spelling as
        every other record — absent, never null, when no phase was reached.
        """
        live = getattr(self, "_live", None)
        cell_seq = getattr(self, "_cell_seq", None)
        if live is not None:
            live.emit(
                "pause.start",
                cell_seq=cell_seq,
                session_id=session_id,
                pause_kind=kind,
                attempt=attempt,
                # None = unbounded: a round count is observed, never declared.
                max_attempts=None,
                **(phase_label or {}),
            )
        started = time.monotonic()
        _hold_for_operator(
            run_label=run_label,
            run_dir=run_dir,
            worktree=worktree,
            container_name=active_cell.container_name,
            live_view_url=f"http://127.0.0.1:{self.serve_host_port}",
            progress=self._progress,
            kind=kind,
            attempt=attempt,
            max_attempts=None,
            told_text=told_text,
            grade=grade,
            why=why,
        )
        held_s = time.monotonic() - started
        if live is not None:
            live.emit(
                "pause.end",
                cell_seq=cell_seq,
                session_id=session_id,
                pause_kind=kind,
                attempt=attempt,
                held_s=round(held_s, 3),
                **(phase_label or {}),
            )
        return held_s

    def _run_cell_attempt(
        self,
        *,
        active_cell: DockerCell,
        run_label: str,
        phase: str,
        prior_cost_usd: float,
        kill_hook: Callable[[], None] | None,
        kill_shell: Callable[[int], None] | None = None,
        stdin_text: str,
        attempt: int | None = None,
        compaction_watermark: int | None = None,
        phase_label: dict[str, Any] | None = None,
    ) -> _OpencodeRunStats:
        """Run ONE cell attempt, delivered over the serve session.

        WO-WATCH-1F transport unification: every scoring attempt (initial,
        feedback, pass-verdict) is delivered to the founder-visible ``opencode
        serve`` session via :meth:`_run_serve` (``POST
        /api/session/<id>/prompt`` -> job, then inbox -> active until idle ->
        persisted-transcript metering) so the founder
        TUI and the transcript advance and truncation capture fires on EVERY
        attempt — not just the first.

        ONE TRANSPORT, NO SECOND ROUTE. There is no stdout fallback: an attempt
        that cannot be delivered over the serve session raises
        :class:`ServeTransportError` and the cell aborts. It used to swap
        silently to the subprocess path on any exception, which meant a single
        cell could deliver some attempts one way and some the other and report
        one set of numbers for both.

        A serve-driven attempt IS re-driven in place by the WO-LOOPREC-1
        loop-guard recovery inside :meth:`_run_serve` (bounded
        anti-repetition nudge on a ``relay_loop_detected`` terminal); no other
        resume nudge fires.
        """
        if self._serve_client is None or self._cell_session_id is None:
            raise ServeTransportError(
                f"no serve session for phase {phase} — the benchmark has one "
                "transport and there is no second way to deliver this attempt"
            )
        try:
            return self._run_serve(
                active_cell=active_cell,
                client=self._serve_client,
                harness=self._harness,
                harness_factory=self._harness_factory,
                session_id=self._cell_session_id,
                prompt=stdin_text,
                run_label=run_label,
                phase=phase,
                prior_cost_usd=prior_cost_usd,
                kill_hook=kill_hook,
                kill_shell=kill_shell,
                attempt=attempt,
                compaction_watermark=compaction_watermark,
                # The phase identity travels with the DRIVE, not with the
                # `feedback-{attempt}` transport string: the string is a
                # position on the wire the dashboard reads, the label is which
                # phase of the plan this round belongs to.
                phase_label=phase_label,
            )
        except ServeTransportError:
            raise
        except CompactionFailureError:
            # An infrastructure compaction fault, not a transport fault: the
            # callers map it to its own terminal reason and notice.
            raise
        except Exception as exc:
            self._progress(
                f"PROGRESS run_label={run_label} step=serve-drive phase={phase} "
                f"status=abort reason=exception detail={exc}"
            )
            raise ServeTransportError(
                f"phase {phase} failed on the serve transport ({exc}) — aborting "
                "rather than delivering this attempt by another route"
            ) from exc

    # ── FEEDBACK VOICE (WO-FEEDBACK-1) ───────────────────────────────────────
    #
    # The benchmark's fiction is that a USER is telling the model what is still
    # broken. Everything the model receives must read that way, because a model
    # that recognises an automated grader loop can optimise toward test names
    # instead of toward the product — which is a different measurement than the
    # one this instrument claims to take.
    #
    # Grader-internal identity (`[G05]`, `[F01]`, `conformance:`, `REQ-*`) is
    # therefore STRIPPED from the delivered text. It is NOT stripped from the
    # artifacts: `failed_gates`, `gate_results` and the roster keep the exact
    # tokens, so the board and every scorecard still address gates precisely.
    # The model hears a human; the record keeps the ids.

    # Absolute paths and stack frames in an assertion message point at the gate
    # files, which the worker cannot read (`external_directory: deny`). Leaving
    # them in only invites turns wasted trying.
    _PATH_RE = re.compile(r"(?:file://)?/\S+")

    # Token as a LOOKUP KEY (anchored, captures the token it matches).
    _GATE_TOKEN_KEY_RE = re.compile(r"^\s*\[([A-Z]+[0-9]*)\]")
    # Conformance sub-checks carry no bracket token; their stable identity is
    # the `REQ-XXX/sub.check` key that `pregate.ts` assigns.
    _CONF_KEY_RE = re.compile(r"^\s*(?:conformance:)?(REQ-[A-Z0-9-]+/\S+)")

    # ── WHICH OF THE TWO PEOPLE REPORTS THIS ─────────────────────────────────
    #
    # The repair message carries two lists from two humans (see
    # `_build_feedback_prompt`). This is the ONE place that decides which, and
    # both the prompt builder and the voice guards read it — two classifiers
    # would let the prompt route a line the guards judged by the other bar.
    #
    #   TESTER   the person playing the game. Reports symptoms. Cannot possibly
    #            observe a JSON field or an automation attribute.
    #   TEAM     a software team integrating the app. Reads API responses and
    #            selects elements. Everything they report is invisible to a
    #            player, which is why forcing it into the tester's mouth
    #            produced "The game doesn't seem to start up correctly at all"
    #            over eleven findings that had nothing to do with starting up.
    #
    # Conformance checks carry a `REQ-*/` key and are split by prefix. Every
    # OTHER gate (`[G05]`, `[F12]`, …) is a played-game symptom and is the
    # tester's by default — the team is an addition, never a reclassification.
    # REQ-RESPONSIVE is a FREEZE — the most player-visible symptom there is, and
    # one an integrator reading API responses would never phrase. Tester, always.
    # All of REQ-RESPONSIVE, the backend files' deadlines too (moving,
    # awkwardroll, bearingoff, aiturn): an engine that never returns freezes the
    # game a player is playing (operator, 2026-10-17: team prose is only for what a
    # player would NEVER see; a frozen game is seen).
    _TESTER_CONF_PREFIXES = ("REQ-RENDER/", "REQ-HINT/", "REQ-RESPONSIVE/")

    @classmethod
    def _aspect_order(cls):
        """Where each check's test asks each aspect (stages.aspect_order), read once."""
        cached = getattr(cls, "_ASPECT_ORDER_CACHE", None)
        if cached is None:
            cached = aspect_order(_GRADER_DIR)
            cls._ASPECT_ORDER_CACHE = cached
        return cached

    @classmethod
    def _player_stages(cls) -> list[Stage]:
        """The challenge's player order (grader/checks.json), loaded once."""
        cached = getattr(cls, "_PLAYER_STAGES_CACHE", None)
        if cached is None:
            cached = load_stages(_GRADER_DIR / "checks.json")
            cls._PLAYER_STAGES_CACHE = cached
        return cached

    @classmethod
    def _player_layers(cls) -> LayerMap:
        """Which layer each check belongs to (grader/layers.json), loaded once.

        A layered grade is scoped by `--layer N`, and the repair message has to
        be scoped the same way: a layer-1 pass must not tell the model about a
        layer-3 check it has not been asked for yet. `player_view` drops those
        against this map.
        """
        cached = getattr(cls, "_PLAYER_LAYERS_CACHE", None)
        if cached is None:
            cached = load_layers(_GRADER_DIR / "layers.json")
            cls._PLAYER_LAYERS_CACHE = cached
        return cached

    def _ensure_gate_roster(self, *, run_dir: Path, run_label: str) -> Path:
        """Make sure a gate roster exists for this cell's grades; return it.

        WHY A LAYERED GRADE NEEDS ONE. `report.mjs` refuses to report a pass it
        cannot scope: the roster is how a scoped grade says which gates exist
        and therefore which ones never ran (grader/report.mjs). A campaign also
        writes one before its first cell, and that roster is the denominator
        every grade in the campaign is compared against — so an existing file is
        used exactly as it is and never re-baselined (invariant I-6). Only when
        there is none (a direct cell run, or a campaign whose enumeration
        failed) is one produced here, at `run_dir/gate-roster.json`.

        ONCE, NEVER PER GRADE: the file check below short-circuits every call
        after the first, and the enumeration itself executes no test.

        FAIL LOUD. A layered grade without a roster cannot report what did not
        run, and a cell that silently graded blind would look identical to one
        that graded the whole suite.
        """
        existing = self.gate_roster_path
        if existing is not None and existing.is_file():
            return existing

        target = Path(run_dir) / "gate-roster.json"
        script = _GRADER_DIR / "roster.mjs"
        if not script.is_file():
            raise RuntimeError(
                f"layered grading needs a gate roster but {script} is missing — "
                "the grader's enumerator is not in the image this harness was "
                "built against"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            completed = subprocess.run(
                [
                    "node",
                    str(script),
                    "--out",
                    str(target),
                    # The roster is metadata for the challenge this cell runs;
                    # `--task` is the label the artifact carries, and the
                    # challenge names itself by its directory (as task_id does).
                    "--task",
                    self.task_dir.name,
                ],
                cwd=str(script.parent),
                capture_output=True,
                text=True,
                timeout=_GATE_ROSTER_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(
                f"could not enumerate the gate roster for a layered grade "
                f"({type(exc).__name__}: {exc})"
            ) from exc
        if not target.is_file():
            raise RuntimeError(
                f"the gate roster enumeration wrote nothing to {target} "
                f"(exit={completed.returncode}, "
                f"stderr={(completed.stderr or '').strip()[:400] or 'none'}) — "
                "a layered grade needs it to say which gates never ran"
            )
        self.gate_roster_path = target
        self._progress(
            f"PROGRESS run_label={run_label} step=gate-roster path={target} "
            f"exit={completed.returncode}"
        )
        return target

    _TESTER_CONF_EXACT = ("REQ-BIND/boot",)

    # WHO TELLS WHAT is decided in FeedbackMixin.feedback_channel: a check that
    # looks at the code underneath (grader/checks.json "looks": "code") is the
    # software team's by where it looks; a page check or aspect is the team's when
    # grader/voices.json lists it (operator, 2026-11-17). The hand list of team gate
    # tokens that lived here is gone.

    # HARNESS-INFRA CHECK NAMES (WO-FEEDBACK-VOICE-3 follow-up, 2026-08-30).
    # These are born only when a RUNNER DIES mid-run —
    # `backend:runner backend/gates-13-16.test.ts` (report.mjs abort case),
    # `frontend:boot`, `backend:report-parse <file>` — and no preflight can
    # pin a symptom line for a name that does not exist until a run fails.
    # They are not gates: the roster has no row for them, and the model cannot
    # repair the gate tooling from inside its cell. A check matching this
    # pattern must NEVER reach `_humanize_check`, because the single-system
    # contract (every check maps to a human symptom line) is defined over
    # GATES, and raising here turns a harness/instrument failure into a
    # campaign-ending crash (measured: run 1788122095 attempt 3 — the
    # gates-13-16 runner was killed externally, the abort line reached
    # `_build_feedback_prompt`, MissingFeedbackOverrideError propagated out of
    # run_cell, and the whole run died with a traceback AFTER the graded
    # attempt had already been recorded).
    _HARNESS_INFRA_CHECK_RE = re.compile(
        # `conformance:runner` replaced `conformance:boot` (2026-09-05). The old
        # name was attached to a FABRICATED problem the conformance phase
        # invented whenever it failed unreadably — a fallback in the scored
        # path, and the thing that let a phase with 11 real failings publish as
        # one boot complaint AND as gradable. The phase now reports itself
        # unreadable and the attempt is marked ungradable, exactly as an aborted
        # backend runner already was. The name says the RUNNER could not be
        # read, never that the code failed to boot.
        # `runner:exception` is report.mjs's own death (it threw; gradable
        # false). Absent here it reached stage_of, which raises for any
        # unstaged name — aborting the campaign over an instrument fault.
        r"^(?:backend:runner|backend:report-parse|frontend:boot|conformance:runner|runner:exception)\b"
    )

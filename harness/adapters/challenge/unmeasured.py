"""Whose fault is an unmeasured grade? — the harness-side flow.

A grade can come back with ``report["unmeasured"]`` entries while carrying
nothing plainly wrong to tell the model (``problems`` and ``failed_gates``
empty). The old answer was to pause the operator and void the cell. That
blames the model, or the operator, for an answer the grader could not produce.
The authoritative flow is instead:

1. Grade our own finished game (``task/<challenge>/golden``) in the same
   grader image, with the same ``checks``, right then.
2. Ours is fine → grade the build once more. If that grade is measurable it is
   the one that counts; if it still cannot be measured, the model is told the
   unmeasured check's own message like any other failure.
3. Ours is troubled too (unreadable, ungradable, or itself unmeasured) → it is
   this machine. Wait a minute, then start again at step 1. After three rounds
   pause for the operator (plainly).
4. Releasing that pause grades again. It never ends the run and never voids it.
   Only stopping the run ends it.

None of these extra grades counts as one of the model's attempts, and none is
shown to the model. The flow is a mixin of small, individually-testable
methods; ``ChallengeRunner`` inherits it once wired.

This module must not import from the package __init__ -- the package __init__
imports this module. The single-grade primitive (``_run_gate_report``), the
operator pause (``_run_operator_pause``) and the progress sink live on the
runner via its other mixins; this mixin only orchestrates them.

INSTRUMENT ARTIFACTS LIVE IN ``<run_dir>/instrument/``, NOT IN ``<run_dir>``
ITSELF. ``gate_argv`` mounts the report's parent as the grader's one writable
path (``/out``), and the gate runner writes its per-phase logs, ``capture.log``
and ``attempt-<n>-board.png`` beside the report. Writing the instrument grade's
report straight into the cell's run dir would overwrite the candidate
attempt's board capture and phase logs. The report still sits inside the
cell's run dir, outside the worktree the worker container mounts, so the model
can never read it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from harness.prompt_pack import phase_label

from .exceptions import GateTimeoutError, GraderReportUnreadableError
from .stages import check_id, needs_of

#: How many golden-game rounds end in the operator pause (the operator: "After three
#: rounds, pause for the operator").
UNMEASURED_ROUNDS_BEFORE_PAUSE = 3

#: Subdirectory of the cell's run dir holding the instrument probes' reports
#: and logs (see the module docstring for why not the run dir itself).
INSTRUMENT_DIRNAME = "instrument"
GOLDEN_REPORT_NAME = "golden-report.json"
GOLDEN_LOG_NAME = "golden-gate.log"
REGRADE_REPORT_NAME = "regrade-report.json"
REGRADE_LOG_NAME = "regrade-gate.log"

#: The operator: "Wait a minute, then start again at step 1."
UNMEASURED_WAIT_SECONDS = 60


def _extract_bracketed_title(text: Any, token: str) -> str | None:
    """The chain segment starting with ``[<token>]``, or None.

    A gate result id is either the bare token (when it uniquely names one
    test) or a slug ``<phase>/<file>::<chain>`` whose chain is joined with
    ``" > "``; a roster entry carries the leaf ``test_name`` and the whole
    ``full_name``. Only the bracketed segment is the title the telling
    pipeline resolves a gate token from (``_humanize_check`` anchors on
    ``^\\s*\\[([A-Z]+[0-9]*)\\]``).
    """
    raw = str(text or "").strip()
    prefix = f"[{token}]"
    if "::" in raw:
        raw = raw.split("::", 1)[1].strip()
    for part in raw.split(" > "):
        candidate = part.strip()
        if candidate.startswith(prefix):
            return candidate
    return None


class UnmeasuredFlowMixin:
    # ── READING THE REPORT ──────────────────────────────────────────────────

    def _report_unmeasured(self, report: Any) -> list:
        """The report's ``unmeasured`` entries, ``[]`` if absent or not a list."""
        if not isinstance(report, dict):
            return []
        value = report.get("unmeasured")
        return list(value) if isinstance(value, list) else []

    def _drop_unmeasured_waiters(self, report: Any) -> Any:
        """A COPY of ``report`` without the problems that only wait on an unmeasured check.

        When the board never holds still (P112 unmeasured), every check that needed
        a still board fails with nothing but ``[needs: P112]``. Those are no finding
        of their own: they wait on a check that has no answer yet, exactly as a
        waiter on a failed check is withheld. Left in, they made a grade look
        plainly wrong, so the whose-fault flow never started and the cell stopped
        on a grader alarm (12-21). The fault suite's renderer drops them the same way.
        """
        ids = {
            str(u.get("check")).strip()
            for u in self._report_unmeasured(report)
            if isinstance(u, dict) and u.get("check")
        }
        problems = report.get("problems") if isinstance(report, dict) else None
        if not ids or not isinstance(problems, list):
            return report
        # Down the chain: a check that waits on a withheld one is withheld too.
        kept = list(problems)
        while True:
            gone = [
                p
                for p in kept
                if isinstance(p, dict) and any(n in ids for n in needs_of(p))
            ]
            if not gone:
                break
            kept = [p for p in kept if p not in gone]
            ids |= {check_id(str(p.get("check", "")).strip()) for p in gone} - {
                "",
                None,
            }
        if len(kept) == len(problems):
            return report
        out = dict(report)
        out["problems"] = kept
        failed = report.get("failed_gates")
        if isinstance(failed, list):
            still = {
                str(p.get("check", "")).strip() for p in kept if isinstance(p, dict)
            }
            out["failed_gates"] = [g for g in failed if str(g).strip() in still]
        return out

    def _tellable_unmeasured(self, report: Any) -> list:
        """The unmeasured entries the model may be told: all but running out of time."""
        return [
            u
            for u in self._report_unmeasured(report)
            if isinstance(u, dict)
            and str(u.get("aspect") or "").strip().lower() != "time"
        ]

    def _is_unmeasured_only(self, report: Any) -> bool:
        """True iff the report has unmeasured entries and nothing plainly wrong.

        Reads ONLY ``unmeasured``, ``problems`` and ``failed_gates``. Never
        ``verdict``, ``results`` or ``gate_results``: those read FAIL even when
        only ``unmeasured`` fired.
        """
        if not isinstance(report, dict):
            return False
        if not self._report_unmeasured(report):
            return False
        if report.get("problems"):
            return False
        return not report.get("failed_gates")

    # ── THE TWO INSTRUMENT GRADES ───────────────────────────────────────────

    def _instrument_run_dir(self) -> Path:
        """The cell's run dir, where the instrument reports are written.

        ``_resolve_unmeasured_grade`` sets ``self._unmeasured_run_dir`` from
        ``report_json``'s parent before the first golden grade. A caller that
        invokes ``_grade_golden_once`` directly can set that attribute (or
        ``self.run_dir``).
        """
        for attr in (
            "_unmeasured_run_dir",
            "run_dir",
            "_run_dir",
            "cell_dir",
            "_cell_dir",
        ):
            value = getattr(self, attr, None)
            if value is not None:
                return Path(value).expanduser().resolve()
        raise RuntimeError(
            "unmeasured flow: the cell's run dir is unknown; set "
            "self._unmeasured_run_dir (or self.run_dir) before grading the "
            "golden game"
        )

    def _grade_once(
        self,
        *,
        target: Path,
        report_path: Path,
        log_path: Path,
        checks: tuple[str, ...] | None,
        layer: int | None,
        run_identity: str | None,
    ) -> dict[str, Any] | None:
        """One SINGLE grade (not the two-pass ``_grade_measured``).

        ``target`` is mounted read-only at ``/candidate`` by ``gate_argv``; it
        is never copied anywhere. ``attempt=None`` keeps this probe from
        pretending to be a numbered model attempt. Returns the parsed report,
        or None when the grade was unreadable or ungradable.
        """
        report_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            report = self._run_gate_report(
                worktree=target,
                report_path=report_path,
                log_path=log_path,
                attempt=None,
                run_identity=run_identity,
                layer=layer,
                checks=checks,
            )
        except (GraderReportUnreadableError, GateTimeoutError):
            return None
        if not isinstance(report, dict) or report.get("gradable") is False:
            return None
        return report

    def _grade_golden_once(
        self,
        *,
        attempt_label,
        checks,
        layer,
        run_identity,
    ) -> dict[str, Any] | None:
        """Grade our own finished game (``task/<challenge>/golden``) ONCE.

        Same grader image and ``checks`` as the candidate grade. The golden
        tree is mounted from its host path, read-only, as the grader target; it
        is never copied into the worktree and its report is written in the
        cell's run dir (under ``instrument/``), never inside the worktree.
        """
        run_dir = self._instrument_run_dir()
        instrument_dir = run_dir / INSTRUMENT_DIRNAME
        golden_dir = Path(self.task_dir) / "golden"
        if not golden_dir.is_dir():
            self._progress(
                f"PROGRESS step=unmeasured-golden attempt_label={attempt_label} "
                f"result=no-golden path={golden_dir}"
            )
            return None
        report = self._grade_once(
            target=golden_dir,
            report_path=instrument_dir / GOLDEN_REPORT_NAME,
            log_path=instrument_dir / GOLDEN_LOG_NAME,
            checks=checks,
            layer=layer,
            run_identity=run_identity,
        )
        self._progress(
            f"PROGRESS step=unmeasured-golden attempt_label={attempt_label} "
            f"result={'measured' if report is not None else 'unreadable'} "
            f"report={instrument_dir / GOLDEN_REPORT_NAME}"
        )
        return report

    def _regrade_build_once(
        self,
        *,
        attempt_label,
        worktree,
        checks,
        layer,
        run_identity,
    ) -> dict[str, Any] | None:
        """Grade the candidate build ONCE more to a probe report path."""
        worktree_path = Path(worktree).expanduser().resolve()
        instrument_dir = worktree_path.parent / INSTRUMENT_DIRNAME
        if not worktree_path.is_dir():
            self._progress(
                f"PROGRESS step=unmeasured-regrade attempt_label={attempt_label} "
                f"result=no-worktree path={worktree_path}"
            )
            return None
        report = self._grade_once(
            target=worktree_path,
            report_path=instrument_dir / REGRADE_REPORT_NAME,
            log_path=instrument_dir / REGRADE_LOG_NAME,
            checks=checks,
            layer=layer,
            run_identity=run_identity,
        )
        self._progress(
            f"PROGRESS step=unmeasured-regrade attempt_label={attempt_label} "
            f"result={'measured' if report is not None else 'unreadable'} "
            f"report={instrument_dir / REGRADE_REPORT_NAME}"
        )
        return report

    # ── TELLING AN UNMEASURED CHECK LIKE ANY OTHER FAILURE ──────────────────

    def _roster_titles(self) -> dict[str, str]:
        """``gate_token -> bracketed leaf title`` from the runner's gate roster.

        ``self.gate_roster_path`` is the roster the runner was handed or wrote
        at cell start (``run_dir/gate-roster.json``). Absent or unreadable, no
        titles are known and callers fall back to ``[<token>]``.
        """
        path = getattr(self, "gate_roster_path", None)
        if path is None:
            return {}
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        gates = data.get("gates") if isinstance(data, dict) else None
        titles: dict[str, str] = {}
        if not isinstance(gates, list):
            return titles
        for gate in gates:
            if not isinstance(gate, dict):
                continue
            token = str(gate.get("gate_token") or "").strip()
            if not token or token in titles:
                continue
            for key in ("test_name", "full_name"):
                title = _extract_bracketed_title(gate.get(key), token)
                if title:
                    titles[token] = title
                    break
        return titles

    def _check_title(self, token: str, report: dict[str, Any]) -> str:
        """The bracketed check title for a bare gate token.

        Tries the report's own ``gate_results`` rows (slug ids carry the full
        title), then the runner's gate roster, then a bare ``[<token>]`` title,
        which ``_humanize_check`` still resolves by its anchor token.
        """
        raw = str(token or "").strip()
        if not raw:
            return ""
        if raw.startswith("["):
            return raw
        rows = report.get("gate_results")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                title = _extract_bracketed_title(row.get("id"), raw)
                if title:
                    return title
        title = self._roster_titles().get(raw)
        if title:
            return title
        return f"[{raw}]"

    def _unmeasured_counted_as_failed(self, report: dict[str, Any]) -> dict[str, Any]:
        """A COPY of ``report`` with each unmeasured entry turned into a problem.

        The synthesized problem routes through ``problems`` (and
        ``failed_gates`` when the report carries one) so the existing telling
        pipeline (``stages.player_view`` -> ``feedback._humanize_check``) tells
        the check's ``<gate>.<aspect>`` line like any other failure:

        * ``check`` is the BRACKETED title -- a bare token with a named aspect
          raises in ``_humanize_check`` (it cannot form ``<gate>.<aspect>``);
        * ``observed`` opens with ``[aspect: <aspect>]`` so the aspect's own
          line resolves.

        The ``unmeasured`` list in the copy is emptied: those entries are now
        told problems, not withheld looks. The original report is untouched.
        """
        entries = self._tellable_unmeasured(report)
        counted = dict(report)
        problems = (
            list(report.get("problems"))
            if isinstance(report.get("problems"), list)
            else []
        )
        failed_raw = report.get("failed_gates")
        failed = list(failed_raw) if isinstance(failed_raw, list) else None
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            token = str(entry.get("check") or "").strip()
            if not token:
                continue
            aspect = str(entry.get("aspect") or "").strip().lower()
            observed = str(entry.get("observed") or "").strip()
            title = self._check_title(token, report)
            marker = f"[aspect: {aspect}] " if aspect else ""
            problems.append(
                {
                    "check": title,
                    "expected": "gate passes",
                    "observed": f"{marker}{observed}",
                }
            )
            if failed is not None and title not in failed:
                failed.append(title)
        counted["problems"] = problems
        if failed is not None:
            counted["failed_gates"] = failed
        counted["unmeasured"] = []
        return counted

    # ── WAITING AND PAUSING ─────────────────────────────────────────────────

    def _wait_one_minute(self) -> None:
        """Wait out a round (override seam for tests)."""
        time.sleep(UNMEASURED_WAIT_SECONDS)

    def _unmeasured_operator_pause(
        self,
        *,
        report: dict[str, Any],
        report_json: Path,
        attempt: int,
        phase: Any,
        rounds: int,
        why: str | None = None,
    ) -> bool:
        """Pause for the operator after three troubled rounds.

        Returns True when the operator released the pause (grade again), False
        when the pause was interrupted, which is the run being stopped.
        """
        from .runner import _pause_grade

        why = why or (
            f"the grader still cannot measure the finished golden game after "
            f"{rounds} rounds: the grader on this machine is at fault, not the "
            "build. Releasing this pause grades the golden game again — the run "
            "does not end here."
        )
        run_dir = report_json.parent
        run_label = (
            getattr(self, "_run_label", None)
            or getattr(self, "run_label", None)
            or Path(self.task_dir).name
        )
        active_cell = getattr(self, "_active_cell", None) or getattr(
            self, "active_cell", None
        )
        session_id = getattr(self, "_cell_session_id", None) or getattr(
            self, "session_id", None
        )
        label = phase_label(phase, "troubleshooting") if phase is not None else None
        try:
            held = self._run_operator_pause(
                run_label=run_label,
                run_dir=run_dir,
                worktree=run_dir / "worktree",
                active_cell=active_cell,
                session_id=session_id,
                kind="instrument-fault",
                attempt=attempt,
                told_text=None,
                grade=_pause_grade(report, report_json),
                why=why,
                phase_label=label,
            )
        except BaseException as exc:  # noqa: BLE001 - an interrupt is Stop, which ends the run
            self._progress(
                f"PROGRESS step=unmeasured-pause attempt={attempt} result=stopped "
                f"detail={type(exc).__name__}: {exc}"
            )
            return False
        self._paused_seconds = float(
            getattr(self, "_paused_seconds", 0.0) or 0.0
        ) + float(held or 0.0)
        self._progress(
            f"PROGRESS step=unmeasured-pause attempt={attempt} result=released "
            f"held_s={float(held or 0.0):.1f}"
        )
        return True

    # ── THE ORCHESTRATOR ────────────────────────────────────────────────────

    def _resolve_unmeasured_grade(
        self,
        report,
        *,
        phase,
        attempt,
        checks,
        layer,
        run_identity,
        report_json,
    ) -> tuple[str, dict[str, Any] | None]:
        """Decide whose fault an unmeasured grade is; return what to tell.

        Returns ONE of:

        * ``("tell", report2)`` -- ``report2`` is tellable and counts as the
          model's attempt: either the clean re-measured grade, or the report
          with its unmeasured entries turned into told problems;
        * ``("stopped", None)`` -- the operator stopped the run during a pause.

        Never returns a "void" signal. The only exit from the loop is a
        tellable grade or the run being stopped.
        """
        report_json_path = Path(report_json).expanduser().resolve()
        run_dir = report_json_path.parent
        worktree = run_dir / "worktree"
        # Context for _grade_golden_once, whose contract carries no paths.
        self._unmeasured_run_dir = run_dir

        rounds = 0
        while True:
            golden = self._grade_golden_once(
                attempt_label=attempt,
                checks=checks,
                layer=layer,
                run_identity=run_identity,
            )
            # Ours is fine only when it passes everything it was graded on.
            golden_fine = (
                golden is not None
                and not self._report_unmeasured(golden)
                and not golden.get("problems")
            )
            if golden_fine:
                regrade = self._regrade_build_once(
                    attempt_label=attempt,
                    worktree=worktree,
                    checks=checks,
                    layer=layer,
                    run_identity=run_identity,
                )
                if regrade is not None and not self._report_unmeasured(regrade):
                    self._progress(
                        f"PROGRESS step=unmeasured-resolved attempt={attempt} "
                        "result=remeasured"
                    )
                    return ("tell", regrade)
                source = self._drop_unmeasured_waiters(
                    regrade if regrade is not None else report
                )
                # Running out of time is this machine, never the build: it is
                # never told. With nothing else unmeasured, it is a troubled round.
                if not self._tellable_unmeasured(source):
                    rounds += 1
                    self._progress(
                        f"PROGRESS step=unmeasured-round attempt={attempt} "
                        f"round={rounds} build=out-of-time action="
                        + (
                            "wait"
                            if rounds < UNMEASURED_ROUNDS_BEFORE_PAUSE
                            else "pause"
                        )
                    )
                    if rounds < UNMEASURED_ROUNDS_BEFORE_PAUSE:
                        self._wait_one_minute()
                        continue
                    if not self._unmeasured_operator_pause(
                        report=report,
                        report_json=report_json_path,
                        attempt=attempt,
                        phase=phase,
                        rounds=rounds,
                        why=(
                            f"the build ran out of time to be measured {rounds} rounds "
                            "running, while our own finished game measured fine: this "
                            "machine is likely too busy. Releasing this pause grades "
                            "again — the run does not end here."
                        ),
                    ):
                        return ("stopped", None)
                    continue
                self._progress(
                    f"PROGRESS step=unmeasured-resolved attempt={attempt} "
                    f"result=counted-as-failed "
                    f"source={'regrade' if regrade is not None else 'attempt'}"
                )
                return ("tell", self._unmeasured_counted_as_failed(source))

            rounds += 1
            if rounds < UNMEASURED_ROUNDS_BEFORE_PAUSE:
                self._progress(
                    f"PROGRESS step=unmeasured-round attempt={attempt} "
                    f"round={rounds} golden=troubled action=wait"
                )
                self._wait_one_minute()
                continue

            self._progress(
                f"PROGRESS step=unmeasured-round attempt={attempt} "
                f"round={rounds} golden=troubled action=pause"
            )
            released = self._unmeasured_operator_pause(
                report=report,
                report_json=report_json_path,
                attempt=attempt,
                phase=phase,
                rounds=rounds,
            )
            if not released:
                return ("stopped", None)
            # Releasing the pause grades again -- back to step 1.
            continue
